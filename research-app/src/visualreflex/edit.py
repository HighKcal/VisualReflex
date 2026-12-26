"""Versioned editing recipes and object-layer rendering in display coordinates."""
from __future__ import annotations

from bisect import bisect_right
from contextlib import AbstractContextManager
from copy import copy
from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from math import isfinite

import cv2
import numpy as np

from .effects import Filter, Look
from .media import Index, Reader
from .motion import Box, BoxTrack, composite, interpolate
from .project import Project
from .projection import SphereProjection
from .registration import PlateFit, match_plate
from .timing import Timeline

# The export verification pass retains per-frame indices, checks and mapping.
MAX_OUTPUT_FRAMES = 1_000_000


def _record_fields(pairs):
    # Qt emits 12.0 for the same gain that a script may supply as 12.
    # Preserve fractional values and text (including exact rate expressions).
    return {k: int(v) if type(v) is float and v.is_integer() and abs(v) < 2**53 else v for k, v in pairs}


def rate(value, name="배속", maximum=64) -> Fraction:
    try:
        q = Fraction(str(value))
    except (ValueError, ZeroDivisionError, OverflowError):
        raise ValueError(f"{name}을 숫자 또는 분수로 입력하세요.") from None
    if not Fraction(1, 100) <= q <= maximum or q.denominator > 1_000_000:
        raise ValueError(f"{name} 범위는 0.01~{maximum}입니다. 분모는 100만 이하여야 합니다.")
    return q


@dataclass(frozen=True)
class Motion:
    mode: str
    observed: dict[int, Box]
    target: dict[int, Box]
    plate: tuple[str, int] | None = None
    shape: str = "ellipse"
    feather: float = 1.0
    padding: int = 2
    difference: int | None = None
    tempo: str = "1"
    polygon: tuple | None = None
    occluder: tuple[int, int, int, int] | None = None
    methods: dict[int, str] = field(default_factory=dict)
    projection: SphereProjection | None = None
    alignment: PlateFit | None = None

    def snapshot(self) -> Motion:
        """Own the mutable dictionaries. Boxes and scalar settings are immutable."""
        return replace(self, observed=copy(self.observed), target=copy(self.target), methods=copy(self.methods))

    def validate(self, timeline: Timeline, start: int, stop: int):
        self.prepare(timeline, start, stop)

    def prepare(self, timeline: Timeline, start: int, stop: int) -> PreparedMotion:
        timeline.check(start, stop)
        if self.mode not in ("move", "restore", "remove"):
            raise ValueError("알 수 없는 물체 편집 방식입니다.")
        if self.projection:
            if self.mode != "move" or self.target != self.projection.track(timeline, start, stop):
                raise ValueError("투영 가정과 목표 경로가 다릅니다. 가정값으로 다시 생성하세요.")

        def checked(name, track):
            if not track or min(track) > start or max(track) < stop - 1:
                raise ValueError(f"{name} 박스 키프레임으로 구간 양쪽 끝을 지정하세요.")
            boxes = BoxTrack(track, timeline.times)
            _ = boxes[start]  # Check the interval if the first sample is interpolated.
            return boxes

        observed = checked("원본", self.observed)
        target = checked("목표", self.target) if self.mode == "move" else None
        if self.shape not in ("ellipse", "rect", "rectangle", "polygon"):
            raise ValueError("알 수 없는 마스크 모양입니다.")
        if self.shape == "polygon" and (not self.polygon or len(self.polygon) < 3):
            raise ValueError("다각형 마스크 점이 세 개 이상 필요합니다.")
        if not isfinite(self.feather) or self.feather < 0 or self.padding < 0:
            raise ValueError("마스크 경계와 여백은 0 이상이어야 합니다.")
        if self.difference is not None and (not self.plate or not 0 <= self.difference <= 254):
            raise ValueError("차분 분리에는 빈 배경과 0~254의 기준이 필요합니다.")
        if self.plate and (len(self.plate) != 2 or type(self.plate[1]) is not int or self.plate[1] < 0):
            raise ValueError("잘못된 빈 배경 참조입니다.")
        if self.alignment is not None:
            fit = self.alignment
            if (not self.plate or not isinstance(fit, PlateFit) or fit.start != start
                    or len(fit.steps) != stop - start):
                raise ValueError("빈 배경과 정렬한 구간이 다릅니다. 배경 위치를 다시 맞추세요.")
            if self.difference is not None and fit.rejected:
                raise ValueError("주변 보간이 섞인 구간입니다. 차분을 끄거나 모든 장과 맞는 배경을 지정하세요.")
        tempo = rate(self.tempo, "물체 배속")
        return PreparedMotion(self, timeline, start, stop, observed, target, tempo)

    def indices(self, timeline: Timeline, start: int, stop: int, i: int):
        return self._indices(timeline, start, stop, i)

    def _indices(self, timeline, start, stop, i, prepared=None):
        if not start <= i < stop:
            raise ValueError("물체 편집 구간을 벗어났습니다.")
        orig = prepared.observed[i] if prepared else interpolate(self.observed, i, timeline.times)
        if self.mode == "remove":
            return None, orig, None
        if self.mode == "restore":
            return i, orig, orig
        t0 = timeline.times[start]
        t = t0 + (timeline.times[i] - t0) * (prepared.tempo if prepared else rate(self.tempo))
        if t >= timeline.boundary(stop):
            return None, orig, None
        n = bisect_right(timeline.times, t, start, stop) - 1
        if prepared:
            return n, orig, prepared.target[n]
        return n, orig, self.target[n] if n in self.target else interpolate(self.target, n, timeline.times)

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        if data.get("alignment") is not None:
            data["alignment"] = PlateFit.from_dict(data["alignment"])
        if data.get("projection") is not None:
            data["projection"] = SphereProjection(**data["projection"])
        for key in ("observed", "target"):
            data[key] = {int(n): Box(**b) for n, b in data[key].items()}
        data["methods"] = {int(n): m for n, m in data.get("methods", {}).items()}
        for key in ("plate", "occluder"):
            if data.get(key) is not None:
                data[key] = tuple(data[key])
        if data.get("polygon") is not None:
            data["polygon"] = tuple(tuple(p) for p in data["polygon"])
        return cls(**data)


