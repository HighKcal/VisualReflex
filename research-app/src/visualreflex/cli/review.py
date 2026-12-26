"""Read-only review packets. Rendered panels are never research frames or label imports."""
from __future__ import annotations

from argparse import Namespace
from bisect import bisect_left, bisect_right
from contextlib import ExitStack
from dataclasses import asdict
from fractions import Fraction
from hashlib import sha256
from itertools import batched
from math import ceil, floor
from operator import itemgetter
from pathlib import Path
import zlib

from ..audit import require
from ..frames import _Selection
from ..labels import LabelBook, identity
from ..media import Reader, check_files, file_hash, file_identity
from ..project import dumps, new_folder, new_output
from ..releases import parse_json
from ..timing import Sync
from .clocks import checked_alignment
from .common import Problem, frame_range, page, read_json, resolve_many, review_matches, span, state

MAX_FRAMES = 120
PER_SHEET = 6


def register(add):
    p = add("review verify", "검토 시트의 지문·장별 화소·주석·시각 대응 재현 검사", _verify,
            description="현재 프로젝트와 기록한 선택으로 시트를 메모리에서 재현합니다. "
                        "이전 응답의 --sha256을 지정하면 원래 요청 지문도 대조합니다.",
            example="-p PROJECT review verify FOLDER")
    p.add_argument("folder", help="검토 폴더 또는 manifest.json")
    p.add_argument("--sha256", help="원래 검토 응답에서 따로 보관한 manifest_sha256")
    for name, help_text, example in (
        ("sheet", "한 영상의 연속 장·시간·저장 구간을 검토용 PNG로 비교",
         "review sheet VIDEO --frames 0,5,10 --label ID --focus --out DIR"),
        ("compare", "직계 편집본의 실제 대응 또는 두 영상의 표시 시각 비교",
         "review compare VIDEO OTHER --mode sync --start 0 --stop 3 --out DIR"),
        ("queue", "사건·검수 상태로 선별한 주석별 검토 시트",
         "review queue --filter pending --limit 4 --out DIR"),
    ):
        p = add("review " + name, help_text, _run, mode="file",
                description=help_text + ". 로컬 검토 전용이며 연구 입력·승인·위험 판정을 만들지 않습니다.",
                example="-p PROJECT " + example)
        p.set_defaults(review=name)
        p.add_argument("--out", required=True, help="PNG와 manifest.json을 보관할 새 폴더")
        if name == "queue":
            p.add_argument("--filter", choices=("pending", "unknown", "stale", "all"),
                           help="검수 필요·판단 불가·재검수·전체. 기본 검수 필요, ID 지정 시 전체. 철회 제외")
            group = p.add_mutually_exclusive_group()
            group.add_argument("--event", action="append", help="사건 ID (반복 가능)")
            group.add_argument("--events", help="사건 ID의 JSON 배열·파일·표준 입력(-) 또는 한 줄에 하나씩 쓴 .txt")
            group.add_argument("--label", action="append", help="주석 ID (반복 가능)")
            p.add_argument("--samples", type=int, default=PER_SHEET, help="주석당 최대 표본 수 (1~6, 기본 6)")
            p.add_argument("--limit", type=int, default=6, help="주석 수 (1~20, 기본 6)")
            p.add_argument("--offset", type=int, default=0, help="건너뛸 주석 수 (기본 0)")
            continue
        p.add_argument("video", help="기준 영상")
        frame_range(p)
        select = p.add_mutually_exclusive_group()
        select.add_argument("--at", type=int, help="0 시작 순번 한 장")
        select.add_argument("--frames", help="쉼표로 나열한 0 시작 순번")
        select.add_argument("--times", help="쉼표로 나열한 표시 시각 (분수 또는 소수 초)")
        select.add_argument("--mark", help="기준 영상의 저장 구간 ID 또는 이름")
        sampling = p.add_mutually_exclusive_group()
        sampling.add_argument("--step", type=int, help="구간 내 순번 간격 (기본 1, 최대 120장)")
        sampling.add_argument("--samples", type=int, help="구간에서 순번 기준 균등 표본, 최대 120장")
        p.add_argument("--label", help="기준 영상에 그릴 주석 ID (선택 조건을 생략하면 주석 구간)")
        crop = p.add_mutually_exclusive_group()
        crop.add_argument("--crop", help="기준 영상의 표시 픽셀 영역 x,y,w,h")
        crop.add_argument("--focus", action="store_true", help="기준 주석의 선택한 점·박스 전체를 고정 영역으로 확대")
        if name == "compare":
            p.add_argument("other", nargs="+", help="기준 영상에 대조할 영상 1~20편. 모든 쌍을 합쳐 기준 120장까지")
            p.add_argument("--mode", choices=("source", "sync", "elapsed"), default="source",
                           help="직계 편집 대응(기본), 저장 기준점 정렬, 같은 표시 시각")
            p.add_argument("--copy", type=int, help="같은 부모 장을 쓰는 파생 장 중 0 시작 순번 (기본 0)")
            p.add_argument("--other-label", help="비교 영상에 그릴 별도 주석 ID (상대 한 편일 때)")
            p.add_argument("--other-crop", help="비교 영상의 표시 픽셀 영역 x,y,w,h")


