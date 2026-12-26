"""Selection diagnostics. A satisfied prerequisite is never evidence of model performance."""
from __future__ import annotations

from collections import Counter, defaultdict
import json

from . import fitness_time as timing
from .capture import validate_capture
from .dataset import Plan, digest, plan, read_snapshot, snapshot_inputs
from .distribution import distribution
from .edit import Recipe
from .labels import identity
from .media import Index, quiet
from .project import Conflict, unpack
from .releases import review_export
from .series import motion_quality
from .split import SPLITS, connected_components
from .study import View, camera
from .study_log import direction_code

PHYSICAL = ("contact", "risk", "early", "false_alarm", "physical_direction")
SEQUENCE = ("early", "false_alarm")
EVENT = ("contact", "risk", "early", "physical_direction")
QUESTIONS = ("visual", "replay", *PHYSICAL)


class _Checks:
    """One machine-readable reason per condition, with bounded evidence for CLI users."""
    def __init__(self):
        self.findings = {}
        self.blockers = {k: [] for k in QUESTIONS}

    def note(self, code, message, sample=None, *, blocks=()):
        item = self.findings.setdefault(code, dict(message=message, count=0, examples=[]))
        item["count"] += 1
        if sample is not None and len(item["examples"]) < 3:
            item["examples"].append(sample)
        for question in blocks:
            if code not in self.blockers[question]:
                self.blockers[question].append(code)

    def results(self):
        return {k: dict(meets_checks=not reasons, blocked_by=reasons) for k, reasons in self.blockers.items()}


def _index(db, view, samples, key):
    meta = view.assets[key]["meta"]
    if samples is None:
        row = db.execute("SELECT samples FROM frame_index WHERE asset=?", (key,)).fetchone()
        return Index.restore(json.loads(meta), unpack(row[0]))
    return Index.restore(meta, samples[key])


def _motion(view, parents, index, inputs, checks, progress):
    """Inspect a shared ancestor once even if many descendants are selected."""
    seen, pending, reports = set(), set(inputs), []
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        info = view.assets[key]
        if info["kind"] == "original":
            continue
        pending.update(parents[key].values())
        saved = info["recipe"]
        recipe = Recipe.from_dict((json.loads(saved) if isinstance(saved, str) else saved)["edit"])
        if recipe.motion:
            quality = motion_quality(index(parents[key]["source"]), recipe, progress=progress)
            reports.append(dict(asset=key, selected=key in inputs, quality=quality))
    reports.sort(key=lambda x: x["asset"])
    for report in reports:
        for flag in report["quality"]["warnings"]:
            message = "편집 경로·표본 검사 결과입니다. 원본과 해당 출력 장을 비교하세요."
            if flag == "object_alignment_fallback":
                message = "물체 원본 장의 정렬 보류로 빈 배경 없이 분리했습니다. 물체 경계를 확인하세요."
            elif flag == "removal_alignment_fallback":
                message = "복원할 장의 정렬 보류로 주변 보간을 선택했습니다. 제거 잔상을 확인하세요."
            checks.note("edit_" + flag, message, report["asset"])
    return reports