@dataclass(slots=True)
class PreparedMotion:
    """Per-job lookups shared by compositing, correspondence and visibility checks."""
    motion: Motion
    timeline: Timeline
    start: int
    stop: int
    observed: BoxTrack
    target: BoxTrack | None
    tempo: Fraction
    _index: int | None = field(default=None, init=False)
    _last: tuple | None = field(default=None, init=False)

    def indices(self, i: int):
        # Never let True or 1.0 hit an integer entry. Only cache successful queries.
        if type(i) is not int or i != self._index:
            self._last = self.motion._indices(self.timeline, self.start, self.stop, i, self)
            self._index = i
        return self._last


class PreparedRenderer(AbstractContextManager):
    """Use the same validated source index and lookups as the output schedule."""

    def __init__(self, project: Project, asset: str, index: Index, prepared: PreparedMotion):
        self.t = index.timeline
        self.prepared = prepared
        self.motion = motion = prepared.motion
        self.start, self.stop = prepared.start, prepared.stop
        self.background = Reader(project.path(asset), index)
        self.foreground = Reader(project.path(asset), index)
        self.plate = None
        size = index.meta["width"], index.meta["height"]
        self.occluder = None
        if motion.occluder is not None:
            Look(cover=motion.occluder).resolve(*size)
            x, y, w, h = motion.occluder
            self.occluder = np.zeros(size[::-1], dtype=bool)
            self.occluder[y:y+h, x:x+w] = True
        if motion.plate is not None:
            a, i = motion.plate
            ref = index if a == asset else project.index(a)
            if size != (ref.meta["width"], ref.meta["height"]) or index.meta["sar"] != ref.meta["sar"]:
                raise ValueError("빈 배경과 원본의 표시 크기·픽셀 종횡비가 다릅니다.")
            with Reader(project.path(a), ref) as reader:
                self.plate = reader.frame(i)

    def frame(self, i, *, remove_only=False):
        m = self.motion
        j, original, target = self.prepared.indices(i)
        if remove_only:
            j = target = None
        rgb = self.background.frame(i)
        foreground = self.foreground.frame(j) if j is not None and j != i else None
        source = self.prepared.observed[j] if foreground is not None else None
        offsets = None
        if m.alignment:
            offsets = m.alignment.at(i), m.alignment.at(j if j is not None else i)
        return composite(rgb, original, target, foreground=foreground, source=source,
                         plate=self.plate, shape=m.shape, feather=m.feather, padding=m.padding,
                         polygon=m.polygon, occluder=self.occluder, difference=m.difference, offsets=offsets)

    def preview_deltas(self, source, ordinal, op: Filter, output):
        """Compare RGB controls on the same grid and noise realization. No identity inference."""
        target = self.prepared.indices(source)[2]
        clean = op(self.frame(source, remove_only=True), ordinal) if target else output
        before = op(self.background.frame(source), ordinal)
        return dict(removal_max_rgb_delta=int(cv2.norm(before, clean, cv2.NORM_INF)),
                    insertion_max_rgb_delta=int(cv2.norm(clean, output, cv2.NORM_INF)) if target else None)

    def close(self):
        self.background.close()
        self.foreground.close()

    def __exit__(self, *args):
        self.close()


