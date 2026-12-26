"""Plan, review and publish Studio derivatives without touching the GUI workspace."""
from __future__ import annotations

from dataclasses import astuple, replace
from hashlib import sha256
import json
from pathlib import Path

import cv2

from ..audit import require
from ..dataset import digest
from ..edit import MAX_OUTPUT_FRAMES, PreparedRenderer, Recipe
from ..effects import COLOR_FIELDS, Filter
from ..media import Cancelled, Reader, check_files
from ..motion import Box
from ..project import dumps, new_output, title
from ..queuefile import read_queue, write_queue
from ..render import _schedule, edit_provenance, render, reproduce, saved_edit
from ..series import (APPROACH, NAMES, TEMPO_SCOPES, check_motion_output, combinations, motion_quality,
                      prepare_series, target_in_view)
from ..variations import FIELDS, LIMIT, _value, prepare_variants, variants
from .common import Problem, classify, frame_range, span
from .edit_motion import read_motion


def register(add):
    add("edit options", "화면·시간 값의 범위와 물체 경로 이름", options, mode="standalone")
    for action, help_text, fn, example in (
        ("plan", "모든 조건 검사, 예상 장수·용량과 GUI 목록 저장", plan,
         '-p DIR edit plan VIDEO --start 0 --stop 20 --brightness=-20,20 --noise 0,6 --seed 7,9 --out edits.json'),
        ("preview", "출력 한 장의 실제 RGB 미리보기와 입력 대응", preview,
         '-p DIR edit preview VIDEO --queue edits.json --item 0 --at 3 --out check.png'),
        ("render", "검사 후 파생 영상 생성 또는 미완료 항목 재시도", generate,
         '-p DIR edit render VIDEO --queue edits.json --apply'),
    ):
        p = add("edit " + action, help_text, fn, mode="write" if action == "render" else "file",
                description="표시 순번은 0 시작, 끝 제외입니다. 조건에는 쉼표로 여러 값을 지정합니다. "
                            "음수 목록은 --brightness=-20,20처럼 입력하세요. 물체 경로는 화면 합성입니다.",
                example=example)
        p.add_argument("video", help="입력 영상 ID 또는 이름")
        p.add_argument("--queue", metavar="FILE", help="Studio JSON 목록이나 초안 파일로 조건 전체 지정")
        p.add_argument("--base", help="이 입력에서 만든 편집본의 구간과 조건을 가져와 변경")
        p.add_argument("--mark", help="저장한 구간 ID 또는 이름")
        frame_range(p)
        p.add_argument("--name", help="결과 영상의 이름 또는 조합 이름 뒤에 붙일 문구")
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--combine", action="store_true", help="입력한 모든 값의 조합 (기본)")
        mode.add_argument("--one-factor", action="store_true", help="한 번에 한 항목씩 변경. 무잡음 기준에서 --noise에 --seed 한 개 고정 가능")
        p.add_argument("--baseline", action="store_true", help="화면·시간 값을 바꾸기 전 조건도 포함")
        p.add_argument("--crop", metavar="X,Y,W,H", help="원본 좌표로 자르기")
        p.add_argument("--mirror", action="store_true", help="좌우 반전")
        p.add_argument("--fixed-noise", action="store_true", help="모든 장에 같은 잡음 무늬")
        p.add_argument("--cover", metavar="X,Y,W,H", help="최종 출력 좌표의 검은 가림")
        for key, label in FIELDS.items():
            p.add_argument("--" + key, help=label + (" (예 640x360)" if key == "size" else ""))
        p.add_argument("--motion", metavar="JSON", help='관측 박스·분리 설정 파일, - 또는 JSON (예 {"label":"주석ID"})')
        p.add_argument("--paths", help="경로 목록 (예 front,left,right,miss_left,miss_right,restore,remove)")
        p.add_argument("--tempos", help="배속 목록 (예 1/2,1,2). 기본은 물체만, clip은 배경과 함께")
        p.add_argument("--tempo-scope", choices=tuple(TEMPO_SCOPES),
                       help="object는 배경 구간 고정(기본), clip은 --tempos를 저장 배속에 곱함. 전체 경로는 고정 FPS 해제·간격 1")
        p.add_argument("--center-y", type=float, help="접근·빗나감 중심의 원본 높이 비율 (0~100, 기본 50)")
        if action == "plan":
            p.add_argument("--out", help="검사한 조건을 저장할 새 GUI 목록 JSON")
            p.add_argument("--details", action="store_true", help="모든 박스와 배경 정렬을 포함한 전체 조건 반환")
        else:
            p.add_argument("--item", type=int, default=0 if action == "preview" else None,
                           help="0 시작 조건 순번 (미리보기는 기본 0, 생성은 기본 전체)")
        if action == "preview":
            p.add_argument("--at", type=int, default=0, help="0 시작 출력 순번 (기본 0)")
            p.add_argument("--out", required=True, help="검토용 새 PNG 경로")
    p = add("edit show", "직접 부모와 저장된 편집 기록·환경 조회", show, mode="file")
    p.add_argument("video", help="편집본 ID 또는 이름")
    p.add_argument("--out", help="직접 부모에서 읽을 새 GUI 목록 JSON")
    p = add("edit reproduce", "같은 조건으로 새 사본을 만들고 RGB·시각·부모 순번 대조", replay, mode="write")
    p.add_argument("video", help="대조할 편집본 ID 또는 이름")