def _related(db, current, selection, log, checks, cross_check):
    """Count independent groups conservatively, even for a session-blind event split.

    Join asset IDs through both present and documented past sessions. Inspect
    only snapshots cited by actual use, not every version in the database.
    """
    edges, first = defaultdict(set), {}

    def link(assets, groups, evidence):
        for row in assets:
            a = row["id"]
            if a not in current.assets:
                raise Conflict("사용한 판본의 원본 식별자가 현재 원장에 없습니다. 무결성을 확인하세요.")
            for kind, value in (("group", groups[a]), ("session", identity(row["session"]))):
                if value:
                    b = first.setdefault((kind, value), a)
                    if a != b:
                        edges[a].add(b)
                        edges[b].add(a)
        for row in evidence.get("connected", ()):
            a = first["group", row[0]]
            for key in row[1:]:
                b = first["group", key]
                edges[a].add(b)
                edges[b].add(a)

    link(current.assets.values(), current.graph.groups, {} if isinstance(selection, dict) else cross_check)
    if isinstance(selection, dict):
        link(selection["tables"]["assets"], selection["groups"], cross_check)
    prior = {(row["data"]["release"], row["data"]["fingerprint"]) for row in log.uses}
    for key, sha in sorted(prior):
        if isinstance(selection, dict) and key == selection["id"]:
            if digest(selection) != sha:
                raise Conflict("사용 기록과 검사한 판본 지문이 다릅니다. 무결성을 확인하세요.")
            continue
        saved = db.execute("SELECT * FROM releases WHERE id=?", (key,)).fetchone()
        if not saved or saved["sha256"] != sha:
            checks.note("use_snapshot_missing", "사용 기록의 판본 원장이 없습니다. 이전 프로젝트에서 촬영 연결을 확인하세요.",
                        key, blocks=PHYSICAL)
            continue
        value = read_snapshot(saved)
        link(value["tables"]["assets"], value["groups"], value.get("cross_check", {}))
    groups = {}
    for part in connected_components(current.assets, edges):
        groups.update(dict.fromkeys(part, min(part)))
    return groups


def _reuse(log, groups, assignment, inputs, checks):
    """Use the latest known connections even when inspecting a historical selection."""
    selected = defaultdict(set)
    for a in inputs:
        selected[groups[a]].add(assignment[a])
    for key in sorted(selected):
        if len(selected[key]) > 1:
            checks.note("related_splits", "기존 출처·판본과 촬영 세션을 연결하면 서로 다른 분할이 만납니다.", key,
                        blocks=PHYSICAL)
    records = []
    for row in log.uses:
        data = row["data"]
        common = {groups[a] for a in data["inputs"]} & selected.keys()
        if not common:
            continue
        splits = sorted({s for g in common for s in selected[g]})
        purpose = data["purpose"]
        records.append(dict(id=row["id"], release=data["release"], purpose=purpose, split=data["split"],
                            affected_splits=splits, affected_groups=len(common)))
        if (purpose == "training" and set(splits) - {"train"}) or (purpose == "tuning" and "test" in splits):
            checks.note("prior_use", "검증·시험 묶음의 학습 또는 시험 묶음의 조정 이력이 있습니다.",
                        row["id"], blocks=PHYSICAL)
        elif purpose in ("evaluation", "inspection") and "test" in splits:
            checks.note("test_seen", "시험 자료를 열람하거나 평가한 기록이 있습니다. 설정 조정에 썼는지 확인하세요.", row["id"])
    counts = Counter(s for splits in selected.values() for s in splits)
    return records, {s: counts[s] for s in SPLITS}


def _relationships(view, inputs, assignment, checks, distinct_backgrounds):
    links = defaultdict(lambda: defaultdict(set))
    cameras = defaultdict(list)
    for key in sorted(inputs):
        info, source = view.assets[key], view.log.source(key)
        for kind, value in (("file", info["sha256"]), ("session", info["session"]),
                            ("recording", source and source["recording"]),
                            ("background", source and source["background"])):
            if value and identity(value):
                links[kind][identity(value)].add(key)
        if not identity(info["session"]):
            checks.note("session_unknown", "촬영 세션이 비어 있습니다. 다른 입력과의 관계를 확인하세요.", key, blocks=PHYSICAL)
        if not source or not source["background"]:
            checks.note("background_unknown", "배경을 구분할 기록이 없습니다.", key,
                        blocks=PHYSICAL if distinct_backgrounds else ())
        if source:
            start = source["first_ordinal"]
            if start is None:
                checks.note("offset_unknown", "원래 촬영 순번을 알 수 없어 발췌본 연결을 확인할 수 없습니다.",
                            key, blocks=SEQUENCE)
            else:
                cameras[camera(source)].append((start, start + info["frames"], key))
    counts = {}
    for name in ("file", "session", "recording", "background"):
        overlap = 0
        for members in links[name].values():
            if len({assignment[k] for k in members}) > 1:
                overlap += 1
                blocks = () if name == "background" and not distinct_backgrounds else PHYSICAL
                checks.note(name + "_shared", "분할 간 같은 식별자가 있습니다. 수집·출처와 배정 근거를 대조하세요.",
                            sorted(members)[:4], blocks=blocks)
        counts[name] = dict(distinct=len(links[name]), across_splits=overlap,
                            repeated=sum(len(ids) > 1 for ids in links[name].values()))
    segments, invalid_times = [], set()
    for key in sorted(cameras):
        for part in timing.segments(cameras[key], view.clocks):
            if part["relation"] == "overlap":
                invalid_times.update((part["previous"], part["asset"]))
                checks.note("overlap", "같은 카메라 촬영의 겹치는 원본입니다. 입력·관측 시간 중복을 확인하세요.",
                            part, blocks=SEQUENCE)
            if "clock_reversal_from" in part or "clock_reversal_to" in part:
                invalid_times.add(part["asset"])
            if "clock_reversal_from" in part:
                checks.note("clock_order", timing.ORDER_WARNING, part, blocks=SEQUENCE)
            if part["relation"] in ("adjacent", "gap"):
                checks.note("separate_segments", "같은 카메라의 연속 또는 이격된 파일입니다. 재생기는 각 파일에서 초기화합니다.", part)
            segments.append(part)
    counts["segments"] = dict(Counter(r["relation"] for r in segments))
    return counts, segments, invalid_times


