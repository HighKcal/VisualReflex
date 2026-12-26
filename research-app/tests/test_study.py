"""Evidence and named review fixtures. Test identities are not independent human studies."""
import json

from cli_support import CliCase
from test_cli_batch import jobs
from test_releases import Workspace
from visualreflex import study, study_log
from visualreflex.audit import verify_project
from visualreflex.cli.inventory import collect
from visualreflex.dataset import Policy, digest, plan
from visualreflex.labels import Label
from visualreflex.media import file_hash
from visualreflex.project import Conflict, dumps
from visualreflex.releases import export_bundle, freeze, restore_bundle, review_export, snapshot
from visualreflex.streams import export_stream, verify_stream

SOURCE = dict(recording="take-1", camera="A", first_ordinal=20, background="scene-4",
              availability="causal", basis="모의 생성식의 프레임 순서")
PROTOCOL = dict(name="시험 전용", version="v1", target="표적 v1", risk_rule="모의 실험",
                scope="모의 영역", near_rule="생성 조건", anchor_rule="접촉 후보 또는 최근접",
                axes="모의 공간에서 대상이 바라보는 방향 기준")
EVIDENCE = dict(study_log.EVIDENCE, source="S1", method="분기 조건", uncertainty="표본 간격", kind="simulation")
NEAR = dict(study_log.ANSWER, first_seen=0, outcome="clear", risk="danger", passage="near",
            physical_direction="왼쪽", anchor=[7, 9], anchor_kind="closest", reason="모의 근접")
SAFE = dict(study_log.ANSWER, outcome="clear", risk="safe", reason="무개입, 전 구간 확인")


def recorded(p, a, source=SOURCE):
    return study.register_source(p, a, "operator", source)


def near_case(case):
    a = case.original(0)
    recorded(case.p, a)
    r = case.approved(a, "E", outcome="clear", contact=None)
    data = study.prepare_case(case.p, a, "operator", PROTOCOL, EVIDENCE, label=r.id, revision=r.rev)
    return a, r, data["id"]


