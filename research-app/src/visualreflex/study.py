"""Supplementary investigation of original footage. Separate from Studio approvals."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
import json

from . import fitness_time as timing
from .capture import validate_capture
from .dataset import digest, read_snapshot, snapshot_inputs
from .labels import _Context, _current, identity
from .media import EDIT_TAG, Index, check_files, quiet
from .project import Conflict, unpack
from .timing import Sync
from .study_log import (Ledger, actor_key, answers_match, direction_claim, known_direction, load, participant,
                        require, validate_answer, validate_evidence, validate_protocol, validate_source)


def register_source(project, asset, actor, source, *, previous=None):
    """One source card per acquired segment. Old shooting links are retained."""
    validate_source(source)
    with project.db(True) as db:
        inventory = load(db)
        item = db.execute("SELECT * FROM assets WHERE id=?", (asset,)).fetchone()
        require(item and item["kind"] == "original" and item["origin"] in ("recording", "simulation")
                and json.loads(item["meta"]).get("studio_tag") != EDIT_TAG, "출처가 명시된 원본을 지정하세요.")
        old = inventory.sources.get(asset)
        if (old and old["id"]) != previous:
            raise Conflict("촬영 정보가 바뀌었습니다. 현재 기록 ID를 --previous로 지정하세요.")
        require(not old or old["data"]["source"] != source, "변경된 촬영 정보가 없습니다.")
        return inventory.append(db, asset, "source", actor, dict(source=source, replaces=previous))


def camera(source):
    """Recording-scoped view. A second file alone does not imply a second camera."""
    return identity(source["recording"]), identity(source["camera"])


def _coverage(db, snapshot, assets, align, needed, clocks):
    """Validate evidence against raw PTS once, retaining only paired timelines."""
    if not needed and not clocks:
        return {}, {}
    samples = {r["asset"]: r["samples"] for r in snapshot["tables"]["frame_index"]} if snapshot else {}
    paired = {asset for pair in needed if align.get(pair) for asset in pair}
    times, invalid = {}, {}
    for key in paired | clocks.keys():
        meta = assets[key]["meta"]
        if snapshot:
            raw = samples[key]
        else:
            meta = json.loads(meta)
            raw = unpack(db.execute("SELECT samples FROM frame_index WHERE asset=?", (key,)).fetchone()[0])
        index = Index.restore(meta, raw)
        try:
            validate_capture(assets[key], index, clocks.get(key))
        except ValueError as exc:
            invalid[key] = str(exc)
        if key in paired:
            times[key] = index.timeline

    coverage = {}
    for key in needed:
        if anchors := align.get(key):
            left, right = (times[k] for k in key)
            sync = Sync.fit((left.times[i], right.times[j]) for i, j in anchors)
            coverage[key] = (bisect_left(left.times, -sync.offset / sync.scale),
                             bisect_left(left.times, (right.end - sync.offset) / sync.scale), left, right, sync)
    return coverage, invalid


def _original_span(assets, source, mapping, asset, start, stop):
    """Cover a marked edit's possible original time. Never project through a composite."""
    seen = set()
    while assets[asset]["kind"] != "original":
        if assets[asset]["kind"] == "composite":
            return None
        require(asset not in seen and asset in source, "주석을 연결할 원본 계보가 없거나 순환합니다.")
        seen.add(asset)
        sequence = mapping(asset)
        # Every supported edit samples its source in nondecreasing order.
        # Cover intervening skips conservatively, without labelling them.
        start, stop = sequence[start][0], sequence[stop - 1][0] + 1
        asset = source[asset]
    return asset, start, stop