def options(ctx, args):
    return dict(fields=FIELDS, colors={key: dict(min=lo, max=hi, default=d, decimals=n)
                                      for _, key, (lo, hi, d, _, n) in COLOR_FIELDS},
                paths=NAMES, center_y_percent=[0, 100], tempo_count=[1, 6], tempo_scopes=TEMPO_SCOPES,
                speed=[.01, 64],
                fps=[.01, 2000], stride="1..stop-start", seed=[0, 2**31-1], native="원래",
                max_conditions=LIMIT, max_megapixels=40, max_frames=MAX_OUTPUT_FRAMES,
                motion_example={"observed": {"0": [12, 35, 17, 17], "4": [16, 35, 17, 17]}},
                physical_truth="합성 경로와 배속은 접촉·위험의 물리 정답으로 쓸 수 없습니다.")


def _base(ctx, args, asset, index):
    if args.mark is not None or args.base is not None:
        require(args.start is None and args.stop is None and (args.mark is None or args.base is None),
                "--mark, --base, 직접 지정한 구간 중 한 가지만 선택하세요.")
    if args.base is not None:
        base = ctx.asset(args.base)
        ctx.validate_lineage(base)
        parent, _, recipe = saved_edit(ctx.project, base)
        require(parent == asset, "--base 편집본의 직접 부모를 입력 영상으로 지정하세요.")
    elif args.mark is not None:
        mark = ctx.mark(asset, args.mark)
        recipe = Recipe(mark["start"], mark["stop"])
    else:
        recipe = Recipe(*span(args, len(index.timeline)))
    look = {}
    for key in ("crop", "cover"):
        text = getattr(args, key)
        if text is not None:
            try:
                look[key] = tuple(map(int, text.split(",")))
            except ValueError:
                raise ValueError(f"--{key}에 x,y,너비,높이 네 정수를 입력하세요.") from None
    if args.size is not None and not (args.one_factor or args.baseline):
        # The GUI checks the initial look before expanding axes. A cover on an
        # enlarged output can be outside the source, yet valid for every result.
        look["size"] = _value("size", args.size.partition(",")[0].strip(), recipe.stop - recipe.start)
    for key in ("mirror", "fixed_noise"):
        if getattr(args, key):
            look[key] = True
    motion = recipe.motion
    if args.motion is not None:
        motion = read_motion(ctx, args.motion, asset, index, recipe.start, recipe.stop)
    return replace(recipe, look=replace(recipe.look, **look), motion=motion)


