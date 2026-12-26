"""Plan, inspect and freeze a dataset using Studio's selection and exposure rules."""
from argparse import BooleanOptionalAction
from collections import Counter, defaultdict
from dataclasses import replace
import json
import os
from pathlib import Path

from ..dataset import Policy, TASKS, digest, plan
from ..distribution import distribution
from ..exposure import inspect_references, read_reference
from ..fitness import QUESTIONS, fitness
from ..media import check_files, file_hash
from ..project import dumps, new_output, title
from ..releases import freeze, snapshot, versions
from ..split import SPLITS
from . import dataset_duplicates, dataset_release
from .common import Problem, page, pagination, read_json
from .dataset_release import verification


FORMAT = "visualreflex.plan/1"
REPLAN = "원본과 검수 이력, 기존 분할을 확인하고 dataset plan으로 새 계획을 만드세요."


def _read_references(ctx, paths, *, keep_records=False):
    tables, records = [], []
    with verification("reference_invalid", "분할 대조표 .vrref, dataset.json과 events.jsonl 또는 사건표 원본을 확인하세요."):
        for path in paths:
            table = read_reference(path, ctx.progress, keep_records=keep_records)
            record = dict(path=str(table.path), sha256=table.sha256, labels=table.labels)
            if table.release:
                record.update(release=table.release, snapshot_sha256=table.snapshot_sha256,
                              exposed_assets=len(table.associations))
            if table.path.name == "dataset.json":
                record["descriptor_sha256"] = file_hash(table.path, ctx.progress)
                check_files(table.files)
            tables.append(table)
            records.append(record)
    return tables, records


def _document(ctx, preview, records):
    # Keep decisions, never trust a serialized list of approved records or locks.
    body = dict(format=FORMAT, project=ctx.project.id, policy=preview.policy.to_dict(),
                stamp=preview.stamp, assignment=preview.assignment, references=records)
    return dict(body, sha256=digest(body))


def _load(ctx, source, *, keep_records=False):
    doc = read_json(source)
    try:
        if doc["format"] != FORMAT or doc["sha256"] != digest({k: v for k, v in doc.items() if k != "sha256"}):
            raise ValueError("계획 형식이나 파일 지문이 다릅니다.")
        if doc["project"] != ctx.project.id:
            raise ValueError("다른 프로젝트의 계획입니다.")
        policy = Policy.from_dict(doc["policy"])
        assignment = doc["assignment"]
        paths = [Path(ref["path"]) for ref in doc["references"]]
        if (not isinstance(assignment, dict) or any(s not in SPLITS for s in assignment.values())
                or not all(path.is_absolute() for path in paths)):
            raise ValueError("계획의 분할 또는 외부 대조 경로가 잘못됐습니다.")
    except (TypeError, ValueError, KeyError) as exc:
        raise Problem("plan_invalid", f"저장한 계획을 확인하세요. {exc}", hint=REPLAN, exit=5) from exc
    with verification("plan_invalid", REPLAN):
        preview = plan(ctx.project, policy, assignment=assignment)
    if preview.stamp != doc["stamp"]:
        raise Problem("plan_changed", "계획을 만든 뒤 프로젝트 자료나 이전 판본이 바뀌었습니다.",
                      hint=REPLAN, exit=4)
    tables, records = _read_references(ctx, paths, keep_records=keep_records)
    if _document(ctx, preview, records) != doc:
        raise Problem("references_changed", "계획의 외부 대조 기록이 달라졌습니다.", hint=REPLAN, exit=4)
    return preview, tables, doc


def _compare(ctx, preview, tables):
    if tables:
        with verification("reference_invalid", REPLAN):
            report = inspect_references(ctx.project, preview, tables)
        if report.blocked:
            preview.issues.append(report.summary)
        return report


def _move(ctx, preview, moves):
    targets = {}
    for spec in moves:
        name, _, split = spec.rpartition("=")
        if not name or split not in SPLITS:
            raise ValueError("--move에는 영상ID=train, 영상ID=val 또는 영상ID=test를 지정하세요.")
        group = preview.graph.groups[ctx.asset(name)]
        if targets.setdefault(group, split) != split:
            raise ValueError("한 묶음에 서로 다른 분할을 지정할 수 없습니다.")
    updated = {a: targets.get(preview.graph.groups[a], split) for a, split in preview.assignment.items()}
    issues = preview.graph.audit(updated, locked=preview.locked)
    if issues:
        raise Problem("split_locked", issues[0],
                      hint="계획을 저장하지 않았습니다. --move 없이 계획을 만든 뒤 dataset groups로 고정 배정을 확인하세요.",
                      details={"issues": issues}, exit=5)
    return updated