class StudyTests(Workspace):
    def test_noncontact_danger_is_not_a_collision_and_an_agent_is_not_a_reader(self):
        a, r, key = near_case(self)
        study.suggest(self.p, key, "agent", NEAR)
        self.assertEqual(study.cases(self.p)[0]["status"], "pending")
        for who in ("Operator", "주석", "검수", "ＯＰＥＲＡＴＯＲ"):
            with self.assertRaises(ValueError):
                study.record_reading(self.p, key, who, NEAR)
        one = study.record_reading(self.p, key, "reader A", NEAR)
        self.assertEqual(one["status"], "single")
        blind = study.cases(self.p, blind=True)[0]
        self.assertIsNone(blind["label"] or blind["decision"])
        self.assertFalse(blind["readings"])
        with self.assertRaises(ValueError):
            study.record_reading(self.p, key, "READER    A", NEAR)
        two = study.record_reading(self.p, key, "reader B", dict(NEAR, reason="다른 사유"))
        self.assertEqual(two["status"], "agreed")
        with self.assertRaises(Conflict):
            study.record_reading(self.p, key, "third", NEAR, adjudicate=True)
        self.assertEqual(self.book.get(r.id), r)
        value = snapshot(self.p, freeze(self.p, "stream", plan(self.p, Policy(task="stream"))))
        event = study.stream_truth(value, a)["events"][0]
        self.assertIsNone(event["contact"])
        self.assertEqual(event["review"]["decision"]["anchor"], [7, 9])
        self.assertEqual(event["review"]["decision"]["passage"], "near")
        self.assertNotIn("reader A", dumps(event))
        self.assertEqual(event["risk"], "danger")
        self.assertEqual(event["outcome"], "clear")

    def test_third_party_dispute_and_disagreement_with_approval_holds_evidence(self):
        a, r, key = near_case(self)
        study.record_reading(self.p, key, "R1", NEAR)
        with self.assertRaises(Conflict):
            study.record_reading(self.p, key, "R2", NEAR, adjudicate=True)
        safe = dict(SAFE, first_seen=0)
        result = study.record_reading(self.p, key, "R2", safe)
        self.assertEqual(result["status"], "disputed")
        with self.assertRaises(ValueError):
            study.record_reading(self.p, key, "R1", NEAR, adjudicate=True)
        result = study.record_reading(self.p, key, "R3", safe, adjudicate=True)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["readings"][2]["actor"], "R3")
        self.assertEqual(self.book.get(r.id).label.risk, "danger")
        value = snapshot(self.p, freeze(self.p, "stream", plan(self.p, Policy(task="stream"))))
        self.assertIsNone(study.stream_truth(value, a)["events"][0]["review"]["decision"])
        study.withdraw(self.p, key, "operator", "주석 재검토")
        self.assertFalse(study.cases(self.p))
        with self.assertRaises(Conflict):
            study.record_reading(self.p, key, "R4", NEAR)
        self.assertTrue(review_export(self.p, value)[1])
        self.assertEqual(verify_project(self.p)["versions"], 1)

    def test_ordinary_window_excludes_any_open_mark_and_can_be_revoked(self):
        a = self.original(1)
        recorded(self.p, a)
        data = study.prepare_case(self.p, a, "operator", PROTOCOL, EVIDENCE, start=1, stop=6)
        for x, y in ((0, 2), (5, 11), (3, 4)):
            with self.assertRaisesRegex(ValueError, "겹칩니다"):
                study.prepare_case(self.p, a, "operator", PROTOCOL, EVIDENCE, start=x, stop=y)
        with self.assertRaisesRegex(ValueError, "새 판본"):
            study.prepare_case(self.p, a, "operator", dict(PROTOCOL, target="다른 범위"), EVIDENCE, start=6, stop=7)
        for actor in ("A", "B"):
            study.record_reading(self.p, data["id"], actor, SAFE)
        value = snapshot(self.p, freeze(self.p, "stream", plan(self.p, Policy(task="stream"))))
        self.assertFalse(value["included"])
        self.assertEqual(study.stream_truth(value, a)["windows"][0]["decision"], SAFE)
        self.book.save(a, Label("E-2", "공", "표적 v1", 5, 7), "작성자")
        self.assertEqual(study.cases(self.p)[0]["status"], "stale")
        self.assertTrue(review_export(self.p, value)[1])
        with self.assertRaises(ValueError):
            study.prepare_case(self.p, a, "operator", PROTOCOL, EVIDENCE, start=6, stop=9)

    def test_archive_and_private_stream_restore_queries_use_log_and_prior_exposure(self):
        a, _, key = near_case(self)
        baseline = collect(self.p)
        study.record_reading(self.p, key, "A", NEAR)
        study.record_reading(self.p, key, "B", NEAR)
        self.assertNotEqual(baseline["assets"][a], collect(self.p)["assets"][a])
        preview = plan(self.p, Policy(task="stream"))
        release = freeze(self.p, "new", preview)
        destination = self.root / "folder"
        pin = export_stream(self.p, release, destination)["manifest_sha256"]
        split = preview.assignment[a]
        use = study.register_use(self.p, release, "owner", split, "evaluation", "test-use")
        self.assertEqual(use["data"]["inputs"], [a])
        with self.assertRaisesRegex(ValueError, "이미"):
            study.register_use(self.p, release, "owner", split, "evaluation", "test-use")
        self.assertEqual(verify_stream(self.p, release, destination, expected=pin)["frames"], 12)
        doc = next((destination / "private").rglob("truth.json"))
        self.assertEqual(json.loads(doc.read_text())["events"][0]["review"]["status"], "agreed")
        value = freeze(self.p, "newer", plan(self.p))
        target = self.root / "archive"
        export_bundle(self.p, value, target)
        p = restore_bundle(target, self.root / "restored")
        self.assertEqual(study.cases(p), study.cases(self.p))
        self.assertEqual(snapshot(p, value)["study"][-1], use)
        self.assertEqual(plan(p).locked[a], split)
        self.assertEqual(verify_project(p)["versions"], 1)
        self.assertEqual(verify_project(self.p)["versions"], 2)

    def test_camera_groups_and_edited_shooting_cards_cannot_break_exposure(self):
        a, b, c = (self.original(i) for i in range(3))
        card = recorded(self.p, a)
        recorded(self.p, b, dict(SOURCE, camera="B"))
        recorded(self.p, c, dict(SOURCE, recording="other"))
        preview = plan(self.p, Policy(task="stream"))
        self.assertEqual(preview.graph.groups[a], preview.graph.groups[b])
        self.assertNotEqual(preview.graph.groups[a], preview.graph.groups[c])
        freeze(self.p, "locked", preview)
        with self.assertRaises(Conflict):
            recorded(self.p, a, dict(SOURCE, recording="new"))
        study.register_source(self.p, a, "op", dict(SOURCE, recording="new"), previous=card["id"])
        self.assertEqual(plan(self.p).graph.groups[a], plan(self.p).graph.groups[b])
        self.assertTrue(review_export(self.p, snapshot(self.p, self.p.rows("SELECT id FROM releases")[0]["id"]))[1])

    def test_external_camera_needs_sync_and_updated_mapping_revokes_prior_decisions(self):
        a, b = self.original(0), self.original(1)
        for key in (a, b):
            self.p.update(key, origin="recording")
            recorded(self.p, key, dict(SOURCE, camera=key))
        self.p.update(b, role="reference")
        proof = dict(EVIDENCE, kind="multiview", reference=b)

        def prepare():
            return study.prepare_case(self.p, a, "op", PROTOCOL, proof, start=0, stop=4)
        with self.assertRaisesRegex(ValueError, "sync set"):
            prepare()
        self.p.align(a, b, [[0, 1], [10, 11]])
        data = prepare()
        for actor in ("A", "B"):
            study.record_reading(self.p, data["id"], actor, SAFE)
        key = freeze(self.p, "two", plan(self.p, Policy(task="stream")))
        folder = self.root / "before"
        export_stream(self.p, key, folder)
        self.p.align(a, b, [[0, 0], [10, 10]])
        self.assertEqual(study.cases(self.p)[0]["status"], "stale")
        with self.assertRaisesRegex(ValueError, "판독"):
            verify_stream(self.p, key, folder)
        self.assertEqual(verify_project(self.p)["assets"], 2)

    def test_intervention_conflict_and_suggestion_roles(self):
        asset, _, key = near_case(self)
        study.suggest(self.p, key, "Agent", NEAR)
        with self.assertRaisesRegex(ValueError, "겸할 수 없"):
            study.record_reading(self.p, key, "ＡＧＥＮＴ", NEAR)
        for who in ("A", "B"):
            report = study.record_reading(self.p, key, who, dict(NEAR, anchor_kind="intervention"))
        self.assertEqual(report["status"], "conflict")
        with self.assertRaisesRegex(ValueError, "겸할 수 없"):
            study.suggest(self.p, key, "a", NEAR)
        value = snapshot(self.p, freeze(self.p, "stream", plan(self.p, Policy(task="stream"))))
        self.assertIsNone(study.stream_truth(value, asset)["events"][0]["review"]["decision"])

    def test_camera_identity_coverage_rights_and_reference_clock_damage(self):
        a, b = self.original(0), self.original(1)
        for key in (a, b):
            self.p.update(key, origin="recording")
            card = recorded(self.p, key)
        self.p.update(b, role="reference", rights="pending")

        def prepare():
            proof = dict(EVIDENCE, kind="multiview", reference=b)
            return study.prepare_case(self.p, a, "op", PROTOCOL, proof, start=2, stop=7)

        self.p.align(a, b, [[0, 11]])
        with self.assertRaisesRegex(ValueError, "카메라"):
            prepare()
        card = study.register_source(self.p, b, "op", dict(SOURCE, recording="다른 촬영", camera="B"),
                                     previous=card["id"])
        with self.assertRaisesRegex(ValueError, "촬영 묶음"):
            prepare()
        study.register_source(self.p, b, "op", dict(SOURCE, camera="B"), previous=card["id"])
        with self.assertRaisesRegex(ValueError, "참조 화면"):
            prepare()
        self.p.align(a, b, [[0, 0], [9, 9]])
        timeline = self.p.index(b).timeline
        clock = dict(version=1, source_sha256=self.p.asset(b)["sha256"], stream=0,
                     time_base=str(timeline.base), clock_id="B", reference="exposure_start",
                     rows=[[i, t.pts, "measured", i * 10, i * 10 + 1, "모의"] for i, t in enumerate(timeline.stamps)])
        clock["sha256"] = digest(clock)
        self.p.save_work(b, "capture", clock)
        key = prepare()["id"]
        for who in ("A", "B"):
            study.record_reading(self.p, key, who, SAFE)
        with self.assertRaisesRegex(ValueError, "참조 영상 사용권"):
            freeze(self.p, "blocked", plan(self.p, Policy(task="stream")))
        self.p.update(b, rights="allowed")
        self.assertEqual(study.cases(self.p)[0]["status"], "stale")
        study.withdraw(self.p, key, "op", "새 권리")
        key = prepare()["id"]
        for who in ("A", "B"):
            study.record_reading(self.p, key, who, SAFE)
        version = freeze(self.p, "ready", plan(self.p, Policy(task="stream")))
        clock["rows"][1][3] -= 1
        with self.p.db(True) as db:
            db.execute("UPDATE work SET value=? WHERE asset=? AND key='capture'", (dumps(clock), b))
        self.assertEqual(study.cases(self.p)[0]["status"], "stale")
        with self.assertRaisesRegex(ValueError, "판독"):
            export_stream(self.p, version, self.root / "out")

    def test_overlapping_original_camera_ordinals_do_not_duplicate_quiet_or_disagree_on_time(self):
        a, b = self.original(0), self.original(1)
        recorded(self.p, a)
        recorded(self.p, b, dict(SOURCE, first_ordinal=19))
        ordinary = study.prepare_case(self.p, b, "op", PROTOCOL, EVIDENCE, start=2, stop=7)
        for actor in ("A", "B"):
            study.record_reading(self.p, ordinary["id"], actor, SAFE)
        with self.assertRaisesRegex(ValueError, "겹치"):
            study.prepare_case(self.p, a, "op", PROTOCOL, EVIDENCE, start=3, stop=8)
        r = self.approved(a, "E", outcome="clear", contact=None)
        self.assertEqual(study.cases(self.p)[0]["status"], "stale")
        study.withdraw(self.p, ordinary["id"], "op", "같은 촬영")
        s = self.approved(b, "E", outcome="clear", contact=None)
        for label, answer in ((r, NEAR), (s, dict(NEAR, anchor=[3, 4]))):
            case = study.prepare_case(self.p, label.asset, "op", PROTOCOL, EVIDENCE,
                                      label=label.id, revision=label.rev)
            for actor in ("A", "B"):
                study.record_reading(self.p, case["id"], actor, answer)
        self.assertEqual([r["status"] for r in study.cases(self.p)], ["conflict", "conflict"])
        study.withdraw(self.p, case["id"], "op", "시점 확인")
        self.assertEqual(study.cases(self.p)[0]["status"], "agreed")

    def test_future_input_warning_does_not_change_legacy_selection_or_hide_unmarked(self):
        a = self.original(0)
        recorded(self.p, a, dict(SOURCE, availability="future"))
        self.original(1)
        preview = plan(self.p, Policy(task="stream"))
        self.assertTrue(any("미래 장 사용 1편" in s for s in preview.input_warnings))
        version = freeze(self.p, "연속", preview)
        result = export_stream(self.p, version, self.root / "future")
        self.assertEqual(result["availability"], {"future": 1, "unregistered": 1})
        self.assertEqual(result["warnings"], preview.input_warnings)
        self.assertNotIn("input_warnings", snapshot(self.p, version))

    def test_invalid_rules_times_origins_and_evidence_are_rejected(self):
        a, r, key = near_case(self)
        for item in (dict(NEAR, anchor=[9, 11]), dict(NEAR, anchor_kind="contact"),
                     dict(NEAR, first_seen=True), dict(NEAR, anchor_ns=[1, 2]), dict(NEAR, reason=""),
                     dict(NEAR, contact=[1, 2]), dict(NEAR, outcome="hit"), dict(NEAR, extra="oops")):
            with self.subTest(item=item), self.assertRaises(ValueError):
                study.record_reading(self.p, key, "X", item)
        study.withdraw(self.p, key, "op", "판정 보류")
        for settings in (dict(PROTOCOL, target="other"), dict(PROTOCOL, risk_rule="new"), PROTOCOL):
            with self.assertRaises(ValueError):
                study.prepare_case(self.p, a, "op", settings, EVIDENCE, label=r.id,
                                   revision=r.rev-1 if settings == PROTOCOL else r.rev)
        with self.assertRaises(ValueError):
            study.prepare_case(self.p, a, "op", PROTOCOL, dict(EVIDENCE, kind="video"), start=10, stop=12)

    def test_chain_tampering_and_snapshot_truncation_are_detected(self):
        _, _, key = near_case(self)
        freeze(self.p, "retained", plan(self.p))
        with self.p.db(True) as db:
            db.execute("UPDATE work SET value=replace(value,'operator','edited') WHERE key GLOB 'study:*'")
        with self.assertRaisesRegex(ValueError, "지문"):
            verify_project(self.p)
        with self.assertRaises(ValueError):
            study.record_reading(self.p, key, "B", NEAR)