def _preflight(ctx, asset, index, entries, item=None):
    """For imported queues and single edits use the same checks as both GUI batch builders."""
    if item is not None:
        require(0 <= item < len(entries), f"--item은 0~{len(entries)-1} 범위입니다.")
        entries = [entries[item]]
    ctx.project.verify_file(asset, ctx.progress)
    checked = {asset}
    for name, recipe in entries:
        if recipe.motion and recipe.motion.plate and recipe.motion.plate[0] not in checked:
            plate = recipe.motion.plate[0]
            ctx.project.verify_file(plate, ctx.progress)
            checked.add(plate)
        geometry = recipe.look.resolve(index.meta["width"], index.meta["height"])
        schedule = recipe.plan(index.timeline)
        _schedule(schedule, ctx.progress)
        if recipe.motion:
            check_motion_output(ctx.project, asset, name, recipe, schedule, geometry, ctx.progress, "물체 합성 확인")


def _entries(ctx, args, asset, index):
    fields = {key: getattr(args, key) for key in FIELDS if getattr(args, key) is not None}
    if args.queue is not None:
        changes = ("base", "mark", "start", "stop", "name", "motion", "paths", "tempos", "tempo_scope",
                   "center_y", "crop", "cover")
        require(not (fields or args.mirror or args.fixed_noise or args.combine or args.one_factor or args.baseline)
                and all(getattr(args, k) is None for k in changes), "--queue와 변경 조건은 함께 쓸 수 없습니다.")
        try:
            entries, rebound = read_queue(Path(args.queue).expanduser(), ctx.project, asset, index)
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError) as exc:
            raise Problem("queue_invalid", f"생성 목록을 확인할 수 없습니다. {exc}", exit=5,
                          hint="원본·배경과 편집 이력이 일치하는 Studio 목록을 선택하세요.") from exc
        require(entries, "생성 목록이 비어 있습니다.")
        _preflight(ctx, asset, index, entries, getattr(args, "item", None))
        return entries, rebound

    require(args.tempo_scope is None or args.tempos is not None, "--tempo-scope에는 --tempos를 함께 지정하세요.")
    scope = args.tempo_scope or "object"
    recipe = _base(ctx, args, asset, index)
    name = title(args.name if args.name is not None else "편집 · " + ctx.project.asset(asset)["name"][:295])
    settings = dict(combine=not args.one_factor, baseline=args.baseline)
    require(fields or not (args.one_factor or args.baseline), "화면 또는 시간 조건을 지정하세요.")
    require(all(v.strip() for v in fields.values()), "조건에 빈 값을 넣을 수 없습니다.")
    if args.paths is None and args.tempos is None:
        require(args.center_y is None, "--center-y와 함께 접근·빗나감 경로를 선택하세요.")
        if fields:
            return prepare_variants(ctx.project, asset, name, recipe, fields, progress=ctx.progress, **settings), 0
        entries = [(name, recipe)]
        _preflight(ctx, asset, index, entries)
        return entries, 0

    motion = recipe.motion
    require(motion is not None, "경로·물체 배속을 지정하려면 --motion 또는 물체 편집본 --base가 필요합니다.")
    default_path = "current" if motion.mode == "move" else motion.mode if scope == "clip" else "copy"
    paths = [p.strip() for p in args.paths.split(",")] if args.paths is not None else [default_path]
    require(args.center_y is None or APPROACH.intersection(paths), "--center-y에는 접근·빗나감 경로가 필요합니다.")
    require(scope == "clip" or args.tempos is None or set(paths) - {"remove", "restore"},
            "원위치·제거에는 물체 배속을 쓰지 않습니다. 전체 배속은 --tempo-scope clip을 선택하세요.")
    require(args.motion is None or motion.projection is None, "가상 투영은 --paths 없이 JSON의 tempo를 사용하세요.")
    require(args.motion is None or not motion.target or "current" in paths, "직접 지정한 목표는 current로 사용하세요.")
    tempos = args.tempos if args.tempos is not None else motion.tempo
    count = len(combinations(paths, tempos, tempo_scope=scope))
    bases = [(name, recipe)]
    if fields:
        bases = [((c.description + " · " + name)[:300], c.recipe)
                 for c in variants(recipe, index, fields, **settings)]
    require(count * len(bases) <= LIMIT, f"화면·시간과 경로 조합을 {LIMIT}개 이내로 나누세요.")
    entries = []
    for prefix, base in bases:
        entries.extend(prepare_series(ctx.project, asset, prefix, base, paths, tempos, tempo_scope=scope,
                                      centre_y=50 if args.center_y is None else args.center_y,
                                      reserved=[n for n, _ in entries], progress=ctx.progress))
    if scope == "clip" and len(bases) > 1:
        # Different products of --speed and --tempos can yield the same final grid.
        unique = {}
        for name, recipe in entries:
            unique.setdefault(_fingerprint(recipe), (name, recipe))
        entries = list(unique.values())
    return entries, 0


