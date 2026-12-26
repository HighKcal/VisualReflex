"""Select on Studio's display clock and keep original packet time separate."""
from __future__ import annotations

from dataclasses import astuple
from fractions import Fraction
from math import isfinite
from pathlib import Path

from ..effects import measurements
from ..frames import _Selection, extract, verify_extraction
from ..media import Reader, check_files, file_hash
from ..motion import Box, suggest, suggest_color
from ..project import dumps, new_output
from .common import Problem, frame_range, page, pagination, span


def register(add):
    for name, text, fn, example in (
        ("list", "원시 PTS·표시 구간·시각 보간 여부와 부모 대응 조회", describe,
         "frame list VIDEO --time 1/5 --stats"),
        ("extract", "구간을 무표시 PNG와 frames.json으로 추출", export,
         "frame extract VIDEO --start 12 --stop 20 --out evidence"),
        ("track", "첫 장의 박스에서 다음 장으로 추적한 제안을 JSON에 저장", track,
         "frame track VIDEO --start 12 --stop 20 --method color --box 90,35,20,20 --out path.json"),
    ):
        p = add("frame " + name, text, fn, mode="read" if name == "list" else "file",
                description=text + ". 순번 0 시작, 끝 제외. 표시 시각은 카메라 노출 시각과 구분합니다.",
                example="-p DIR " + example)
        p.add_argument("video", help="영상 ID 또는 이름")
        frame_range(p)
        select = p.add_mutually_exclusive_group()
        select.add_argument("--mark", help="구간 이름 또는 ID")
        if name != "track":
            select.add_argument("--at", type=int, help="0 시작 순번 한 장")
            select.add_argument("--time", help="해당 표시 시각의 한 장 (분수 또는 소수 초)")
        if name == "list":
            p.add_argument("--step", type=int, default=1, help="조회 간격 (기본 1장)")
            p.add_argument("--stats", action="store_true", help="해당 페이지의 표시 밝기·표준편차·흑백 비율")
            p.add_argument("--histogram", action="store_true", help="통계와 함께 밝기 0~255별 픽셀 수")
            p.add_argument("--issues", action="store_true", help="표시 시각이나 구간 길이에 추정이 있는 장만")
            pagination(p, default=10)
            continue
        p.add_argument("--out", required=True, help="새 출력 폴더" if name == "extract" else "새 물체 경로 JSON")
        if name == "extract":
            select.add_argument("--all", action="store_true", help="전체 추출 명시")
        else:
            p.add_argument("--box", required=True, help="첫 장의 왼쪽 위 경계와 크기 x,y,w,h (표시 픽셀)")
            p.add_argument("--method", choices=("color", "template"), default="template",
                           help="색 중심·크기 유지 또는 모양·크기 맞춤 (기본 template)")
            p.add_argument("--threshold", type=float, default=.5, help="이 유사도 미만에서 중단 (0.01~1, 기본 0.5)")
            p.add_argument("--radius", type=int, help="탐색 반경 (양수 px, 기본 자동)")
    p = add("frame verify", "추출한 PNG 전체를 시간표와 실제 디코딩 RGB에 대조", verify)
    p.add_argument("video", help="추출한 영상의 ID 또는 이름")
    p.add_argument("folder", help="추출 폴더 또는 그 안의 frames.json")


def select(ctx, args, key, *, explicit=False):
    at = getattr(args, "at", None)
    time = getattr(args, "time", None)
    has_bounds = args.start is not None or args.stop is not None
    if has_bounds and any((args.mark is not None, at is not None, time is not None, getattr(args, "all", False))):
        raise ValueError("--start/--stop과 --at, --time, --mark, --all을 섞을 수 없습니다.")
    total = ctx.project.asset(key)["frames"]
    if args.mark is not None:
        mark = ctx.mark(key, args.mark)
        start, stop = mark["start"], mark["stop"]
    elif time is not None:
        if "e" in time.lower() or len(time) > 128:
            raise ValueError("표시 시각은 짧은 분수나 소수로 입력하세요.")
        timeline = ctx.project.index(key).timeline
        at = timeline.at(Fraction(time))
        if at is None:
            raise ValueError(f"표시 시각의 범위는 0 이상 {timeline.end}초 미만입니다.")
        start, stop = at, at + 1
    elif at is not None:
        start, stop = at, at + 1
    elif explicit and not has_bounds and not getattr(args, "all", False):
        raise ValueError("추출 범위를 지정하세요. 전체 추출에는 --all이 필요합니다.")
    else:
        return span(args, total)
    if not 0 <= start < stop <= total:
        raise ValueError(f"구간 [{start}, {stop})이 영상 범위를 벗어납니다. 전체 {total}장입니다.")
    return start, stop