def _summary(preview, document, report):
    inputs, counts = preview.inputs, preview.counts()
    notes = preview.warnings + preview.input_warnings
    if len(preview.included) > len(preview.events):
        notes.append("한 사건에 여러 주석이 있습니다. 사건 ID 수와 출처 묶음 수를 따로 확인하세요.")
    if not preview.policy.local and any("로컬 전용" in s for s in preview.excluded.values()):
        notes.append("로컬 전용 영상은 제외했습니다. 로컬 연구에만 쓸 때 --local을 지정하세요.")
    if not preview.policy.group_sessions:
        notes.append("같은 촬영 세션의 영상이 나뉠 수 있습니다. 촬영 기록을 대조하세요.")
    for row in counts.values():
        row["simulations"] = row["assets"] - row["views"] - row["recordings"]
        row["asset_fraction"] = row["assets"] / len(inputs) if inputs else None
    comparison = None
    if report:
        comparison = dict(matched=report.matched, blocked=report.blocked, changes=report.changes,
                          conflicts=report.conflicts, inactive_changes=report.inactive_changes,
                          details=report.details[:10], stale=report.stale)
        if len(comparison["details"]) < len(report.details):
            notes.append("대표 묶음은 10건까지 표시합니다. 사건별 근거는 dataset check PLAN --include-matches로 확인하세요.")
    return dict(stamp=preview.stamp, plan_sha256=document["sha256"], policy=preview.policy, counts=counts,
                inputs=len(inputs), events=len(preview.events), labels=len(preview.included),
                locked_groups=len({preview.graph.groups[a] for a in preview.locked}),
                excluded=Counter(preview.excluded.values()), warnings=notes, issues=preview.issues,
                references=document["references"], comparison=comparison, blocked=bool(preview.issues))


def _checked(preview, document, report, **extra):
    result = {**_summary(preview, document, report), **extra}
    if result["blocked"]:
        hint = "제외 사유와 묶음의 노출 이력을 확인하세요. 실제 누수가 있으면 관련 평가를 재검토하세요."
        if report and report.conflicts:
            hint = "dataset check PLAN의 evidence에서 사건·행과 양쪽 분할을 확인하고 관련 평가를 재검토하세요."
        elif report and report.blocked and report.changes:
            hint = "기존 사건과 연결을 확인하고 dataset plan --from-plan PLAN --align으로 재계산하세요."
        raise Problem("plan_blocked", preview.issues[0], details=result, hint=hint, exit=5)
    return result


def _plan(ctx, args):
    options = {k: getattr(args, k) for k in Policy().to_dict() if getattr(args, k) is not None}
    if args.from_plan is not None:
        if options:
            raise ValueError("--from-plan은 기존 조건을 유지합니다. 과제를 바꾸려면 새로 계획하세요.")
        preview, tables, saved = _load(ctx, args.from_plan)
        records = saved["references"]
    else:
        policy = Policy()
        if args.from_version is not None:
            policy = Policy.from_dict(snapshot(ctx.project, ctx.version(args.from_version))["policy"])
        if "ratios" in options:
            options["ratios"] = tuple(options["ratios"])
        policy = replace(policy, **options)
        with verification("plan_invalid", REPLAN):
            preview = plan(ctx.project, policy)
        tables, records = [], []
    if args.reference:
        added, sources = _read_references(ctx, args.reference)
        tables.extend(added)
        records.extend(sources)
    if args.move:
        preview = plan(ctx.project, preview.policy, assignment=_move(ctx, preview, args.move))
    report = _compare(ctx, preview, tables)
    if args.align:
        if not report:
            raise ValueError("--align에는 --reference로 추가한 대조 자료가 필요합니다.")
        if report.changes and not report.conflicts and not report.stale and not preview.graph.audit(
                preview.assignment, locked=preview.locked):
            preview = plan(ctx.project, preview.policy, assignment=report.align(preview))
            report = _compare(ctx, preview, tables)
    document = _document(ctx, preview, records)
    out = ctx.output(args.out) if args.out is not None else None
    if out:
        with new_output(out) as handle:
            handle.write(dumps(document) + "\n")
    return _checked(preview, document, report, out=out)