def _batch(ctx, args):
    asset = ctx.asset(args.video)
    index = ctx.project.index(asset)
    ctx.validate_lineage(asset, index)
    try:
        entries, changed = _entries(ctx, args, asset, index)
        item = getattr(args, "item", None)
        if item is not None and args.queue is None:
            require(0 <= item < len(entries), f"--item은 0~{len(entries)-1} 범위입니다.")
        if len(entries) == 1 and args.name is not None:
            entries = [(title(args.name), entries[0][1])]
        used = entries if item is None else [entries[item]]
        plates = {r.motion.plate[0] for _, r in used if r.motion and r.motion.plate}
        for plate in sorted(plates - {asset}):
            ctx.validate_lineage(plate)
    except (TypeError, AttributeError, KeyError, IndexError, OverflowError) as exc:
        raise ValueError(f"물체·편집 목록 JSON의 항목과 형식을 확인하세요. {exc}") from exc
    return asset, index, entries, changed


def _fingerprint(recipe):
    # Studio serialises integer keyframe keys as JSON strings. Sort after conversion
    # so "10" and "2" have the same order when hashing current and saved conditions.
    return digest(json.loads(dumps(recipe.to_dict())))


def _existing(project, asset):
    matches = {}
    for row in project.rows("""
        SELECT a.id, a.recipe FROM assets a JOIN parents p ON a.id=p.child
        WHERE p.parent=? AND p.role='source' ORDER BY a.archived,a.created,a.id
    """, (asset,)):
        matches.setdefault(digest(json.loads(row["recipe"])["edit"]), row["id"])
    return matches


def _summary(index, restrictions, item, name, recipe):
    schedule = recipe.plan(index.timeline)
    last = schedule[len(schedule)-1]
    geom = recipe.look.resolve(index.meta["width"], index.meta["height"])
    motion = recipe.motion
    brief = None
    if motion:
        fit = motion.alignment
        brief = dict(mode=motion.mode, tempo=motion.tempo, observed_keys=len(motion.observed),
                     target_keys=len(motion.target), plate=motion.plate,
                     alignment_rejected=fit.rejected if fit else None,
                     projection=motion.projection is not None, methods=sorted(set(motion.methods.values())))
    return dict(item=item, name=name, recipe_sha256=_fingerprint(recipe), kind=recipe.kind,
                start=recipe.start, stop=recipe.stop, speed=recipe.speed, fps=recipe.fps, stride=recipe.stride,
                width=geom.width, height=geom.height, sar=index.meta["sar"], frames=len(schedule),
                duration_s=last.time + last.duration, rgb_bytes=geom.width * geom.height * len(schedule) * 3,
                look=recipe.look, motion=brief, **restrictions)