class View:
    """Use the same adjudication and drift rules for live work and a frozen release."""

    def __init__(self, db=None, *, snapshot=None, preparing=None, stream_inputs=()):
        self.actors = defaultdict(set)
        self._order_inputs = snapshot.get("stream_inputs", ()) if snapshot is not None else stream_inputs
        if snapshot is not None:
            tables = snapshot["tables"]
            self.log = Ledger(snapshot.get("study", []))
            self.assets = {a["id"]: a for a in tables["assets"]}
            self.clocks = snapshot["capture"]
            self.align = {(r["left_asset"], r["right_asset"]): r["pairs"] for r in tables["alignments"]}
            source = {r["child"]: r["parent"] for r in tables["parents"] if r["role"] == "source"}
            mapping = {r["asset"]: r["mapping"] for r in tables["frame_index"]}.__getitem__
            owners = {r["id"]: r["asset"] for r in tables["annotations"]}
            self.latest = {}
            for r in tables["revisions"]:
                key = r["annotation"]
                self.actors[key].add(participant(r["actor"]))
                self.latest[key] = dict(r, asset=owners[key], stale=False)
        else:
            self.log = load(db)
            self.assets = {r["id"]: dict(r) for r in db.execute("SELECT * FROM assets")}
            self.clocks = {a: json.loads(v) for a, v in db.execute(
                "SELECT asset,value FROM work WHERE key='capture' AND value!='null'")}
            ctx = _Context(db)
            self.align = ctx.alignments
            source, mapping = ctx.source, ctx.mapping
            self.latest = {k: dict(asset=r.asset, rev=r.rev, state=r.state, data=r.label.to_dict(), stale=r.stale)
                           for k, r in _current(db, ctx).items()}
            for key, actor in db.execute("SELECT annotation,actor FROM revisions"):
                self.actors[key].add(participant(actor))
        pairs = {(r["asset"], r["data"]["evidence"]["reference"]) for r in self.log.active.values()
                 if r["data"]["evidence"]["reference"]}
        if preparing and preparing[1]:
            pairs.add(preparing)
        self.recordings = defaultdict(list)
        for asset in self.log.sources:
            scope = camera(self.log.source(asset))
            self.recordings[scope[0]].append(asset)
        # An ordinary window also relies on the clocks of other cameras in
        # its recording, even without an explicit multiview evidence link.
        active = {r["asset"] for r in self.log.active.values()}
        if preparing:
            active.add(preparing[0])
        used = {k for group in self.recordings.values() if not active.isdisjoint(group) for k in group}
        used.update(ref for _, ref in pairs)
        clocks = {k: self.clocks[k] for k in used & self.clocks.keys()}
        self.coverage, self.bad_clocks = _coverage(db, snapshot, self.assets, self.align, pairs, clocks)
        self._checked_clocks = clocks.keys() - self.bad_clocks.keys()
        self.marked = defaultdict(list)
        self.labels = defaultdict(list)
        self.transferred = defaultdict(list)
        for key, r in self.latest.items():
            self.labels[r["asset"]].append(key)
            if r["state"] != "withdrawn":
                span = _original_span(self.assets, source, mapping, r["asset"], r["data"]["start"], r["data"]["stop"])
                if span:
                    root, start, stop = span
                    self.marked[root].append((start, stop))
                    if root != r["asset"]:
                        self.transferred[root].append((key, start, stop))
        self._checked_head = None
        self._order_head = None
        self._flag_head = None
        self._flags = {}

    def requests(self, asset):
        return [self.log.active[key] for key in sorted(self.log.by_asset[asset])]

    def ordinary_alerts(self, asset):
        """Only human observations can challenge another view's quiet interval.

        While disputed, preserve either reader's concern. Once adjudicated,
        use the third reading. This never creates an event or a danger label.
        """
        if self._flag_head != self.log.head:
            self._flags = defaultdict(dict)
            for key, row in self.log.active.items():
                case = row["data"]
                if case["label"]:
                    continue
                votes = self.log.readings[key]
                for vote in votes[-1:] if len(votes) == 3 else votes:
                    answer = vote["data"]["answer"]
                    if answer["outcome"] == "hit" or answer["risk"] == "danger" or answer["passage"] == "near":
                        self._flags[row["asset"]][key] = (case["start"], case["stop"])
            self._flag_head = self.log.head
        return self._flags.get(asset, {})

    def child_only(self, asset, included):
        """Find events marked in an edit but not covered by a selected original annotation."""
        if not self.transferred[asset]:
            return

        def subject(data):
            return tuple(identity(data[k]) for k in ("event", "subject", "target"))

        originals = defaultdict(list)
        for label in self.labels[asset]:
            if label in included:
                data = self.latest[label]["data"]
                originals[subject(data)].append((data["start"], data["stop"]))
        for label, start, stop in self.transferred[asset]:
            spans = originals[subject(self.latest[label]["data"])]
            if not any(i <= start and stop <= j for i, j in spans):
                yield label

    def _source(self, asset):
        info = self.assets[asset]
        require(asset in self.log.sources, "촬영 정보를 먼저 등록하세요. study source")
        if asset in self.bad_clocks:
            raise ValueError(f"촬영 기록 오류 · {self.bad_clocks[asset]}")
        require(info["kind"] == "original" and not info["archived"]
                and info["origin"] in ("simulation", "recording"), "보관되지 않은 실사 또는 모의 원본이 필요합니다.")
        return dict(card=self.log.sources[asset]["id"], clock=(self.clocks.get(asset) or {}).get("sha256"),
                    **{k: info[k] for k in ("id", "sha256", "origin", "role", "session", "frames", "rights")})

    def binding(self, asset, case):
        """Bind evidence to both source clocks, synchronization, review revision and source cards."""
        primary = self._source(asset)
        require(primary["role"] == "input", "주 시점은 입력용 원본이어야 합니다.")
        lo, hi, label = case["start"], case["stop"], case["label"]
        require(type(lo) is int and type(hi) is int and 0 <= lo < hi <= primary["frames"],
                "의뢰 구간을 원본 순번 [시작, 끝)으로 지정하세요.")
        evidence = case["evidence"]
        kind, ref = evidence["kind"], evidence["reference"]
        if kind != "none":
            require((kind == "simulation") == (primary["origin"] == "simulation"),
                    "실사 근거와 모의 조건을 구분하세요.")
        sources = [primary]
        pairs = None
        if ref:
            secondary = self._source(ref)
            pairs = self.align.get((asset, ref))
            require(ref != asset and secondary["role"] == "reference" and primary["origin"] == secondary["origin"]
                    and (primary["sha256"], self._stream(asset)) != (secondary["sha256"], self._stream(ref)),
                    "다른 시점의 참조용 원본이 필요합니다.")
            require(pairs, "복수 시점은 공통 시각의 대응 쌍을 먼저 저장하세요. sync set")
            take, primary_camera = camera(self.log.source(asset))
            other, reference_camera = camera(self.log.source(ref))
            require(take == other and primary_camera != reference_camera,
                    "복수 시점은 같은 촬영 묶음의 서로 다른 카메라 ID와 자료를 지정하세요.")
            start, stop, *_ = self.coverage[asset, ref]
            require(start <= lo and hi <= stop,
                    f"동기화한 참조 화면은 주 영상 순번 [{start}, {stop})에만 대응합니다. 의뢰 전 구간을 확인하세요.")
            sources.append(secondary)
        payload = None
        if label is not None:
            r = self.latest.get(label)
            require(r and r["asset"] == asset and r["rev"] == case["revision"] and r["state"] == "approved"
                    and not r["stale"], "승인 주석의 수정본 또는 검수 근거가 바뀌었습니다.")
            payload = r["data"]
            protocol = case["protocol"]
            require((lo, hi) == (payload["start"], payload["stop"]), "승인한 주석과 의뢰 구간이 다릅니다.")
            require(payload["target"] == protocol["target"], "주석과 규약의 보호 대상·판본이 다릅니다.")
            require(not payload["criterion"] or payload["criterion"] == protocol["risk_rule"],
                    "주석의 위험 판단 규칙과 규약 본문이 다릅니다.")
            require(not payload["reference"] or ref == payload["reference"], "기존 승인에 사용한 참조 영상을 연결하세요.")
            if payload["risk"] != "unknown" or payload["outcome"] != "unknown":
                require(kind != "none", "이미 물리 판정이 있는 주석에는 구체적인 근거가 필요합니다.")
        else:
            require(not any(i < hi and j > lo for i, j in self.marked[asset]),
                    "일반 관측 구간이 사건 주석과 겹칩니다. 미작업을 비위험으로 처리하지 않습니다.")
            self._check_ordinary(asset, lo, hi)
        if ref:
            self._check_reference_span(asset, case, payload or {})
        return digest([sources, pairs, payload])

    def _check_reference_span(self, asset, case, answer):
        """Reject impossible readings as before. Pair eligibility is stricter."""
        ref = case["evidence"]["reference"]
        clock, second = self.clocks.get(asset), self.clocks.get(ref)
        if not ref or timing.clock_issue(clock, second):
            return
        _, _, left, right, sync = self.coverage[asset, ref]
        lo, hi = case["start"], case["stop"]
        first, last = (sync.displayed(left, right, i) for i in (lo, hi - 1))
        span = timing.bounds(second, first, last + 1)
        if not span:
            return
        for label, pair in (("의뢰", (lo, hi)), ("접촉 후보", answer.get("contact")),
                            ("위험 기준", answer.get("anchor"))):
            if pair and (measured := timing.bounds(clock, *pair)):
                require(measured[0] < span[1] and span[0] < measured[1],
                        f"표시 동기화와 공통 촬영 시계가 충돌합니다. {label} 측정 구간과 참조 시점이 겹치지 않습니다.")
        if ns := answer.get("anchor_ns"):
            require(ns[0] < span[1] and span[0] < ns[1], "위험 기준 시각이 참조 시점의 측정 범위 밖입니다.")

    def _check_ordinary(self, asset, lo, hi):
        card = self.log.source(asset)
        scope = camera(card)
        for other in self.recordings[scope[0]]:
            if other == asset:
                continue
            if camera(self.log.source(other)) != scope:
                # Never compare frame ordinals across cameras. A coincident
                # mark in any other view must be resolved before declaring
                # the whole protected scene event-free.
                if self.marked[other]:
                    self._check_other_view(asset, lo, hi, other, self.marked[other])
                continue
            start = card["first_ordinal"]
            second = self.log.source(other)["first_ordinal"]
            intervals = self.marked[other] + [(r["data"]["start"], r["data"]["stop"])
                                               for r in self.requests(other) if not r["data"]["label"]]
            if intervals:
                if other in self.bad_clocks:
                    raise ValueError("같은 촬영·카메라의 다른 원본에 촬영 기록 오류가 있습니다. "
                                     f"{other} · {self.bad_clocks[other]}")
                require(start is not None and second is not None,
                        "같은 촬영과 카메라에 다른 기록이 있습니다. 두 원본의 촬영 시작 순번을 먼저 확인하세요.")
                require(not any(i + second < hi + start and j + second > lo + start for i, j in intervals),
                        "같은 촬영·카메라의 다른 영상에 겹치는 사건 또는 일반 관측 구간이 있습니다.")

    def _check_other_view(self, asset, lo, hi, other, intervals):
        clock, second = self.clocks.get(asset), self.clocks.get(other)
        require(other not in self.bad_clocks and not timing.clock_issue(clock, second),
                "같은 촬영의 다른 시점에 사건이 있습니다. 공통 촬영 시계와 노출 기준을 확인하세요.")
        window = timing.bounds(clock, lo, hi)
        for i, j in intervals:
            mark = timing.bounds(second, i, j)
            require(window and mark,
                    "다른 시점의 사건과 구분하려면 양쪽 구간의 처음과 마지막 촬영 시각이 필요합니다.")
            require(window[1] <= mark[0] or mark[1] <= window[0],
                    "같은 촬영의 다른 시점에 시간상 겹칠 수 있는 사건이 있습니다. 일반 구간을 다시 확인하세요.")

    def _ordinary_order(self):
        """Check related evidence even if the output policy omits one file."""
        if self._order_head == self.log.head:
            return self._order
        spans = {k: list(v) for k, v in self.marked.items() if v}
        for asset in self._order_inputs:
            spans.setdefault(asset, [])
        for row in self.log.active.values():
            data = row["data"]
            if not data["label"]:
                spans.setdefault(row["asset"], []).append((data["start"], data["stop"]))
        cameras = defaultdict(list)
        for asset in spans.keys() & self._checked_clocks:
            source = self.log.source(asset)
            if source and (start := source["first_ordinal"]) is not None:
                cameras[camera(source)].append((start, start + self.assets[asset]["frames"], asset))
        self._order = {}
        for rows in cameras.values():
            if len(rows) > 1:
                self._order.update(timing.clock_order(rows, self.clocks, spans))
        self._order_head = self.log.head
        return self._order

    def _stream(self, asset):
        meta = self.assets[asset]["meta"]
        return (json.loads(meta) if isinstance(meta, str) else meta)["stream"]

    def _assess(self, row, *, blind=False):
        data, asset, key = row["data"], row["asset"], row["id"]
        label = data["label"]
        votes = self.log.readings[key]
        readings = [dict(actor=r["actor"], answer=r["data"]["answer"], adjudicate=i == 2)
                    for i, r in enumerate(votes)]
        reasons, decision = [], None
        status = ("pending", "single", "disputed", "adjudicated")[len(votes)]
        if len(votes) == 2 and answers_match(*(r["answer"] for r in readings)):
            status = "agreed"
        if status in ("agreed", "adjudicated"):
            decision = readings[-1]["answer"]
            if label is None:
                if decision["outcome"] != "clear" or decision["risk"] != "safe" or decision["passage"] == "near":
                    reasons.append("일반 관측 구간의 전 구간 비접촉·비위험을 확인하지 못했습니다.")
            elif label in self.latest:
                saved = self.latest[label]["data"]
                for field in ("outcome", "risk", "first_seen", "contact"):
                    if digest(saved[field]) != digest(decision[field]):
                        reasons.append(f"승인 주석과 독립 판독의 {field} 불일치")
                if saved["intervention"] == "none" and decision["anchor_kind"] == "intervention":
                    reasons.append("무개입으로 승인한 주석과 개입 기준 시각이 충돌합니다.")
            if reasons:
                status = "conflict"
        try:
            require(not any(actor_key(r["actor"]) in self.log.proposers[key] for r in votes),
                    "같은 의뢰에서 제안자가 독립 판독에 참여했습니다. 다시 의뢰하세요.")
            require(self.binding(asset, data) == data["binding"], "촬영 정보·시계·영상 대응 또는 근거가 바뀌었습니다.")
            for reading in readings:
                self._check_reference_span(asset, data, reading["answer"])
        except ValueError as exc:
            status = "stale"
            reasons.append(str(exc))
        return dict(id=key, asset=asset, kind="event" if label else "ordinary",
                    label=None if blind else label, revision=None if blind else data["revision"],
                    status=status, readings=[] if blind else readings, decision=None if blind else decision,
                    reasons=[] if blind else reasons, protocol_sha256=digest(data["protocol"]),
                    **{k: data[k] for k in ("start", "stop", "protocol", "evidence", "clock_id")})

    def _reference_time(self, report, answer):
        asset, ref = report["asset"], report["evidence"]["reference"]
        _, _, left, right, sync = self.coverage[asset, ref]
        return timing.reference_time(left, right, sync, self.clocks.get(asset), self.clocks.get(ref),
                                     report, answer)

    def _event_times(self, report):
        """Constrain each candidate by this case's usable measurements only."""
        answer = report["decision"]
        clock = self.clocks[report["asset"]]
        critical = {}
        if report["evidence"]["reference"]:
            paired = report.get("reference_time") or self._reference_time(report, answer)
            if paired["usable"]:
                critical = paired["critical"]
        for field in ("contact", "anchor"):
            span = answer[field]
            if not span or not (primary := timing.bounds(clock, *span)):
                continue
            ranges = [primary]
            if field in critical:
                ranges.append(critical[field]["reference_ns"])
            if answer["anchor_ns"] and (field == "anchor" or answer["anchor_kind"] == "contact"):
                ranges.append(answer["anchor_ns"])
            common = timing.common_span(ranges)
            yield field, dict(interval=span, primary_ns=primary, constrained_ns=list(common) if common else None)

    def _inconsistent(self):
        # Compare only completed decisions about the same subject, target and
        # protocol. Frame numbers from distinct cameras have no common origin.
        if self._checked_head == self.log.head:
            return self._conflicts
        values, intervals = defaultdict(dict), defaultdict(dict)
        measured = defaultdict(list)
        for key, row in self.log.active.items():
            label = row["data"]["label"]
            if not label or len(self.log.readings[key]) < 2:
                continue
            report = self._assess(row)
            if report["status"] not in ("agreed", "adjudicated"):
                continue
            answer = report["decision"]
            saved = self.latest[label]["data"]
            event = (identity(saved["event"]), identity(saved["subject"]), report["protocol_sha256"])
            for field in ("outcome", "risk", "passage", "physical_direction", "anchor_kind"):
                if field == "physical_direction" and not direction_claim(answer[field]):
                    continue
                if answer[field] not in ("", "unknown"):
                    values[event, field][key] = identity(answer[field])
            asset = row["asset"]
            source = self.log.source(asset)
            offset = source["first_ordinal"]
            scope = camera(source) if offset is not None else asset
            for field in ("anchor", "contact"):
                if span := answer[field]:
                    intervals[event, scope, field][key] = [n + (offset or 0) for n in span]
            if answer["anchor_ns"]:
                intervals[event, report["clock_id"], "ns"][key] = answer["anchor_ns"]
            if clock := self.clocks.get(asset):
                measured[event, clock["clock_id"], clock["reference"]].append(report)
        conflicts = {}
        reason = "같은 사건·물체·규약의 다른 의뢰와 판정 또는 기준 구간이 충돌합니다."
        for rows in values.values():
            if len(set(rows.values())) > 1:
                conflicts.update(dict.fromkeys(rows, reason))
        for rows in intervals.values():
            if not timing.common_span(rows.values()):
                conflicts.update(dict.fromkeys(rows, reason))
        for reports in measured.values():
            if len(reports) < 2:
                continue
            by_field = defaultdict(dict)
            for report in reports:
                for field, candidate in self._event_times(report):
                    by_field[field][report["id"]] = candidate["constrained_ns"]
            for field, rows in by_field.items():
                if len(rows) > 1 and (None in rows.values() or not timing.common_span(rows.values())):
                    what = "접촉 후보" if field == "contact" else "위험 기준"
                    message = f"같은 사건·물체·규약의 {what}에 공통 촬영 시각이 없습니다. 시계와 근거를 확인하세요."
                    for key in rows:
                        conflicts.setdefault(key, message)
        self._conflicts, self._checked_head = conflicts, self.log.head
        return conflicts

    def describe(self, row, *, blind=False):
        report = self._assess(row, blind=blind)
        # Keep open and disputed readings blind and available for adjudication.
        if report["status"] in ("agreed", "adjudicated") and not row["data"]["label"]:
            asset = row["asset"]
            if not blind and (order := self._ordinary_order().get(asset)):
                report["clock_order"] = order
                report["reasons"].append(timing.ORDER_WARNING)
            recording, primary = camera(self.log.source(asset))
            try:
                for other in self.recordings[recording]:
                    if camera(self.log.source(other))[1] != primary and (alerts := self.ordinary_alerts(other)):
                        self._check_other_view(asset, report["start"], report["stop"], other, alerts.values())
            except ValueError as exc:
                report["status"] = "conflict"
                if not blind:
                    report["reasons"].append(f"다른 시점의 일반 판독에 사건 후보가 있습니다. {exc}")
        if report["status"] in ("agreed", "adjudicated") and (reason := self._inconsistent().get(row["id"])):
            report["status"] = "conflict"
            if not blind:
                report["reasons"].append(reason)
        ref = report["evidence"]["reference"]
        if ref and report["status"] != "stale":
            answer = report["decision"]
            if not blind and answer is None and report["label"]:
                answer = self.latest[report["label"]]["data"]
            report["reference_time"] = self._reference_time(report, answer)
        if (not blind and report["status"] == "conflict" and report["label"] and report["decision"]
                and (clock := self.clocks.get(row["asset"]))):
            candidates = dict(self._event_times(report))
            if candidates:
                report["time_candidates"] = dict(clock_id=clock["clock_id"], reference=clock["reference"],
                                                 **candidates)
        return report

    def truth(self, asset, included, *, diagnostics=False):
        source = self.log.sources.get(asset)
        reviews, windows = {}, []
        for row in self.requests(asset):
            report = self.describe(row)
            paired = report.get("reference_time")
            if not diagnostics:
                # Keep the private stream bytes stable for unaffected releases.
                report.pop("reference_time", None)
                report.pop("time_candidates", None)
            if report["status"] not in ("agreed", "adjudicated") or report.get("clock_order"):
                report["decision"] = None
            elif paired and not paired["usable"]:
                report["reference_time_status"] = paired["status"]
                report["reasons"].append(timing.PAIR_STATUS[paired["status"]])
                report["decision"] = None
            elif not known_direction(report["decision"]["physical_direction"], report["protocol"]):
                # Keep the verbatim answer in the ledger, not in an evaluation
                # field where arbitrary free text could become a new class.
                report["decision"] = dict(report["decision"], physical_direction="")
            # The private evaluation material omits personal names and individual votes.
            report.pop("readings")
            if report["label"] is None:
                windows.append(report)
            else:
                reviews[report["label"]] = report
        events = []
        for key in sorted(self.labels[asset]):
            if key not in included:
                continue
            r = self.latest[key]
            item = r["data"]
            events.append(dict(label=key, revision=r["rev"], event=item["event"], subject=item["subject"],
                               target=item["target"], interval=[item["start"], item["stop"]],
                               first_seen=item["first_seen"], contact=item["contact"], outcome=item["outcome"],
                               risk=item["risk"], movement=item["movement"], direction=item["direction"],
                               review=reviews.get(key)))
        return dict(source=source["data"]["source"] if source else None,
                    events=events, windows=windows, unmarked="unknown")