def _evidence(preview, tables, report, args):
    """Explain the same transitive connections that block a freeze, one reference row at a time."""
    files = defaultdict(list)
    inputs = preview.inputs
    for key in preview.assets:
        files[preview.assets[key]["sha256"]].append(key)

    rows = []
    for index, table in enumerate(tables):
        for row, record in enumerate(table.records, 1):
            link = report.links.get(record["group"])
            if not link or (not link.local and len(link.splits) < 2):
                continue
            if link.reason != "match" or args.include_matches:
                rows.append((index, row, record, link))

    result = page(rows, args)
    items = []
    for index, row, record, link in result["items"]:
        same = []
        for key in files.get(record["sha256"], ()):
            asset = preview.assets[key]
            same.append(dict(id=key, name=asset["name"], kind=asset["kind"], selected=key in inputs,
                             stream=json.loads(asset["meta"])["stream"], group=preview.graph.groups[key]))
        items.append(dict(reference=index, row=row, record=record, reason=link.reason, same_file=same,
                          local_groups=link.local, reference_splits=link.splits))
    return dict(result, items=items, include_matches=args.include_matches,
                scope="reference는 references의 0 기준 번호, row는 사건표의 행 또는 .vrref 영상의 1 기준 순번입니다. "
                      "연결은 간접 관계도 포함합니다. 대조 기록만으로 실제 학습·시험 수행을 입증할 수 없습니다.")


def _check(ctx, args):
    preview, tables, document = _load(ctx, args.plan, keep_records=True)
    report = _compare(ctx, preview, tables)
    evidence = _evidence(preview, tables, report, args) if report else page([], args)
    return _checked(preview, document, report, evidence=evidence)


def _groups(ctx, args):
    preview, tables, _ = _load(ctx, args.plan)
    _compare(ctx, preview, tables)
    inputs = preview.inputs
    chosen = preview.graph.groups[ctx.asset(args.video)] if args.video is not None else None
    members = defaultdict(list)
    for a, group in preview.graph.groups.items():
        if not chosen or chosen == group:
            members[group].append(a)
    result = page(sorted(members), args)
    items = []
    for group in result["items"]:
        ids = members[group]
        rows = [dict(asset=a, name=preview.assets[a]["name"], input=a in inputs, locked=preview.locked.get(a),
                     reasons=preview.graph.reasons(a)) for a in ids]
        items.append(dict(group=group, split=preview.assignment[ids[0]], inputs=len(inputs.intersection(ids)),
                          locked=any(a in preview.locked for a in ids), members=rows))
    return dict(result, issues=preview.issues, items=items)


def _selection(ctx, args):
    preview, tables, _ = _load(ctx, args.plan)
    _compare(ctx, preview, tables)
    selected = preview.included | preview.inputs if preview.policy.task == "stream" else preview.included
    keys = {"included": selected, "excluded": preview.excluded,
            None: selected | preview.excluded.keys()}[args.status]
    result = page(sorted(keys), args)
    items = []
    for key in result["items"]:
        revision = preview.revisions.get(key)
        a = revision.asset if revision else key
        included = key in selected
        row = dict(asset=a, name=preview.assets[a]["name"], group=preview.graph.groups[a],
                   split=preview.assignment[a], included=included, reason=preview.excluded.get(key),
                   origin=preview.origins[a], kind=preview.assets[a]["kind"], composite=a in preview.composite)
        if revision:
            label = revision.label
            row.update(id=key, rev=revision.rev, state=revision.state, stale=revision.stale, event=label.event,
                       subject=label.subject, target=label.target, start=label.start, stop=label.stop,
                       outcome=label.outcome, risk=label.risk)
        if preview.policy.task == "stream":
            row["unit"] = "annotation" if revision else "source"
        items.append(row)
    return dict(result, issues=preview.issues, items=items)


def _distribution(ctx, args):
    if args.plan is not None:
        source, tables, _ = _load(ctx, args.plan)
        _compare(ctx, source, tables)
    else:
        source = snapshot(ctx.project, ctx.version(args.version))
    result = distribution(source, ctx.progress)
    out = ctx.output(args.out) if args.out is not None else None
    if out:
        result.save(out)
    notes = []
    for split, row in result.counts.items():
        if row["groups"] == 1:
            notes.append(f"{split}에 입력을 제공한 출처 묶음이 하나입니다.")
        for positive, negative, label in (("hit", "clear", "접촉"), ("danger", "safe", "위험")):
            if bool(row[positive]) != bool(row[negative]):
                notes.append(f"{split}의 {label} 확정 판정이 한 종류뿐입니다.")
    return dict(out=out, version=result.version, stamp=result.stamp, policy=result.policy,
                blocked=result.blocked, counts=result.counts, warnings=notes,
                totals={k: result.values(k)[-1] for k in result.counts["train"]})