def _reference(report, record, checks, tasks):
    if not report or "reference_time" not in report:
        return
    paired = record["reference_time"] = report["reference_time"]
    status = paired["status"]
    if status != "within_limit":
        mismatches = [key for key, span in paired["critical"].items() if span["overlap"] is False]
        checks.note("reference_time_" + status, timing.PAIR_STATUS[status],
                    dict(case=report["id"], clock_issue=paired["clock_issue"], issues=paired["issues"],
                         critical_mismatches=mismatches, max_pair_skew_ns=paired["max_pair_skew_ns"],
                         worst_pair=paired["worst_pair"], max_abs_delta_ns=paired["max_abs_delta_ns"]),
                    blocks=() if paired["usable"] else tasks)


def _time_windows(windows, clocks, invalid, assignment, profiles, checks):
    """Accumulate observation time only after validating all sources and their ordering."""
    for window in windows:
        if not window["confirmed"]:
            continue
        asset = window["asset"]
        span = timing.measured_span(clocks.get(asset), *window["interval"]) if asset not in invalid else None
        if span and span[0] > 0:
            window["observed_ns"] = span
            profiles[assignment[asset]]["ordinary"]["timed_windows"] += 1
        else:
            checks.note("ordinary_time", "미측정·중복·시계 역전 또는 시간 하한 문제로 분모를 확인할 수 없습니다.",
                        window["case"], blocks=("false_alarm",))


def _lead(report, timeline, clock, checks, criteria):
    key = report["id"]
    lead = timing.context(timeline, clock, report)
    if not lead or not lead["capture"]:
        checks.note("anchor_unmeasured", "위험 기준 장과 원본 전체의 공통 시계·기준 ns를 확인하세요.", key, blocks=("early",))
        return lead
    observed = lead["capture"]["observable_ns"]
    if not observed or observed[0] <= 0:
        checks.note("no_observed_lead", "최초 관측부터 위험 기준까지 양의 선행 시간을 확인할 수 없습니다.", key,
                    blocks=("early",))
    for side in ("before", "after"):
        limit = criteria[f"min_{side}_ms"]
        if limit is not None and lead["capture"][side + "_ns"][0] < limit * 1_000_000:
            checks.note("short_" + side, "위험 기준 전후에 확보한 시간 하한이 지정한 조건에 미달합니다.", key,
                        blocks=("early",))
    return lead


