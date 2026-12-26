"""Post-hoc, per-camera timing evidence. Never used as an algorithm input."""
from __future__ import annotations

from collections import Counter
from itertools import pairwise


def clock_report(index, clock):
    timeline = index.timeline
    lo = hi = None
    previous = None
    for stamp in timeline.stamps:
        if stamp.pts is not None and previous is not None and stamp.pts > previous:
            step = stamp.pts - previous
            lo = step if lo is None else min(step, lo)
            hi = step if hi is None else max(step, hi)
        previous = stamp.pts
    stamps = clock["rows"] if clock else []
    measured = Counter(r[2] for r in stamps)
    return dict(frames=len(timeline), pts_issues=len(timeline.issues), variable_pts=timeline.variable,
                min_step_ticks=lo, max_step_ticks=hi,
                time_base_s=str(timeline.base), estimated_tail=timeline.estimated_tail,
                b_frames=index.meta.get("b_frames"), empty_packets=len(index.meta.get("empty_packets", [])),
                reported_frames=index.meta.get("reported_frames") or None,
                clock_id=clock["clock_id"] if clock else None,
                measured=measured["measured"], missing=measured["missing"],
                unknown=measured["unknown"] if clock else len(timeline),
                overlapping_bounds=sum(a[2] == b[2] == "measured" and a[4] > b[3] for a, b in pairwise(stamps)),
                max_step_upper_ns=max((b[4] - a[3] for a, b in pairwise(stamps)
                                       if a[2] == b[2] == "measured"), default=None))


def difference(later, earlier):
    """Conservative bounds on later - earlier. Signed integer ns, never point estimates."""
    return [later[0] - earlier[1], later[1] - earlier[0]]


def measured_span(clock, start, stop):
    """Duration bounded by observed instants only; do not join gaps or infer a tail."""
    if not clock or stop - start < 2:
        return None
    rows = clock["rows"]
    if any(rows[i][2] != "measured" for i in range(start, stop)):
        return None
    lo, hi = difference(rows[stop-1][3:5], rows[start][3:5])
    return [max(0, lo), hi]


def context(timeline, clock, review):
    """Available context around a reference in the complete original, not alarm latency."""
    answer = review["decision"]
    anchor = answer["anchor"]
    if not anchor:
        return None
    a, b = anchor
    stamps = timeline.stamps
    # PTS describes presentation, even when every timestamp is valid.
    display = None
    if not timeline.issues:
        display = dict(before_s=str((stamps[a].pts - stamps[0].pts) * timeline.base),
                       after_s=str((stamps[-1].pts - stamps[b-1].pts) * timeline.base))
    start, end = review["start"], review["stop"]
    report = dict(anchor=anchor, kind=answer["anchor_kind"], first_seen=answer["first_seen"],
                  before_frames=a, after_frames=len(stamps)-b, pre_event_frames=start,
                  post_event_frames=len(stamps)-end, display=display, capture=None)
    span = answer["anchor_ns"]
    if not span or not measured_span(clock, 0, len(stamps)):
        return report
    samples = clock["rows"]
    first = answer["first_seen"]
    report["capture"] = dict(
        clock_id=clock["clock_id"], anchor_ns=span,
        before_ns=difference(span, samples[0][3:5]), after_ns=difference(samples[-1][3:5], span),
        observable_ns=difference(span, samples[first][3:5]) if first is not None else None)
    return report


def segments(rows, clocks):
    """Describe relationships per original camera without quadratic pair enumeration.

    Compare each start to the farthest covered endpoint of the earlier excerpts.
    A missing original offset is not a new independent recording.
    """
    end, last = None, None
    measured = {}
    for start, stop, asset in sorted(rows):
        relation = "first"
        if end is not None:
            relation = "overlap" if start < end else "adjacent" if start == end else "gap"
        part = dict(asset=asset, previous=last, source_start=start, source_stop=stop,
                    relation=relation, gap_frames=None if end is None else start - end)
        clock = clocks.get(asset)
        if clock:
            key = clock["clock_id"], clock["reference"]
            stamps = clock["rows"]
            first = next((r for r in stamps if r[2] == "measured"), None)
            if first is None:
                # Leave malformed tables to validate_capture's diagnostic.
                yield part
                continue
            final = next(r for r in reversed(stamps) if r[2] == "measured")
            old = measured.get(key)
            if old and start >= old[0] and (first[3] <= old[1][3] or first[4] <= old[1][4]):
                part["clock_reversal_from"] = old[2]
            if old is None or stop > old[0]:
                measured[key] = stop, final, asset
        yield part
        if end is None or stop > end:
            end, last = stop, asset