def _sample(start, stop, count):
    require(1 <= count <= MAX_FRAMES, "표본 수는 1~120으로 지정하세요.")
    n = min(count, stop - start)
    if n == 1:
        return [start]
    return [start + round(Fraction(j * (stop - start - 1), n - 1)) for j in range(n)]


def _event_sample(label, count):
    """Keep explicitly recorded landmarks visible even on a sparse event sheet."""
    frames = _sample(label.start, label.stop, count)
    pins = []
    if label.contact:
        pins.extend((label.contact[0], label.contact[1] - 1))
    if label.first_seen is not None:
        pins.append(label.first_seen)
    if len(frames) == 1:
        return (pins or frames)[:1]
    movable = set(frames[1:-1])
    for n in pins:
        if n not in frames and movable:
            nearest = min(movable, key=lambda j: (abs(n - j), j))
            frames[frames.index(nearest)] = n
            movable.remove(nearest)
        movable.discard(n)
    return sorted(frames)


def _select(ctx, args, video, timeline, rev):
    selected = any(x is not None for x in (args.at, args.frames, args.times))
    has_range = args.start is not None or args.stop is not None
    if (selected or args.mark is not None) and has_range:
        raise ValueError("구간 경계와 순번·시각·저장 구간 중 하나만 지정하세요.")
    if selected and (args.step is not None or args.samples is not None):
        raise ValueError("--step과 --samples는 구간에만 적용합니다.")
    source = {}
    if args.times is not None:
        try:
            values = args.times.split(",")
            if any("e" in v.lower() or len(v) > 128 for v in values):
                raise ValueError
            times = [Fraction(v) for v in values]
        except (ValueError, ZeroDivisionError):
            raise ValueError("--times는 0,1/30,0.25처럼 초 단위로 입력하세요.") from None
        ordinals = [timeline.at(t) for t in times]
        require(None not in ordinals, "기준 영상의 표시 시각 범위를 벗어났습니다.")
        source["times_s"] = list(map(str, times))
    elif selected:
        try:
            ordinals = [args.at] if args.at is not None else [int(v) for v in args.frames.split(",")]
        except ValueError:
            raise ValueError("--frames는 0,1,5처럼 정수로 입력하세요.") from None
        require(all(0 <= i < len(timeline) for i in ordinals), "기준 영상의 순번 범위를 벗어났습니다.")
    else:
        if args.mark is not None:
            mark = ctx.mark(video, args.mark)
            a, b = mark["start"], mark["stop"]
            source["mark"] = mark["id"]
        elif rev and not has_range:
            a, b = rev.label.start, rev.label.stop
        else:
            a, b = span(args, len(timeline))
        timeline.check(a, b)
        source.update(start=a, stop=b)
        if args.samples is not None:
            ordinals = _sample(a, b, args.samples)
        else:
            step = 1 if args.step is None else args.step
            require(step > 0, "--step은 양수로 지정하세요.")
            ordinals = range(a, b, step)
    require(len(ordinals) <= MAX_FRAMES, "한 번에 기준 영상 120장까지 검토합니다. 구간을 나누거나 --step 또는 --samples를 쓰세요.")
    return dict(source, ordinals=list(ordinals))