def cases(project, *, asset=None, blind=False):
    with project.db() as db:
        view = View(db)
        return [view.describe(row, blind=blind) for row in view.log.active.values()
                if asset is None or row["asset"] == asset]


def _verify(project, asset, evidence, progress):
    stamps = {}
    for key in (asset, evidence["reference"]):
        if key:
            project.verify_file(key, progress, file_stamps=stamps)
    check_files(stamps)
    return stamps


def prepare_case(project, asset, actor, protocol, evidence, *, label=None, revision=None,
                 start=None, stop=None, progress=quiet):
    validate_protocol(protocol)
    validate_evidence(evidence)
    require((label is None) == (revision is None), "이벤트 의뢰에는 주석 ID와 수정본을 함께 지정하세요.")
    stamps = _verify(project, asset, evidence, progress)
    with project.db(True) as db:
        view = View(db, preparing=(asset, evidence["reference"]))
        excluded = {actor_key(actor)}
        if label is not None:
            require(start is None and stop is None, "사건 의뢰에는 승인된 구간을 그대로 사용합니다.")
            require(label in view.latest, "없는 주석입니다.")
            r = view.latest[label]
            start, stop = r["data"]["start"], r["data"]["stop"]
            excluded.update(view.actors[label])
        clock = view.clocks.get(asset)
        data = dict(label=label, revision=revision, protocol=protocol, evidence=evidence,
                    start=start, stop=stop, clock_id=clock.get("clock_id") if isinstance(clock, dict) else None,
                    excluded=sorted(excluded))
        data["binding"] = view.binding(asset, data)
        row = view.log.append(db, asset, "case", actor, data)
        check_files(stamps)
        return view.describe(row)


