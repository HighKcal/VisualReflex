"""Inspect frozen selections, check current eligibility, and publish verified outputs."""
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
import zlib

from .. import footprint
from ..audit import verify_project
from ..dataset import digest
from ..exchange import compare_releases, export_research, verify_research
from ..media import check_files
from ..project import Conflict
from ..releases import export_bundle, restore_bundle, review_export, snapshot, versions
from . import inventory
from .common import Problem, page, pagination, state


PROJECT_HINT = "project verify로 등록 파일과 판본을 검사하고 보관한 원본과 대조하세요."
INTEGRITY_HINT = "보관본·등록 파일·판본 이력을 원래 프로젝트 사본과 대조하세요."
INVENTORY_HINT = "편집 전에 저장한 기준표 파일과 지문, 대상 프로젝트를 확인하세요."
REVIEW_HINT = "release show에서 변경 사유를 확인하고 사용권·근거와 이전 배정을 검토하세요."


@contextmanager
def verification(code, hint):
    """Distinguish failures in verified data from bad CLI options."""
    try:
        yield
    except (ValueError, KeyError, IndexError, TypeError, FileNotFoundError, zlib.error) as exc:
        raise Problem(code, str(exc), hint=hint, exit=5) from exc


def _verify_project(ctx, args):
    if args.against is None and (args.sha256 is not None or args.allow_additions):
        raise ValueError("--sha256과 --allow-additions는 --against와 함께 사용하세요.")
    out = ctx.output(args.out) if args.out is not None else None
    against = Path(args.against).expanduser().absolute() if args.against is not None else None
    if against is not None:
        with verification("inventory_invalid", INVENTORY_HINT):
            previous, stamp, reference = inventory.load(against, ctx.project.id, args.sha256)

    stamps = {} if out is not None or against is not None else None
    before = state(ctx.project) if stamps is not None else None
    with verification("project_invalid", INTEGRITY_HINT):
        result = verify_project(ctx.project, ctx.progress, file_stamps=stamps)
    if result["unregistered_media"] or result["stale"]:
        raise Problem("project_review", "등록 자료 무결성은 통과했으나 확인할 항목이 있습니다.", details=result,
                      hint="media의 미등록 항목은 보관본에서 제외됩니다. 출처와 재검수 대상 주석을 확인하세요.", exit=5)
    if stamps is None:
        return result

    def checkpoint():
        ctx.checkpoint()
        with verification("project_invalid", INTEGRITY_HINT):
            check_files(stamps)
        if state(ctx.project) != before:
            raise Conflict("검사 중 프로젝트가 바뀌었습니다. 작업이 끝난 뒤 다시 검사하세요.")

    with verification("project_invalid", INTEGRITY_HINT):
        items = inventory.collect(ctx.project)
    if out is not None:
        stamp = inventory.save(out, ctx.project.id, items, checkpoint)
        return dict(result, manifest=out, manifest_sha256=stamp)

    valid, changes = inventory.compare(previous, items, args.allow_additions)
    checkpoint()
    with verification("inventory_invalid", INVENTORY_HINT):
        check_files(reference)
    result.update(manifest=against, manifest_sha256=stamp, pinned=args.sha256 is not None,
                  allow_additions=args.allow_additions, changes=changes)
    if not valid:
        raise Problem("inventory_changed", "기준표의 자료가 누락·변경되었거나 허용하지 않은 추가가 있습니다.",
                      hint="changes의 유형별 건수와 예시 ID를 원래 프로젝트 사본에 대조하세요.",
                      details=result, exit=5)
    return result


def _list(ctx, args):
    return page(versions(ctx.project), args)


def _show(ctx, args):
    key = ctx.version(args.version)
    with verification("release_invalid", PROJECT_HINT):
        value = snapshot(ctx.project, key)
        current, issues = review_export(ctx.project, value)
    history = {r["annotation"]: r["rev"] for r in value["tables"]["revisions"]}
    included = set(value["included"])
    change = dict(new_assets=len(current.assets) - len(value["tables"]["assets"]),
                  new_labels=len(current.revisions.keys() - history.keys()),
                  revised_labels=sum(r.rev != history[k] for k, r in current.revisions.items() if k in history),
                  newly_selected=len(current.included - included), no_longer_selected=len(included - current.included))
    return dict(id=key, name=value["name"], created=value["created"], sha256=digest(value), previous=value["previous"],
                policy=value["policy"], counts=value["counts"], labels=len(included),
                excluded=Counter(value["excluded"].values()), exposed_assets=len(value["exposure"]),
                warnings=value["warnings"], changes=change, eligible=not issues, issues=issues)


def _check(ctx, args):
    output = {}
    if args.folder is not None:
        folder = Path(args.folder).expanduser().absolute()
        key = ctx.version(args.version)
        with verification("research_invalid", "같은 판본으로 만든 원래 연구용 폴더와 구성 파일을 대조하세요."):
            counts = verify_research(ctx.project, key, folder, ctx.progress, audit_frames=args.audit_frames)
        output = dict(folder=folder, files_valid=True, **counts)
    # Evaluate rights after any lengthy PNG verification.
    current = _show(ctx, args)
    result = {k: current[k] for k in ("id", "sha256", "eligible", "issues", "warnings", "labels")}
    result.update(output)
    if not result["eligible"]:
        result.pop("frame_audit", None)
        raise Problem("release_blocked", result["issues"][0], details=result, hint=REVIEW_HINT, exit=5)
    return result


