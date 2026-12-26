"""Saved spans and alignment live on display time. A capture CSV has a separate clock."""
from collections import Counter
from pathlib import Path

from ..audit import _check_anchors, require, same
from ..capture import capture_source, read_capture, validate_capture, write_capture
from ..project import Conflict, title
from ..timing import Sync
from .common import Problem, frame_range, page, pagination, read_json, span


def register(add):
    p = add("mark list", "영상의 저장 구간과 표시 시각 조회", marks)
    p.add_argument("video")
    pagination(p)
    p = add("mark add", "현재 영상에 새 관심 구간을 추가", save_mark, mode="write",
            example="-p DIR mark add VIDEO --name 접근 --start 3 --stop 10 --apply")
    p.add_argument("video")
    p.add_argument("--name", required=True)
    p.add_argument("--note", default="")
    frame_range(p)
    for action, text in (("show", "저장된 표시 시각 대응과 잔차 조회"), ("set", "동일 순간의 순번 쌍으로 표시 시각 대응 저장")):
        p = add("sync " + action, text, alignment, mode="read" if action == "show" else "write",
                description=text + ". 한 쌍은 오프셋만, 여러 쌍은 최소제곱 직선입니다. 실제 노출 동시성을 보장하지 않습니다.",
                example=("-p DIR sync show A B --at 4" if action == "show"
                         else """-p DIR sync set A B --pairs '[[0,1],[9,12]]' --apply"""))
        p.add_argument("video", help="기준 영상")
        p.add_argument("other", help="대응 영상")
        p.add_argument("--at", type=int, help="기준 영상 순번을 대응 영상으로 변환 (0 시작)")
        if action == "set":
            p.add_argument("--pairs", required=True, help="[[기준 순번,대응 순번],...] JSON·경로·표준 입력(-). 교체는 --expect 필요")
    for action, text, mode in (("show", "원본 촬영 시계의 측정 상태와 불확실성", "read"),
                               ("export", "원본 촬영 기록 CSV 또는 빈 서식 생성", "file"),
                               ("import", "직접 측정한 카메라 시계 CSV를 원본에 연결", "write")):
        p = add("clock " + action, text, clock, mode=mode,
                description=text + ". 파생 영상은 기준 원본만 참조합니다. 시각 측정 근거 없이 값을 만들지 마세요.")
        p.add_argument("video")
        p.set_defaults(clock=action)
        if action == "show":
            frame_range(p)
            pagination(p, default=10)
        elif action == "export":
            p.add_argument("--out", required=True, help="새 CSV 파일")
            p.add_argument("--template", action="store_true", help="측정값이 비어 있는 서식")
        else:
            p.add_argument("file", help="실측 CSV (기존 측정값 교체는 --expect 필요)")


def marks(ctx, args):
    key = ctx.asset(args.video)
    t = ctx.project.index(key).timeline
    result = page(ctx.project.marks(key), args)
    for row in result["items"]:
        t.check(row["start"], row["stop"])
        row.update(start_s=t.boundary(row["start"]), stop_s=t.boundary(row["stop"]))
    return result


def save_mark(ctx, args):
    key, name = ctx.asset(args.video), title(args.name)
    if args.start is None or args.stop is None:
        raise ValueError("저장할 구간의 --start와 --stop이 필요합니다.")
    start, stop = span(args, ctx.project.asset(key)["frames"])
    ctx.project.verify_file(key, ctx.progress)
    for row in ctx.project.marks(key):
        if (row["name"], row["start"], row["stop"], row["note"]) == (name, start, stop, args.note):
            return dict(status="existing", **row)
    uid = ctx.project.save_mark(key, name, start, stop, note=args.note)
    return dict(id=uid, asset=key, status="created", name=name, start=start, stop=stop, note=args.note)


def require_replace(args, lookup):
    if not getattr(args, "expect", None):
        raise Problem("replacement_requires_state", "기존 기록을 교체하려면 해당 상태를 먼저 확인하세요.",
                      hint=f"{lookup} --json에서 project.state를 확인하고 --expect STATE를 추가하세요.", exit=4)


