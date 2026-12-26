"""Descriptive counts for a preview or a frozen selection, without moving any inputs."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import json
from pathlib import Path

from .dataset import Plan, Policy, digest, frame_ranges
from .labels import Label, identity
from .media import quiet
from .project import new_output
from .split import SPLITS


# Stable CSV keys. One event may have multiple subjects, targets, or views.
METRICS = (
    ("groups", "출처 묶음", "group"), ("events", "사건 ID", "event"),
    ("assets", "입력 영상", "video"), ("labels", "승인 주석", "label"),
    ("frames", "입력 프레임", "frame"), ("box_frames", "박스가 있는 장", "frame"),
    ("boxes", "COCO 객체 박스", "box"),
    ("hit", "접촉", "label"), ("clear", "비접촉", "label"), ("outcome_unknown", "접촉 판단 불가", "label"),
    ("danger", "위험", "label"), ("safe", "비위험", "label"), ("risk_unknown", "위험 판단 불가", "label"),
    ("hit_events", "접촉 기록이 있는 사건", "event"), ("clear_events", "비접촉 기록이 있는 사건", "event"),
    ("danger_events", "위험 기록이 있는 사건", "event"), ("safe_events", "비위험 기록이 있는 사건", "event"),
    ("recordings", "실사 원본", "video"), ("simulations", "모의 원본", "video"),
    ("views", "파생 영상", "video"), ("invalid", "물체 합성과 후손", "video"),
    ("future", "미래 장에 의존한 편집", "video"),
)


@dataclass(frozen=True)
class Distribution:
    version: str | None
    stamp: str
    policy: Policy
    counts: dict[str, dict[str, int]]
    blocked: bool

    def values(self, metric):
        parts = [self.counts[s][metric] for s in SPLITS]
        return (*parts, sum(parts))

    def save(self, path: Path):
        # No video names, event identifiers or user-supplied free text.
        with new_output(path, encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(["scope", "version", "sha256", "task", "metric", "unit", *SPLITS, "total"])
            scope = "frozen" if self.version else "preview"
            if self.blocked:
                scope = "blocked_preview"
            for key, _, unit in METRICS:
                writer.writerow([scope, self.version or "", self.stamp, self.policy.task, key, unit,
                                 *self.values(key)])


def distribution(selection: Plan | dict, progress=quiet) -> Distribution:
    """Aggregate only included observations. Never recalculate a historical selection."""
    by_asset = defaultdict(list)
    if isinstance(selection, Plan):
        version, stamp = None, selection.stamp
        assets, assignment, policy = selection.assets, selection.assignment, selection.policy
        counts = selection.counts()
        blocked = bool(selection.issues)
        for key in selection.included:
            r = selection.revisions[key]
            by_asset[r.asset].append(r.label)
    else:
        version, stamp = selection["id"], digest(selection)
        assignment, policy = selection["assignment"], Policy.from_dict(selection["policy"])
        counts, blocked = selection["counts"], False
        tables = selection["tables"]
        assets = {a["id"]: a for a in tables["assets"]}
        owners = {a["id"]: a["asset"] for a in tables["annotations"]}
        latest = {r["annotation"]: r["data"] for r in tables["revisions"]}
        for key in selection["included"]:
            by_asset[owners[key]].append(latest[key])
    if policy.task == "stream":
        for asset in selection.inputs if isinstance(selection, Plan) else selection["stream_inputs"]:
            by_asset.setdefault(asset, [])
    parts = {s: Counter(counts[s]) for s in SPLITS}
    events = {s: defaultdict(set) for s in SPLITS}
    for j, (a, labels) in enumerate(by_asset.items()):
        progress("분할별 자료 집계", j, len(by_asset))
        split = assignment[a]
        row = parts[split]
        info = assets[a]
        if info["kind"] == "original":
            row["simulations"] += int(info["origin"] == "simulation")
        else:
            edit = info["recipe"]
            if isinstance(edit, str):
                edit = json.loads(edit)
            row["invalid"] += int(edit["physical_truth"] == "invalid")
            row["future"] += int(edit["future_dependency"])
        spans, boxes, frames = [], set(), set()
        for item in labels:
            label = item if isinstance(item, Label) else Label.from_dict(item)
            spans.append((a, label.start, label.stop))
            event, subject = identity(label.event), identity(label.subject)
            for field, key in (("outcome", label.outcome), ("risk", label.risk)):
                row[key if key != "unknown" else field + "_unknown"] += 1
                if key != "unknown":
                    events[split][key].add(event)
            # Match COCO's identity within an asset. Multiple target labels
            # must not create duplicate training examples for one object.
            for i, obs in label.track.items():
                if obs.box:
                    boxes.add((i, event, subject))
                    frames.add(i)
        row["frames"] += (info["frames"] if policy.task == "stream" else
                          sum(stop - start for _, start, stop in frame_ranges(spans)))
        row["box_frames"] += len(frames)
        row["boxes"] += len(boxes)
    for s in SPLITS:
        for key, ids in events[s].items():
            parts[s][key + "_events"] = len(ids)
    progress("분할별 자료 집계", len(by_asset), len(by_asset))
    kept = {s: {key: parts[s][key] for key, _, _ in METRICS} for s in SPLITS}
    return Distribution(version, stamp, policy, kept, blocked)