def _fitness(ctx, args):
    out = ctx.output(args.out) if args.out else None
    tables = []
    source_hash = None
    comparison = None
    if args.plan is not None:
        source, tables, document = _load(ctx, args.plan)
        comparison = _compare(ctx, source, tables)
        source_hash = document["sha256"]
    elif args.version is not None:
        source = snapshot(ctx.project, ctx.version(args.version))
    else:
        source = plan(ctx.project)
    limits = dict(min_events=args.min_events, min_groups=args.min_groups,
                  min_before_ms=args.min_before_ms, min_after_ms=args.min_after_ms)
    if any(x is not None and x < 0 for x in limits.values()):
        raise ValueError("분할별 하한과 문맥 시간은 0 이상 정수로 지정하세요.")
    report = fitness(ctx.project, source, distinct_backgrounds=args.distinct_backgrounds,
                     measurement_only=args.measurement_only,
                     cross_check=comparison.evidence(tables) if comparison else None,
                     progress=ctx.progress, **limits)
    for table in tables:
        check_files(table.files)
    frozen = (report["details"]["cross_check"] or {}).get("sha256", ()) if args.version is not None else ()
    report.update(plan_sha256=source_hash, external_references=len(tables), frozen_reference_digests=len(frozen),
                  required=args.require or [])
    failures = [key for key in dict.fromkeys(report["required"]) if not report["questions"][key]["meets_checks"]]
    report["unmet"] = failures
    if out:
        with new_output(out) as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(dumps(report) + "\n")
            ctx.checkpoint()
        report.update(out=out, report_sha256=file_hash(out, ctx.progress))
    if not args.details:
        report.pop("details")
    if args.summary:
        for key in ("profiles", "rules", "relationships"):
            report.pop(key)
        report["findings"] = {k: v["count"] for k, v in report["findings"].items()}
        report["counts"] = {s: {k: row[k] for k in ("assets", "frames", "groups", "events", "labels")}
                            for s, row in report["counts"].items()}
    if failures:
        raise Problem("fitness_unmet", "연구 조건 미충족 · " + ", ".join(failures), details=report, exit=5,
                      hint="questions의 blocked_by와 findings를 대조하세요. 원장 보류와 연구 조건을 구분합니다.")
    return report


def _freeze(ctx, args):
    name = title(args.name)
    if any(v["name"] == name for v in versions(ctx.project)):
        raise Problem("release_exists", "같은 이름의 판본이 있습니다.", hint="새 판본 이름을 지정하세요.", exit=4)
    preview, tables, document = _load(ctx, args.plan)
    _checked(preview, document, _compare(ctx, preview, tables))

    def progress(phase, count, total):
        ctx.progress(phase, count, total)
        # Studio re-reads the event rows. Also retain the reviewed descriptor
        # identity across the handoff from the CLI check to Studio's transaction.
        if phase == "판본 고정":
            for table in tables:
                check_files(table.files)

    with verification("freeze_failed", REPLAN):
        key = freeze(ctx.project, name, preview, progress, references=tables)
    return dict(id=key, name=name, stamp=preview.stamp, plan_sha256=document["sha256"],
                inputs=len(preview.inputs), labels=len(preview.included))