class StudyCliTests(CliCase):
    def test_templates_prepare_suggest_and_measurement_recheck(self):
        a = self.original(1)
        self.p.update(a, origin="recording")
        folder = self.root / "secret"
        folder.mkdir()
        measurements = folder / "instrument.csv"
        measurements.write_text("1,2")
        case = self.root / "case.json"
        self.cli("study", "template", "case", "--out", case, project=self.root / "none")
        value = json.loads(case.read_text())
        self.assertEqual(set(value), {"protocol", "evidence"})
        self.cli("study", "source", a, "--data", dumps(SOURCE), "--actor", "lab", "--apply")
        data = dumps(dict(protocol=PROTOCOL, evidence=dict(EVIDENCE, kind="measurement")))
        args = ("study", "prepare", a, "--data", data, "--actor", "lab", "--ordinary", "--start", 1,
                "--stop", 4, "--apply")
        self.cli(*args, status=2)
        row = self.cli(*args, "--evidence-file", measurements)["result"]
        self.assertEqual(row["evidence"]["sha256"], file_hash(measurements))
        self.assertNotIn(str(folder), dumps(row))
        key = row["id"]
        self.cli("study", "evidence", key[:8], measurements)
        self.cli("study", "suggest", key, "--data", dumps(SAFE), "--actor", "agent", "--apply")
        self.assertEqual(self.cli("study", "cases")["result"]["items"][0]["status"], "pending")
        self.assertEqual(self.cli("study", "history", "--case", key)["result"]["total"], 2)
        measurements.write_text("2,3")
        self.cli("study", "evidence", key, measurements, status=5)
        self.cli("study", "withdraw", key, "--actor", "lab", "--reason", "외부 기록 변경", "--apply")
        self.assertEqual(self.cli("study", "cases")["result"]["total"], 0)
        self.assertEqual(self.cli("study", "history")["result"]["total"], 4)

    def test_case_and_agent_proposal_in_one_checked_batch(self):
        a = self.original(0)
        r = self.approved(a, "E", outcome="clear", contact=None)
        spec = jobs(("card", "study", "source", a, "--data", dumps(SOURCE), "--actor", "agent"),
                    ("open", "study", "prepare", a, "--label", r.id, "--rev", str(r.rev), "--data",
                     dumps(dict(protocol=PROTOCOL, evidence=EVIDENCE)), "--actor", "agent"),
                    ("assist", "study", "suggest", "@open.id", "--data", dumps(NEAR), "--actor", "agent"))
        token = self.cli("batch", "check", spec)["result"]["confirmation"]
        self.cli("batch", "run", spec, "--out", self.root / "test", "--confirm", token, "--apply")
        self.assertEqual(study.cases(self.p)[0]["status"], "pending")
        self.cli("study", "reading", status=2)