def _scan(db, selection, view, current, included, inputs, assignment, checks, criteria, details, progress):
    frozen = isinstance(selection, dict)
    samples = {r["asset"]: r["samples"] for r in selection["tables"]["frame_index"]} if frozen else None
    edges = selection["tables"]["parents"] if frozen else db.execute("SELECT * FROM parents")
    parents = defaultdict(dict)
    for row in edges:
        parents[row["child"]][row["role"]] = row["parent"]

    def index(key):
        return _index(db, view, samples, key)

    profiles = {s: defaultdict(Counter) for s in SPLITS}
    events = {s: defaultdict(set) for s in SPLITS}
    targets, rules, protocols = set(), set(), set()
    permitted = {"allowed", "local"} if current.policy.local else {"allowed"}
    for n, key in enumerate(sorted(inputs)):
        progress("연구 적격성 확인", n, len(inputs))
        split, info, video = assignment[key], view.assets[key], index(key)
        source, clock = view.log.source(key), view.clocks.get(key)
        validate_capture(info, video, clock)
        row = profiles[split]
        times = timing.clock_report(video, clock)
        availability = (source or {}).get("availability", "unregistered")
        row["availability"][availability] += 1
        if availability != "causal":
            checks.note("availability_" + availability, "원본 입력의 미래 정보 사용 여부를 확인하세요.", key, blocks=SEQUENCE)
        if info["kind"] != "original":
            checks.note("derivative", "편집본은 물리적 사건의 독립 실사로 집계할 수 없습니다.", key, blocks=PHYSICAL)
        elif info["origin"] != "recording":
            checks.note("simulation", "모의 입력이 포함돼 있습니다. 실제 환경 성능으로 일반화할 수 없습니다.",
                        key, blocks=PHYSICAL)
        if times["measured"] < info["frames"]:
            checks.note("incomplete_clock", "원본에 미측정 장이 있습니다. PTS는 촬영 시계가 아닙니다.", key, blocks=("early",))
        if times["pts_issues"]:
            checks.note("pts_issues", "PTS 누락·중복·역행이 있습니다. 표시 시각을 보간해 경보 기준으로 쓰지 마세요.", key)
        if times["empty_packets"] or times["reported_frames"] not in (None, info["frames"]):
            checks.note("frame_count", "빈 패킷 또는 장수 불일치가 있습니다. 촬영 연속성을 확인하세요.", key)
        if times["b_frames"]:
            checks.note("b_frames", "표시 순서와 코덱의 해독 순서가 다를 수 있습니다. 실제 지연을 별도 측정하세요.", key)
        for field in ("measured", "unknown", "missing", "pts_issues", "overlapping_bounds"):
            row["clock"][field] += times[field]
        row["clock"]["variable_sources"] += int(times["variable_pts"])
        details["sources"].append(dict(asset=key, split=split, availability=availability, **times))

        truth = view.truth(key, included, diagnostics=True)
        for window in truth["windows"]:
            row["ordinary"][window["status"]] += 1
            if criteria["measurement_only"] and window["decision"] and window["evidence"]["kind"] != "measurement":
                checks.note("ordinary_measurement", "일반 판독의 근거가 별도 계측 자료가 아닙니다.", window["id"],
                            blocks=("false_alarm",))
            if window["id"] in view.ordinary_alerts(key):
                checks.note("ordinary_event", "일반 판독에 접촉·위험·근접 신호가 있습니다. 사건 누락을 확인하세요.",
                            window["id"], blocks=SEQUENCE)
            record = dict(case=window["id"], asset=key, interval=[window["start"], window["stop"]],
                          status=window["status"], clock_id=window["clock_id"],
                          confirmed=window["decision"] is not None, observed_ns=None)
            _reference(window, record, checks, ("false_alarm",))
            if window["reasons"]:
                record["reasons"] = window["reasons"]
            if order := window.get("clock_order"):
                record["clock_order"] = order
                if any(other not in inputs for other in order.values()):
                    checks.note("clock_order", timing.ORDER_WARNING, dict(asset=key, **order), blocks=SEQUENCE)
            details["windows"].append(record)
            if record["confirmed"]:
                protocols.add(window["protocol_sha256"])
                row["ordinary"]["confirmed_frames"] += window["stop"] - window["start"]
            else:
                checks.note("ordinary_pending", "판독이 끝나지 않았거나 보류한 일반 구간은 분모에서 제외합니다.",
                            dict(case=window["id"], reasons=window["reasons"]))
        for item in truth["events"]:
            label = item["label"]
            data = view.latest[label]["data"]
            targets.add(identity(data["target"]))
            if data["criterion"]:
                rules.add(identity(data["criterion"]))
            for field in ("direction", "movement", "approach"):
                row[field][data[field]] += 1
            report = item["review"]
            status = report["status"] if report else "unrequested"
            row["review"][status] += 1
            record = dict(label=label, asset=key, split=split, status=status,
                          case=report["id"] if report else None,
                          confirmed=report is not None and report["decision"] is not None,
                          protocol=report["protocol_sha256"] if report else None,
                          risk=item["risk"], outcome=item["outcome"], interval=item["interval"])
            details["events"].append(record)
            if report and report["reasons"]:
                record["reasons"] = report["reasons"]
            if report and "time_candidates" in report:
                record["time_candidates"] = report["time_candidates"]
            _reference(report, record, checks, EVENT)
            if not record["confirmed"]:
                if status not in ("agreed", "adjudicated"):
                    checks.note("review_" + status, "독립 판독·조정이 필요한 승인 주석입니다.", label, blocks=EVENT)
                continue
            ref = report["evidence"]["reference"]
            if ref and any(assets[ref]["rights"] not in permitted for assets in (view.assets, current.assets)):
                checks.note("reference_rights", "독립 판독 근거에 사용된 다른 시점의 사용권을 확인하세요.",
                            ref, blocks=PHYSICAL)
            protocols.add(report["protocol_sha256"])
            answer = report["decision"]
            event = identity(item["event"])
            row["evidence"][report["evidence"]["kind"]] += 1
            if criteria["measurement_only"] and report["evidence"]["kind"] != "measurement":
                checks.note("event_measurement", "사건 판독의 근거가 별도 계측 자료가 아닙니다.", label, blocks=EVENT)
            if report["evidence"]["kind"] == "video":
                checks.note("video_only", "단일 시점의 독립 판독입니다. 가림과 미계측 범위, 규약에 따른 판단 가능성을 확인하세요.",
                            label)
            row["passage"][answer["passage"]] += 1
            for field, tasks in (("risk", ("risk", "early")), ("outcome", ("contact",))):
                if answer[field] == "unknown":
                    checks.note("unknown_" + field, "판단 불가 주석은 양성·음성 어느 쪽으로도 세지 않습니다.",
                                label, blocks=tasks)
                else:
                    events[split][answer[field]].add(event)
            code = record["physical_direction"] = direction_code(answer["physical_direction"], report["protocol"])
            if code is not None:
                row["physical_direction"][code] += 1
                events[split]["physical_direction"].add(event)
            else:
                checks.note("missing_direction", "실공간 방향이 비어 있거나 인정된 방향 표기가 아닙니다. "
                            "판독 원문과 규약의 방향 코드·좌표축을 확인하세요.",
                            label, blocks=("physical_direction",))
            if answer["risk"] == "danger":
                record["lead"] = _lead(report, video.timeline, clock, checks, criteria)
        if not truth["events"] and not truth["windows"]:
            row["unmarked"]["videos"] += 1
            checks.note("unmarked", "판독 구간이 없는 영상입니다. 비위험으로 계산하지 않습니다.", key)
    progress("연구 적격성 확인", len(inputs), len(inputs))
    details["motion"] = _motion(view, parents, index, inputs, checks, progress)
    for name, values in (("targets", targets), ("rules", rules), ("protocols", protocols)):
        if len(values) > 1:
            checks.note("mixed_" + name, "보호 대상·위험 규칙·독립 판독 규약의 혼재를 분리해 확인하세요.",
                        len(values), blocks=PHYSICAL)
    for s in SPLITS:
        profiles[s]["confirmed_events"] = {k: len(events[s][k]) for k in
                                            ("hit", "clear", "danger", "safe", "physical_direction")}
    return profiles, dict(targets=len(targets), risk_rules=len(rules), protocols=sorted(protocols))


