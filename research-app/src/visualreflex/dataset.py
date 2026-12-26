"""Reviewable dataset plans and subset policy. No filesystem exports or Qt here."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
import hashlib
import json
import zlib

from .labels import Revision, _Context, _current, identity
from .media import Index
from .project import Project, dumps, unpack
from .split import SplitGraph, SPLITS
from .timing import Sync

TASKS = {"observation": "승인한 관측 전체", "contact": "접촉 여부 확정", "risk": "위험 여부 확정",
         "box": "객체 박스 관측", "stream": "연속 입력 · 원본 전체"}
SPLIT_NAMES = {"train": "학습", "val": "검증", "test": "시험"}


def digest(value) -> str:
    return hashlib.sha256(dumps(value).encode("utf-8")).hexdigest()


def frame_ranges(intervals):
    """Yield ordered non-overlapping (asset, start, stop) spans, excluding stop."""
    segments = defaultdict(list)
    for a, start, stop in intervals:
        segments[a].append((start, stop))
    for a in sorted(segments):
        last = 0
        for start, stop in sorted(segments[a]):
            if stop > last:
                yield a, max(start, last), stop
            last = max(last, stop)


@dataclass(frozen=True)
class Policy:
    task: str = "observation"
    ratios: tuple[int, int, int] = (70, 15, 15)
    seed: int = 42
    group_sessions: bool = True
    local: bool = False
    simulations: bool = True
    derivatives: bool = True
    composites: bool = False

    def __post_init__(self):
        if self.task not in TASKS or type(self.seed) is not int or abs(self.seed) > 2**63-1:
            raise ValueError("과제와 분할 시드를 확인하세요.")
        if (len(self.ratios) != 3 or not sum(self.ratios)
                or any(type(x) is not int or not 0 <= x <= 10000 for x in self.ratios)):
            raise ValueError("학습·검증·시험 비중은 합이 양수인 0~10000 정수여야 합니다.")
        for flag in (self.group_sessions, self.local, self.simulations, self.derivatives, self.composites):
            if type(flag) is not bool:
                raise ValueError("데이터셋 옵션을 확인하세요.")
        if self.task == "stream":
            object.__setattr__(self, "derivatives", False)
            object.__setattr__(self, "composites", False)

    def to_dict(self):
        return {**asdict(self), "ratios": list(self.ratios)}

    @classmethod
    def from_dict(cls, obj):
        return cls(**{**obj, "ratios": tuple(obj["ratios"])})


def stream_exclusion(info, policy):
    """Choose complete sources independently of where events have been marked."""
    if info["kind"] != "original":
        return "연속 입력은 원본만 선택"
    if info["role"] != "input":
        return "참조용 영상"
    if info["archived"]:
        return "보관함"
    if info["origin"] not in ("recording", "simulation"):
        return "원본 출처 미지정"
    if info["origin"] == "simulation" and not policy.simulations:
        return "모의 자료 제외"
    if info["rights"] == "local" and not policy.local:
        return "로컬 전용"
    if info["rights"] not in ("allowed", "local"):
        return "사용권 검토 대기"
    return None


def stream_inputs(assets, policy):
    return {a for a, info in assets.items() if not stream_exclusion(info, policy)}


@dataclass
class Plan:
    policy: Policy
    assets: dict[str, dict]
    graph: SplitGraph
    revisions: dict[str, Revision]
    origins: dict[str, str]
    composite: set[str]
    included: set[str]            # annotation IDs
    excluded: dict[str, str]       # per observation, or per unworked asset
    assignment: dict[str, str]    # asset IDs including inactive evidence
    locked: dict[str, str]        # exposures in previous versions
    warnings: list[str]
    issues: list[str]
    stamp: str
    # Diagnostic wording is not part of the frozen selection or restore checks.
    input_warnings: list[str] = field(default_factory=list)

    @property
    def inputs(self):
        if self.policy.task == "stream":
            return stream_inputs(self.assets, self.policy)
        return {self.revisions[key].asset for key in self.included}

    @property
    def events(self):
        return {identity(self.revisions[key].label.event) for key in self.included}

    @property
    def exposure(self):
        # Once a group has supplied inputs, pin every member for later versions.
        groups = {self.graph.groups[a] for a in self.inputs}
        return {**self.locked, **{a: s for a, s in self.assignment.items() if self.graph.groups[a] in groups}}

    def counts(self):
        rows = Counter()
        inputs = self.inputs
        for split in SPLITS:
            selected = [self.revisions[k] for k in self.included
                        if self.assignment[self.revisions[k].asset] == split]
            assets = {a for a in inputs if self.assignment[a] == split}
            rows[split] = {
                "groups": len({self.graph.groups[a] for a in assets}),
                "events": len({identity(r.label.event) for r in selected}),
                "assets": len(assets), "labels": len(selected),
                "recordings": sum(self.assets[a]["kind"] == "original" and self.origins[a] == "recording"
                                  for a in assets),
                "views": sum(self.assets[a]["kind"] != "original" for a in assets),
            }
        return dict(rows)


def _conflicts(current, ctx):
    """Only compare approved judgements for the same event, object and protected target."""
    votes = defaultdict(lambda: defaultdict(set))
    windows = defaultdict(list)
    for r in current.values():
        if r.state != "approved" or r.stale:
            continue
        label = r.label
        key = (identity(label.event), identity(label.subject), identity(label.target))
        if label.intervention != "unknown":
            votes[key + ("intervention",)][label.intervention].add(r.id)
        if label.outcome != "unknown":
            votes[key + ("contact",)][label.outcome].add(r.id)
        if label.contact:
            # Two independently authored first-contact ranges must be compatible
            # on the same recording. Do not compare ordinals across cameras.
            root, _ = ctx.root(r.asset)
            windows[key + (root["id"],)].append(r)
        if label.risk != "unknown":
            votes[key + ("risk", identity(label.criterion))][label.risk].add(r.id)
    conflicts = {k for group in votes.values() if len(group) > 1 for ids in group.values() for k in ids}
    for observations in windows.values():
        if len(observations) < 2:
            continue
        common = None
        for r in observations:
            a = r.asset
            candidates = range(*r.label.contact)
            while a in ctx.source:
                mapping = ctx.mapping(a)
                candidates = {mapping[i][0] for i in candidates}
                a = ctx.source[a]
            common = set(candidates) if common is None else common.intersection(candidates)
            if not common:
                conflicts.update(x.id for x in observations)
                break
    return conflicts


def _exclude(r, ctx, assets, parents, policy, conflicts):
    if r.state == "withdrawn":
        return "철회"
    if r.stale:
        return "원본·근거 변경으로 재검수 필요"
    if r.state != "approved":
        return "검수 미완료"
    if r.id in conflicts:
        return "같은 사건·물체·표적의 판정 충돌"
    item = assets[r.asset]
    if policy.task == "stream" and (reason := stream_exclusion(item, policy)):
        return reason
    if item["archived"]:
        return "보관함"
    if item["role"] == "reference":
        return "참조용 영상"
    root, composite = ctx.root(r.asset)
    if root["origin"] == "unspecified":
        return "원본 출처 미지정"
    if root["origin"] == "simulation" and not policy.simulations:
        return "모의 자료 제외"
    if not policy.derivatives and item["kind"] != "original":
        return "원본만 선택"
    if composite and not policy.composites:
        return "물체 합성 제외"
    if policy.task == "contact" and r.label.outcome == "unknown":
        return "접촉 판단 불가"
    if policy.task == "risk" and r.label.risk == "unknown":
        return "위험 판단 불가"
    if policy.task == "box" and not any(o.box for o in r.label.track.values()):
        return "관측 박스 없음"
    ctx.validate(r.asset, r.label, strict=True)
    # Neither the derivative's permission nor its role overrides an ancestor.
    stack = [r.asset]
    checked = set()
    while stack:
        a = stack.pop()
        if a in checked:
            continue
        checked.add(a)
        source = assets[a]
        if source["role"] != "input":
            return "입력 계보에 참조 영상 포함"
        if source["rights"] == "pending":
            return "영상·부모의 사용권 검토 대기"
        if source["rights"] == "local" and not policy.local:
            return "영상·부모가 로컬 전용"
        if source["kind"] == "original":
            if source["origin"] == "unspecified":
                return "부모 출처 미지정"
            if source["origin"] == "simulation" and not policy.simulations:
                return "모의 부모 제외"
        stack.extend(parents.get(a, ()))
    if r.label.reference:
        rights = assets[r.label.reference]["rights"]
        if rights == "pending" or (rights == "local" and not policy.local):
            return "근거 영상 사용 범위 확인 필요"
    return None


def _observation_issues(current, included, assets, warnings):
    """The observed object is shared across targets within the same camera."""
    objects = defaultdict(list)
    for k in sorted(included):
        r = current[k]
        objects[r.asset, identity(r.label.event), identity(r.label.subject)].append(r.label)
    for (asset, _, _), labels in objects.items():
        if len(labels) == 1:
            continue
        boxes, points = {}, {}
        visible = {label.first_seen for label in labels if label.first_seen is not None}
        hidden, different, point_difference = set(), set(), set()
        for label in labels:
            for i, obs in label.track.items():
                if obs.visibility in {"visible", "partial"}:
                    visible.add(i)
                elif obs.visibility in {"outside", "occluded"}:
                    hidden.add(i)
                if obs.box and boxes.setdefault(i, obs.box) != obs.box:
                    different.add(i)
                if obs.point and points.setdefault(i, obs.point) != obs.point:
                    point_difference.add(i)
        name = f"{assets[asset]['name']} · {labels[0].event} · {labels[0].subject}"
        if different:
            yield f"{name} · {min(different)+1}번째 장의 동일 물체에 서로 다른 박스가 있습니다."
        if hidden & visible:
            yield f"{name} · {min(hidden & visible)+1}번째 장의 보임과 가림·화면 밖 판정이 충돌합니다."
        known = sorted(visible)
        for label in labels:
            if label.first_seen is not None:
                first = known[bisect_left(known, label.start)]
                if first < label.first_seen:
                    yield f"{name} · 첫 가시 장 {label.first_seen+1}보다 앞선 {first+1}번째 장에서 물체가 보입니다."
                    break
        if point_difference:
            warnings.append(f"{name} · {min(point_difference)+1}번째 장부터 서로 다른 관측점이 있습니다. "
                            "기록한 부위와 좌표 기준을 확인하세요.")


def _reference_warnings(current, included, ctx):
    """Display alignment can flag a missing view, but cannot certify contact."""
    timelines = {}

    def timeline(a):
        if a not in timelines:
            samples, = ctx.db.execute("SELECT samples FROM frame_index WHERE asset=?", (a,)).fetchone()
            timelines[a] = Index.restore(json.loads(ctx.assets[a]["meta"]), unpack(samples)).timeline
        return timelines[a]

    outside = set()
    unaligned = set()
    for k in included:
        r = current[k]
        ref = r.label.reference
        if not ref or not r.label.contact:
            continue
        a = r.asset
        candidates = range(*r.label.contact)
        while not ctx.alignments.get((a, ref)) and a in ctx.source:
            mapping = ctx.mapping(a)
            candidates = {mapping[i][0] for i in candidates}
            a = ctx.source[a]
        anchors = ctx.alignments.get((a, ref))
        if not anchors:
            unaligned.add(r.label.event)
            continue
        left, right = timeline(a), timeline(ref)
        sync = Sync.fit((left.times[i], right.times[j]) for i, j in anchors)
        if not any(sync.displayed(left, right, i) is not None for i in candidates):
            outside.add(r.label.event)
    for events, reason in [(outside, "첫 접촉 후보가 동기화한 참조 영상의 표시 범위 밖입니다."),
                           (unaligned, "별도 근거 영상과의 표시 기준점이 없습니다.")]:
        if events:
            yield f"{reason} 실제 접촉 시각을 별도로 확인하세요.  " + ", ".join(sorted(events))


def prior_groups(groups, older, exposed, inherited):
    """Carry earlier group identities when a later release adds or separates views."""
    history = defaultdict(set)
    pairs = {(groups[a], older[a]) for a in exposed}
    for current, previous in pairs:
        history[current].add(previous)
        history[current].update(inherited.get(previous, ()))
    return {g: sorted(values - {g}) for g, values in history.items() if values - {g}}


def read_snapshot(row):
    try:
        data = unpack(row["snapshot"])
        if (type(data) is dict and digest(data) == row["sha256"]
                and all(row[k] == data.get(k) for k in ("id", "name", "created"))):
            return data
    except (zlib.error, ValueError, TypeError):
        pass
    raise ValueError("저장한 판본의 내용 지문이나 식별자가 다릅니다.")


def snapshot_inputs(value):
    """Actual input videos, excluding evidence-only members of assigned groups."""
    if value["policy"]["task"] == "stream":
        return set(value["stream_inputs"])
    owners = {row["id"]: row["asset"] for row in value["tables"]["annotations"]}
    return {owners[key] for key in value["included"]}


def latest_release(db):
    row = db.execute("SELECT * FROM releases ORDER BY rowid DESC LIMIT 1").fetchone()
    anchor = db.execute("SELECT value FROM settings WHERE key='release_head'").fetchone()
    if (anchor[0] if anchor else None) != (row["sha256"] if row else None):
        raise ValueError("최근 판본의 누적 배정 지문이 다릅니다. 전체 무결성을 확인하세요.")
    if row is None:
        return None, None
    return row["sha256"], read_snapshot(row)


def _historical_groups(history, wanted):
    """Offer historical names only when an imported row explicitly refers to them."""
    if not history or not wanted:
        return
    prior = {group: wanted.intersection(aliases) for group, aliases in history.get("prior_groups", {}).items()}
    for a, group in history["groups"].items():
        if group in wanted:
            yield a, group
        for key in prior.get(group, ()):
            yield a, key


def _plan(db, policy: Policy, *, locked=None, assignment=None, previous=None, history=None,
          legacy_backgrounds=False, legacy_imports=False, new_release=True) -> Plan:
    assets = {r["id"]: dict(r) for r in db.execute("SELECT * FROM assets ORDER BY created,id")}
    edges = [dict(r) for r in db.execute("SELECT * FROM parents ORDER BY child,role")]
    parents = defaultdict(set)
    for edge in edges:
        parents[edge["child"]].add(edge["parent"])
    ctx = _Context(db)
    current = _current(db, ctx, legacy_backgrounds=legacy_backgrounds)
    # Do not lose a connection merely because one side was archived, corrected or withdrawn.
    events, links = set(), set()
    for row in db.execute("""SELECT a.asset, json_extract(r.data,'$.event') AS event,
        json_extract(r.data,'$.reference') AS reference
        FROM revisions r JOIN annotations a ON a.id=r.annotation"""):
        events.add((row["asset"], row["event"]))
        if row["reference"]:
            links.add((row["asset"], row["reference"]))
    decisions = [dict(r) for r in db.execute("SELECT * FROM duplicate_links ORDER BY a,b")]
    from . import study_log
    ledger = study_log.load(db)
    links.update(ledger.links())
    for pair in decisions:
        if pair["decision"] == "together":
            links.add((pair["a"], pair["b"]))
    imported = [tuple(row) for row in db.execute(
        "SELECT asset,group_sha256 FROM import_groups ORDER BY asset,group_sha256")]
    if locked is None:
        previous, history = latest_release(db)
        locked = history["exposure"] if history else {}
    graph = SplitGraph(list(assets.values()), edges, sorted(events), sorted(links),
                       group_sessions=policy.group_sessions, imported=imported,
                       historical=_historical_groups(history, {k for _, k in imported}), legacy_imports=legacy_imports)
    conflicts = _conflicts(current, ctx)
    included, excluded = set(), {}
    unworked = set(assets)
    for r in current.values():
        unworked.discard(r.asset)
        cause = _exclude(r, ctx, assets, parents, policy, conflicts)
        if cause:
            excluded[r.id] = cause
        else:
            included.add(r.id)
    warnings = []
    if policy.task == "stream":
        inputs = stream_inputs(assets, policy)
        for a in assets.keys() - inputs:
            excluded[a] = stream_exclusion(assets[a], policy)
        warnings.append("연속 입력은 미작업을 포함한 허용 원본 전체입니다. 미검수 구간은 비위험으로 집계하지 않습니다.")
    else:
        for a in unworked:
            excluded[a] = "미작업"
        inputs = {current[k].asset for k in included}
    issues = list(_observation_issues(current, included, assets, warnings))
    if assignment is None:
        try:
            assignment = graph.assign(ratios=policy.ratios, seed=policy.seed, locked=locked, included=inputs)
        except ValueError as exc:
            # Show the proposed groups and blocking reasons even when old assignments conflict.
            issues.append(str(exc))
            assignment = graph.assign(ratios=policy.ratios, seed=policy.seed, included=inputs)
    issues.extend(graph.audit(assignment, locked=locked))
    if not inputs:
        issues.append("선택한 조건에 맞는 원본 입력이 없습니다." if policy.task == "stream" else
                      "선택한 조건에 맞는 승인 라벨이 없습니다.")
    if policy.task == "stream" and not policy.group_sessions:
        issues.append("연속 입력은 같은 촬영 세션을 하나의 분할에 두세요.")
    input_warnings = []
    if policy.task == "stream":
        input_warnings = ledger.availability(inputs)[1]
        permitted = {"allowed", "local"} if policy.local else {"allowed"}
        if new_release:
            for case in ledger.active.values():
                ref = case["data"]["evidence"]["reference"]
                if case["asset"] in inputs and ref and assets[ref]["rights"] not in permitted:
                    issues.append(f"조사 기록의 참조 영상 사용권을 확인하세요. {ref[:8]}")
    missing = [SPLIT_NAMES[s] for s, w in zip(SPLITS, policy.ratios)
               if w and not any(assignment.get(a) == s for a in inputs)]
    warnings.extend(_reference_warnings(current, included, ctx))
    if missing:
        warnings.append("입력이 비어 있는 분할 · " + ", ".join(missing) + ". 독립 묶음과 고정 배정을 확인하세요.")
    if conflicts:
        warnings.append(f"판정이 충돌한 승인 라벨 {len(conflicts)}개를 제외했습니다.")
    if any(pairs and graph.groups[a] != graph.groups[b] for (a, b), pairs in ctx.alignments.items()):
        warnings.append("동기화한 영상 중 서로 다른 묶음이 있습니다. 같은 사건이면 사건 ID나 중복 연결을 확인하세요.")
    if policy.local:
        warnings.append("로컬 연구 전용입니다. 외부 배포 권한을 의미하지 않습니다.")
    if any(not item["session"].strip() and item["kind"] == "original" for item in assets.values()):
        warnings.append("세션 미지정 원본이 있습니다. 촬영 세션의 독립성을 확인하세요.")
    roots = {a: ctx.root(a) for a in assets}
    composite = {a for a, (_, edited) in roots.items() if edited}
    if composite & inputs:
        warnings.append("합성 입력은 시각 실험용입니다. 실제 충돌 또는 인과적인 실시간 평가에 사용할 수 없습니다.")
    alignments = sorted((a, b, pairs) for (a, b), pairs in ctx.alignments.items())
    marks = [dict(r) for r in db.execute("SELECT * FROM marks ORDER BY id")]
    settings = dict(db.execute("SELECT key,value FROM settings"))
    token = digest([list(assets.values()), edges, sorted(events), sorted(links), imported, decisions, ctx.clocks,
                    settings, alignments, marks,
                    [(r.id, r.rev, r.state, r.stale, r.label.to_dict()) for r in current.values()],
                    policy.to_dict(), previous, locked, assignment, sorted(included)])
    return Plan(policy, assets, graph, current, {a: root["origin"] for a, (root, _) in roots.items()},
                composite, included, excluded, assignment, locked, warnings, list(dict.fromkeys(issues)), token,
                input_warnings)


def plan(project: Project, policy=Policy(), *, assignment=None) -> Plan:
    with project.db() as db:
        return _plan(db, policy, assignment=assignment)