def _decide(project, case_id, actor, answer, *, suggestion, adjudicate, progress):
    with project.db(True) as db:
        view = View(db)
        row = view.log.active.get(case_id)
        if not row:
            raise Conflict("의뢰가 철회되었거나 없습니다. 목록을 다시 여세요.")
        case = view.describe(row)
        if case["status"] == "stale":
            raise Conflict(" · ".join(case["reasons"]))
        if not suggestion and case["status"] not in (("disputed",) if adjudicate else ("pending", "single")):
            raise Conflict("독립 판독 상태가 바뀌었거나 이미 처리했습니다. 다시 확인하세요.")
        validate_answer(answer, case)
        view._check_reference_span(case["asset"], case, answer)
        ns = answer["anchor_ns"]
        if ns:
            samples = view.clocks[case["asset"]]["rows"]
            a, b = answer["anchor"]
            span = samples[a:b]
            require(all(x[2] == "measured" for x in span) and span[0][3] < ns[1] and ns[0] < span[-1][4],
                    "위험 기준 시각과 해당 구간의 측정 범위가 겹쳐야 합니다. 누락한 촬영 기록을 확인하세요.")
        stamps = _verify(project, case["asset"], case["evidence"], progress)
        result = view.log.append(db, case["asset"], "suggestion" if suggestion else "reading", actor,
                                 dict(case=case_id, answer=answer))
        check_files(stamps)
        return result if suggestion else view.describe(row)


