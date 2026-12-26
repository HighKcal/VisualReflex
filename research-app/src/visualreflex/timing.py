"""Display time arithmetic. Indices are zero based and slices are [start, stop).

Recorded timestamps never change. A separate, strictly increasing time axis is
used for preview and resampling. None of these values is a sensor clock.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from statistics import median_low
from typing import Iterable


@dataclass(frozen=True, slots=True)
class Stamp:
    pts: int | None
    duration: int | None = None
    key: bool = False


@dataclass(frozen=True, slots=True)
class Sample:
    source: int
    time: Fraction
    duration: Fraction


class Timeline:
    def __init__(
        self, stamps: Iterable[Stamp], base: Fraction, nominal: Fraction | None = None
    ):
        self.stamps = tuple(stamps)
        if not self.stamps or base <= 0:
            raise ValueError("읽을 수 있는 프레임 또는 시간 단위가 없습니다.")
        self.base = Fraction(base)
        self.nominal = nominal
        steps = [
            b.pts - a.pts
            for a, b in zip(self.stamps, self.stamps[1:])
            if a.pts is not None and b.pts is not None and b.pts > a.pts
        ]
        self.step = (
            median_low(steps) * self.base if steps else
            1 / Fraction(nominal) if nominal and nominal > 0 else
            next((s.duration * self.base for s in self.stamps if s.duration and s.duration > 0),
                 Fraction(1, 30))
        )
        self.issues: dict[int, str] = {}
        # Interpolate only gaps bounded by monotonic anchors. For leading and
        # trailing gaps use the local schedule and retain every original PTS.
        times: list[Fraction] = []
        last = None
        for i, stamp in enumerate(self.stamps):
            if stamp.pts is None:
                self.issues[i] = "PTS 누락"
                continue
            t = stamp.pts * self.base
            if last is not None and t <= last:
                self.issues[i] = "PTS 중복" if t == last else "PTS 역행"
                continue
            gap = i - len(times)
            if gap:
                period = self.step if last is None else (t - last) / (gap + 1)
                times.extend(t - period * j for j in range(gap, 0, -1))
            times.append(t)
            last = t
        while len(times) < len(self.stamps):
            if not times:
                times.append(Fraction(0))
            else:
                d = self.stamps[len(times) - 1].duration
                times.append(times[-1] + (d * self.base if d and d > 0 else self.step))
        self.origin = times[0]
        self.times = tuple(t - self.origin for t in times)
        tail = self.stamps[-1].duration
        self.estimated_tail = not tail or tail <= 0
        self.end = self.times[-1] + (self.step if self.estimated_tail else tail * self.base)
        self.variable = len(set(steps)) > 1

    def __len__(self) -> int:
        return len(self.stamps)

    def boundary(self, i: int) -> Fraction:
        if not 0 <= i <= len(self):
            raise IndexError(i)
        return self.end if i == len(self) else self.times[i]

    def estimated(self, i: int) -> bool:
        """Whether either endpoint of this display interval used inferred timing."""
        return 0 in self.issues or i in self.issues or self._inferred_end(i)

    def _inferred_end(self, i: int) -> bool:
        return i + 1 in self.issues or (i + 1 == len(self) and self.estimated_tail)

    def estimate_note(self, i: int, *, inherited=False, interval=True) -> str:
        """Separate a repaired timestamp, an inferred duration and an edit dependency."""
        notes = ["상위 시각 추정"] if inherited else []
        if i in self.issues:
            notes.append(self.issues[i] + " · 표시 시각 추정")
        elif 0 in self.issues:
            notes.append("표시 기준점 추정")
        if interval and self._inferred_end(i):
            notes.append("길이 추정")
        return " · ".join(notes)

    def stamp_text(self, i: int, *, inherited=False, interval=True) -> str:
        pts = self.stamps[i].pts
        raw = f"PTS {pts} × {self.base}초" if pts is not None else f"1틱 = {self.base}초"
        note = self.estimate_note(i, inherited=inherited, interval=interval)
        return raw + (" · " + note if note else "")

    def check(self, start: int, stop: int) -> None:
        if not 0 <= start < stop <= len(self):
            raise ValueError(f"잘못된 프레임 구간 [{start}, {stop}) / {len(self)}")

    def at(self, time: Fraction) -> int | None:
        """The displayed frame at time, never clamp a missing second view."""
        if not 0 <= time < self.end:
            return None
        return bisect_right(self.times, time) - 1

    def plan(
        self,
        start: int,
        stop: int,
        *,
        speed: Fraction = Fraction(1),
        fps: Fraction | None = None,
        stride: int = 1,
    ) -> Schedule:
        """Keep timestamps or sample on a fixed grid using causal hold.

        Stride drops frames without shortening the clip. The last CFR sample
        occupies one whole period, so padding is always less than one period.
        """
        self.check(start, stop)
        speed = Fraction(speed)
        if speed <= 0 or (fps is not None and fps <= 0) or type(stride) is not int or stride < 1:
            raise ValueError("배속, 출력 FPS, 표본 간격은 양수여야 합니다.")
        return Schedule(self, start, stop, speed, Fraction(fps) if fps else None, stride)


@dataclass(frozen=True, slots=True)
class Schedule:
    """Constant memory for both preview seeking and sequential output."""
    timeline: Timeline
    start: int
    stop: int
    speed: Fraction
    fps: Fraction | None
    stride: int

    def __len__(self):
        if self.fps is None:
            return (self.stop - self.start + self.stride - 1) // self.stride
        duration = self.timeline.boundary(self.stop) - self.timeline.times[self.start]
        return ceil(duration * self.fps / self.speed)

    def __getitem__(self, j: int) -> Sample:
        if not 0 <= j < len(self):
            raise IndexError(j)
        t = self.timeline
        t0 = t.times[self.start]
        if self.fps is None:
            i = self.start + j * self.stride
            stop = t.boundary(min(self.stop, i + self.stride))
            return Sample(i, (t.times[i] - t0) / self.speed, (stop - t.times[i]) / self.speed)
        dt = 1 / self.fps
        i = bisect_right(t.times, t0 + j * dt * self.speed, self.start, self.stop) - 1
        return Sample(i - (i - self.start) % self.stride, j * dt, dt)

    def nearest_output(self, source: int) -> int:
        if not self.start <= source < self.stop:
            raise IndexError(source)
        if self.fps is None:
            return (source - self.start) // self.stride
        dt = self.timeline.times[source] - self.timeline.times[self.start]
        return min(len(self) - 1, ceil(dt * self.fps / self.speed))


@dataclass(frozen=True, slots=True)
class Sync:
    """Map elapsed time in view A to elapsed time in view B."""
    scale: Fraction = Fraction(1)
    offset: Fraction = Fraction(0)

    def __call__(self, t: Fraction) -> Fraction:
        return self.scale * t + self.offset

    def displayed(self, left: Timeline, right: Timeline, ordinal: int) -> int | None:
        """Reference ordinal shown with this primary frame, without clamping."""
        return right.at(self(left.times[ordinal]))

    @classmethod
    def fit(cls, pairs: Iterable[tuple[Fraction, Fraction]]) -> Sync:
        anchors = sorted(pairs)
        if not anchors:
            return cls()
        if len(anchors) == 1:
            a, b = anchors[0]
            return cls(offset=b - a)
        if any(x2 <= x or y2 <= y for (x, y), (x2, y2) in zip(anchors, anchors[1:])):
            raise ValueError("두 영상에서 기준점의 시간 순서가 같아야 합니다.")
        n = len(anchors)
        ax = sum((x for x, _ in anchors), Fraction()) / n
        by = sum((y for _, y in anchors), Fraction()) / n
        slope = sum((x - ax) * (y - by) for x, y in anchors) / sum(
            (x - ax) ** 2 for x, _ in anchors
        )
        return cls(slope, by - slope * ax)


def clock(seconds: Fraction) -> str:
    ms = round(seconds * 1000)
    hours, rest = divmod(abs(ms), 3600000)
    minutes, rest = divmod(rest, 60000)
    return f"{'-' if ms < 0 else ''}{hours:02}:{minutes:02}:{rest // 1000:02}.{rest % 1000:03}"
