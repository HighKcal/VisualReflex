"""Screen-space path presets and preflight for the existing render queue."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import replace

from .edit import MotionRenderer, Recipe, rate
from .effects import Geometry
from .media import Cancelled, Index, Progress, quiet
from .motion import Box, _region, interpolate
from .project import Project, title
from .render import _schedule
from .timing import Timeline

PRESETS = (("관측 경로 복사", "copy"), ("정면 접근", "front"),
           ("왼쪽에서 접근", "left"), ("오른쪽에서 접근", "right"),
           ("왼쪽으로 빗나감", "miss_left"), ("오른쪽으로 빗나감", "miss_right"),
           ("왼쪽으로 이동", "shift_left"), ("오른쪽으로 이동", "shift_right"))
CONTROLS = (("원위치 재합성", "restore"), ("제거만", "remove"))
APPROACH = frozenset(("front", "left", "right", "miss_left", "miss_right"))
NAMES = {key: text for text, key in (*PRESETS, *CONTROLS, ("현재 2D 경로", "current"))}
TEMPO_SCOPES = {"object": "물체만 · 배경 구간 고정", "clip": "경로와 배경 함께 · 구간 길이 변경"}


def preset_path(preset: str, observed: dict[int, Box], timeline: Timeline, start: int,
                stop: int, width: int, height: int) -> dict[int, Box]:
    """Use the source display grid and presentation times, before crop and mirror."""
    if not any(key == preset for _, key in PRESETS):
        raise ValueError("알 수 없는 목표 경로입니다.")
    timeline.check(start, stop)
    if not observed or min(observed) > start or max(observed) < stop - 1:
        raise ValueError("원본 관측에서 첫 장과 끝 장을 먼저 지정하세요.")
    times = timeline.times
    first, last = start, stop - 1
    a, b = interpolate(observed, first, times), interpolate(observed, last, times)
    if preset in ("copy", "shift_left", "shift_right"):
        offset = {"copy": 0, "shift_left": -.15, "shift_right": .15}[preset] * width
        return {i: Box(box.x + offset, box.y, box.w, box.h) for i, box in observed.items()}

    # The midpoint controls apparent growth. No depth or contact is inferred.
    middle = bisect_left(times, (times[first] + times[last]) / 2, first, last)
    scale = max(1.75, b.w / a.w)
    generated = {}
    for i in sorted({first, middle, last}):
        u = float((times[i] - times[first]) / (times[last] - times[first])) if last > first else 0
        factor = 1 + (scale - 1) * u * (.4 + .6 * u)
        bw, bh = a.w * factor, a.h * factor
        cx = (.5 + {"left": -.31, "right": .31}.get(preset, 0) * (1 - u)) * width
        if preset in ("miss_left", "miss_right"):
            sign = -1 if preset == "miss_left" else 1
            cx = .5 * width + sign * u * (.5 * width + bw / 2)
        x = cx - bw / 2
        if last > first and i == last and preset in ("miss_left", "miss_right"):
            # Anchor the edge exactly. Subtracting two rounded half-widths can
            # leave a spurious positive sliver in a fully off-screen frame.
            x = -bw if preset == "miss_left" else width
        generated[i] = Box(x, (height - bh) / 2, bw, bh)
    return generated


def combinations(paths, tempos: str, *, tempo_scope="object") -> list[tuple[str, str]]:
    """Controls follow the clip clock, never the independent object clock."""
    if tempo_scope not in TEMPO_SCOPES:
        raise ValueError("배속 적용 범위를 선택하세요.")
    if not paths:
        raise ValueError("경로나 대조 조건을 하나 이상 선택하세요.")
    if len(set(paths)) != len(paths) or any(key not in NAMES for key in paths):
        raise ValueError("알 수 없거나 중복된 경로가 있습니다.")
    controls = {"restore", "remove"} if tempo_scope == "object" else set()
    speeds = []
    if any(key not in controls for key in paths):
        values = tempos.split(",")
        if not 1 <= len(values) <= 6 or not all(value.strip() for value in values):
            raise ValueError("배속 1~6개를 쉼표로 구분하세요.")
        speeds = [str(rate(value.strip())) for value in values]
        if len(set(speeds)) != len(speeds):
            raise ValueError("같은 배속을 두 번 입력했습니다.")
    return [(key, speed) for key in paths for speed in (["1"] if key in controls else speeds)]


def _unique(prefix, name, used):
    text = f"{prefix} · {name}"
    result, number = text[:300].rstrip(), 1
    while result in used:
        number += 1
        suffix = f" ({number})"
        result = text[:300 - len(suffix)].rstrip() + suffix
    used.add(result)
    return result


def target_in_view(renderer: MotionRenderer, frame: int, geometry: Geometry, cover=None) -> bool:
    """Can any of the target box remain after cropping and rectangular masks?"""
    _, _, box = renderer.prepared.indices(frame)
    return box is not None and "box_visible" in _target_flags(box, geometry, renderer.motion.occluder, cover)


def _target_flags(box, geometry, occluder, cover):
    """Classify continuous box edges, without claiming a pixel or an object is visible."""
    dest = geometry.bounds(box.x, box.y, box.w, box.h)
    if dest is None:
        return ["outside"]
    flags = []
    if (box.x < geometry.x or box.y < geometry.y or box.x + box.w > geometry.x + geometry.w
            or box.y + box.h > geometry.y + geometry.h):
        flags.append("clipped")
    guard = geometry.bounds(*occluder) if occluder else None
    masks = [guard] if guard else []
    if cover:
        x, y, w, h = cover
        masks.append((x, y, x + w, y + h))
    # For half-open boxes an uncovered cell starts at a target edge or the
    # far edge of a mask. Check their union, including when the masks touch.
    left, top, right, bottom = dest
    xs = {left} | {c for _, _, c, _ in masks if left < c < right}
    ys = {top} | {d for _, _, _, d in masks if top < d < bottom}
    if any(not any(a <= u < c and b <= v < d for a, b, c, d in masks)
           for u in xs for v in ys):
        flags.append("box_visible")
        if any(a < right and c > left and b < bottom and d > top for a, b, c, d in masks):
            flags.append("partially_masked")
    else:
        flags.append("fully_masked")
    return flags


def motion_quality(index: Index, recipe: Recipe, *, progress: Progress = quiet) -> dict | None:
    """Summarize the actual output grid in bounded memory, without opening media.

    Reaching the end of the path, sampling every donor, and having an uncovered
    rectangle are three independent properties. None verifies object identity.
    """
    m = recipe.motion
    if m is None:
        return None
    t = index.timeline
    schedule, positions = recipe.prepare(t)
    height, width = index.meta["height"], index.meta["width"]
    geometry = recipe.look.resolve(width, height)
    total = len(schedule)
    counts, fallbacks, object_fallbacks = Counter(), Counter(), Counter()
    first, last = {}, {}
    previous_source = last_object = None
    peak, peak_at = 0., 0

    def record(flag, ordinal):
        counts[flag] += 1
        first.setdefault(flag, ordinal)
        last[flag] = ordinal

    for j, sample in enumerate(schedule):
        if j % 1024 == 0:
            progress("출력 경로와 가림 확인", j, total)
        i = sample.source
        counts["source_repeated"] += i == previous_source
        previous_source = i
        donor, _, target = positions.indices(i)
        # composite() selects a plate independently at the removal and
        # foreground times. A later crop or cover does not skip the cutout.
        step = m.alignment.step(i) if m.alignment else None
        fg = None
        if m.alignment and donor is not None:
            fg = step if donor == i else m.alignment.step(donor)
        restore_failed = isinstance(step, str)
        cutout_failed = isinstance(fg, str) and all(s.start < s.stop for s in _region(target, (height, width)))
        if not m.plate or restore_failed:
            record("inpaint", j)
        if restore_failed:
            fallbacks[step] += 1
            record(("removal", step), j)
        if cutout_failed:
            object_fallbacks[fg] += 1
            record(("object", fg), j)
        if restore_failed or cutout_failed:
            counts["alignment_fallback"] += 1
        if donor is None:
            record("background", j)
            continue
        counts["object"] += 1
        counts["object_repeated"] += donor == last_object
        last_object = donor
        for flag in _target_flags(target, geometry, m.occluder, recipe.look.cover):
            record(flag, j)
        source_box = positions.observed[donor]
        scale = max(target.w / source_box.w, target.h / source_box.h)
        if scale > peak:
            peak, peak_at = scale, j
    progress("출력 경로와 가림 확인", total, total)

    span = recipe.stop - recipe.start
    removal = m.mode == "remove"
    complete = None if removal else last_object == recipe.stop - 1
    counts["source_skipped"] = span - total + counts["source_repeated"]
    if not removal:
        counts["object_skipped"] = span - counts["object"] + counts["object_repeated"]
    risks = ("source_skipped", "source_repeated", "object_skipped", "object_repeated",
             "clipped", "outside", "fully_masked", "partially_masked", "inpaint")
    warnings = [flag for flag in risks if counts[flag]]
    if fallbacks:
        warnings.append("removal_alignment_fallback")
    if object_fallbacks:
        warnings.append("object_alignment_fallback")
    if complete is False:
        warnings.append("path_incomplete")
    if not removal and "background" in first:
        warnings.append("object_ends_early")
    if not removal and not counts["box_visible"]:
        warnings.append("no_uncovered_box")
    if peak > 1:
        warnings.append("enlarged")
    if any(method in ("suggested", "suggested_color", "color", "template") for method in m.methods.values()):
        warnings.append("check_tracking")
    if sum(recipe.start <= i < recipe.stop for i in m.observed) < span:
        warnings.append("interpolated_observation")
    # Keep both ends of each condition, including transitions between plate
    # and inpaint. A long series must not create a frame-sized JSON payload.
    review = {0, total // 2, total - 1, peak_at}
    for j in first.values():
        review.update((max(0, j - 1), j))
    for j in last.values():
        review.update((j, min(j + 1, total - 1)))
    end = sample.time + sample.duration
    duration = (t.boundary(recipe.stop) - t.times[recipe.start]) / schedule.speed
    return dict(
        basis="schedule_and_boxes", frames=total, last_pts_s=str(sample.time),
        duration_s=str(end), fps_padding_s=str(end - duration),
        source_skipped=counts["source_skipped"], source_repeated=counts["source_repeated"],
        object_frames=counts["object"], object_skipped=counts["object_skipped"],
        object_repeated=counts["object_repeated"], last_object_ordinal=last_object,
        background_only_frames=counts["background"], path_complete=complete,
        first_visible_output=first.get("box_visible"), last_visible_output=last.get("box_visible"),
        box_visible_frames=counts["box_visible"], clipped_frames=counts["clipped"],
        outside_frames=counts["outside"], fully_masked_frames=counts["fully_masked"],
        partially_masked_frames=counts["partially_masked"], inpaint_frames=counts["inpaint"],
        alignment_fallbacks=dict(fallbacks), object_alignment_fallbacks=dict(object_fallbacks),
        alignment_fallback_frames=counts["alignment_fallback"], max_axis_scale=peak or None,
        review_ordinals=sorted(review), warnings=warnings,
        manual_checks=["tracking", "removal_residue", "seams", "silhouette", "occlusion_order"],
    )


def prepare_series(project: Project, asset: str, name: str, recipe: Recipe, paths, tempos: str,
                   *, tempo_scope="object", centre_y=50, reserved=(),
                   progress: Progress = quiet) -> list[tuple[str, Recipe]]:
    """Prepare every item and test every used source frame before returning any."""
    name = title(name)
    options = combinations(paths, tempos, tempo_scope=tempo_scope)
    if type(centre_y) not in (int, float) or not 0 <= centre_y <= 100:
        raise ValueError("접근·빗나감의 중심 Y는 화면 높이의 0~100%로 지정하세요.")
    motion = recipe.motion
    if motion is None:
        raise ValueError("물체 분리와 경로 편집에서 원본 관측 키를 먼저 적용하세요.")
    if "current" in paths and (motion.mode != "move" or motion.projection is not None):
        raise ValueError("현재 2D 경로는 직접 만든 2D 목표 키가 있을 때만 선택할 수 있습니다.")
    index = project.index(asset)
    w, h = index.meta["width"], index.meta["height"]
    geometry = recipe.look.resolve(w, h)
    base = recipe.plan(index.timeline)
    project.verify_file(asset, progress)
    if motion.plate and motion.plate[0] != asset:
        project.verify_file(motion.plate[0], progress)
    used = set(reserved)
    used.update(row["name"] for row in project.rows("SELECT name FROM assets"))
    targets = {"current": motion.target, "restore": {}, "remove": {}}
    entries = []
    schedules = {}
    for key, speed in options:
        if key not in targets:
            targets[key] = preset_path(key, motion.observed, index.timeline, recipe.start, recipe.stop, w, h)
            if key in APPROACH and centre_y != 50:
                offset = (centre_y - 50) * h / 100
                targets[key] = {n: replace(box, y=box.y + offset) for n, box in targets[key].items()}
        mode = key if key in ("restore", "remove") else "move"
        # Compile the choice to existing clocks so old queues, saved recipes
        # and plate alignment keep their exact rendering and replay semantics.
        together = tempo_scope == "clip"
        output_speed = str(rate(base.speed * rate(speed), "최종 저장 배속")) if together else recipe.speed
        variant = replace(motion, mode=mode, target=dict(targets[key]), projection=None,
                          tempo="1" if together else speed,
                          observed=dict(motion.observed), methods=dict(motion.methods))
        prefix = NAMES[key]
        if together:
            prefix += f" · 전체 {output_speed}×"
        elif mode == "move":
            prefix += f" · 물체 {speed}×"
        if key in APPROACH and centre_y != 50:
            prefix += f" · Y {centre_y:g}%"
        item = replace(recipe, motion=variant, speed=output_speed)
        if output_speed not in schedules:
            schedule = item.plan(index.timeline)
            _schedule(schedule, progress)
            schedules[output_speed] = schedule
        entries.append((_unique(prefix, name, used), item))

    # Use the same renderer as the queue. A retimed foreground can hit an
    # occlusion or a bad mask even if the frame visible in the editor is valid.
    for i, (output, item) in enumerate(entries, 1):
        phase = f"{i}/{len(entries)}  ·  {output[:40]}  ·  합성 확인"
        check_motion_output(project, asset, output, item, schedules[item.speed], geometry, progress, phase)
    return entries


def check_motion_output(project, asset, output, item, schedule, geometry, progress, phase):
    """Validate distinct source samples and visibility in the final output crop."""
    progress(phase, 0, len(schedule))
    frame = item.start
    in_view = item.motion.mode == "remove"
    try:
        with MotionRenderer(project, asset, item.motion, item.start, item.stop) as renderer:
            previous = None
            for j, sample in enumerate(schedule, 1):
                frame = sample.source
                if frame != previous:
                    renderer.frame(frame)
                    if not in_view:
                        in_view = target_in_view(renderer, frame, geometry, item.look.cover)
                    previous = frame
                progress(phase, j, len(schedule))
    except Cancelled:
        raise
    except Exception as exc:
        raise ValueError(f"{output} · 원본 {frame+1}번째 장에서 확인을 중단했습니다. {exc}") from exc
    if not in_view:
        raise ValueError(f"{output} · 모든 출력 장에서 목표 박스가 화면 밖이거나 보호 영역 또는 검은 가림에 가려집니다. "
                         "중심 Y, 목표 경로 또는 자르기 범위를 조정하세요.")