def checked_alignment(project, left, right, a, b):
    try:
        anchors = project.alignment(left, right)
        _check_anchors(anchors, len(a), len(b))
        require(same(project.alignment(right, left), [[j, i] for i, j in anchors]),
                "양방향 동기화 기준점이 다릅니다.")
        return anchors
    except ValueError as exc:
        raise Problem("invalid_alignment", str(exc), hint="project verify로 양쪽 영상을 확인하세요.", exit=5) from exc


def alignment(ctx, args):
    left, right = ctx.asset(args.video), ctx.asset(args.other)
    if left == right:
        raise ValueError("서로 다른 영상 두 편을 선택하세요.")
    a, b = ctx.project.index(left).timeline, ctx.project.index(right).timeline
    saved = checked_alignment(ctx.project, left, right, a, b)
    update = hasattr(args, "pairs")
    pairs = read_json(args.pairs) if update else saved
    _check_anchors(pairs, len(a), len(b))
    if update and not pairs:
        raise ValueError("한 쌍 이상의 동기화 기준점을 지정하세요.")
    if args.at is not None and not pairs:
        raise ValueError("동기화 기준점이 없습니다. 단순 표시 시각 비교에는 review compare --mode elapsed를 사용하세요.")
    if args.at is not None:
        a.check(args.at, args.at + 1)
    anchors = [(a.times[i], b.times[j]) for i, j in pairs]
    sync = Sync.fit(anchors)
    if update:
        if saved != pairs:
            if saved:
                require_replace(args, "sync show A B")
            ctx.project.align(left, right, pairs, expected=saved)
        elif saved != checked_alignment(ctx.project, left, right, a, b):
            raise Conflict("조회 후 동기화 기록이 변경되었습니다.")
    residuals = [sync(x) - y for x, y in anchors]
    result = dict(video=left, other=right, pairs=pairs, aligned=bool(pairs), scale=sync.scale, offset_s=sync.offset,
                  residuals_s=residuals, max_abs_residual_s=max(map(abs, residuals), default=None))
    if args.at is not None:
        mapped = sync(a.times[args.at])
        result.update(ordinal=args.at, elapsed_s=a.times[args.at], mapped_s=mapped, other_ordinal=b.at(mapped))
    return result


def clock(ctx, args):
    key = ctx.asset(args.video)
    info, index, ordinals, edits = capture_source(ctx.project, key)
    origin = info["id"]
    missing = object()
    saved = ctx.project.work(origin, "capture", missing)
    data = None if saved is missing else saved
    validate_capture(info, index, data)
    result = dict(asset=key, source=origin, edits=sorted(edits), scope="base_image_only")
    if args.clock == "export":
        path = ctx.output(args.out)
        if data is None and not args.template:
            raise ValueError("측정된 시각표가 없습니다. 빈 서식은 --template으로 저장하세요.")
        write_capture(path, info, index, None if args.template else data, ctx.progress)
        return dict(**result, out=path, template=args.template, rows=len(index.timeline))
    if args.clock == "import":
        if key != origin:
            raise ValueError("원본 영상에만 촬영 시계를 연결할 수 있습니다.")
        ctx.project.verify_file(origin, ctx.progress)
        proposed = read_capture(Path(args.file).expanduser(), info, index, ctx.progress)
        if proposed != data:
            if data:
                require_replace(args, "clock show VIDEO")
            ctx.project.save_work(origin, "capture", proposed, expected={} if saved is missing else saved)
            data = proposed
        elif ctx.project.work(origin, "capture") != data:
            raise Conflict("조회 후 촬영 기록이 변경되었습니다.")
    result["recorded"] = data is not None
    if args.clock == "show":
        start, stop = span(args, len(ordinals))
        part = page(range(start, stop), args)
        items = []
        for n in part["items"]:
            i = ordinals[n]
            item = dict(ordinal=n, source_ordinal=i, source_pts=index.timeline.stamps[i].pts)
            if data:
                _, _, status, lower, upper, evidence = data["rows"][i]
                item.update(status=status, lower_ns=lower, upper_ns=upper, evidence=evidence)
            items.append(item)
        result.update(part, items=items)
    if data:
        result.update(clock_id=data["clock_id"], reference=data["reference"], sha256=data["sha256"],
                      source_counts=Counter(row[2] for row in data["rows"]))
    return result