def _events(args):
    values = args.event or []
    if args.events is not None:
        if args.events.lower().endswith(".txt") and not args.events.lstrip().startswith("["):
            lines = Path(args.events).expanduser().read_text(encoding="utf-8-sig").splitlines()
            values = [v.strip() for v in lines if v.strip()]
        else:
            values = read_json(args.events)
        require(isinstance(values, list) and values, "사건 ID를 하나 이상 나열하세요.")
    require(all(isinstance(v, str) and v.strip() and v.isprintable() for v in values),
            "사건 ID는 비어 있지 않은 문자열이어야 합니다.")
    ordered = {}
    for value in values:
        ordered.setdefault(identity(value), value)
    return ordered


def _queue(ctx, args):
    require(1 <= args.samples <= PER_SHEET, "주석별 표본 수는 1~6입니다.")
    require(1 <= args.limit <= 20, "한 번에 주석 1~20건을 지정하세요. 나머지는 --offset으로 확인하세요.")
    events = _events(args)
    labels = []
    if args.label:
        rows = ctx.project.rows("SELECT id FROM annotations ORDER BY id")
        labels = [r["id"] for r in resolve_many(rows, args.label, "라벨", "label list")]
    mode = args.filter or ("all" if events or labels else "pending")
    active = [r for r in LabelBook(ctx.project).latest() if r.state != "withdrawn"]
    if labels:
        by_id = {r.id: r for r in active}
        require(all(k in by_id for k in labels), "철회된 주석은 검토 대상에서 제외합니다.")
        active = [by_id[k] for k in labels]
    groups = {}
    for r in active:
        groups.setdefault(identity(r.label.event), []).append(r)
    missing = [v for k, v in events.items() if k not in groups]
    if missing and len(missing) == len(events):
        raise Problem("events_not_found", "현재 활성 주석에서 요청한 사건을 찾지 못했습니다.",
                      details={"missing_events": missing}, exit=3)
    filtered, selected = [], []
    for k in events or sorted(groups):
        if k not in groups:
            continue
        matches = [r for r in groups[k] if review_matches(r, mode)]
        if events and not matches:
            filtered.append(events[k])
        selected.extend(matches)
    if labels:
        matches = {r.id: r for r in selected}
        selected = [matches[k] for k in labels if k in matches]
    window = page(selected, args)
    items = window.pop("items")
    return items, dict(window, filter=mode, missing_events=missing, filtered_events=filtered,
                       requested_events=list(events.values()), requested_labels=list(labels),
                       items=[dict(label=r.id, rev=r.rev, asset=r.asset, event=r.label.event,
                                   state=r.state, stale=r.stale, file=_filename(i)) for i, r in enumerate(items)])


def _source_pairs(ctx, views, selection, copy):
    left = next(iter(views))
    parents = {v: ctx.project.parents(v) for v in views}
    edges = [e for rows in parents.values() for e in rows
             if e["role"] == "source" and e["parent"] in views]
    require(len(edges) == 1, "source는 직접 연결된 입력과 파생 영상에만 사용합니다.")
    edge, = edges
    child, parent = edge["child"], edge["parent"]
    require(copy is None or (left == parent and copy >= 0), "--copy는 부모가 기준일 때만 0 이상으로 지정하세요.")
    output = views[child]
    mapping = output.mapping
    # _Selection validated the complete mapping and both branches before rendering.
    pairs = []
    for n in selection["ordinals"]:
        source = mapping[n][0] if left == child else n
        lo = bisect_left(mapping, source, key=itemgetter(0))
        hi = bisect_right(mapping, source, key=itemgetter(0))
        j = n if left == child else lo + (copy or 0)
        row = dict(ordinal=None, source_ordinal=source, copy_count=hi - lo, copy_index=j - lo)
        if lo == hi:
            row["missing"] = ("omitted" if edge["start"] <= n < edge["stop"] else "outside_edit")
        elif j >= hi:
            row["missing"] = "copy_unavailable"
        else:
            row.update(ordinal=source if left == child else j, child_ordinal=j,
                       object_parent_ordinal=mapping[j][1])
        pairs.append(row)
    return dict(mode="source", relation=edge), pairs