def record_reading(project, case_id, actor, answer, *, adjudicate=False, progress=quiet):
    """Human GUI submission. A self-declared identifier does not establish identity."""
    return _decide(project, case_id, actor, answer, suggestion=False, adjudicate=adjudicate, progress=progress)


def suggest(project, case_id, actor, answer, *, progress=quiet):
    """CLI proposals never count toward independent agreement."""
    return _decide(project, case_id, actor, answer, suggestion=True, adjudicate=False, progress=progress)


def withdraw(project, case_id, actor, reason):
    with project.db(True) as db:
        ledger = load(db)
        case = ledger.active.get(case_id)
        if case is None:
            raise Conflict("의뢰가 철회되었거나 없습니다.")
        return ledger.append(db, case["asset"], "withdraw", actor, dict(case=case_id, reason=reason))


def register_use(project, release, actor, split, purpose, experiment):
    """Report actual use, including mistakes. Exposure when frozen is tracked separately."""
    with project.db(True) as db:
        saved = db.execute("SELECT * FROM releases WHERE id=?", (release,)).fetchone()
        require(saved, "고정한 판본이 없습니다.")
        value = read_snapshot(saved)
        assets = sorted(a for a in snapshot_inputs(value) if value["assignment"][a] == split)
        require(assets, "선택한 분할에 사용한 입력이 없습니다.")
        data = dict(release=release, fingerprint=saved["sha256"], split=split, purpose=purpose,
                    experiment=experiment, inputs=assets)
        return load(db).append(db, assets[0], "use", actor, data)


def stream_truth(value, asset: str) -> dict:
    return View(snapshot=value).truth(asset, value["included"])