def plan(ctx, args):
    out = ctx.output(args.out) if args.out is not None else None
    asset, index, entries, changed = _batch(ctx, args)
    matches = _existing(ctx.project, asset)
    restrictions = {}
    items = []
    for i, (name, recipe) in enumerate(entries):
        key = (recipe.start, recipe.stop, bool(recipe.motion), recipe.motion.plate if recipe.motion else None)
        if key not in restrictions:
            _, restrictions[key] = edit_provenance(ctx.project, asset, index, recipe)
        row = _summary(index, restrictions[key], i, name, recipe)
        if recipe.motion:
            row["motion_quality"] = motion_quality(index, recipe, progress=ctx.progress)
        row["existing_id"] = matches.get(row["recipe_sha256"])
        if row["existing_id"]:
            ctx.validate_lineage(row["existing_id"])
        if args.details:
            row["recipe"] = recipe.to_dict()
        items.append(row)
    checksum = write_queue(out, ctx.project, asset, index, entries) if out is not None else None
    return dict(source=asset, source_sha256=ctx.project.asset(asset)["sha256"], count=len(entries),
                frames=sum(r["frames"] for r in items), rgb_bytes=sum(r["rgb_bytes"] for r in items),
                rebound_plates=changed, queue=out, queue_sha256=checksum, items=items, warnings=index.meta["warnings"])


def _estimated(info, timeline, ordinal):
    return bool(json.loads(info["recipe"] or "{}").get("estimated_time")) or timeline.estimated(ordinal)


def _output_box(geometry, box):
    if box is not None:
        bounds = geometry.box(*astuple(box))
        if bounds:
            return Box(*bounds)
    return None


def preview(ctx, args):
    out = ctx.output(args.out)
    asset, index, entries, _ = _batch(ctx, args)
    item = args.item
    name, recipe = entries[item]
    schedule, motion = recipe.prepare(index.timeline)
    require(0 <= args.at < len(schedule), f"--at은 출력 순번 0~{len(schedule)-1} 범위입니다.")
    sample = schedule[args.at]
    source = sample.source
    stamps = {}
    path = ctx.project.verify_file(asset, ctx.progress, file_stamps=stamps)
    _, restrictions = edit_provenance(ctx.project, asset, index, recipe)
    data = _summary(index, restrictions, item, name, recipe)
    info = ctx.project.asset(asset)
    data.update(source=asset, source_sha256=info["sha256"], source_ordinal=source,
                source_width=index.meta["width"], source_height=index.meta["height"],
                source_stream=index.meta["stream"], source_pts=index.timeline.stamps[source].pts,
                source_time_base=index.timeline.base, source_estimated=_estimated(info, index.timeline, source),
                source_elapsed_s=index.timeline.times[source], ordinal=args.at, elapsed_s=sample.time,
                display_duration_s=sample.duration, object_ordinal=None, usage="observation_only")
    op = Filter(recipe.look, index.meta["width"], index.meta["height"])
    if motion:
        m = recipe.motion
        if m.plate:
            plate, n = m.plate
            if plate != asset:
                ctx.project.verify_file(plate, ctx.progress, file_stamps=stamps)
            plate_info = ctx.project.asset(plate)
            timeline = index.timeline if plate == asset else ctx.project.index(plate).timeline
            data.update(plate_sha256=plate_info["sha256"], plate_estimated=_estimated(plate_info, timeline, n))
        donor, removed, target = motion.indices(source)
        data.update(object_ordinal=donor, removed_box=removed, target_box=target,
                    object_elapsed_s=index.timeline.times[donor] if donor is not None else None,
                    object_pts=index.timeline.stamps[donor].pts if donor is not None else None,
                    object_estimated=_estimated(info, index.timeline, donor) if donor is not None else None,
                    box_space="source_display_pixel_edges", output_box_space="output_pixel_edges_clipped_before_masks",
                    output_removed_box=_output_box(op.geometry, removed),
                    output_target_box=_output_box(op.geometry, target))
        if m.alignment:
            data.update(removal_shift=m.alignment.step(source),
                        object_shift=m.alignment.step(donor) if donor is not None else None)
    with (PreparedRenderer(ctx.project, asset, index, motion) if motion else Reader(path, index)) as reader:
        rgb = op(reader.frame(source), args.at)
        if motion:
            data["target_box_has_uncovered_area"] = target_in_view(reader, source, op.geometry, recipe.look.cover)
            data.update(reader.preview_deltas(source, args.at, op, rgb))
    ok, png = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    require(ok, "미리보기 PNG를 만들 수 없습니다.")
    with new_output(out, encoding=None) as handle:
        handle.write(png)
        ctx.progress("미리보기 확인", 1, 1)
        check_files(stamps)
    return dict(data, out=out, sha256=sha256(png).hexdigest())