class MotionRenderer(PreparedRenderer):
    def __init__(self, project: Project, asset: str, motion: Motion, start: int, stop: int):
        index = project.index(asset)
        super().__init__(project, asset, index, motion.prepare(index.timeline, start, stop))


def register_plate(project, asset, motion, start, stop, radius, progress):
    """Compute a candidate track without changing the editor or the project."""
    if not motion.plate:
        raise ValueError("먼저 빈 배경을 선택하세요.")
    clip = replace(motion, mode="remove", alignment=None, projection=None, difference=None)
    steps = []
    with MotionRenderer(project, asset, clip, start, stop) as view:
        for i in range(start, stop):
            progress("빈 배경 위치 비교", i - start, stop - start)
            steps.append(match_plate(view.background.frame(i), view.plate, view.prepared.observed[i],
                                     padding=clip.padding, protection=clip.occluder, radius=radius))
    progress("빈 배경 위치 확인", stop - start, stop - start)
    return PlateFit(start, radius, tuple(steps))


@dataclass(frozen=True)
class Recipe:
    start: int
    stop: int
    look: Look = Look()
    speed: str = "1"
    fps: str | None = None
    stride: int = 1
    motion: Motion | None = None

    @property
    def kind(self):
        if self.motion:
            return "composite"
        if rate(self.speed) != 1 or self.fps or self.stride != 1:
            return "retimed"
        return "view"

    def plan(self, t: Timeline):
        return self.prepare(t)[0]

    def prepare(self, t: Timeline):
        if type(self.start) is not int or type(self.stop) is not int:
            raise ValueError("구간 경계는 정수여야 합니다.")
        motion = self.motion.prepare(t, self.start, self.stop) if self.motion else None
        plan = t.plan(self.start, self.stop, speed=rate(self.speed), stride=self.stride,
                      fps=None if self.fps is None else rate(self.fps, "출력 FPS", 2000))
        if plan.__len__() > MAX_OUTPUT_FRAMES:
            raise ValueError("출력 한 편은 100만 장까지입니다. 구간을 나누거나 FPS·배속을 조정하세요.")
        return plan, motion

    @property
    def version(self):
        if not self.motion or not self.motion.alignment:
            return 1
        return 3 if self.motion.alignment.omitted else 2

    def to_dict(self):
        data = asdict(self, dict_factory=_record_fields)
        version = self.version
        if self.motion and version == 1:
            del data["motion"]["alignment"]
        elif version == 2:
            del data["motion"]["alignment"]["omitted"]
        data["version"] = version
        return data

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        version = data.pop("version", None)
        if type(version) is not int or version not in (1, 2, 3):
            raise ValueError("지원되지 않는 편집 설정 판본입니다.")
        data["look"] = Look.from_dict(data["look"])
        if data.get("motion") is not None:
            data["motion"] = Motion.from_dict(data["motion"])
        recipe = cls(**data)
        if recipe.version != version:
            raise ValueError("편집 설정 판본과 빈 배경 기록이 다릅니다.")
        return recipe
