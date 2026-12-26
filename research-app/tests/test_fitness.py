"""Research prerequisites on generated fixtures. No real risk or human reading is claimed."""
import json
from unittest.mock import Mock, patch

from cli_support import CliCase
from test_cli_batch import jobs
from test_releases import Workspace
from test_study import EVIDENCE, NEAR, PROTOCOL, SAFE, SOURCE, recorded
from visualreflex import fitness_time, footprint, study
from visualreflex.audit import verify_cross_check
from visualreflex.dataset import Policy, digest, plan
from visualreflex.duplicates import save_decision
from visualreflex.edit import Motion, Recipe
from visualreflex.fitness import fitness
from visualreflex.labels import Label
from visualreflex.media import Cancelled, file_hash
from visualreflex.motion import Box
from visualreflex.project import Conflict, Project, dumps
from visualreflex.releases import export_bundle, freeze, restore_bundle, snapshot
from visualreflex.render import render


STREAM = Policy(task="stream", ratios=(1, 0, 0))
EPOCH = 2**60
MS = 1_000_000
PROOF = dict(EVIDENCE, kind="measurement", sha256="a"*64)


def measured(project, asset, *, gap=None):
    idx = project.index(asset)
    rows = []
    for i, stamp in enumerate(idx.timeline.stamps):
        t = EPOCH + i * MS
        status, lo, hi = ("missing", None, None) if i == gap else ("measured", t, t + 10)
        rows.append([i, stamp.pts, status, lo, hi, "가상 계측표"])
    clock = dict(version=1, source_sha256=project.asset(asset)["sha256"], stream=0,
                 time_base=str(idx.timeline.base), clock_id="test", reference="exposure_start", rows=rows)
    clock["sha256"] = digest(clock)
    project.save_work(asset, "capture", clock)
    return clock


def read(project, key, answer):
    for who in ("QA-A", "QA-B"):
        report = study.record_reading(project, key, who, answer)
    if report["status"] != "agreed":
        raise AssertionError(report)


