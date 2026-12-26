"""Supplementary investigation of original footage. Separate from Studio approvals."""
from __future__ import annotations

from collections import defaultdict
import json

from .dataset import digest, read_snapshot
from .labels import _Context, _current
from .media import EDIT_TAG, check_files, quiet
from .project import Conflict
from .study_log import (Ledger, actor_key, answers_match, load, participant, require, validate_answer,
                        validate_evidence, validate_protocol, validate_source)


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


class View:
    """Use the same adjudication and drift rules for live work and a frozen release."""

    def __init__(self, db=None, *, snapshot=None):
        self.actors = defaultdict(set)
        if snapshot is not None:
            tables = snapshot["tables"]
            self.log = Ledger(snapshot.get("study", []))
            self.assets = {a["id"]: a for a in tables["assets"]}
            self.clocks = snapshot["capture"]
            self.align = {(r["left_asset"], r["right_asset"]): r["pairs"] for r in tables["alignments"]}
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
            self.latest = {k: dict(asset=r.asset, rev=r.rev, state=r.state, data=r.label.to_dict(), stale=r.stale)
                           for k, r in _current(db, ctx).items()}
            for key, actor in db.execute("SELECT annotation,actor FROM revisions"):
                self.actors[key].add(participant(actor))
        self.marked = defaultdict(list)
        for r in self.latest.values():
            if r["state"] != "withdrawn":
                self.marked[r["asset"]].append((r["data"]["start"], r["data"]["stop"]))
        self.labels = defaultdict(list)
        for key, r in self.latest.items():
            self.labels[r["asset"]].append(key)

    def requests(self, asset):
        return [self.log.active[key] for key in sorted(self.log.by_asset[asset])]

    def _source(self, asset):
        info = self.assets[asset]
        require(asset in self.log.sources, "촬영 정보를 먼저 등록하세요. study source")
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
        return digest([sources, pairs, payload])

    def _stream(self, asset):
        meta = self.assets[asset]["meta"]
        return (json.loads(meta) if isinstance(meta, str) else meta)["stream"]

    def describe(self, row, *, blind=False):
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
            if reasons:
                status = "conflict"
        try:
            require(self.binding(asset, data) == data["binding"], "촬영 정보·시계·영상 대응 또는 근거가 바뀌었습니다.")
        except ValueError as exc:
            status = "stale"
            reasons.append(str(exc))
        return dict(id=key, asset=asset, kind="event" if label else "ordinary",
                    label=None if blind else label, revision=None if blind else data["revision"],
                    status=status, readings=[] if blind else readings, decision=None if blind else decision,
                    reasons=[] if blind else reasons, protocol_sha256=digest(data["protocol"]),
                    **{k: data[k] for k in ("start", "stop", "protocol", "evidence", "clock_id")})

    def truth(self, asset, included):
        source = self.log.sources.get(asset)
        reviews, windows = {}, []
        for row in self.requests(asset):
            report = self.describe(row)
            if report["status"] not in ("agreed", "adjudicated"):
                report["decision"] = None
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
        view = View(db)
        excluded = {actor_key(actor)}
        if label is not None:
            require(start is None and stop is None, "사건 의뢰에는 승인된 구간을 그대로 사용합니다.")
            require(label in view.latest, "없는 주석입니다.")
            r = view.latest[label]
            start, stop = r["data"]["start"], r["data"]["stop"]
            excluded.update(view.actors[label])
        data = dict(label=label, revision=revision, protocol=protocol, evidence=evidence,
                    start=start, stop=stop, clock_id=(view.clocks.get(asset) or {}).get("clock_id"),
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
        inputs = value.get("stream_inputs")
        if inputs is None:
            labels = set(value["included"])
            inputs = {r["asset"] for r in value["tables"]["annotations"] if r["id"] in labels}
        assets = sorted(a for a in inputs if value["assignment"][a] == split)
        require(assets, "선택한 분할에 사용한 입력이 없습니다.")
        data = dict(release=release, fingerprint=saved["sha256"], split=split, purpose=purpose,
                    experiment=experiment, inputs=assets)
        return load(db).append(db, assets[0], "use", actor, data)


def stream_truth(value, asset: str) -> dict:
    return View(snapshot=value).truth(asset, value["included"])
