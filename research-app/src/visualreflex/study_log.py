"""Append-only evidence log in the existing local DB. No names are authenticated."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
import re
import unicodedata

from .dataset import digest
from .labels import OUTCOMES, RISKS, _text, identity
from .project import dumps, now, uid

SOURCE = {"recording": "", "camera": "", "first_ordinal": None, "background": "",
          "availability": "unknown", "basis": ""}
PROTOCOL = dict.fromkeys(("name", "version", "target", "scope", "risk_rule", "near_rule", "anchor_rule", "axes"), "")
EVIDENCE = dict(kind="none", source="", method="", uncertainty="", reference=None, sha256=None)
ANSWER = dict(outcome="unknown", risk="unknown", passage="unknown", physical_direction="", first_seen=None,
              contact=None, anchor_kind="unknown", anchor=None, anchor_ns=None, reason="")
STATUS = {"pending": "미판독", "single": "1인 판독", "disputed": "의견 불일치", "agreed": "독립 일치",
          "adjudicated": "제3자 조정", "conflict": "원래 주석·일반 구간과 불일치", "stale": "근거 변경"}
KEY = "study:"
HEAD = "study_head"
FIELDS = "id asset kind actor created previous data sha256".split()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _keys(value, fields, label, *, optional=()):
    require(type(value) is dict, f"{label} 항목은 JSON 객체여야 합니다.")
    missing, extra = set(fields) - value.keys(), value.keys() - set(fields) - set(optional)
    if missing or extra:
        raise ValueError(f"{label} 필드를 확인하세요. 누락 {sorted(missing)} · 초과 {sorted(extra)}")


def _name(text, field, *, optional=False):
    _text(text, field, required=not optional, length=300)
    require(text.strip() == text and (not text or text.isprintable()), f"{field} 앞뒤 공백과 제어 문자를 제거하세요.")


def actor_key(text):
    _name(text, "담당자")
    return participant(text)


def participant(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


# Legacy forms allowed arbitrary prose. Only recognize a whole direction
# token, never extract a guess from a sentence or from the axes description.
BASE_DIRECTIONS = (
    "왼쪽", "오른쪽", "좌", "우", "좌측", "우측", "앞", "뒤", "위", "아래", "정면", "전방", "후방", "상방", "하방",
    "left", "right", "front", "back", "up", "down", "+X", "-X", "+Y", "-Y", "+Z", "-Z",
)
_BASE_CODES = {participant(code): code for code in BASE_DIRECTIONS}


def direction_code(value, protocol=None):
    """Return the statistical category without editing the stored reading."""
    if not isinstance(value, str) or not value:
        return None
    if protocol and "direction_codes" in protocol:
        return value if value in protocol["direction_codes"] and _code_key(value) else None
    return _BASE_CODES.get(participant(value).replace("−", "-"))


def known_direction(value, protocol=None):
    return direction_code(value, protocol) is not None


def direction_claim(value):
    """Preserve 0.2.0's conservative cross-case conflict holds on free text.

    A reported string can disagree with another reading without being a
    usable measurement. Dropping the disagreement could promote hit or risk.
    """
    return participant(value).replace(" ", "") not in {
        "", "unknown", "미상", "판단불가", "판단불가능", "미확인", "알수없음", "불명",
        "미정", "없음", "해당없음", "n/a", "none", "uncertain", "undetermined", "?", "-",
    }


# Reject obvious missing-data codes even in a user-supplied vocabulary.
# This is an input safeguard. Recognition always requires positive membership.
_ABSTENTION = re.compile(
    r"미(상|정|확|측정|판|관측|작업|지정|입력|기록|수집|결정|분류|응답|기재|제출)|"
    r"불가|불능|불명|불확|모름|없음|보류|유보|실패|결측|무응답|"
    r"unknown|uncertain|undetermined|indeterminate|unmeasured|unavailable|unsure|"
    r"unobserved|unreadable|inconclusive|ambiguous|missing|abstain|nodirection|nodata|noresponse|"
    r"not(measured|known|applicable|available|determined|sure|observed|recorded|assessed|visible)"
)
_GLYPHS = str.maketrans("−‐‑‒–—", "------", " \ufe0e\ufe0f")


def _code_key(code):
    """Comparison only. Never rewrite a protocol's axis, sign or stored answer."""
    key = participant(code).translate(_GLYPHS)
    if (not direction_claim(key) or re.search(r"[?\u115f\u1160\u2800]", key)
            or re.match(r"(?:n[./-]?a|nan|null|none|unk|tbd)(?:[\W_]|$)", key)):
        return None
    compact = re.sub(r"[\W_]", "", key)
    if _ABSTENTION.search(compact):
        return None
    if not compact and not any("ARROW" in unicodedata.name(c, "") for c in key):
        return None
    return key