def _by_split(stats, profiles, criteria, checks, related):
    active = []
    for s, weight in zip(SPLITS, stats.policy.ratios, strict=True):
        row, counts = profiles[s], stats.counts[s]
        if not weight and not counts["assets"]:
            continue
        active.append(s)
        if not counts["assets"]:
            checks.note("empty_split", "요청한 분할에 입력이 없습니다.", s, blocks=PHYSICAL)
        known = row["confirmed_events"]
        for field in ("hit", "clear", "danger", "safe"):
            if not counts[field + "_events"]:
                checks.note("no_" + field, "이 분할의 승인 주석에 해당 판정이 없습니다.", s)
            if not known[field]:
                tasks = ("contact",) if field in ("hit", "clear") else (
                    ("risk", "early") if field == "danger" else ("risk",))
                checks.note("unconfirmed_" + field, "이 분할에서 평가에 반영할 수 있는 해당 판정이 없습니다. "
                            "판독 상태와 근거·시각 보류 사유를 확인하세요.", s, blocks=tasks)
        if not known["physical_direction"]:
            checks.note("no_direction", "이 분할에서 평가에 반영할 수 있는 실공간 방향이 없습니다.", s,
                        blocks=("physical_direction",))
        if not row["ordinary"]["timed_windows"]:
            checks.note("no_ordinary_time", "별도로 판독하고 시간을 측정한 일반 관측 구간이 없습니다.", s,
                        blocks=("false_alarm",))
        for field in ("groups", "events"):
            minimum = criteria["min_" + field]
            actual = min(related[s], counts[field]) if field == "groups" else counts[field]
            if minimum is not None and actual < minimum:
                checks.note("few_" + field, "분할별 구성 수가 사용자가 지정한 하한에 미달합니다.",
                            dict(split=s, actual=actual, minimum=minimum), blocks=PHYSICAL)
        if related[s] == 1:
            checks.note("one_group", "한 출처 묶음에 의존하는 분할입니다.", s)
        for field in ("direction", "movement", "physical_direction"):
            values = row[field].keys() - {"unknown"}
            if len(values) == 1:
                checks.note("one_" + field, "확인된 방향이 한 종류뿐인 분할입니다.", s)
    return active