def _pair(ctx, args, views, selection):
    left, right = views
    if args.mode == "source":
        return _source_pairs(ctx, views, selection, args.copy)
    require(args.copy is None, "--copy는 source 비교에만 적용됩니다.")
    a, b = (v.index.timeline for v in views.values())
    anchors = []
    if args.mode == "sync":
        anchors = checked_alignment(ctx.project, left, right, a, b)
        require(anchors, "저장한 기준점이 없습니다. 단순 표시 시각 비교는 --mode elapsed를 사용하세요.")
    sync = Sync.fit((a.times[x], b.times[y]) for x, y in anchors)
    alignment = dict(mode=args.mode, pairs=anchors, scale=str(sync.scale), offset_s=str(sync.offset),
                     residuals_s=[str(sync(a.times[x]) - b.times[y]) for x, y in anchors])
    pairs = []
    for k, n in enumerate(selection["ordinals"]):
        time = Fraction(selection["times_s"][k]) if "times_s" in selection else a.times[n]
        target = sync(time)
        j = b.at(target)
        row = dict(target_s=str(target), ordinal=j)
        if j is None:
            row["missing"] = "outside_time"
        else:
            row["elapsed_in_frame_s"] = str(target - b.times[j])
        pairs.append(row)
    return alignment, pairs


def _crop(text, focus, header, rev, ordinals):
    w, h = header["width"], header["height"]
    if focus:
        require(rev is not None, "--focus에는 기준 주석 --label이 필요합니다.")
        regions = []
        for i in ordinals:
            obs = rev.label.track.get(i)
            if obs and obs.box:
                regions.append(obs.box)
            if obs and obs.point:
                regions.append((*obs.point, 1, 1))
        require(regions, "선택한 장에 확대할 점이나 박스가 없습니다. --crop으로 화면 영역을 지정하세요.")
        # One common viewport preserves relative motion and scale between frames.
        x0 = min(x for x, _, _, _ in regions)
        y0 = min(y for _, y, _, _ in regions)
        x1 = max(x + dx for x, _, dx, _ in regions)
        y1 = max(y + dy for _, y, _, dy in regions)
        pad = max(16, ceil(max(x1 - x0, y1 - y0) * .15))
        x, y = max(0, floor(x0) - pad), max(0, floor(y0) - pad)
        return x, y, min(w, ceil(x1) + pad) - x, min(h, ceil(y1) + pad) - y
    if text is None:
        return 0, 0, w, h
    try:
        x, y, dx, dy = map(int, text.split(","))
    except ValueError:
        raise ValueError("잘라볼 영역은 x,y,w,h 순서로 픽셀 정수 네 개를 지정하세요.") from None
    require(0 <= x < x + dx <= w and 0 <= y < y + dy <= h, f"잘라볼 영역이 {w}×{h} 화면 범위를 벗어납니다.")
    return x, y, dx, dy


def _revision(ctx, k, asset):
    if k is None:
        return None
    r = LabelBook(ctx.project).get(ctx.label(k))
    require(r.asset == asset and r.state != "withdrawn", "선택한 영상의 활성 주석을 지정하세요.")
    return r


def _label_info(r):
    if r is None:
        return None
    label = r.label
    return dict(id=r.id, rev=r.rev, state=r.state, stale=r.stale, parent=r.parent, parent_rev=r.parent_rev,
                warnings=r.warnings, event=label.event, subject=label.subject, target=label.target,
                start=label.start, stop=label.stop, contact=label.contact, first_seen=label.first_seen,
                risk=label.risk, outcome=label.outcome, basis=label.basis, criterion=label.criterion,
                evidence=label.evidence, reference=label.reference)


def _video(ctx, asset, manifest, stamps):
    info = ctx.project.asset(asset)
    try:
        view = _Selection(ctx.project, asset, 0, info["frames"], ctx.progress, stamps)
    except (ValueError, KeyError, TypeError, IndexError, RecursionError, FileNotFoundError, zlib.error) as e:
        raise Problem("invalid_video", str(e), hint="project verify로 영상과 편집 조건을 확인하세요.", exit=5) from e
    header = {k: v for k, v in view.header.items() if k not in {"format", "usage", "start", "stop"}}
    manifest["videos"][asset] = dict(header, name=info["name"], frames=info["frames"],
                                     origin=info["origin"], rights=info["rights"])
    return view


