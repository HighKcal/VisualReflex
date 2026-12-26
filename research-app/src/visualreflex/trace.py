"""Descriptive changes on the displayed pixel grid. No 3D or collision inference."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path

from .labels import Observation
from .media import EDIT_TAG, Index, quiet
from .project import new_output


@dataclass(frozen=True, slots=True)
class Measurement:
    values: tuple[float, ...]
    interval: Fraction | None = None
    rates: tuple[float, ...] = ()


def coordinates(obs: Observation | None, kind: str):
    if not obs or obs.visibility not in ("visible", "partial"):
        return ()
    if kind == "point":
        return obs.point or ()
    if obs.box:
        x, y, w, h = obs.box
        # Boxes use pixel edges. Express their centres in the same coordinate
        # system as point labels, with (0, 0) the centre of the first pixel.
        return x + (w - 1) / 2, y + (h - 1) / 2, w, h
    return ()


class Trace:
    """Read accepted observations only. Never bridge a gap or mix points and boxes."""

    def __init__(self, index: Index, info: dict, track: dict[int, Observation], start: int, stop: int):
        self.t, self.meta = index.timeline, index.meta
        self.t.check(start, stop)
        self.start, self.stop = start, stop
        self.track = {i: track[i] for i in sorted(track) if start <= i < stop}
        self.kinds = tuple(k for k in ("box", "point") if any(coordinates(o, k) for o in self.track.values()))
        recipe = json.loads(info["recipe"] or "{}")
        self.estimated = bool(recipe.get("estimated_time"))
        invalid = (recipe.get("physical_truth") == "invalid" or info["kind"] == "composite"
                   or (info["kind"] == "original" and self.meta.get("studio_tag") == EDIT_TAG))
        self.identity = dict(usage="observation_only", asset=info["id"], video_sha256=info["sha256"],
                             stream=self.meta["stream"], sar=self.meta["sar"], edit_kind=info["kind"],
                             physical_truth="invalid" if invalid else "not_assessed", start=start, stop=stop)

    def uncertain(self, i):
        return self.estimated or 0 in self.t.issues or i in self.t.issues

    def sample(self, i: int, kind: str) -> Measurement:
        if kind not in ("box", "point") or not self.start <= i < self.stop:
            raise ValueError("관측 종류와 구간을 확인하세요.")
        now, prev = self.track.get(i), self.track.get(i - 1)
        values = coordinates(now, kind)
        if (not values or now.visibility != "visible" or not prev or prev.visibility != "visible"
                or self.uncertain(i) or self.uncertain(i - 1)):
            return Measurement(values)
        before = coordinates(prev, kind)
        if not before:
            return Measurement(values)
        dt = self.t.times[i] - self.t.times[i - 1]
        return Measurement(values, dt, tuple((v - u) / float(dt) for v, u in zip(values, before, strict=True)))

    def record(self, i: int, kind: str):
        measurement = self.sample(i, kind)
        obs = self.track.get(i)
        row = dict(self.identity, ordinal=i, number=i + 1, pts=self.t.stamps[i].pts,
                   time_base=str(self.t.base), display_time_s=str(self.t.times[i]), estimated_time=self.uncertain(i),
                   visibility=obs.visibility if obs else "", method=obs.method if obs else "", coordinate=kind,
                   display_interval_s=measurement.interval)
        for j, field in enumerate(("x", "y", "width", "height")):
            row[f"{field}_px"] = measurement.values[j] if j < len(measurement.values) else None
            row[f"d{field}_px_per_display_s"] = measurement.rates[j] if j < len(measurement.rates) else None
        return row

    def save(self, path: Path, kind: str, progress=quiet):
        if kind not in self.kinds:
            raise ValueError("이 구간에 해당 위치 기록이 없습니다.")
        with new_output(path, encoding="utf-8-sig") as out:
            writer = csv.DictWriter(out, fieldnames=list(self.record(self.start, kind)))
            writer.writeheader()
            count = self.stop - self.start
            for i in range(self.start, self.stop):
                if (i - self.start) % 128 == 0:
                    progress("관측 분석 저장", i - self.start, count)
                writer.writerow(self.record(i, kind))
            out.flush()
            progress("관측 분석 저장", count, count)
        return path