def fitness(project, selection, *, min_groups=None, min_events=None, min_before_ms=None, min_after_ms=None,
            distinct_backgrounds=False, measurement_only=False, cross_check=None, progress=quiet):
    """Evaluate the supplied selection and current restrictions, without decoding media."""
    criteria = dict(min_groups=min_groups, min_events=min_events, min_before_ms=min_before_ms, min_after_ms=min_after_ms)
    if any(v is not None and (type(v) is not int or v < 0) for v in criteria.values()):
        raise ValueError("분할별 하한과 문맥 시간은 0 이상 정수로 지정하세요.")
    criteria["distinct_backgrounds"] = distinct_backgrounds
    criteria["measurement_only"] = measurement_only
    before = project.catalog_stamp()
    checks = _Checks()
    frozen = not isinstance(selection, Plan)
    if frozen:
        cross_check = selection.get("cross_check")
        stored = project.rows("SELECT sha256 FROM releases WHERE id=?", (selection["id"],))
        if not stored or stored[0]["sha256"] != digest(selection):
            raise Conflict("해당 판본이 없거나 판본 지문이 다릅니다. 원래 프로젝트에서 다시 확인하세요.")
        current, issues = review_export(project, selection)
        included, excluded = set(selection["included"]), selection["excluded"]
        assignment = selection["assignment"]
        warnings = selection["warnings"]
    else:
        current = plan(project, selection.policy, assignment=selection.assignment)
        if current.stamp != selection.stamp:
            raise Conflict("자료나 배정이 바뀌었습니다. 최신 분할 계획을 다시 확인하세요.")
        issues = list(dict.fromkeys(current.issues + selection.issues))
        selection = current
        warnings = selection.warnings + selection.input_warnings
        included, excluded, assignment = selection.included, selection.excluded, selection.assignment
    stats = distribution(selection, progress)
    if issues:
        checks.note("catalog", "선별·분할·현재 출력 자격에 보류 사유가 있습니다.", blocks=QUESTIONS)
    if stats.policy.task != "stream":
        checks.note("event_cut", "승인 구간의 시작·길이와 사건표가 답을 암시할 수 있습니다. 연속 입력을 별도 구성하세요.",
                    blocks=("replay", *SEQUENCE))
    details = dict(sources=[], events=[], windows=[])
    with project.db() as db:
        inputs = snapshot_inputs(selection) if frozen else selection.inputs
        live = View(db, stream_inputs=inputs if stats.policy.task == "stream" else ())
        view = View(snapshot=selection) if frozen else live
        if frozen and stats.policy.task == "stream":
            warnings = warnings + view.log.availability(inputs)[1]
        if frozen and stats.policy.task != "stream":
            for key in sorted(inputs):
                if digest(view.truth(key, included)) != digest(live.truth(key, included)):
                    checks.note("changed_evidence", "고정한 입력의 조사 근거가 변경되었습니다.", key, blocks=PHYSICAL)
        profiles, rules = _scan(db, selection, view, current, included, inputs, assignment, checks, criteria,
                                details, progress)
        connections, details["segments"], invalid = _relationships(view, inputs, assignment, checks, distinct_backgrounds)
        _time_windows(details["windows"], view.clocks, invalid, assignment, profiles, checks)
        details["cross_check"] = cross_check
        groups = _related(db, current, selection, live.log, checks, cross_check or {})
        details["use"], related = _reuse(live.log, groups, assignment, inputs, checks)
        connections["independent_groups"] = related
        unresolved = Counter(r["state"] if not r["stale"] else "stale" for k, r in view.latest.items()
                             if r["asset"] in inputs and k not in included and r["state"] != "withdrawn")
        if unresolved:
            checks.note("excluded_on_inputs", "선택한 입력에 제외된 주석이 있습니다. 사건 누락과 검수 상태를 확인하세요.",
                        dict(unresolved), blocks=SEQUENCE)
        if stats.policy.task == "stream":
            for asset in sorted(inputs):
                gaps = set(view.child_only(asset, included))
                if frozen:
                    gaps.update(live.child_only(asset, included))
                for label in sorted(gaps):
                    checks.note("child_only", "비합성 편집본의 사건을 원본 승인 구간에서 확인할 수 없습니다.",
                                dict(asset=asset, label=label), blocks=SEQUENCE)
        if frozen:
            for k in sorted(live.latest):
                r = live.latest[k]
                old = view.latest.get(k)
                if (r["asset"] in inputs and r["state"] != "withdrawn" and
                        (not old or (r["rev"], r["state"], r["stale"]) != (old["rev"], old["state"], old["stale"]))):
                    checks.note("live_label_change", "입력 영상에 고정 이후 추가·변경된 주석이 있습니다. 최신 검수 상태를 확인하세요.",
                                k, blocks=SEQUENCE)
    active = _by_split(stats, profiles, criteria, checks, related)
    if project.catalog_stamp() != before:
        raise Conflict("검사 중 프로젝트가 변경되었습니다. 최신 계획과 판본을 다시 검사하세요.")
    return dict(format="visualreflex.fitness/1", version=stats.version, stamp=stats.stamp,
                live_study_head=live.log.head, task=stats.policy.task, criteria=criteria,
                catalog=dict(eligible=not issues, issues=issues, warnings=warnings, excluded=Counter(excluded.values())),
                active_splits=active, counts=stats.counts, profiles={s: dict(profiles[s]) for s in active},
                rules=rules, relationships=connections, uses=Counter(r["purpose"] for r in details["use"]),
                questions=checks.results(), findings=checks.findings, details=details,
                limits=["원장·색인만 검사했습니다. 실제 파일과 외부 근거, 판독 독립성은 별도 확인하세요.",
                        "항목 충족만으로 대표성·통계적 충분성·성능을 입증할 수 없습니다.",
                        "촬영 시각 차이는 관찰 기회입니다. 경보 선행 시간과 입력부터 판단까지의 지연은 별도 측정합니다."])