def _evidence(ctx, asset, manifest, stamps):
    # Check and retain restrictions for sources, plates and any cited video.
    chain = manifest["lineage"]
    stack = [asset]
    while stack:
        k = stack.pop()
        if k in chain:
            continue
        row = ctx.project.asset(k)
        if ctx.project.path(k) not in stamps:
            ctx.verify_media(k, stamps=stamps)
        parents = ctx.project.parents(k)
        chain[k] = {f: row[f] for f in ("sha256", "kind", "role", "rights", "origin", "archived")}
        chain[k]["parents"] = parents
        stack.extend(r["parent"] for r in parents)


def _frame(view, reader, r, n):
    if n is None:
        return dict(ordinal=None, observation=None, observation_status="no_frame"), None
    rgb = reader.frame(n)
    row = view.describe(n, sha256(rgb).hexdigest())
    del row["file"]
    obs = r.label.track.get(n) if r else None
    status = ("unselected" if not r else "outside_label" if not r.label.start <= n < r.label.stop
              else "recorded" if obs else "unrecorded")
    row.update(frame_number=n + 1, rgb_sha256=row.pop("sha256"), observation=asdict(obs) if obs else None,
               observation_status=status)
    return row, rgb


def _filename(index):
    return f"review-{index + 1:04d}.png"


def _write(path, data, stamps):
    digest = sha256(data).hexdigest()
    with new_output(path, encoding=None) as f:
        f.write(data)
    stamps[path] = file_identity(path)
    require(file_hash(path) == digest, f"{path.name} 저장 결과가 다릅니다.")
    return digest


def _render(ctx, args, folder, manifest, stamps, rev=None, baseline=None):
    from .review_sheet import draw

    video = rev.asset if rev else ctx.asset(args.video)
    if args.review != "queue":
        rev = _revision(ctx, args.label, video)
    views = {video: baseline or _video(ctx, video, manifest, stamps)}
    labels = [rev]
    if args.review == "queue":
        a, b = rev.label.start, rev.label.stop
        selection = dict(start=a, stop=b, ordinals=_event_sample(rev.label, args.samples))
    else:
        selection = _select(ctx, args, video, views[video].index.timeline, rev)
    ordinals = selection["ordinals"]
    compare = args.review == "compare"
    mode, pairs = dict(mode=args.review), []
    if compare:
        other = args.other
        require(other != video, "서로 다른 두 영상을 지정하세요.")
        views[other] = _video(ctx, other, manifest, stamps)
        labels.append(_revision(ctx, args.other_label, other))
        mode, pairs = _pair(ctx, args, views, selection)
    panels = []
    for j, (key, v) in enumerate(views.items()):
        _evidence(ctx, key, manifest, stamps)
        if labels[j] and labels[j].label.reference:
            _evidence(ctx, labels[j].label.reference, manifest, stamps)
        crop = _crop(args.other_crop if j else getattr(args, "crop", None),
                     not j and getattr(args, "focus", False), v.header, labels[j], ordinals)
        panels.append(dict(asset=key, crop=crop, label=_label_info(labels[j])))
    group = dict(panels=panels, selection=selection, comparison=mode)
    manifest["groups"].append(group)
    capacity = PER_SHEET // len(views)
    with ExitStack() as stack:
        readers = [stack.enter_context(Reader(v.path, v.index, cache_bytes=32 * 2**20,
                                              interrupted=lambda: ctx.cancelled)) for v in views.values()]
        for batch in batched(range(len(ordinals)), capacity):
            name = _filename(len(manifest["sheets"]))
            sheet = dict(file=name, group=len(manifest["groups"]) - 1, tiles=[])

            def images():
                for i in batch:
                    ctx.progress("검토 장 확인", i + 1, len(ordinals))
                    for j, v in enumerate(views.values()):
                        n = pairs[i]["ordinal"] if j else ordinals[i]
                        tile, rgb = _frame(v, readers[j], labels[j], n)
                        tile.update(panel=j, sample=i)
                        if j:
                            tile["match"] = pairs[i]
                        elif "times_s" in selection:
                            tile["requested_time_s"] = selection["times_s"][i]
                        sheet["tiles"].append(tile)
                        yield tile, rgb

            data = draw(manifest["videos"], group, images(), len(batch), name)
            sheet["sha256"] = (_write(folder / name, data, stamps) if folder is not None
                               else sha256(data).hexdigest())
            manifest["sheets"].append(sheet)
    return views[video]