def register(add):
    p = add("dataset plan", "과제별 선별과 묶음 배정, 이전 노출·누수 대조", _plan, mode="file",
            description="새 계획은 기본 조건을 씁니다. 종료값 5에서는 판본 고정이 보류됩니다. "
                        "plan_blocked일 때 --out을 지정하면 검토용 계획이 남습니다. "
                        "split_locked는 저장 전 오류입니다. --move 없이 고정 배정을 확인하세요.",
            example="-p DIR dataset plan --task observation --local --out plan.json")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--from-version", help="이 판본의 조건으로 현재 자료를 재계산")
    source.add_argument("--from-plan", help="저장한 조건·배정·대조 파일을 유지")
    p.add_argument("--out", help="검토와 판본 고정에 사용할 새 계획 JSON 경로")
    p.add_argument("--task", choices=TASKS, help="관측 전체 / 접촉 확정 / 위험 확정 / 박스 관측 / 원본 전체 연속 입력")
    p.add_argument("--ratios", type=int, nargs=3, metavar=("TRAIN", "VAL", "TEST"), help="입력 영상 수 기준 정수 비중")
    p.add_argument("--seed", type=int, help="배정 시드")
    for key, text in (("group-sessions", "같은 세션 묶기"), ("local", "로컬 연구 전용 포함"),
                      ("simulations", "모의 자료 포함"), ("derivatives", "파생 영상 포함"),
                      ("composites", "물체 합성과 후손 포함")):
        p.add_argument("--" + key, action=BooleanOptionalAction, help=text)
    p.add_argument("--reference", action="append", help="release footprint의 .vrref, dataset.json 또는 사건표 CSV·JSONL. 반복 가능")
    assignment = p.add_mutually_exclusive_group()
    assignment.add_argument("--align", action="store_true", help="기존 분할에 맞춰 미고정 묶음 이동")
    assignment.add_argument("--move", action="append", metavar="VIDEO=SPLIT", help="영상과 연결된 묶음 전체 이동. 반복 가능")
    for key, text, handler in (("check", "저장한 계획의 현재 조건과 누수 재검사", _check),
                               ("groups", "묶음별 배정·잠금·연결 근거 확인", _groups),
                               ("selection", "주석별 포함 여부와 제외 사유 확인", _selection)):
        p = add("dataset " + key, text, handler)
        p.add_argument("plan", help="저장한 계획 JSON")
        if key == "check":
            pagination(p, default=10)
            p.add_argument("--include-matches", action="store_true", help="충돌·차이와 함께 일치한 외부 대조 행도 표시")
        else:
            pagination(p)
        if key == "groups":
            p.add_argument("--video", help="이 영상이 속한 묶음만 표시")
        if key == "selection":
            p.add_argument("--status", choices=("included", "excluded"), help="포함 / 제외만 표시")
    p = add("dataset distribution", "분할별 사건·판정·출처·프레임 수와 구성표 CSV", _distribution, mode="file")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan", help="저장한 계획 JSON")
    source.add_argument("--version", help="고정 판본 ID 또는 이름")
    p.add_argument("--out", help="새 CSV 경로")
    p = add("dataset fitness", "과제별 적격성·표본 편향·시간·사용 이력 검사", _fitness, mode="file",
            description="기본은 현재 관측 계획입니다. 전체 재생, 실사 과제별 판독과 시계, 분할을 대조합니다. "
                        "파일 무결성이나 성능은 판정하지 않습니다. --require가 없으면 보류도 정상 보고합니다.",
            example="-p DIR dataset fitness --version VERSION --require replay --out report.json")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--plan", help="외부 대조까지 다시 확인할 계획 JSON")
    source.add_argument("--version", help="고정 판본 ID 또는 이름")
    p.add_argument("--out", help="전체 근거를 담은 새 비공개 JSON 파일")
    p.add_argument("--require", choices=QUESTIONS, action="append", help="선택한 검사 미충족 시 종료값 5. 반복 가능")
    p.add_argument("--distinct-backgrounds", action="store_true", help="배경 누락·공유 시 실사 과제 보류")
    p.add_argument("--measurement-only", action="store_true", help="대상 판독에 별도 계측 근거가 없으면 관련 실사 과제 보류")
    for flag, label in (("groups", "출처 묶음 수"), ("events", "사건 수"), ("before-ms", "기준 전 문맥(ms)"),
                        ("after-ms", "기준 후 문맥(ms)")):
        p.add_argument("--min-" + flag, type=int, help=f"분할별 {label} 하한 (기본 미지정)")
    detail = p.add_mutually_exclusive_group()
    detail.add_argument("--details", action="store_true", help="영상·사건·일반 구간별 근거도 응답에 포함")
    detail.add_argument("--summary", action="store_true", help="구성·사유 요약만 응답")
    p = add("dataset freeze", "전체 무결성 재검사 후 판본과 사용한 묶음 배정 고정", _freeze, mode="write",
            example="-p DIR dataset freeze plan.json --name v1 --apply")
    p.add_argument("plan", help="검토한 계획 JSON")
    p.add_argument("--name", required=True, help="새 판본 이름")
    dataset_release.register(add)
    dataset_duplicates.register(add)
