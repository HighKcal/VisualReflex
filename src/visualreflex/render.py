"""Reproducible RGB8 derivatives, verified before entering the project."""
from __future__ import annotations

import json
from contextlib import ExitStack
from dataclasses import replace
from fractions import Fraction
from math import lcm
from zlib import crc32

import av
import cv2
import numpy as np

from . import __version__
from .edit import PreparedRenderer, Recipe
from .effects import Filter
from .frames import extract as extract
from .media import EDIT_TAG, Progress, Reader, quiet, scan
from .project import Project, title
from .timing import Schedule

MAX_TIMESCALE = 2**31 - 1
# FFmpeg validates packet durations as signed deltas before writing MOV stts.
MAX_DURATION = 2**31 - 1


def _schedule(plan: Schedule, progress: Progress):
    if plan.fps is not None:
        # Every duration is 1/fps, so a single sample determines the timescale.
        return len(plan), plan.fps.numerator
    scale = 1
    count = 0
    longest = Fraction(0)
    for sample in plan:
        scale = lcm(scale, sample.duration.denominator)
        longest = max(longest, sample.duration)
        if count % 1024 == 0:
            progress("표시 시각 계산", count, 0)
        if scale > MAX_TIMESCALE:
            raise ValueError("MOV가 표시 간격을 정확히 담을 수 없습니다. 다른 배속이나 출력 FPS를 선택하세요.")
        count += 1
    # The final common scale also applies to earlier (potentially longer)
    # samples. A valid timescale does not guarantee that every delta fits.
    if longest * scale > MAX_DURATION:
        raise ValueError("출력 프레임 길이가 MOV 표현 범위를 벗어납니다. 다른 배속이나 출력 FPS를 선택하세요.")
    return count, scale


def _write(path, project, asset, index, recipe, progress):
    op = Filter(recipe.look, index.meta["width"], index.meta["height"])
    width, height = op.geometry.width, op.geometry.height
    schedule, positions = recipe.prepare(index.timeline)
    n, scale = _schedule(schedule, progress)
    base = Fraction(1, scale)
    t = index.timeline
    plan_rate = Fraction(n, 1) / (t.boundary(recipe.stop) - t.times[recipe.start])
    mappings, checks = [], []
    with ExitStack() as stack:
        if positions:
            reader = stack.enter_context(PreparedRenderer(project, asset, index, positions))
        else:
            reader = stack.enter_context(Reader(project.path(asset), index))
        out = stack.enter_context(av.open(str(path), mode="w", format="mov", options={
            "movie_timescale": str(scale), "video_track_timescale": str(scale),
        }))
        out.metadata["comment"] = EDIT_TAG
        rate = Fraction(recipe.fps) if recipe.fps else (plan_rate * Fraction(recipe.speed))
        stream = out.add_stream("png", rate=rate.limit_denominator(10000))
        ctx = stream.cctx
        ctx.width, ctx.height, ctx.pix_fmt = width, height, "rgb24"
        ctx.sample_aspect_ratio = Fraction(index.meta["sar"])
        ctx.time_base = stream.time_base = base
        ctx.thread_count = 1
        ctx.options = {"compression_level": "3"}
        out.start_encoding()
        if stream.time_base != base:
            raise ValueError("인코더가 출력 시간 단위를 바꿨습니다.")
        packet_index = 0

        def mux(packets):
            nonlocal packet_index
            for packet in packets:
                pts, duration, _ = checks[packet_index]
                if packet.pts != pts:
                    raise ValueError("인코더에서 출력 프레임 순서가 달라졌습니다.")
                packet.duration = duration
                out.mux(packet)
                packet_index += 1

        for i, s in enumerate(schedule):
            progress("파생 영상 생성", i + 1, n)
            rgb = op(reader.frame(s.source), i)
            fg = positions.indices(s.source)[0] if positions else None
            mappings.append([s.source, fg])
            pts, duration = int(s.time * scale), int(s.duration * scale)
            if duration <= 0 or duration > MAX_DURATION:
                raise ValueError("출력 프레임 길이가 MOV 표현 범위를 벗어납니다.")
            checks.append((pts, duration, crc32(rgb)))
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.time_base, frame.pts, frame.duration = base, pts, duration
            mux(stream.encode(frame))
        mux(stream.encode())
    return base, mappings, checks


def _inherited(project: Project, parents: list) -> dict:
    """Propagate restrictions across both the footage and background branches."""
    sources = list({a for a, *_ in parents})
    placeholders = ",".join("?" * len(sources))
    rows = project.rows(f"""
        WITH RECURSIVE family(id) AS (
            SELECT id FROM assets WHERE id IN ({placeholders})
            UNION SELECT p.parent FROM parents p JOIN family f ON p.child=f.id
        ) SELECT kind, recipe, json_extract(meta,'$.studio_tag') AS tag FROM assets JOIN family USING(id)
    """, sources)
    recipes = [json.loads(row["recipe"]) for row in rows if row["recipe"]]
    composite = any(row["kind"] == "composite" or (row["kind"] == "original" and row["tag"] == EDIT_TAG)
                    for row in rows)
    return {
        "invalid": composite or any(r["physical_truth"] == "invalid" for r in recipes),
        "future": composite or any(r["future_dependency"] for r in recipes),
        "estimated": any(r["estimated_time"] for r in recipes),
    }