class FitnessTests(Workspace):
    def source(self, index, *, gap=None, **fields):
        # The simulated bytes exercise the recording branch only inside a disposable DB.
        key = self.original(index)
        self.p.update(key, origin="recording")
        recorded(self.p, key, dict(SOURCE, recording=f"test-{index}") | fields)
        measured(self.p, key, gap=gap)
        return key

    def event(self, i, *, safe=False, protocol=PROTOCOL, gap=None, direction=None, **fields):
        key = self.source(i, gap=gap, **fields)
        record = self.approved(key, f"event-{i}", safe=safe, evidence="sensor", criterion=protocol["risk_rule"])
        case = study.prepare_case(self.p, key, "QA", protocol, PROOF, label=record.id, revision=record.rev)
        answer = (dict(SAFE, first_seen=0, physical_direction="우") if safe else
                  dict(NEAR, outcome="hit", passage="unknown", anchor_kind="contact", contact=[7, 9],
                       anchor_ns=[EPOCH+7*MS+1, EPOCH+7*MS+8]))
        if direction is not None:
            answer = dict(answer, physical_direction=direction)
        read(self.p, case["id"], answer)
        return key

    def general(self, index, **options):
        key = self.source(index, **options)
        case = study.prepare_case(self.p, key, "QA", PROTOCOL, PROOF, start=2, stop=10)
        read(self.p, case["id"], SAFE)
        return key

    def test_other_camera_event_revokes_overlapping_ordinary_but_not_separate_observation(self):
        quiet = self.general(0, recording="same", camera="B")
        self.event(1, recording="same", camera="A")
        result = fitness(self.p, plan(self.p, STREAM))
        record, = result["details"]["windows"]
        self.assertEqual((record["status"], record["observed_ns"]), ("stale", None))
        self.assertFalse(result["questions"]["false_alarm"]["meets_checks"])
        third = self.source(2, recording="same", camera="C")
        with self.assertRaisesRegex(ValueError, "다른 시점"):
            study.prepare_case(self.p, third, "QA", PROTOCOL, PROOF, start=0, stop=2)
        case = study.prepare_case(self.p, quiet, "QA", PROTOCOL, PROOF, start=10, stop=12)
        read(self.p, case["id"], SAFE)
        result = fitness(self.p, plan(self.p, STREAM))
        self.assertEqual(result["profiles"]["train"]["ordinary"]["timed_windows"], 1)
        self.p.save_work(third, "capture", None)
        with self.assertRaisesRegex(ValueError, "공통 촬영 시계"):
            study.prepare_case(self.p, third, "QA", PROTOCOL, PROOF, start=10, stop=12)

    def test_disjoint_measured_intervals_override_display_pairing_only_on_a_shared_clock(self):
        a = self.source(1, recording="common")
        b = self.source(2, recording="common", camera="B")
        self.p.update(b, role="reference")
        self.p.align(a, b, [[0, 0], [11, 11]])
        proof = dict(PROOF, kind="multiview", reference=b, sha256=None)
        table = measured(self.p, b)
        for row in table["rows"]:
            row[3] += MS * 3
            row[4] += MS * 3

        def save_clock():
            table.pop("sha256")
            table["sha256"] = digest(table)
            self.p.save_work(b, "capture", table)

        save_clock()
        # Sources overlap in general. Their aligned two-frame observation does not.
        with self.assertRaisesRegex(ValueError, "공통 촬영 시계"):
            study.prepare_case(self.p, a, "op", PROTOCOL, proof, start=2, stop=4)
        table["clock_id"] = "different"
        save_clock()
        key = study.prepare_case(self.p, a, "op", PROTOCOL, proof, start=2, stop=4)["id"]
        read(self.p, key, SAFE)
        table["clock_id"] = "test"
        save_clock()
        self.assertEqual(study.cases(self.p)[0]["status"], "stale")

    def test_risk_reported_during_ordinary_review_withholds_another_camera_until_adjudicated(self):
        quiet = self.general(1, recording="same")
        b = self.source(2, recording="same", camera="B")
        key = study.prepare_case(self.p, b, "op", PROTOCOL, PROOF, start=2, stop=10)["id"]
        mark = dict(NEAR, first_seen=2, anchor_ns=[EPOCH+7*MS+1, EPOCH+7*MS+8])
        study.suggest(self.p, key, "agent", mark)
        self.assertEqual(study.cases(self.p, asset=quiet)[0]["status"], "agreed")
        study.record_reading(self.p, key, "one", mark)
        study.record_reading(self.p, key, "two", SAFE)
        value = snapshot(self.p, freeze(self.p, "분쟁", plan(self.p, STREAM)))
        self.assertIsNone(study.stream_truth(value, quiet)["windows"][0]["decision"])
        result = fitness(self.p, value)
        self.assertTrue(all(w["observed_ns"] is None for w in result["details"]["windows"]))
        for task in ("early", "false_alarm"):
            self.assertIn("ordinary_event", result["questions"][task]["blocked_by"])
        study.record_reading(self.p, key, "three", dict(SAFE, reason="3자 확인"), adjudicate=True)
        final = fitness(self.p, plan(self.p, STREAM))
        self.assertEqual(final["profiles"]["train"]["ordinary"]["timed_windows"], 2)
        self.assertNotIn("ordinary_event", final["findings"])
        self.assertFalse(fitness(self.p, value)["catalog"]["eligible"])

    def test_reference_must_cover_known_contact_and_risk_times_even_with_some_shared_frames(self):
        a = self.source(1, recording="common")
        b = self.source(2, recording="common", camera="B")
        self.p.update(b, role="reference")
        self.p.align(a, b, [[0, 0], [11, 11]])
        proof = dict(PROOF, kind="multiview", reference=b, sha256=None)

        def offset(steps):
            clock = measured(self.p, b)
            for row in clock["rows"]:
                row[3] += steps * MS
                row[4] += steps * MS
            clock.pop("sha256")
            clock["sha256"] = digest(clock)
            self.p.save_work(b, "capture", clock)

        offset(9)
        event = self.approved(a, "E", evidence="reference", reference=b)
        with self.assertRaisesRegex(ValueError, "접촉 후보"):
            study.prepare_case(self.p, a, "op", PROTOCOL, proof, label=event.id, revision=event.rev)
        # New evidence changes the clock. Reapprove the current label.
        offset(8)
        fresh = self.book.save(a, event.label, "주석", annotation=event.id, expected=event.rev, reason="시계 정정")
        accepted = self.accept(fresh)
        key = study.prepare_case(self.p, a, "op", PROTOCOL, proof, label=accepted.id, revision=accepted.rev)["id"]
        answer = dict(NEAR, outcome="hit", passage="unknown", contact=[7, 9], anchor_kind="contact",
                      anchor_ns=[EPOCH + 7*MS + 1, EPOCH + 7*MS + 8])
        with self.assertRaisesRegex(ValueError, "기준 시각이 참조 시점"):
            study.record_reading(self.p, key, "QA", answer)
        read(self.p, key, dict(answer, anchor_ns=[EPOCH + 8*MS + 1, EPOCH + 8*MS + 8]))
        self.assertEqual(study.cases(self.p)[0]["status"], "agreed")

    def test_requesting_measurement_evidence_is_separate_from_video_only_review(self):
        a = self.source(1)
        event = self.approved(a, "E", evidence="direct")
        proof = dict(PROOF, kind="video", sha256=None)
        key = study.prepare_case(self.p, a, "op", PROTOCOL, proof, label=event.id, revision=event.rev)["id"]
        read(self.p, key, dict(NEAR, outcome="hit", passage="unknown", contact=[7, 9], physical_direction=""))
        b = self.source(2)
        read(self.p, study.prepare_case(self.p, b, "op", PROTOCOL, proof, start=2, stop=10)["id"], SAFE)
        self.event(3, safe=True)
        current = plan(self.p, STREAM)
        default = fitness(self.p, current)
        self.assertIn("video_only", default["findings"])
        self.assertTrue(default["questions"]["contact"]["meets_checks"])
        held = fitness(self.p, current, measurement_only=True)
        self.assertIn("event_measurement", held["questions"]["contact"]["blocked_by"])
        self.assertIn("ordinary_measurement", held["questions"]["false_alarm"]["blocked_by"])
        self.assertTrue(held["questions"]["replay"]["meets_checks"])

    def test_trim_only_event_is_a_review_flag_and_never_becomes_original_truth(self):
        a = self.general(0)
        before = snapshot(self.p, freeze(self.p, "quiet", plan(self.p, STREAM)))
        trim = render(self.p, a, "자르기", Recipe(1, 11))
        child = render(self.p, trim, "배속", Recipe(0, 10, speed=2))
        self.approved(child, "edited", evidence="direct")
        held = fitness(self.p, before)
        self.assertFalse(held["catalog"]["eligible"])
        self.assertIn("child_only", held["questions"]["early"]["blocked_by"])
        new = snapshot(self.p, freeze(self.p, "flagged", plan(self.p, STREAM)))
        truth = study.stream_truth(new, a)
        self.assertFalse(truth["events"])
        self.assertEqual(truth["windows"][0]["status"], "stale")
        self.assertIsNone(fitness(self.p, new)["details"]["windows"][0]["observed_ns"])

    def test_composite_annotation_never_reclassifies_the_source_interval(self):
        a = self.general(0)
        boxes = {0: Box(11, 34, 19, 18), 11: Box(22, 34, 19, 18)}
        child = render(self.p, a, "제거", Recipe(0, 12, motion=Motion("remove", boxes, {})))
        grandchild = render(self.p, child, "자르기", Recipe(1, 11))
        self.book.save(grandchild, Label("합성", "공", "표적", 0, 10), "QA")
        result = fitness(self.p, plan(self.p, STREAM))
        self.assertNotIn("child_only", result["findings"])
        self.assertTrue(result["questions"]["false_alarm"]["meets_checks"])

    def test_clock_reset_between_consecutive_files_suppresses_false_denominator(self):
        self.event(1, recording="same")
        other = self.general(2, recording="same", first_ordinal=32)
        result = fitness(self.p, plan(self.p, STREAM))
        self.assertIsNone(result["details"]["windows"][0]["observed_ns"])
        for q in ("early", "false_alarm"):
            self.assertIn("clock_order", result["questions"][q]["blocked_by"])
        clock = measured(self.p, other)
        for row in clock["rows"]:
            row[3] += 12*MS
            row[4] += 12*MS
        clock.pop("sha256")
        clock["sha256"] = digest(clock)
        self.p.save_work(other, "capture", clock)
        updated = fitness(self.p, plan(self.p, STREAM))
        self.assertNotIn("clock_order", updated["findings"])
        for row in clock["rows"]:
            row[2:5] = ["missing", None, None]
        clock.pop("sha256")
        clock["sha256"] = digest(clock)
        self.p.save_work(other, "capture", clock)
        with self.assertRaisesRegex(ValueError, "측정된 구간"):
            fitness(self.p, plan(self.p, STREAM))

    def test_order_contradictions_survive_excluding_the_other_file(self):
        event = self.event(0, recording="take", first_ordinal=0)
        quiet = self.general(1, recording="take", first_ordinal=12)
        for name, state in (("로컬", dict(rights="local")), ("대기", dict(rights="pending")),
                            ("보관", dict(archived=True, rights="allowed"))):
            self.p.update(event, **state)
            preview = plan(self.p, STREAM)
            self.assertEqual(set(preview.inputs), {quiet})
            live = fitness(self.p, preview)
            frozen = snapshot(self.p, freeze(self.p, name, preview))
            window, = study.stream_truth(frozen, quiet)["windows"]
            self.assertEqual(window["status"], "agreed")
            self.assertIsNone(window["decision"])
            self.assertIn("시계", " ".join(window["reasons"]))
            for result in (live, fitness(self.p, frozen)):
                self.assertIn("clock_order", result["questions"]["false_alarm"]["blocked_by"])
                item, = result["details"]["windows"]
                self.assertIsNone(item["observed_ns"])
                self.assertFalse(item["confirmed"])
                self.assertEqual(item["clock_order"]["clock_reversal_from"], event)

    def test_damaged_clock_in_excluded_evidence_cannot_restore_ordinary_time(self):
        event = self.event(0, recording="take", first_ordinal=0)
        quiet = self.general(1, recording="take", first_ordinal=12)
        self.p.update(event, rights="pending")
        self.assertFalse(fitness(self.p, plan(self.p, STREAM))["questions"]["false_alarm"]["meets_checks"])
        table = self.p.work(event, "capture")
        table["rows"][4][1] += 1
        self.p.save_work(event, "capture", table)
        preview = plan(self.p, STREAM)
        self.assertEqual(set(preview.inputs), {quiet})
        damaged = fitness(self.p, preview)
        self.assertFalse(damaged["questions"]["false_alarm"]["meets_checks"])
        item, = damaged["details"]["windows"]
        self.assertEqual(item["status"], "stale")
        self.assertFalse(item["confirmed"])
        self.assertIsNone(item["observed_ns"])
        self.assertIn(event, " ".join(item["reasons"]))
        self.assertIn("PTS", " ".join(item["reasons"]))
        self.assertFalse(study.cases(self.p, asset=quiet, blind=True)[0]["reasons"])
        with self.assertRaisesRegex(ValueError, "PTS"):
            freeze(self.p, "손상", preview)
        # A corrected clock restores eligibility if the measurements are ordered.
        table = measured(self.p, event)
        for row in table["rows"]:
            row[3] -= 12*MS
            row[4] -= 12*MS
        table.pop("sha256")
        table["sha256"] = digest(table)
        self.p.save_work(event, "capture", table)
        repaired = fitness(self.p, plan(self.p, STREAM))
        self.assertTrue(repaired["questions"]["false_alarm"]["meets_checks"])
        self.assertIsNotNone(repaired["details"]["windows"][0]["observed_ns"])

    def test_earlier_ordinary_time_held_by_later_unselected_mark_and_rechecked_on_freeze(self):
        quiet = self.general(0, recording="take", first_ordinal=0)
        old = snapshot(self.p, freeze(self.p, "일반", plan(self.p, STREAM)))
        event = self.source(1, recording="take", first_ordinal=12)
        selected = plan(self.p, STREAM)
        report = fitness(self.p, selected)
        self.assertFalse(report["details"]["windows"][0]["confirmed"])
        version = snapshot(self.p, freeze(self.p, "미작업도 입력에 포함", selected))
        self.assertIsNone(study.stream_truth(version, quiet)["windows"][0]["decision"])
        self.assertTrue(fitness(self.p, version)["catalog"]["eligible"])
        self.p.update(event, rights="pending")
        self.assertTrue(fitness(self.p, plan(self.p, STREAM))["questions"]["false_alarm"]["meets_checks"])
        self.book.save(event, Label("E", "공", "표적", 1, 9), "QA")
        self.assertFalse(fitness(self.p, old)["catalog"]["eligible"])
        quiet_case, = study.cases(self.p, asset=quiet)
        self.assertEqual(quiet_case["clock_order"]["clock_reversal_to"], event)
        self.assertNotIn("clock_order", study.cases(self.p, asset=quiet, blind=True)[0])
        self.assertIsNone(fitness(self.p, plan(self.p, STREAM))["details"]["windows"][0]["observed_ns"])
        clock = measured(self.p, event)
        for row in clock["rows"]:
            # Overlapping uncertainty alone does not reverse either bound.
            row[3] += 11*MS + 1
            row[4] += 11*MS + 1
        clock.pop("sha256")
        clock["sha256"] = digest(clock)
        self.p.save_work(event, "capture", clock)
        self.assertTrue(fitness(self.p, plan(self.p, STREAM))["questions"]["false_alarm"]["meets_checks"])

    def test_clock_order_marks_all_involved_files_in_both_directions(self):
        rows = [(i*12, (i+1)*12, i) for i in range(4)]
        for starts in ((0, -5, 7, 20), (0, 12, 3, 25)):
            clocks = {k: dict(clock_id="1", reference="exposure_start",
                              rows=[[i, None, "measured", (a+i)*20, (a+i)*20+10] for i in range(12)])
                      for k, a in enumerate(starts)}
            parts = list(fitness_time.segments(rows, clocks))
            affected = [p["asset"] for p in parts if "clock_reversal_to" in p or "clock_reversal_from" in p]
            self.assertEqual(affected, [0, 1, 2])
        clocks[2]["clock_id"] = "unrelated"
        self.assertFalse(any("clock_reversal_from" in p for p in fitness_time.segments(rows, clocks)))

    def test_hold_for_new_draft_or_group_merge_keeps_original_counts(self):
        a = self.event(1)
        b = self.event(2, safe=True)
        self.general(3)
        frozen = snapshot(self.p, freeze(self.p, "기준", plan(self.p, STREAM)))
        self.book.save(a, Label("신규", "공", "표적", 10, 12), "QA")
        report = fitness(self.p, frozen)
        self.assertTrue(report["catalog"]["eligible"])
        self.assertEqual(report["counts"]["train"]["labels"], 2)
        self.assertIn("live_label_change", report["questions"]["false_alarm"]["blocked_by"])
        save_decision(self.p, a, b, "together")
        report = fitness(self.p, frozen, min_groups=3)
        self.assertEqual(report["counts"]["train"]["groups"], 3)
        self.assertEqual(report["relationships"]["independent_groups"]["train"], 2)
        self.assertIn("few_groups", report["questions"]["contact"]["blocked_by"])
        with self.assertRaises(Conflict):
            fitness(self.p, dict(frozen, name="변조"))

    def test_seen_session_on_excluded_or_renamed_asset_still_counts_for_usage(self):
        a = self.source(1)
        self.p.update(a, session="Test 1")
        key = freeze(self.p, "used", plan(self.p, STREAM))
        study.register_use(self.p, key, "QA", "train", "training", "run")
        self.p.update(a, session="새 이름")
        c = self.event(2)
        self.p.update(c, session="test 1")
        assignment = {a: "train", c: "test"}
        report = fitness(self.p, plan(self.p, Policy(ratios=(0, 0, 1), group_sessions=False),
                                      assignment=assignment))
        self.assertIn("prior_use", report["questions"]["risk"]["blocked_by"])
        self.assertEqual(report["details"]["use"][0]["affected_splits"], ["test"])

    def test_recheck_free_text_on_plan_release_and_restore_without_changing_the_ledger(self):
        words = ["판정 불가", "판독 불가", "측정 불가", "미측정", "불확실", "북서 20°"]
        for i, text in enumerate(words):
            self.event(i, direction=text)
        preview = plan(self.p, STREAM)
        live = fitness(self.p, preview)
        key = freeze(self.p, "before", preview)
        frozen = snapshot(self.p, key)
        saved = digest(frozen)
        archive = self.root / "test.vrset"
        export_bundle(self.p, key, archive)
        restored = restore_bundle(archive, self.root / "copy")
        for r in (live, fitness(self.p, frozen), fitness(restored, snapshot(restored, key), measurement_only=True)):
            train = r["profiles"]["train"]
            self.assertFalse(train["physical_direction"])
            self.assertEqual(train["confirmed_events"]["physical_direction"], 0)
            self.assertEqual(train["confirmed_events"]["hit"], len(words))
            self.assertEqual(r["findings"]["missing_direction"]["count"], len(words))
            self.assertFalse(r["questions"]["physical_direction"]["meets_checks"])
            self.assertTrue(r["questions"]["early"]["meets_checks"])
        self.assertEqual(saved, digest(frozen))
        self.assertCountEqual([r["decision"]["physical_direction"] for r in study.cases(restored)], words)

    def test_declared_codes_and_legacy_spelling_use_stable_direction_bins(self):
        for i, word in enumerate(("+x", "+X", "＋Ｘ")):
            self.event(i, direction=word)
        r = fitness(self.p, plan(self.p, STREAM))
        self.assertEqual(r["profiles"]["train"]["physical_direction"], {"+X": 3})
        self.assertIn("one_physical_direction", r["findings"])
        self.assertTrue(r["questions"]["physical_direction"]["meets_checks"])
        protocol = dict(PROTOCOL, version="2", direction_codes=["북서 20°", "↙"])
        for i, code in enumerate(protocol["direction_codes"], 3):
            self.event(i, direction=code, protocol=protocol)
        r = fitness(self.p, plan(self.p, STREAM))
        self.assertEqual(r["profiles"]["train"]["physical_direction"], {"+X": 3, "북서 20°": 1, "↙": 1})
        self.assertIn("mixed_protocols", r["questions"]["physical_direction"]["blocked_by"])

    def test_unknown_direction_or_session_does_not_confirm_an_independent_measurement(self):
        for i, value in enumerate(("UNKNOWN", "판단 불가", "미상", "")):
            self.event(i, direction=value)
        unmarked = self.source(4)
        self.p.update(unmarked, session="  ")
        r = fitness(self.p, plan(self.p, STREAM))
        self.assertEqual(r["profiles"]["train"]["confirmed_events"]["physical_direction"], 0)
        self.assertEqual(r["findings"]["missing_direction"]["count"], 4)
        self.assertIn("session_unknown", r["questions"]["physical_direction"]["blocked_by"])

    def test_evidence_permission_for_event_only_and_outdated_plan(self):
        a = self.source(1, recording="same")
        b = self.source(2, recording="same", camera="B")
        self.p.update(b, role="reference", rights="pending")
        self.p.align(a, b, [[1, 1], [9, 9]])
        record = self.approved(a, "e1", evidence="sensor", criterion=PROTOCOL["risk_rule"])
        proof = dict(PROOF, kind="multiview", reference=b, sha256=None)
        case = study.prepare_case(self.p, a, "QA", PROTOCOL, proof, label=record.id, revision=record.rev)
        read(self.p, case["id"], dict(NEAR, outcome="hit", passage="unknown", contact=[7, 9]))
        preview = plan(self.p, Policy(ratios=(1, 0, 0)))
        self.assertIn("reference_rights", fitness(self.p, preview)["questions"]["contact"]["blocked_by"])
        frozen = snapshot(self.p, freeze(self.p, "old", preview))
        self.p.update(b, rights="allowed")
        self.assertIn("reference_rights", fitness(self.p, frozen)["questions"]["contact"]["blocked_by"])
        with self.assertRaises(Conflict):
            fitness(self.p, preview)

    def test_exact_lead_and_ordinary_duration_and_caller_conditions(self):
        a = self.event(1)
        self.event(2, safe=True)
        self.general(3)
        preview = plan(self.p, STREAM)
        report = fitness(self.p, preview, min_before_ms=6, min_after_ms=3, min_events=2, min_groups=3)
        self.assertTrue(all(r["meets_checks"] for r in report["questions"].values()), report["findings"])
        self.assertEqual(report["profiles"]["train"]["confirmed_events"],
                         dict(danger=1, safe=1, hit=1, clear=1, physical_direction=2))
        self.assertEqual((report["counts"]["train"]["frames"], report["counts"]["train"]["events"]), (36, 2))
        item, = (e for e in report["details"]["events"] if e["asset"] == a)
        lead = item["lead"]
        self.assertEqual(lead["capture"]["before_ns"], [7*MS-9, 7*MS+8])
        self.assertEqual(lead["capture"]["observable_ns"], lead["capture"]["before_ns"])
        self.assertEqual(lead["capture"]["after_ns"], [4*MS-8, 4*MS+9])
        self.assertEqual((lead["pre_event_frames"], lead["post_event_frames"]), (0, 2))
        self.assertEqual(lead["display"]["before_s"], str(self.p.index(a).timeline.times[7]))
        window, = report["details"]["windows"]
        self.assertEqual(window["observed_ns"], [7*MS-10, 7*MS+10])
        key = freeze(self.p, "실험", preview)
        frozen = fitness(self.p, snapshot(self.p, key))
        for field in ("counts", "profiles", "details", "relationships", "questions"):
            self.assertEqual(frozen[field], report[field])
        harder = fitness(self.p, snapshot(self.p, key), min_before_ms=7, min_after_ms=4, min_events=3, min_groups=4)
        self.assertTrue({"short_before", "short_after", "few_events", "few_groups"}
                        <= set(harder["questions"]["early"]["blocked_by"]))

    def test_reference_in_gap_unknown_and_one_frame_ordinary_have_no_denominator(self):
        self.event(1, gap=4)
        self.general(2, gap=6)
        a = self.source(3)
        short = study.prepare_case(self.p, a, "QA", PROTOCOL, PROOF, start=1, stop=2)
        read(self.p, short["id"], SAFE)
        study.prepare_case(self.p, a, "QA", PROTOCOL, PROOF, start=3, stop=10)
        report = fitness(self.p, plan(self.p, STREAM))
        self.assertIsNone(report["details"]["events"][0]["lead"]["capture"])
        self.assertTrue(all(x["observed_ns"] is None for x in report["details"]["windows"]))
        self.assertIn("incomplete_clock", report["questions"]["early"]["blocked_by"])
        self.assertIn("no_ordinary_time", report["questions"]["false_alarm"]["blocked_by"])
        self.assertEqual(report["findings"]["ordinary_time"]["count"], 2)
        self.assertEqual(report["findings"]["ordinary_pending"]["count"], 1)

    def test_unworked_is_not_safe_and_reading_updates_cannot_rewrite_frozen_profiles(self):
        a = self.source(1, availability="future")
        self.book.save(a, Label("X", "공", "대상", 0, 3), "QA")
        b = self.source(2)
        case = study.prepare_case(self.p, b, "QA", PROTOCOL, PROOF, start=0, stop=12)
        held = freeze(self.p, "before", plan(self.p, STREAM))
        value = snapshot(self.p, held)
        read(self.p, case["id"], SAFE)
        report = fitness(self.p, value)
        self.assertEqual(report["counts"]["train"]["safe"], 0)
        self.assertEqual(report["profiles"]["train"]["ordinary"], {"pending": 1})
        self.assertIn("availability_future", report["findings"])
        self.assertIn("excluded_on_inputs", report["findings"])
        self.assertFalse(report["catalog"]["eligible"])
        self.assertIn("catalog", report["questions"]["visual"]["blocked_by"])
        self.assertTrue(fitness(self.p, plan(self.p, STREAM))["catalog"]["eligible"])

    def test_overlap_adjacency_gaps_and_use_after_source_was_frozen(self):
        keys = [self.source(i, recording="same", first_ordinal=start) for i, start in enumerate((20, 32, 33, 46))]
        preview = plan(self.p, Policy(task="stream", ratios=(0, 0, 1)))
        self.assertEqual(len({preview.graph.groups[k] for k in keys}), 1)
        key = freeze(self.p, "test", preview)
        value = snapshot(self.p, key)
        old = fitness(self.p, value)
        self.assertEqual(old["relationships"]["segments"], dict(first=1, adjacent=1, overlap=1, gap=1))
        self.assertIn("overlap", old["questions"]["early"]["blocked_by"])
        self.assertFalse(old["uses"])
        for purpose in ("training", "tuning", "evaluation"):
            study.register_use(self.p, key, "QA", "test", purpose, "report-use")
        updated = fitness(self.p, value)
        self.assertEqual(updated["findings"]["prior_use"]["count"], 2)
        self.assertEqual(updated["findings"]["test_seen"]["count"], 1)
        self.assertTrue(updated["catalog"]["eligible"])
        self.assertEqual([v["affected_groups"] for v in updated["details"]["use"]], [1]*3)
        self.assertEqual(updated["stamp"], old["stamp"])
        self.assertNotEqual(updated["live_study_head"], old["live_study_head"])

    def test_ambiguity_coverage_diversity_and_policy_mix(self):
        a = self.event(1, first_ordinal=None)
        b = self.event(2, safe=True, protocol=dict(PROTOCOL, version="v2", risk_rule="다른 규칙"))
        preview = plan(self.p, Policy(task="stream"), assignment={a: "train", b: "test"})
        report = fitness(self.p, preview)
        for code in ("empty_split", "offset_unknown", "background_shared", "mixed_protocols", "mixed_rules"):
            self.assertIn(code, report["findings"])
        self.assertNotIn("background_shared", report["questions"]["contact"]["blocked_by"])
        strict = fitness(self.p, preview, distinct_backgrounds=True)
        self.assertIn("background_shared", strict["questions"]["contact"]["blocked_by"])
        self.assertEqual(report["relationships"]["background"]["across_splits"], 1)

    def test_object_removal_and_descendant_are_only_visual(self):
        a = self.original(0)
        boxes = {0: Box(11, 34, 19, 18), 11: Box(22, 34, 19, 18)}
        child = render(self.p, a, "제거", Recipe(0, 12, motion=Motion("remove", boxes, {})))
        grandchild = render(self.p, child, "후손", Recipe(0, 12))
        for asset in (child, grandchild):
            self.p.update(asset, rights="allowed")
        self.accept(self.book.save(grandchild, Label("합성", "공", "표면", 0, 12, basis="관측"), "QA"))
        preview = plan(self.p, Policy(composites=True, ratios=(1, 0, 0)))
        report = fitness(self.p, preview)
        self.assertEqual(report["counts"]["train"]["invalid"], 1)
        source, = report["details"]["motion"]
        self.assertEqual((source["asset"], source["selected"]), (child, False))
        self.assertEqual(source["quality"]["background_only_frames"], 12)
        self.assertIn("derivative", report["questions"]["contact"]["blocked_by"])
        self.assertTrue(report["questions"]["visual"]["meets_checks"])
        self.assertFalse(report["questions"]["replay"]["meets_checks"])

    def test_catalog_race_bad_options_and_cancel(self):
        self.original(0)
        preview = plan(self.p, STREAM)
        with patch.object(self.p, "catalog_stamp", side_effect=[1, 2]), self.assertRaises(Conflict):
            fitness(self.p, preview)
        for x in (True, -1, 1.5, "two"):
            with self.assertRaises(ValueError):
                fitness(self.p, preview, min_groups=x)
        with self.assertRaises(Cancelled):
            fitness(self.p, preview, progress=Mock(side_effect=Cancelled))


