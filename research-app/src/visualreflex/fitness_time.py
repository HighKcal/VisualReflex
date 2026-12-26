"""Post-hoc, per-camera timing evidence. Never used as an algorithm input."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import pairwise


PAIR_STATUS = {
    "overlap": "모든 대응 장의 측정 범위가 겹칩니다. 허용 오차 미지정으로 동시성은 보장하지 않습니다.",
    "within_limit": "모든 대응 장의 촬영 시각 차이 상한이 규약 이내입니다.",
    "mismatch": "대응 장 또는 접촉·위험 기준의 촬영 시각이 맞지 않아 물리 판정을 보류합니다.",
    "uncertain": "측정 불확실성을 포함하면 규약의 시각 차이 한도를 보장할 수 없어 물리 판정을 보류합니다.",
    "unverified": "같은 시계·노출 기준의 대응 장별 측정이 부족해 물리 판정을 보류합니다.",
}


def clock_issue(primary, reference):
    if not primary or not reference:
        return "no_clock"
    if primary["clock_id"] != reference["clock_id"]:
        return "clock_id"
    if primary["reference"] != reference["reference"]:
        return "exposure"
    return None


def bounds(clock, start, stop):
    first, last = clock["rows"][start], clock["rows"][stop - 1]
    if first[2] == last[2] == "measured":
        return [first[3], last[4]]
    return None


def common_span(ranges):
    """Return the exact half-open intersection, preserving integer ns."""
    spans = iter(ranges)
    start, stop = next(spans)
    for lo, hi in spans:
        start, stop = max(start, lo), min(stop, hi)
    return (start, stop) if start < stop else None


def critical_spans(left, right, sync, clock, second, answer):
    """Compare event evidence on common clocks, including interframe events."""
    critical = {}
    for field in ("contact", "anchor"):
        if span := answer.get(field):
            a, b = span
            u = sync.displayed(left, right, a)
            v = sync.displayed(left, right, b - 1) + 1
            primary, reference = bounds(clock, a, b), bounds(second, u, v)
            item = critical[field] = dict(primary=[a, b], reference=[u, v], primary_ns=primary,
                                          reference_ns=reference, overlap=None, flagged_pairs=0)
            if field == "anchor" and answer.get("anchor_ns"):
                item["anchor_ns"] = answer["anchor_ns"]
            if primary and reference:
                ranges = [primary, reference]
                if "anchor_ns" in item:
                    ranges.append(item["anchor_ns"])
                # A pair tolerance does not expand a measured event interval.
                item["overlap"] = common_span(ranges) is not None
    return critical


def reference_time(left, right, sync, clock, second, case, answer):
    """Check the displayed pairs, not the fit anchors or matching ordinals.

    Half-open measured intervals give open extrema for reference - primary.
    Without a declared limit we test compatibility only. With a limit we
    require the entire possible difference to be within it.
    """
    start, stop = case["start"], case["stop"]
    limit = case["protocol"].get("max_pair_skew_ns")
    issue = clock_issue(clock, second)
    result = dict(status="unverified", usable=False, clock_issue=issue, max_pair_skew_ns=limit,
                  pairs=stop - start, measured_pairs=0, max_abs_delta_ns=None, worst_pair=None,
                  issues={}, examples=[], critical={})
    if issue:
        return result
    # Never select examples from a hidden annotation or another reader's answer.
    critical = result["critical"] = critical_spans(left, right, sync, clock, second, answer or {})
    bound = limit if limit is not None else 0
    counts = Counter()
    for i in range(start, stop):
        j = sync.displayed(left, right, i)
        a, b = clock["rows"][i], second["rows"][j]
        delta = problem = None
        if a[2] == b[2] == "measured":
            result["measured_pairs"] += 1
            delta = difference(b[3:5], a[3:5])
            upper = max(-delta[0], delta[1])
            if result["max_abs_delta_ns"] is None or upper > result["max_abs_delta_ns"]:
                result.update(max_abs_delta_ns=upper, worst_pair=[i, j])
            if delta[0] >= bound or delta[1] <= -bound:
                problem = "mismatch"
            elif limit is not None and upper > limit:
                problem = "uncertain"
        else:
            problem = "missing" if "missing" in (a[2], b[2]) else "unknown"
        if problem:
            counts[problem] += 1
            for item in critical.values():
                if item["primary"][0] <= i < item["primary"][1]:
                    item["flagged_pairs"] += 1
            if len(result["examples"]) < 3:
                result["examples"].append(dict(primary=i, reference=j, issue=problem, delta_ns=delta,
                                               primary_status=a[2], reference_status=b[2],
                                               primary_ns=a[3:5], reference_ns=b[3:5]))
    result["issues"] = dict(counts)
    if counts["mismatch"] or any(item["overlap"] is False for item in critical.values()):
        result["status"] = "mismatch"
    elif counts["missing"] or counts["unknown"]:
        result["status"] = "unverified"
    elif counts["uncertain"]:
        result["status"] = "uncertain"
    else:
        result.update(status="overlap" if limit is None else "within_limit", usable=True)
    return result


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


ORDER_WARNING = "같은 촬영·카메라의 순번과 공통 시계의 장별 측정 순서가 다릅니다."


def clock_order(rows, clocks, windows=None):
    """Find *all* files with a reversed lower or upper bound on disjoint spans.

    Sweep in both directions so an intervening reset cannot hide a conflict.
    Keep one witness per side and asset, not the quadratic set of pairs.
    """
    edges = []
    for start, stop, asset in rows:
        if not (clock := clocks.get(asset)):
            continue
        basis = clock["clock_id"], clock["reference"]
        samples = clock["rows"]
        spans = [(0, stop - start)]
        if windows:
            spans.extend(windows[asset])
        for lo, hi in spans:
            first = next((samples[i] for i in range(lo, hi) if samples[i][2] == "measured"), None)
            if first is None:
                continue
            last = next(samples[i] for i in range(hi-1, lo-1, -1) if samples[i][2] == "measured")
            # The end of [i, j) must be processed before another start at j.
            edges.append((start + lo, True, asset, basis, first[3], first[4]))
            edges.append((start + hi, False, asset, basis, last[3], last[4]))

    edges.sort()
    found = defaultdict(dict)
    for reverse, field in ((False, "clock_reversal_from"), (True, "clock_reversal_to")):
        extreme = {}
        for _, opening, asset, basis, lower, upper in reversed(edges) if reverse else edges:
            for side, value in enumerate((lower, upper)):
                bound = -value if reverse else value
                old = extreme.get((basis, side))
                if opening == reverse:
                    if old is None or bound > old[0]:
                        extreme[basis, side] = bound, asset
                elif old and bound <= old[0]:
                    found[asset][field] = old[1]
    return dict(found)


def segments(rows, clocks):
    """Describe relationships per original camera without quadratic pair enumeration.

    Compare each start to the farthest covered endpoint of the earlier excerpts.
    A missing original offset is not a new independent recording.
    """
    end, last = None, None
    rows = sorted(rows)
    conflicts = clock_order(rows, clocks)
    for start, stop, asset in rows:
        relation = "first"
        if end is not None:
            relation = "overlap" if start < end else "adjacent" if start == end else "gap"
        part = dict(asset=asset, previous=last, source_start=start, source_stop=stop,
                    relation=relation, gap_frames=None if end is None else start - end)
        part.update(conflicts.get(asset, {}))
        yield part
        if end is None or stop > end:
            end, last = stop, asset