def edit_provenance(project: Project, asset: str, index, recipe: Recipe):
    """Use the same parent intervals and evidence restrictions for estimates and publication."""
    parents = [(asset, "source", recipe.start, recipe.stop)]
    if recipe.motion and recipe.motion.plate:
        plate, n = recipe.motion.plate
        parents.append((plate, "plate", n, n + 1))
    inherited = _inherited(project, parents)
    estimated = inherited["estimated"]
    for key, _, _, stop in parents:
        timeline = index.timeline if key == asset else project.index(key).timeline
        estimated |= bool(timeline.issues or (timeline.estimated_tail and stop == len(timeline)))
    return parents, {
        "estimated_time": estimated,
        "physical_truth": "invalid" if recipe.motion or inherited["invalid"] else "source_evidence_only",
        "future_dependency": bool(recipe.motion or inherited["future"]),
    }


def render(project: Project, asset: str, name: str, recipe: Recipe, progress: Progress = quiet,
           *, compare_to: str | None = None) -> str:
    """Write a single derivative. Failure or cancellation leaves no catalog row."""
    name = title(name)
    if recipe.motion:
        # A callback can change the caller's dictionaries while we work. The
        # recorded recipe and the rendered pixels must describe the same keys.
        recipe = replace(recipe, motion=recipe.motion.snapshot())
    inputs = {}
    project.verify_file(asset, progress, file_stamps=inputs)
    index = project.index(asset)
    if recipe.motion and recipe.motion.plate and recipe.motion.plate[0] != asset:
        project.verify_file(recipe.motion.plate[0], progress, file_stamps=inputs)
    parents, restrictions = edit_provenance(project, asset, index, recipe)
    with project.temporary(".mov") as temp:
        base, mapping, expected = _write(temp, project, asset, index, recipe, progress)
        result = scan(temp, lambda _, i, count: progress("출력 재검사", i, count))
        if result.meta.get("studio_tag") != EDIT_TAG:
            raise ValueError("저장한 파일에 편집본 표식이 없습니다.")
        t = result.timeline
        if len(t) != len(expected) or t.issues:
            raise ValueError("재개봉한 영상의 프레임 수 또는 표시 시각이 잘못되었습니다.")
        if result.meta["sar"] != index.meta["sar"]:
            raise ValueError("파생 영상의 픽셀 종횡비가 바뀌었습니다.")
        for i, (pts, duration, check) in enumerate(expected):
            s = t.stamps[i]
            if (s.pts * t.base != pts * base or not s.duration or
                    s.duration * t.base != duration * base or check != result.signatures[i]):
                raise ValueError(f"재개봉한 영상의 {i + 1}번째 프레임이 계획과 다릅니다.")
        if compare_to is not None:
            reference = project.index(compare_to)
            if (reference.signatures != result.signatures or reference.timeline.times != t.times
                    or reference.timeline.end != t.end or reference.timeline.origin != t.origin
                    or any(reference.meta[k] != result.meta[k] for k in ("width", "height", "sar"))
                    or project.mapping(compare_to) != mapping):
                raise ValueError("기존 결과와 픽셀·시간·원본 대응이 다릅니다. 편집 환경과 설정을 확인하세요.")
        recipe_data = {
            "edit": recipe.to_dict(),
            "tool": {"studio": __version__, "av": av.__version__, "opencv": cv2.__version__,
                     "numpy": np.__version__, "ffmpeg": av.library_versions,
                     "opencv_optimized": cv2.useOptimized()},
            "format": "mov/png/rgb24", "duration": str(t.end), "audio": False,
            "parents": {role: project.asset(a)["sha256"] for a, role, _, _ in parents},
            **restrictions,
        }
        return project.publish(temp, name, result, kind=recipe.kind, inputs=inputs,
                               parents=parents, recipe=recipe_data, mapping=mapping, progress=progress)


def saved_edit(project: Project, asset: str) -> tuple[str, str, Recipe]:
    """Load the direct input and settings, without flattening a chain of edits."""
    info = project.asset(asset)
    if not info["recipe"]:
        raise ValueError("이 영상에는 저장된 편집 조건이 없습니다. E로 새 편집을 시작하세요.")
    saved = json.loads(info["recipe"])
    links = {r["role"]: r for r in project.parents(asset)}
    sources = {k: v["parent"] for k, v in links.items()}
    if "source" not in links or {k: project.asset(v)["sha256"] for k, v in sources.items()} != saved["parents"]:
        raise ValueError("편집 당시의 부모 파일이 아닙니다.")
    recipe = Recipe.from_dict(saved["edit"])
    expected = {"source": (sources["source"], recipe.start, recipe.stop)}
    if recipe.motion and recipe.motion.plate:
        plate, i = recipe.motion.plate
        expected["plate"] = (plate, i, i+1)
    if expected != {k: (v["parent"], v["start"], v["stop"]) for k, v in links.items()}:
        raise ValueError("저장된 조건과 부모 영상·구간이 다릅니다. 전체 무결성 검사를 실행하세요.")
    return sources["source"], info["name"], recipe


def reproduce(project: Project, asset: str, progress: Progress = quiet) -> str:
    source, name, recipe = saved_edit(project, asset)
    return render(project, source, f"{name[:295]} · 재현", recipe, progress, compare_to=asset)