class FitnessCliTests(CliCase):
    def test_external_match_is_counted_on_the_plan_and_frozen_inside_a_private_archive(self):
        used = self.original(0)
        policy = Policy(task="stream", ratios=(0, 0, 1))
        first = freeze(self.p, "past", plan(self.p, policy))
        study.register_use(self.p, first, "QA", "test", "training", "과거 사용")
        self.p.update(used, archived=True)
        a, b = self.original(1), self.original(2)
        other = Project.create(self.root / "other")
        for key in (used, a, b):
            k = other.import_video(self.p.path(key))
            other.update(k, origin="simulation", rights="allowed", session="shared")
        path = self.root / "private.vrref"
        footprint.save(other, freeze(other, "prior", plan(other, policy)), path)
        saved = self.root / "plan.json"
        self.cli("dataset", "plan", "--task", "stream", "--ratios", 0, 0, 1, "--reference", path, "--out", saved)
        preview = self.cli("dataset", "fitness", "--plan", saved, "--details", "--min-groups", 2)["result"]
        version = self.cli("dataset", "freeze", saved, "--name", "조사", "--apply")["result"]["id"]
        value = snapshot(self.p, version)
        self.assertNotIn(str(path), dumps(value))
        evidence = value["cross_check"]
        self.assertEqual(evidence["sha256"], [file_hash(path)])
        self.assertEqual(evidence, preview["details"]["cross_check"])
        self.assertEqual(len(evidence["connected"][0]), 3)
        path.unlink()
        held = self.cli("dataset", "fitness", "--version", version, "--details", "--min-groups", 2)["result"]
        self.assertEqual((held["external_references"], held["frozen_reference_digests"]), (0, 1))
        archive = self.root / "release.vrset"
        export_bundle(self.p, version, archive)
        restored = restore_bundle(archive, self.root / "restored")
        old = fitness(restored, snapshot(restored, version), min_groups=2)
        for r in (preview, held, old):
            self.assertEqual(r["counts"]["test"]["groups"], 2)
            self.assertEqual(r["relationships"]["independent_groups"]["test"], 1)
            self.assertEqual(r["details"]["use"][0]["affected_groups"], 1)
            self.assertTrue({"prior_use", "few_groups"} <= set(r["questions"]["risk"]["blocked_by"]))
        self.assertIn("use_snapshot_missing", old["findings"])
        for broken in (dict(evidence, connected=[["x", "y"]]), dict(evidence, sha256=[]),
                       dict(evidence, connected=evidence["connected"] * 2)):
            with self.assertRaisesRegex(ValueError, "대조표"):
                verify_cross_check(dict(value, cross_check=broken))

    def test_unready_output_exit_summary_details_and_no_overwrite(self):
        self.scenario()
        out = self.root / "질문.json"
        result = self.cli("dataset", "fitness", "--summary")["result"]
        self.assertNotIn("profiles", result)
        self.assertTrue(result["questions"]["visual"]["meets_checks"])
        failure = self.cli("dataset", "fitness", "--require", "risk", "--out", out, status=5)["error"]
        self.assertEqual(failure["code"], "fitness_unmet")
        self.assertEqual(failure["details"]["unmet"], ["risk"])
        self.assertEqual(failure["details"]["report_sha256"], file_hash(out))
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        saved = json.loads(out.read_text())
        self.assertEqual(saved["format"], "visualreflex.fitness/1")
        self.assertEqual(len(saved["details"]["events"]), 4)
        self.assertEqual(saved["catalog"]["eligible"], True)
        self.assertNotIn(str(self.root), dumps(saved))
        self.cli("dataset", "fitness", "--out", out, status=4)
        self.cli("dataset", "fitness", "--min-before-ms", -1, status=2)
        self.cli("dataset", "fitness", "--details", "--summary", status=2)
        self.assertEqual(file_hash(out), failure["details"]["report_sha256"])

    def test_plan_state_rechecked_and_batch_binds_saved_and_generated_plans(self):
        self.original(0)
        path = self.root / "plan.json"
        planned = self.cli("dataset", "plan", "--task", "stream", "--out", path)["result"]
        value = self.cli("dataset", "fitness", "--plan", path, "--require", "replay", "--details")["result"]
        self.assertEqual(value["plan_sha256"], planned["plan_sha256"])
        self.assertTrue(value["details"]["sources"])
        spec = jobs(("prepare", "dataset", "plan", "--task", "stream", "--out", "plan.json"),
                    ("check", "dataset", "fitness", "--plan", "@prepare.out", "--out", "quality.json"),
                    ("prior", "dataset", "fitness", "--plan", str(path), "--summary"))
        request = self.cli("batch", "check", spec)["result"]
        root = self.root / "result"
        result = self.cli("batch", "run", spec, "--out", root, "--confirm", request["confirmation"])["result"]
        self.assertTrue(result["complete"])
        self.assertTrue(self.cli("batch", "verify", root, "--sha256", result["latest_sha256"])["result"]["valid"])
        self.original(1)
        self.assertEqual(self.cli("dataset", "fitness", "--plan", path, status=4)["error"]["code"], "plan_changed")
        version = freeze(self.p, "판본", plan(self.p, STREAM))
        current = self.cli("dataset", "fitness", "--version", version, "--require", "replay")["result"]
        self.assertEqual(current["version"], version)