def _compare(ctx, args):
    before, after = ctx.version(args.before), ctx.version(args.after)
    if before == after:
        raise ValueError("서로 다른 두 판본을 선택하세요.")
    with verification("release_invalid", PROJECT_HINT):
        result = compare_releases(ctx.project, before, after, ctx.progress)
    changes = result.pop("changes")
    result["summary"] = Counter(row["kind"] for row in changes)
    if args.kind:
        changes = [row for row in changes if row["kind"] == args.kind]
    result.update(page(changes, args))
    if not args.details:
        for row in result["items"]:
            for side in ("before", "after"):
                record = row[side]
                if record:
                    row[side] = dict(asset=record["asset"], rev=record["rev"], split=record["split"],
                                     event=record["data"]["event"], risk=record["data"]["risk"],
                                     outcome=record["data"]["outcome"])
    return result


def _export(ctx, args):
    key = ctx.version(args.version)
    out = ctx.output(args.out)
    with verification("research_export_failed", REVIEW_HINT):
        counts = export_research(ctx.project, key, out, ctx.progress)
    return dict(id=key, out=out, files_valid=True, **counts)


def _archive(ctx, args):
    key = ctx.version(args.version)
    out = ctx.output(args.out)
    with verification("archive_failed", PROJECT_HINT):
        export_bundle(ctx.project, key, out, ctx.progress)
    return dict(id=key, out=out, private=True, warnings=["사용권 보류·참조·미작업 자료와 이력을 포함하는 로컬 보관본입니다."])


def _footprint(ctx, args):
    key = ctx.version(args.version)
    out = ctx.output(args.out)
    if out.suffix.lower() != ".vrref":
        raise ValueError("새 분할 대조표 파일 이름에 .vrref 확장자를 사용하세요.")
    with verification("release_invalid", PROJECT_HINT):
        result = footprint.save(ctx.project, key, out, ctx.progress)
    return dict(result, warnings=["촬영·사건 ID와 파일의 지문도 민감한 정보입니다. 비공개로 보관하세요.",
                                  "해당 판본까지 고정한 분할입니다. 실제 사용 여부와 촬영 ID의 의미는 별도로 확인하세요."])


def _restore(ctx, args):
    with verification("archive_invalid", "manifest.json과 영상 전체가 들어 있는 원래 보관본을 대조하세요."):
        ctx.project = restore_bundle(Path(args.folder), ctx.root, ctx.progress)
    return dict(version=versions(ctx.project)[0], private=True)


def register(add):
    p = add("project verify", "전체 영상·장별 시간·화소·편집 재현·주석 이력·판본 연결 검사", _verify_project,
            mode="file", description="미등록 파일이나 재검수 대상이 있으면 종료값 5로 보고합니다. "
                                     "기준표를 저장하거나 앞서 저장한 기준표와 대조할 수 있습니다. "
                                     "분할 누수는 dataset check를 사용하세요.")
    manifest = p.add_mutually_exclusive_group()
    manifest.add_argument("--out", metavar="NEW.json", help="전체 검사 통과 후 새 지문 기준표 저장")
    manifest.add_argument("--against", metavar="FILE", help="전체 검사와 기존 지문 기준표 대조")
    p.add_argument("--sha256", metavar="HASH", help="--against에 사용할 원래 응답의 manifest_sha256")
    p.add_argument("--allow-additions", action="store_true", help="--against에서 새 영상·라벨·판본 ID만 허용")
    pagination(add("release list", "고정 판본과 지문 조회. 최근 순", _list))
    p = add("release footprint", "미작업·참조 영상을 포함한 누적 분할 대조표 저장", _footprint, mode="file",
            description="선택한 판본까지 노출된 묶음만 기록합니다. 다른 프로젝트의 dataset plan --reference에 "
                        "사용하세요. 지문이 포함된 비공개 파일입니다.")
    p.add_argument("version", help="고정 판본 ID 또는 이름")
    p.add_argument("--out", required=True, metavar="NEW.vrref", help="비공개 대조표를 저장할 새 파일")
    for verb, text, handler in (("show", "고정한 조건·구성과 현재 출력 보류 사유 조회", _show),
                                ("check", "현재 사용권·승인·근거와 누적 분할 검사", _check),
                                ("verify", "판본과 연구용 파일을 대조하고 현재 출력 자격 재검사", _check),
                                ("export", "승인한 입력 PNG와 시각표·사건표 CSV·JSONL·COCO 출력 및 검증", _export),
                                ("archive", "제외 자료와 이력을 포함한 비공개 로컬 보관본 저장", _archive)):
        writes_files = verb in ("export", "archive")
        p = add("release " + verb, text, handler, mode="file" if writes_files else "read")
        p.add_argument("version", help="고정 판본 ID 또는 이름")
        if writes_files:
            p.add_argument("--out", required=True, help="새 출력 폴더")
        elif verb == "verify":
            p.add_argument("folder", help="dataset.json이 있는 연구용 폴더")
            p.add_argument("--audit-frames", action="store_true", help="원본 장·PNG 지문별 고유 수와 분할 간 중복 사례 표시")
        elif verb == "check":
            p.set_defaults(folder=None)
    p = add("release compare", "두 판본의 주석별 차이와 분할별 입력 장수 증감", _compare)
    p.add_argument("before", help="기준 판본 ID 또는 이름")
    p.add_argument("after", help="대상 판본 ID 또는 이름")
    p.add_argument("--kind", choices=("added", "removed", "changed"), help="포함 / 제외 / 변경만 표시")
    p.add_argument("--details", action="store_true", help="변경 전후 사건표 원문 포함")
    pagination(p)
    p = add("release restore", "비공개 보관본을 검증하고 새 프로젝트로 복원", _restore, mode="create",
            description="manifest.json이 있는 폴더와 -p로 새 프로젝트 경로를 지정합니다.")
    p.add_argument("folder", help="비공개 보관본 폴더")