def _build(ctx, args, folder, stamps):
    manifest = dict(format="visualreflex.review/1", usage="review_only", project=ctx.project.id,
                    videos={}, lineage={}, groups=[], sheets=[])
    result = {}
    if args.review == "queue":
        jobs, result = _queue(ctx, args)
        manifest["queue"] = result.copy()
        for r in jobs:
            _render(ctx, args, folder, manifest, stamps, r)
    elif args.review == "compare":
        require(1 <= len(args.other) <= 20, "비교할 상대는 한 번에 1~20편입니다.")
        require(len(args.other) == 1 or args.other_label is None, "--other-label은 한 편에만 지정하세요.")
        others = resolve_many(ctx.project.rows("SELECT id,name FROM assets"), args.other, "영상", "video list")
        require(len(others) == len(args.other), "같은 비교 영상을 두 번 지정했습니다.")
        result["items"] = []
        baseline = None
        for i, other in enumerate(others):
            index = len(manifest["sheets"])
            one = Namespace(**{**vars(args), "other": other["id"]})
            baseline = _render(ctx, one, folder, manifest, stamps, baseline=baseline)
            frames = len(manifest["groups"][i]["selection"]["ordinals"])
            require(frames * len(others) <= MAX_FRAMES,
                    "전체 비교 범위가 120쌍을 넘습니다. --samples를 줄이거나 상대 영상을 나누세요.")
            result["items"].append(dict(id=other["id"], name=other["name"], group=i,
                                        first_sheet=index, sheets=len(manifest["sheets"]) - index, pairs=frames))
    else:
        _render(ctx, args, folder, manifest, stamps)
    count = len(manifest["groups"])
    ctx.progress("검토 자료 대조", count, count)
    return manifest, result


def _run(ctx, args):
    out = ctx.output(args.out)
    token = state(ctx.project)
    with new_folder(out) as folder:
        stamps = {}
        manifest, result = _build(ctx, args, folder, stamps)
        digest = _write(folder / "manifest.json", (dumps(manifest) + "\n").encode(), stamps)
        check_files(stamps)
        require(len(list(folder.iterdir())) == len(manifest["sheets"]) + 1, "검토 폴더 안에 알 수 없는 파일이 있습니다.")
        if token != state(ctx.project):
            raise Problem("project_changed", "검토 중 프로젝트가 변경되었습니다. 다시 확인하세요.", exit=4)
    result.update(usage=manifest["usage"], manifest=out / "manifest.json", manifest_sha256=digest,
                  sheets=[out / s["file"] for s in manifest["sheets"]],
                  missing_frames=sum("missing" in t.get("match", {}) for s in manifest["sheets"] for t in s["tiles"]))
    if result.get("missing_events"):
        raise Problem("partial_events", "요청한 사건 중 일부는 활성 주석이 없습니다.",
                      hint="생성한 자료는 details에 있습니다. missing_events의 ID를 확인하세요.", details=result, exit=7)
    return result