def _direction_codes(codes):
    require(type(codes) is list and codes, "direction_codes에는 유효한 방향 코드만 배열로 지정하세요.")
    seen = set()
    for code in codes:
        _name(code, "방향 코드")
        key = _code_key(code)
        require(key, "미상·판단 불가 표기는 방향 코드에서 빼고 판독할 때 방향을 비워 두세요.")
        require(key not in seen, "방향 코드가 중복됩니다. 대소문자·띄어쓰기와 부호를 확인하세요.")
        seen.add(key)


def _hex(value, length=32):
    return isinstance(value, str) and len(value) == length and bool(re.fullmatch("[0-9a-f]+", value))


def _interval(pair, lo, hi, what):
    require(type(pair) is list and len(pair) == 2 and all(type(i) is int for i in pair)
            and lo <= pair[0] < pair[1] <= hi, f"{what} 범위는 [{lo}, {hi}) 안에 끝을 제외한 정수 쌍을 쓰세요.")


def validate_source(value):
    _keys(value, SOURCE, "촬영 정보")
    _name(value["recording"], "촬영 묶음")
    _name(value["camera"], "카메라")
    _name(value["background"], "배경", optional=True)
    first = value["first_ordinal"]
    require(first is None or type(first) is int and first >= 0, "촬영 시작 순번은 0 이상 정수 또는 null입니다.")
    require(value["availability"] in ("causal", "future", "unknown"), "입력 시 이용 가능 여부를 확인하세요.")
    _text(value["basis"], "촬영 정보·입력 시점 판단 근거", True)


def validate_protocol(protocol):
    _keys(protocol, PROTOCOL, "판정 규약", optional=("direction_codes", "max_pair_skew_ns"))
    if "direction_codes" in protocol:
        _direction_codes(protocol["direction_codes"])
    if "max_pair_skew_ns" in protocol:
        limit = protocol["max_pair_skew_ns"]
        require(type(limit) is int and limit >= 0, "max_pair_skew_ns는 두 시점 사이에 허용할 0 이상 정수 ns입니다.")
    for k in PROTOCOL:
        v = protocol[k]
        if k in ("name", "version", "target"):
            _name(v, k)
        else:
            _text(v, k, True)


def validate_evidence(value):
    _keys(value, EVIDENCE, "판정 근거")
    kind = value["kind"]
    require(kind in ("video", "multiview", "measurement", "simulation", "none"), "근거 종류를 확인하세요.")
    _name(value["source"], "근거 자료 ID")
    for k in ("method", "uncertainty"):
        _text(value[k], k, True)
    require((_hex(value["reference"]) if kind == "multiview" else value["reference"] is None),
            "복수 시점 근거는 다른 원본의 전체 ID가 필요합니다. 그 외에는 reference를 비워 두세요.")
    require(value["sha256"] is None or _hex(value["sha256"], 64), "계측 자료 지문을 확인하세요.")
    require(kind != "measurement" or value["sha256"], "계측 판독은 외부 근거 파일의 SHA-256이 필요합니다.")


def validate_answer(answer, case):
    _keys(answer, ANSWER, "판독")
    outcome, risk, passage = answer["outcome"], answer["risk"], answer["passage"]
    start, stop = case["start"], case["stop"]
    kind = case["evidence"]["kind"]
    require(outcome in tuple(OUTCOMES) and risk in tuple(RISKS) and passage in ("near", "far", "unknown"),
            "접촉·위험·근접 통과의 선택값을 확인하세요.")
    _text(answer["reason"], "판독·조정 사유", True)
    _name(answer["physical_direction"], "물리적 접근 방향", optional=True)
    require(not answer["physical_direction"] or kind in ("measurement", "multiview", "simulation"),
            "물리적 접근 방향에는 계측·복수 시점·모의 조건과 좌표계가 필요합니다.")
    if answer["physical_direction"] and "direction_codes" in case["protocol"]:
        require(known_direction(answer["physical_direction"], case["protocol"]),
                "규약에 등록한 방향 코드를 그대로 쓰세요. 미상이면 방향을 비우고 사유를 적으세요.")
    require(kind != "none" or outcome == risk == "unknown", "근거가 없으면 접촉·위험은 판단 불가입니다.")
    require(passage == "unknown" or outcome == "clear" and kind in ("measurement", "multiview", "simulation"),
            "근접·원거리 통과에는 비접촉 및 계측·복수 시점·모의 근거가 필요합니다.")
    require(risk != "safe" or outcome == "clear", "비위험은 전 구간 비접촉·무개입을 확인하세요.")
    first = answer["first_seen"]
    require(first is None or type(first) is int and start <= first < stop, "최초 관측이 의뢰 구간을 벗어났습니다.")
    if answer["contact"] is not None:
        require(outcome == "hit", "접촉 판정에만 접촉 후보 시각을 지정하세요.")
        _interval(answer["contact"], start, stop, "접촉")
    mode, anchor, ns = answer["anchor_kind"], answer["anchor"], answer["anchor_ns"]
    require(mode in ("unknown", "contact", "closest", "boundary", "intervention", "other")
            and (mode == "unknown") == (anchor is None), "위험 기준 종류와 구간을 함께 지정하세요.")
    if anchor is not None:
        require(risk == "danger", "위험 기준 시각은 위험 판정에만 지정하세요.")
        _interval(anchor, start, stop, "위험 기준")
        require(mode != "contact" or anchor == answer["contact"], "접촉 기준이면 접촉 구간과 일치해야 합니다.")
    if ns is not None:
        require(anchor is not None and case["clock_id"] and kind in ("measurement", "multiview", "simulation"),
                "실측 시각은 촬영 시계와 기준 구간, 계측·복수 시점·모의 근거가 필요합니다.")
        _interval(ns, -(2**63), 2**63-1, "위험 기준 시각(ns)")