def describe(ctx, args):
    key = ctx.asset(args.video)
    if args.step <= 0:
        raise ValueError("--step은 양수입니다.")
    start, stop = select(ctx, args, key)
    stamps = {}
    selection = _Selection(ctx.project, key, start, stop, ctx.progress, stamps)
    t = selection.index.timeline
    ordinals = range(start, stop, args.step)
    if args.issues:
        ordinals = [i for i in ordinals if t.estimated(i) or selection.inferred]
    result = page(ordinals, args)
    items = []
    with Reader(selection.path, selection.index, interrupted=lambda: ctx.cancelled) as reader:
        for i in result["items"]:
            ctx.progress("표시 정보", len(items) + 1, len(result["items"]))
            record = selection.describe(i, None)
            del record["file"], record["sha256"]
            record.update(frame_number=i + 1, keyframe=t.stamps[i].key, issue=t.issues.get(i))
            if args.stats or args.histogram:
                values = measurements(reader.frame(i))
                if not args.histogram:
                    del values["histogram"]
                record["stats"] = values
            items.append(record)
    check_files(stamps)
    source = {k: v for k, v in selection.header.items() if k != "format"}
    result["items"] = items
    return dict(**source, **result, step=args.step, duration_s=t.end)


def export(ctx, args):
    key, folder = ctx.asset(args.video), ctx.output(args.out)
    start, stop = select(ctx, args, key, explicit=True)
    paths = extract(ctx.project, key, start, stop, folder, ctx.progress)
    manifest = folder / "frames.json"
    return dict(asset=key, start=start, stop=stop, count=len(paths), first=paths[0], last=paths[-1],
                out=folder, manifest=manifest, manifest_sha256=file_hash(manifest), usage="observation_only")


def verify(ctx, args):
    key = ctx.asset(args.video)
    manifest = Path(args.folder).expanduser()
    if manifest.is_dir():
        manifest /= "frames.json"
    try:
        result = verify_extraction(ctx.project, key, manifest, ctx.progress)
    except (ValueError, OSError, KeyError, TypeError, IndexError) as error:
        raise Problem("invalid_extraction", str(error), exit=5,
                      hint="원본 영상, frames.json과 PNG를 확인하고 필요하면 새 폴더에 다시 추출하세요.") from error
    return dict(asset=key, valid=True, **result)


def track(ctx, args):
    key, path = ctx.asset(args.video), ctx.output(args.out)
    start, stop = select(ctx, args, key)
    if stop - start < 2 or not .01 <= args.threshold <= 1:
        raise ValueError("추적은 2장 이상, 중지 기준은 0.01~1입니다.")
    if args.radius is not None and args.radius < 1:
        raise ValueError("탐색 반경은 양의 정수 픽셀이어야 합니다.")
    try:
        box = Box(*map(float, args.box.split(",")))
    except (TypeError, ValueError) as exc:
        raise ValueError("--box x,y,w,h 형태로 첫 장의 박스를 입력하세요.") from exc
    stamps = {}
    selection = _Selection(ctx.project, key, start, stop, ctx.progress, stamps)
    meta = selection.header
    if not (0 <= box.x < box.x + box.w <= meta["width"] and 0 <= box.y < box.y + box.h <= meta["height"]):
        raise ValueError(f"첫 박스가 표시 범위 {meta['width']}×{meta['height']}를 벗어납니다.")
    basis = dict(asset=key, sha256=meta["source_sha256"], stream=meta["stream"], timeline_sha256=meta["timeline_sha256"])
    tracker = suggest_color if args.method == "color" else suggest
    observed = {str(start): astuple(box)}
    low = 1.
    with Reader(selection.path, selection.index, interrupted=lambda: ctx.cancelled) as reader:
        previous = reader.frame(start)
        for n in range(start + 1, stop):
            ctx.progress("물체 추적", n - start, stop - start - 1)
            current = reader.frame(n)
            match, score = tracker(previous, current, box, radius=args.radius)
            if not isfinite(score) or score < args.threshold:
                raise Problem("track_lost", f"순번 {n}에서 추적을 보류했습니다. 파일을 저장하지 않았습니다.",
                              hint="review sheet로 전후를 확인한 후 구간을 나누거나 첫 박스·추적 방식을 다시 선택하세요.",
                              details=dict(ordinal=n, previous_box=astuple(box), score=score if isfinite(score) else None,
                                           threshold=args.threshold), exit=5)
            observed[str(n)] = astuple(match)
            low = min(low, float(score))
            box, previous = match, current
    with new_output(path) as out:
        out.write(dumps(dict(source=basis, observed=observed, method=args.method)) + "\n")
        ctx.progress("경로 확인", len(observed), len(observed))
        check_files(stamps)
    return dict(source=basis, start=start, stop=stop, method=args.method, radius=args.radius,
                threshold=args.threshold, min_similarity=low, count=len(observed), first_box=observed[str(start)],
                last_box=astuple(box), out=path, sha256=file_hash(path), status="suggestion",
                warning="표시 픽셀 기반 제안입니다. 유사도는 확률이 아니며 실제 움직임은 원본에서 검토하세요.")
