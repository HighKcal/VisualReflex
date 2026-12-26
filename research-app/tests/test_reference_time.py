"""Multiview time evidence on simulated VFR clips. No real measurement or human label."""
from copy import deepcopy
import json

from cli_support import CliCase
from test_fitness import EPOCH, MS, PROOF, STREAM, measured, read
from test_study import NEAR, PROTOCOL, SAFE, SOURCE, recorded
from visualreflex import study, study_log
from visualreflex.dataset import digest, plan
from visualreflex.fitness import fitness
from visualreflex.releases import export_bundle, freeze, restore_bundle, snapshot
from visualreflex.streams import export_stream, verify_stream


class CrossCaseTimeTests(CliCase):
    """Two independently commissioned input views of one simulated event."""

    def review(self, index, contact, *, delta=0, exposure="exposure_start", clock_id="test",
               anchor=None, instant=None, event="E", reference=None):
        key = self.original(index)
        self.p.update(key, origin="recording")
        recorded(self.p, key, dict(SOURCE, camera=str(index)))
        table = measured(self.p, key)
        table.pop("sha256")
        table.update(clock_id=clock_id, reference=exposure)
        for row in table["rows"]:
            row[3] += delta
            row[4] += delta
        table["sha256"] = digest(table)
        self.p.save_work(key, "capture", table)
        proof = PROOF
        if reference:
            self.p.align(key, reference, [[0, 0], [11, 11]])
            proof = dict(PROOF, kind="multiview", reference=reference, sha256=None)
        label = self.approved(key, event, evidence="reference" if reference else "sensor",
                              reference=reference, contact=tuple(contact))
        case = study.prepare_case(self.p, key, "QA", PROTOCOL, proof, label=label.id, revision=label.rev)
        answer = dict(NEAR, outcome="hit", passage="unknown", contact=contact,
                      anchor_kind="boundary" if anchor else "contact", anchor=anchor or contact, anchor_ns=instant)
        for actor in ("A", "B"):
            study.record_reading(self.p, case["id"], actor, answer)
        return case["id"]

    def test_common_clock_rejects_disjoint_contact_even_with_shared_broad_anchor(self):
        broad = [EPOCH + 3*MS + 1, EPOCH + 7*MS + 8]
        self.review(0, [3, 4], instant=broad)
        last = self.review(1, [7, 8], instant=broad)
        listing = self.cli("study", "cases", "--details")["result"]
        self.assertIn("dataset fitness", listing["scope"])
        self.assertTrue(all(r["decision"] and r["time_candidates"] for r in listing["items"]))
        for case in study.cases(self.p):
            self.assertEqual(case["status"], "conflict")
            self.assertIn("촬영 시각", " ".join(case["reasons"]))
            self.assertEqual(case["decision"]["anchor_ns"], broad)
            self.assertIn("time_candidates", case)
        for case in study.cases(self.p, blind=True):
            self.assertFalse(case["reasons"])
            self.assertIsNone(case["decision"])
            self.assertNotIn("time_candidates", case)
        preview = plan(self.p, STREAM)
        live = fitness(self.p, preview)
        version = freeze(self.p, "엇갈린 근거", preview)
        frozen = snapshot(self.p, version)
        command = self.cli("dataset", "fitness", "--version", version, "--details")["result"]
        for r in (live, fitness(self.p, frozen), command):
            self.assertIn("review_conflict", r["questions"]["early"]["blocked_by"])
            self.assertFalse(any(r["profiles"]["train"]["confirmed_events"].values()))
            self.assertIn("촬영 시각", r["details"]["events"][0]["reasons"][0])
            rows = r["details"]["events"]
            self.assertEqual(sorted(e["time_candidates"]["contact"]["interval"] for e in rows), [[3, 4], [7, 8]])
            for row in rows:
                self.assertFalse(row["confirmed"])
                c = row["time_candidates"]
                self.assertEqual((c["clock_id"], c["reference"]), ("test", "exposure_start"))
                at = EPOCH + c["contact"]["interval"][0]*MS
                self.assertEqual(c["contact"]["primary_ns"], [at, at+10])
                self.assertEqual(c["contact"]["constrained_ns"], [max(at, broad[0]), min(at+10, broad[1])])
                self.assertEqual(c["contact"], c["anchor"])
        root = self.root / "out"
        result = export_stream(self.p, version, root)
        self.assertEqual(verify_stream(self.p, version, root, expected=result["manifest_sha256"])["frames"], 24)
        truths = [json.loads(path.read_text())["events"][0]["review"] for path in root.rglob("truth.json")]
        self.assertEqual([r["decision"] for r in truths], [None, None])
        self.assertTrue(all("time_candidates" not in r for r in truths))
        study.withdraw(self.p, last, "QA", "근거 재조사")
        self.assertEqual(study.cases(self.p)[0]["status"], "agreed")
        event = next(e for e in fitness(self.p, plan(self.p, STREAM))["details"]["events"] if e["case"])
        self.assertTrue(event["confirmed"])
        self.assertNotIn("time_candidates", event)
        self.assertEqual(snapshot(self.p, version), frozen)
        self.assertIn("review_conflict", fitness(self.p, frozen)["findings"])

    def test_contact_and_boundary_are_distinct_and_both_compared(self):
        self.review(0, [7, 8], anchor=[1, 2])
        other = self.review(1, [7, 8], anchor=[2, 3])
        self.assertEqual([r["status"] for r in study.cases(self.p)], ["conflict"] * 2)
        study.withdraw(self.p, other, "QA", "경계 재조사")
        self.review(2, [8, 9], anchor=[1, 2])
        self.assertEqual([r["status"] for r in study.cases(self.p)], ["conflict"] * 2)

    def test_actual_clock_and_exposure_not_ordinals_or_pts(self):
        self.review(0, [3, 4])
        self.review(1, [7, 8], delta=-4*MS + 9)
        self.review(2, [7, 8], exposure="exposure_end")
        self.review(3, [7, 8], clock_id="other")
        self.review(4, [7, 8], event="elsewhere")
        self.assertEqual([r["status"] for r in study.cases(self.p)], ["agreed"] * 5)
        self.review(5, [3, 4], delta=10)
        states = [r["status"] for r in study.cases(self.p)]
        self.assertEqual(states.count("conflict"), 3)
        self.assertEqual(states.count("agreed"), 3)

    def test_each_anchor_must_share_a_time_with_the_other_measured_interval(self):
        t = EPOCH + 3*MS
        self.review(0, [3, 4], instant=[t, t+5])
        self.review(1, [3, 4], delta=5, instant=[t, t+15])
        self.assertEqual([r["status"] for r in study.cases(self.p)], ["conflict"] * 2)

    def test_valid_paired_reference_can_narrow_a_shared_contact(self):
        ref = self.original(2)
        self.p.update(ref, origin="recording", role="reference")
        recorded(self.p, ref, dict(SOURCE, camera="side"))
        table = measured(self.p, ref)
        table.pop("sha256")
        for row in table["rows"]:
            row[3] += 6
            row[4] += 6
        table["sha256"] = digest(table)
        self.p.save_work(ref, "capture", table)
        self.review(0, [3, 4], reference=ref)
        self.assertTrue(study.cases(self.p)[0]["reference_time"]["usable"])
        self.review(1, [3, 4], delta=-4)
        self.assertEqual([r["status"] for r in study.cases(self.p)], ["conflict"] * 2)
        a = next(case for case in study.cases(self.p) if case["evidence"]["reference"])
        span = a["time_candidates"]["contact"]
        self.assertEqual(span["constrained_ns"], [EPOCH+3*MS+6, EPOCH+3*MS+10])