def _replay(data):
    """Recover selections from review/1 without following any path stored in the packet."""
    groups = data["groups"]
    if "queue" in data:
        queue = data["queue"]
        samples = max((len(g["selection"]["ordinals"]) for g in groups), default=1)
        require(queue["filter"] in ("all", "unknown", "pending", "stale"), "알 수 없는 검토 필터입니다.")
        return Namespace(review="queue", samples=samples, limit=max(1, len(groups)), offset=queue["offset"],
                         event=queue["requested_events"], events=None, label=queue["requested_labels"],
                         filter=queue["filter"])
    group = groups[0]
    panels, selection = group["panels"], group["selection"]
    a = panels[0]
    mode = group["comparison"]["mode"]
    require(mode in ("sheet", "sync", "source", "elapsed"), "알 수 없는 검토 방식입니다.")

    def panel_options(panel):
        label = panel["label"]
        return panel["asset"], label["id"] if label else None, ",".join(map(str, panel["crop"]))

    args = Namespace(review="sheet" if mode == "sheet" else "compare", mode=mode, focus=False,
                     start=None, stop=None, at=None, frames=None, times=None,
                     mark=selection.get("mark"), step=None, samples=None, copy=None)
    args.video, args.label, args.crop = panel_options(a)
    if args.review == "compare":
        _, args.other_label, args.other_crop = panel_options(panels[1])
        args.other = [g["panels"][1]["asset"] for g in groups]
        # Only the default full viewport varies with each video's display dimensions.
        if any(g["panels"][1]["crop"] != panels[1]["crop"] for g in groups[1:]):
            args.other_crop = None
        if mode == "source" and group["comparison"]["relation"]["parent"] == args.video:
            # The default may cover both a parent and a child of the baseline.
            args.copy = data["sheets"][0]["tiles"][1]["match"]["copy_index"] or None
    seq = selection["ordinals"]
    require(1 <= len(seq) <= MAX_FRAMES, "표본 수가 허용 범위를 벗어났습니다.")
    if "times_s" in selection:
        args.times = ",".join(selection["times_s"])
    elif "start" in selection:
        start, stop = selection["start"], selection["stop"]
        if args.mark is None:
            args.start, args.stop = start, stop
        # A single sample and a step larger than the interval select the same first frame.
        if seq == _sample(start, stop, len(seq)):
            args.samples = len(seq)
        else:
            args.step = seq[1] - seq[0]
    else:
        args.frames = ",".join(map(str, seq))
    return args


def _verify(ctx, args):
    folder = Path(args.folder).expanduser()
    if folder.name == "manifest.json" and not folder.is_dir():
        folder = folder.parent
    doc = folder / "manifest.json"
    try:
        require(not folder.is_symlink() and not doc.is_symlink() and doc.is_file(),
                "원래의 검토 폴더와 manifest.json이 필요합니다.")
        stamps = {doc: file_identity(doc)}
        content = doc.read_bytes()
        stamp = sha256(content).hexdigest()
        if args.sha256 is not None:
            require(stamp == args.sha256, "보관한 검토 목록 지문과 다릅니다.")
        data = parse_json(content.decode("utf-8"))
        require(data["format"] == "visualreflex.review/1" and data["project"] == ctx.project.id,
                "검토 형식 또는 프로젝트 ID가 다릅니다.")
        sheets = data["sheets"]
        require(len(sheets) <= MAX_FRAMES, "시트 수가 허용 범위를 벗어났습니다.")
        for i, sheet in enumerate(sheets):
            path = folder / _filename(i)
            require(not path.is_symlink() and path.is_file(), f"검토 시트를 확인하세요. {path.name}")
            stamps[path] = file_identity(path)
            require(file_hash(path, ctx.progress) == sheet["sha256"], f"검토 이미지가 바뀌었습니다. {path.name}")
        rebuilt, _ = _build(ctx, _replay(data), None, stamps)
        require(dumps(data) == dumps(rebuilt),
                "현재의 장·영상 정보·주석·시각 대응 또는 다시 그린 시트가 검토 기록과 다릅니다.")
        check_files(stamps)
        require(sum(1 for _ in folder.iterdir()) == len(sheets) + 1, "등록되지 않은 검토 파일이 있습니다.")
    except (ValueError, TypeError, IndexError, KeyError, AttributeError, OverflowError, RecursionError,
            FileNotFoundError, Problem) as exc:
        raise Problem("review_invalid", str(exc), exit=5,
                      hint="원래 프로젝트와 주석 수정본, PNG와 글꼴 환경을 대조하고 새 폴더에 다시 생성하세요.") from exc
    return dict(valid=True, usage=data["usage"], manifest=doc.absolute(), manifest_sha256=stamp,
                pinned=args.sha256 is not None, sheets=len(sheets), groups=len(data["groups"]),
                frames=sum(t["ordinal"] is not None for s in sheets for t in s["tiles"]),
                missing_frames=sum(t["ordinal"] is None for s in sheets for t in s["tiles"]),
                missing_events=data.get("queue", {}).get("missing_events", []),
                scope="현재 프로젝트와 기록한 선택의 시트·주석·화소를 대조했습니다. 승인과 실제 미탐 판정은 별도입니다.")