def answers_match(first, second):
    return all(first[k] == second[k] for k in ANSWER if k != "reason")


class Ledger:
    """Replay and validate the history once. A correction appends a successor."""
    def __init__(self, rows=()):
        self.rows = []
        self.by_id = {}
        self.sources = {}
        self.protocols = {}
        self.active = {}
        self.by_asset = defaultdict(set)
        self.by_label = {}
        self.readings = defaultdict(list)
        self.proposers = defaultdict(set)
        self.uses = []
        self.head = None
        for row in rows:
            self.accept(row)

    def accept(self, row):
        _keys(row, FIELDS, "조사 기록")
        key, asset, kind, data = (row[k] for k in ("id", "asset", "kind", "data"))
        require(_hex(key) and key not in self.by_id and _hex(asset), "조사 기록 ID가 잘못되거나 중복됐습니다.")
        who = actor_key(row["actor"])
        require(type(row["created"]) is str and datetime.fromisoformat(row["created"]).tzinfo,
                "조사 기록의 시각 또는 시간대가 없습니다.")
        require(row["previous"] == self.head and row["sha256"] == digest({k: row[k] for k in FIELDS[:-1]}),
                "조사 이력 연결 또는 지문이 다릅니다.")
        if kind == "source":
            _keys(data, ("source", "replaces"), "촬영 개정")
            validate_source(data["source"])
            require(data["replaces"] == self.sources.get(asset, {}).get("id"), "이전 촬영 정보가 달라졌습니다.")
            self.sources[asset] = row
        elif kind == "case":
            self._add_case(row)
        elif kind in ("reading", "suggestion", "withdraw"):
            _keys(data, ("case", "reason") if kind == "withdraw" else ("case", "answer"), "판독 기록")
            require(_hex(data["case"]) and data["case"] in self.active, "종료되었거나 없는 판독 의뢰입니다.")
            case = self.active[data["case"]]
            require(case["asset"] == asset, "의뢰와 판독 대상이 다릅니다.")
            if kind == "withdraw":
                _text(data["reason"], "철회 사유", True)
                self.by_asset[asset].remove(data["case"])
                self.by_label.pop(case["data"]["label"], None)
                del self.active[data["case"]]
            else:
                validate_answer(data["answer"], case["data"])
                if kind == "reading":
                    self._add_reading(case, who, row)
                else:
                    self.proposers[case["id"]].add(who)
        elif kind == "use":
            _keys(data, ("release", "fingerprint", "split", "purpose", "experiment", "inputs"), "사용 이력")
            require(_hex(data["release"]) and _hex(data["fingerprint"], 64)
                    and data["split"] in ("train", "val", "test")
                    and data["purpose"] in ("training", "tuning", "evaluation", "inspection"),
                    "판본·분할·사용 목적을 확인하세요.")
            _name(data["experiment"], "실험 ID")
            ids = data["inputs"]
            require(type(ids) is list and ids and all(_hex(a) for a in ids)
                    and ids == sorted(set(ids)) and ids[0] == asset, "사용 영상 목록이 올바르지 않습니다.")
            require(not any(prev["data"] == data for prev in self.uses), "같은 판본 사용 기록이 이미 있습니다.")
            self.uses.append(row)
        else:
            raise ValueError("알 수 없는 조사 이력 구분입니다.")
        self.by_id[key] = row
        self.rows.append(row)
        self.head = row["sha256"]

    def _add_case(self, row):
        data, asset = row["data"], row["asset"]
        _keys(data, "label revision start stop protocol evidence clock_id binding excluded".split(), "판독 의뢰")
        validate_protocol(data["protocol"])
        validate_evidence(data["evidence"])
        protocol = data["protocol"]
        token = identity(protocol["name"]), identity(protocol["version"])
        require(self.protocols.setdefault(token, protocol) == protocol,
                "같은 이름·판본의 규약 내용이 다릅니다. 새 판본을 지정하세요.")
        require(asset in self.sources and _hex(data["binding"], 64), "원본과 연결된 촬영 기록이 필요합니다.")
        a, b = data["start"], data["stop"]
        _interval([a, b], 0, 2**63-1, "의뢰")
        label = data["label"]
        rev = data["revision"]
        require((label is None and rev is None) or (_hex(label) and type(rev) is int and rev > 0),
                "주석 ID와 수정본이 필요합니다.")
        if data["clock_id"] is not None:
            _name(data["clock_id"], "시계")
        excluded = data["excluded"]
        require(type(excluded) is list and all(actor_key(k) == k for k in excluded)
                and excluded == sorted(set(excluded)) and actor_key(row["actor"]) in excluded,
                "의뢰자 및 기존 판정 참여자 목록을 확인하세요.")
        for key in self.by_asset[asset]:
            old = self.active[key]["data"]
            if label is None or old["label"] is None:
                require(old["stop"] <= a or old["start"] >= b, "일반 관측 구간과 기존 의뢰가 겹칩니다.")
        if label:
            require(label not in self.by_label, "이미 열린 의뢰입니다. 변경 전 기존 의뢰를 사유와 함께 철회하세요.")
            self.by_label[label] = row["id"]
        self.active[row["id"]] = row
        self.by_asset[asset].add(row["id"])

    def _add_reading(self, case, who, row):
        votes = self.readings[case["id"]]
        require(who not in case["data"]["excluded"] and all(actor_key(v["actor"]) != who for v in votes),
                "의뢰자·기존 주석 참여자·같은 판독자는 독립 판독할 수 없습니다.")
        require(len(votes) < 2 or len(votes) == 2 and not answers_match(
            votes[0]["data"]["answer"], votes[1]["data"]["answer"]), "독립 판독이 이미 끝났습니다.")
        votes.append(row)

    def append(self, db, asset, kind, actor, data):
        # Replay remains possible for old logs; an existing overlap holds the decision.
        if kind in ("reading", "suggestion"):
            other = (self.proposers[data["case"]] if kind == "reading" else
                     {actor_key(v["actor"]) for v in self.readings[data["case"]]})
            require(actor_key(actor) not in other, "같은 의뢰에서 제안과 독립 판독을 겸할 수 없습니다.")
        row = dict(id=uid(), asset=asset, kind=kind, actor=actor, created=now(), previous=self.head, data=data)
        row["sha256"] = digest(row)
        self.accept(row)
        db.execute("INSERT INTO work VALUES(?,?,?)", (asset, KEY + row["id"], dumps(row)))
        db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (HEAD, self.head))
        return row

    def source(self, asset):
        row = self.sources.get(asset)
        return row["data"]["source"] if row else None

    def availability(self, inputs):
        counts = Counter((self.source(a) or {}).get("availability", "unregistered") for a in inputs)
        warnings = []
        if counts["future"] or counts["unknown"] or counts["unregistered"]:
            warnings.append(f"촬영 시점 정보 · 미래 장 사용 {counts['future']}편, 미상 {counts['unknown']}편, "
                            f"미등록 {counts['unregistered']}편. 순서대로 읽어도 인과적인 입력을 보장하지 않습니다.")
        return dict(counts), warnings

    def links(self):
        # Keep even corrected shooting IDs. Editing metadata must not allow a
        # previously exposed excerpt or a second camera to cross a split.
        first = {}
        for row in self.rows:
            asset = row["asset"]
            if row["kind"] == "source":
                key = identity(row["data"]["source"]["recording"])
                other = first.setdefault(key, asset)
            elif row["kind"] == "case":
                other = row["data"]["evidence"]["reference"]
            else:
                continue
            if other and asset != other:
                yield tuple(sorted((asset, other)))


def load(db) -> Ledger:
    ledger = Ledger()
    for asset, key, raw in db.execute("SELECT asset,key,value FROM work WHERE key GLOB 'study:*' ORDER BY rowid"):
        row = json.loads(raw)
        require(type(row) is dict and row.get("asset") == asset and key == KEY + str(row.get("id"))
                and dumps(row) == raw, "조사 원장 순서·영상 또는 형식이 다릅니다.")
        ledger.accept(row)
    stored = db.execute("SELECT value FROM settings WHERE key=?", (HEAD,)).fetchone()
    require((stored[0] if stored else None) == ledger.head, "조사 이력의 마지막 지문이 다릅니다.")
    return ledger