def _result(project, key):
    info = project.asset(key)
    record = json.loads(info["recipe"])
    return dict(id=key, name=info["name"], frames=info["frames"], sha256=info["sha256"],
                archived=bool(info["archived"]), physical_truth=record["physical_truth"],
                future_dependency=record["future_dependency"], estimated_time=record["estimated_time"])


def _checked_result(ctx, key, progress):
    ctx.validate_lineage(key)
    try:
        ctx.project.verify_file(key, progress)
    except (ValueError, FileNotFoundError) as exc:
        raise Problem("invalid_media", str(exc), exit=5, hint="project verify로 기존 영상의 지문을 확인하세요.") from exc


def generate(ctx, args):
    asset, _, entries, changed = _batch(ctx, args)
    matches = _existing(ctx.project, asset)
    selected = range(len(entries)) if args.item is None else [args.item]
    rows = []
    interrupted = False
    for i in selected:
        name, recipe = entries[i]
        fingerprint = _fingerprint(recipe)
        row = dict(item=i, recipe_sha256=fingerprint, requested_name=name)

        def progress(phase, count, total):
            ctx.progress(f"{i+1}/{len(entries)} · {phase}", count, total)

        try:
            key = matches.get(fingerprint)
            if key is not None:
                _checked_result(ctx, key, progress)
                status = "skipped"
            else:
                key = render(ctx.project, asset, name, recipe, progress)
                matches[fingerprint] = key
                status = "created"
            rows.append(dict(row, status=status, **_result(ctx.project, key)))
        except Cancelled:
            interrupted = True
            break
        except Exception as exc:
            issue = classify(exc)
            if issue.code in ("state_changed", "inputs_changed"):
                issue.details = dict(items=rows, pending=list(selected[len(rows):]))
                if issue is exc:
                    raise
                raise issue from exc
            rows.append(dict(row, status="failed", message=str(issue), code=issue.code, exit=issue.exit))
    failed = [r["item"] for r in rows if r["status"] == "failed"]
    pending = list(selected[len(rows):])
    result = dict(source=asset, rebound_plates=changed, count=len(selected),
                  created=sum(r["status"] == "created" for r in rows),
                  skipped=sum(r["status"] == "skipped" for r in rows),
                  failed=failed, pending=pending, items=rows)
    hint = "완료한 영상은 보존했습니다. 같은 목록으로 다시 실행하면 저장된 조건은 지문을 대조한 뒤 건너뜁니다."
    if interrupted:
        raise Problem("interrupted", "영상 생성을 중단했습니다.", hint=hint, details=result, exit=130)
    if failed:
        partial = len(failed) < len(selected)
        if not partial and all(r["exit"] == 5 for r in rows):
            raise Problem("invalid_result", "기존 편집본의 지문 또는 계보 검증에 실패했습니다.",
                          hint="project verify로 영상을 대조하세요.", details=result, exit=5)
        raise Problem("partial" if partial else "render_failed", f"영상 {len(failed)}개를 생성하지 못했습니다.",
                      hint=hint, details=result, exit=7 if partial else 6)
    return result


def show(ctx, args):
    asset = ctx.asset(args.video)
    ctx.validate_lineage(asset)
    source, name, recipe = saved_edit(ctx.project, asset)
    out = ctx.output(args.out) if args.out is not None else None
    index = ctx.project.index(source)
    quality = motion_quality(index, recipe, progress=ctx.progress)
    if out is not None:
        write_queue(out, ctx.project, source, index, [(name, recipe)])
    return dict(id=asset, name=name, source=source, parents=ctx.project.parents(asset),
                record=json.loads(ctx.project.asset(asset)["recipe"]), recipe_sha256=_fingerprint(recipe), queue=out,
                motion_quality=quality)


def replay(ctx, args):
    asset = ctx.asset(args.video)
    _checked_result(ctx, asset, ctx.progress)
    key = reproduce(ctx.project, asset, ctx.progress)
    return dict(_result(ctx.project, key), compared_to=asset)