class ReferenceTimeTests(CliCase):
    def setUp(self):
        super().setUp()
        self.a = self.original(0)
        self.b = self.original(1)
        for key, camera in ((self.a, "A"), (self.b, "B")):
            self.p.update(key, origin="recording", role="input" if camera == "A" else "reference")
            recorded(self.p, key, dict(SOURCE, camera=camera))
            measured(self.p, key)
        self.p.align(self.a, self.b, [[0, 0], [11, 11]])
        self.proof = dict(PROOF, kind="multiview", reference=self.b, sha256=None)

    def save(self, video, table):
        table.pop("sha256", None)
        table["sha256"] = digest(table)
        self.p.save_work(video, "capture", table)

    def shift(self, ns, *, ordinals=range(12)):
        table = measured(self.p, self.b)
        for i in ordinals:
            row = table["rows"][i]
            row[3] += ns
            row[4] += ns
        self.save(self.b, table)

    def ordinary(self, protocol=PROTOCOL, start=0, stop=10):
        return study.prepare_case(self.p, self.a, "QA", protocol, self.proof, start=start, stop=stop)

    def event(self, anchor_ns, *, protocol=PROTOCOL, hit=True):
        label = self.approved(self.a, "E", evidence="reference", reference=self.b,
                              outcome="hit" if hit else "clear", contact=(7, 9) if hit else None)
        case = study.prepare_case(self.p, self.a, "QA", protocol, self.proof, label=label.id, revision=label.rev)
        answer = dict(NEAR, anchor_ns=anchor_ns)
        if hit:
            answer.update(outcome="hit", contact=[7, 9], anchor_kind="contact", passage="unknown")
        read(self.p, case["id"], answer)
        return study.cases(self.p)[0]

    def test_700_vs_1000_ms_held_on_live_release_archive_and_private_stream(self):
        for key in (self.a, self.b):
            table = self.p.work(key, "capture")
            for i, row in enumerate(table["rows"]):
                t = i * 100 * MS + (300 * MS if key == self.b and i >= 7 else 0)
                row[3:5] = [t, t + 10]
            self.save(key, table)
        case = self.event([700 * MS + 1, 700 * MS + 8])
        self.assertEqual(case["status"], "agreed")
        check = case["reference_time"]
        self.assertEqual((check["status"], check["issues"], check["worst_pair"]), ("mismatch", {"mismatch": 3}, [7, 7]))
        self.assertEqual(check["examples"][0]["delta_ns"], [300 * MS - 10, 300 * MS + 10])
        for field in ("anchor", "contact"):
            span = check["critical"][field]
            self.assertFalse(span["overlap"])
            self.assertEqual((span["reference"], span["flagged_pairs"]), ([7, 9], 2))
        self.assertFalse(study.cases(self.p, blind=True)[0]["reference_time"]["critical"])
        live = fitness(self.p, plan(self.p, STREAM))
        release = freeze(self.p, "bad sync", plan(self.p, STREAM))
        value = snapshot(self.p, release)
        archive = self.root / "archive"
        export_bundle(self.p, release, archive)
        other = restore_bundle(archive, self.root / "restored")
        for r in (live, fitness(self.p, value), fitness(other, snapshot(other, release))):
            self.assertTrue(r["questions"]["replay"]["meets_checks"])
            for question in ("contact", "risk", "physical_direction", "early"):
                self.assertIn("reference_time_mismatch", r["questions"][question]["blocked_by"])
            self.assertFalse(any(r["profiles"]["train"]["confirmed_events"].values()))
            self.assertEqual(r["details"]["events"][0]["reference_time"], check)
            self.assertNotIn("lead", r["details"]["events"][0])
        row = self.cli("study", "cases")["result"]["items"][0]
        self.assertEqual(row["reference_time_status"], "mismatch")
        self.assertNotIn("reference_time", row)
        self.assertEqual(self.cli("study", "cases", "--details")["result"]["items"][0]["reference_time"], check)
        failure = self.cli("dataset", "fitness", "--version", release, "--require", "early",
                           "--require", "physical_direction", status=5)["error"]
        self.assertEqual(set(failure["details"]["unmet"]), {"early", "physical_direction"})
        folder = self.root / "stream"
        result = export_stream(self.p, release, folder)
        verify_stream(self.p, release, folder, expected=result["manifest_sha256"])
        review = json.loads(next(folder.rglob("truth.json")).read_text())["events"][0]["review"]
        self.assertIsNone(review["decision"])
        self.assertEqual(review["reference_time_status"], "mismatch")
        self.assertNotIn("readings", review)

    def test_offset_midway_through_observation_blocks_even_with_matching_endpoints(self):
        self.shift(50, ordinals=[4])
        self.event([EPOCH + 7 * MS + 1, EPOCH + 7 * MS + 8])
        r = fitness(self.p, plan(self.p, STREAM))
        t = r["details"]["events"][0]["reference_time"]
        self.assertTrue(t["critical"]["contact"]["overlap"])
        self.assertEqual((t["issues"], t["worst_pair"]), ({"mismatch": 1}, [4, 4]))
        self.assertIn("reference_time_mismatch", r["questions"]["early"]["blocked_by"])

    def test_narrow_anchor_needs_its_own_corresponding_range_without_contact(self):
        self.shift(9)  # Each measured pair overlaps by 1 ns but the first anchor starts too late.
        case = self.event([EPOCH + 7 * MS + 1, EPOCH + 7 * MS + 8], hit=False)
        t = case["reference_time"]
        self.assertFalse(t["issues"])
        self.assertFalse(t["critical"]["anchor"]["overlap"])
        self.assertNotIn("contact", t["critical"])
        self.assertFalse(fitness(self.p, plan(self.p, STREAM))["questions"]["early"]["meets_checks"])

    def test_interframe_event_is_admissible_when_correspondence_supports_it(self):
        self.shift(9)
        start = EPOCH + 7 * MS + MS // 2
        case = self.event([start, start + 1], hit=False)
        self.assertEqual(case["reference_time"]["status"], "overlap")
        r = fitness(self.p, plan(self.p, STREAM))
        self.assertIn("reference_time_overlap", r["findings"])
        self.assertTrue(r["questions"]["early"]["meets_checks"])
        self.assertTrue(r["questions"]["physical_direction"]["meets_checks"])
        self.assertEqual(r["details"]["events"][0]["lead"]["capture"]["anchor_ns"], [start, start + 1])

    def test_pair_limit_never_waives_disjoint_recordings_or_known_contact(self):
        self.shift(3 * MS)
        protocol = dict(PROTOCOL, max_pair_skew_ns=3 * MS + 10)
        with self.assertRaisesRegex(ValueError, "의뢰 측정 구간"):
            self.ordinary(protocol, start=2, stop=4)
        self.shift(9 * MS)
        with self.assertRaisesRegex(ValueError, "접촉 후보"):
            self.event([EPOCH + 7 * MS, EPOCH + 7 * MS + 1],
                       protocol=dict(PROTOCOL, max_pair_skew_ns=9 * MS + 10))

    def test_pair_limit_does_not_imply_event_time_support(self):
        self.shift(2 * MS)
        case = self.event([EPOCH + 7 * MS + 1, EPOCH + 7 * MS + 8],
                          protocol=dict(PROTOCOL, max_pair_skew_ns=2 * MS + 10))
        t = case["reference_time"]
        self.assertFalse(t["issues"])
        self.assertFalse(t["critical"]["contact"]["overlap"])
        self.assertEqual(t["status"], "mismatch")

    def test_fitness_explains_anchor_only_failure_even_when_every_pair_passes(self):
        self.shift(50)
        start = EPOCH + 7 * MS
        instant = [start + 1, start + 8]
        self.event(instant, protocol=dict(PROTOCOL, max_pair_skew_ns=60))
        release = freeze(self.p, "anchor", plan(self.p, STREAM))
        result = self.cli("dataset", "fitness", "--version", release, "--details",
                          "--require", "early", status=5)["error"]["details"]
        example, = result["findings"]["reference_time_mismatch"]["examples"]
        self.assertEqual(example["issues"], {})
        self.assertEqual(example["critical_mismatches"], ["anchor"])
        self.assertEqual(example["max_pair_skew_ns"], example["max_abs_delta_ns"])
        spans = result["details"]["events"][0]["reference_time"]["critical"]
        self.assertEqual(spans["anchor"]["anchor_ns"], instant)
        self.assertGreater(spans["anchor"]["reference_ns"][0], instant[1])
        self.assertNotIn("anchor_ns", spans["contact"])
        self.assertTrue(spans["contact"]["overlap"])
        self.assertFalse(study.cases(self.p, blind=True)[0]["reference_time"]["critical"])

    def test_signed_pair_bounds_and_protocol_uncertainty_are_not_rounded(self):
        for invalid in (-1, "0", 0.0, False, True, None):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "max_pair_skew_ns"):
                study_log.validate_protocol(dict(PROTOCOL, max_pair_skew_ns=invalid))
        for n, (delta, limit, expected) in enumerate((
                (0, None, "overlap"), (10, None, "mismatch"), (-10, None, "mismatch"),
                (0, 0, "uncertain"), (50, 40, "mismatch"), (50, 59, "uncertain"),
                (-50, 59, "uncertain"), (-50, 60, "within_limit"), (50, 60, "within_limit"))):
            with self.subTest(delta=delta, limit=limit):
                self.shift(delta)
                protocol = dict(PROTOCOL, version=str(n))
                if limit is not None:
                    protocol["max_pair_skew_ns"] = limit
                case = self.ordinary(protocol)
                t = case["reference_time"]
                self.assertEqual(t["status"], expected)
                self.assertEqual(t["max_abs_delta_ns"], abs(delta) + 10)
                self.assertLessEqual(len(t["examples"]), 3)
                read(self.p, case["id"], SAFE)
                report = fitness(self.p, plan(self.p, STREAM))
                eligible = expected in ("within_limit", "overlap")
                self.assertEqual(report["questions"]["false_alarm"]["meets_checks"], eligible)
                self.assertEqual(report["details"]["windows"][0]["observed_ns"] is not None, eligible)
                self.assertEqual(report["profiles"]["train"]["ordinary"].get("confirmed_frames", 0),
                                 10 if eligible else 0)
                study.withdraw(self.p, case["id"], "QA", "다음 검증 조건")

    def test_unknown_missing_or_noncomparable_camera_never_supplies_observation_time(self):
        for state in ("unknown", "missing", "no_clock", "exposure", "clock_id"):
            with self.subTest(state=state):
                table = measured(self.p, self.b)
                if state in ("unknown", "missing"):
                    table["rows"][4][2:5] = [state, None, None]
                elif state == "clock_id":
                    table["clock_id"] = "independent"
                elif state == "exposure":
                    table["reference"] = "exposure_end"
                if state == "no_clock":
                    self.p.save_work(self.b, "capture", None)
                else:
                    self.save(self.b, table)
                case = self.ordinary()
                read(self.p, case["id"], SAFE)
                t = case["reference_time"]
                self.assertEqual(t["status"], "unverified")
                if state in ("unknown", "missing"):
                    self.assertEqual((t["measured_pairs"], t["issues"]), (9, {state: 1}))
                else:
                    self.assertEqual(t["clock_issue"], state)
                report = fitness(self.p, plan(self.p, STREAM))
                self.assertIn("reference_time_unverified", report["questions"]["false_alarm"]["blocked_by"])
                self.assertIsNone(report["details"]["windows"][0]["observed_ns"])
                study.withdraw(self.p, case["id"], "QA", "다음 검증 조건")

    def test_raw_pts_source_row_shape_and_order_checked_even_with_a_valid_digest(self):
        valid = self.p.work(self.b, "capture")
        for change in ("pts", "source", "order", "short", "shape", "status"):
            with self.subTest(change=change):
                table = deepcopy(valid)
                rows = table["rows"]
                if change == "pts":
                    rows[4][1] += 1
                elif change == "source":
                    table["source_sha256"] = "a" * 64
                elif change == "order":
                    rows[4][3:5] = rows[3][3:5]
                elif change == "short":
                    rows.pop()
                elif change == "shape":
                    rows[4].pop()
                else:
                    rows[4][2] = "invalid"
                self.save(self.b, table)
                with self.assertRaisesRegex(ValueError, "촬영 기록 오류"):
                    self.ordinary()
        self.save(self.b, valid)
        self.ordinary()
        table = self.p.work(self.a, "capture")
        table["rows"].pop()
        self.save(self.a, table)
        self.assertEqual(study.cases(self.p)[0]["status"], "stale")

    def test_damaged_primary_clock_rejected_before_segment_analysis(self):
        case = self.ordinary()
        read(self.p, case["id"], SAFE)
        valid = self.p.work(self.a, "capture")
        for mode in ("short", "missing_rows", "missing_id"):
            with self.subTest(mode=mode):
                table = deepcopy(valid)
                if mode == "short":
                    table["rows"][0] = []
                else:
                    del table["rows" if mode == "missing_rows" else "clock_id"]
                self.save(self.a, table)
                self.assertEqual(study.cases(self.p)[0]["status"], "stale")
                with self.assertRaisesRegex(ValueError, "기록 형식"):
                    fitness(self.p, plan(self.p, STREAM))

    def test_display_mapping_not_raw_ordinals_or_the_individual_fit_anchors(self):
        self.p.align(self.a, self.b, [[4, 0], [8, 4]])
        self.shift(4 * MS)
        case = self.ordinary(start=4, stop=9)
        self.assertTrue(case["reference_time"]["usable"])
        self.assertEqual(case["reference_time"]["worst_pair"], [4, 0])
        study.withdraw(self.p, case["id"], "QA", "대조")
        self.shift(0)
        for pairs, stop, issue, first in (
                ([[4, 0], [8, 4]], 9, 5, [4, 0]),
                ([[0, 0], [11, 7]], 10, 9, [1, 0]),
                ([[0, 0], [7, 11]], 8, 6, [2, 3]),
                ([[0, 0], [4, 6], [11, 11]], 10, 3, [0, 1])):
            with self.subTest(pairs=pairs):
                self.p.align(self.a, self.b, pairs)
                case = self.ordinary(start=pairs[0][0], stop=stop)
                t = case["reference_time"]
                self.assertEqual(t["issues"], {"mismatch": issue})
                self.assertEqual([t["examples"][0][k] for k in ("primary", "reference")], first)
                study.withdraw(self.p, case["id"], "QA", "대조")
