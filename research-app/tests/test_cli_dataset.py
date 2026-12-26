"""Exercise saved plans, exposure, immutable releases and private restores via scripts/vr."""
import csv
import json
from unittest.mock import patch

from cli_support import CliCase
from visualreflex.cli import dataset
from visualreflex.cli.common import Context, Problem
from visualreflex.cli.main import catalogue
from visualreflex.dataset import Policy, plan
from visualreflex.distribution import distribution
from visualreflex.exchange import _FrameAudit, event_rows, export_research, verify_research, write_events
from visualreflex.labels import LabelBook
from visualreflex.media import Cancelled
from visualreflex.project import Project
from visualreflex.releases import freeze, snapshot, versions


class DatasetCliTests(CliCase):
    def test_policy_selection_group_move_and_reviewed_plan(self):
        a, b, c, d, m, _ = self.scenario()
        path = self.root / "가안.json"
        first = self.cli("dataset", "plan", "--task", "risk", "--ratios", 6, 2, 2, "--seed", -4,
                         "--out", path)["result"]
        expected = plan(self.p, Policy(task="risk", ratios=(6, 2, 2), seed=-4))
        self.assertEqual((first["stamp"], first["inputs"], first["events"]), (expected.stamp, 3, 2))
        self.assertEqual(first["excluded"], {"참조용 영상": 1, "위험 판단 불가": 1})
        self.assertTrue(any("한 사건" in note for note in first["warnings"]))
        checked = self.cli("dataset", "check", "-", stdin=path.read_text())["result"]
        self.assertEqual(checked["stamp"], expected.stamp)
        rows = self.cli("dataset", "selection", path, "--status", "excluded")["result"]
        self.assertEqual({r["asset"] for r in rows["items"]}, {b, d})
        final = self.root / "결정.json"
        self.cli("dataset", "plan", "--from-plan", path, "--move", f"{m}=test", "--out", final)
        group, = self.cli("dataset", "groups", final, "--video", "원본 0")["result"]["items"]
        self.assertEqual((group["split"], group["inputs"], group["locked"]), ("test", 2, False))
        self.assertEqual({r["asset"] for r in group["members"] if r["reasons"]}, {a, b, m})
        result = self.cli("dataset", "freeze", final, "--name", "1차", "--apply")["result"]
        locked = snapshot(self.p, result["id"])["exposure"]
        self.assertEqual(set(locked), {a, b, c, m})
        self.assertEqual({locked[x] for x in (a, b, m)}, {"test"})
        blocked = self.root / "분할 변경.json"
        error = self.cli("dataset", "plan", "--from-version", "1차", "--move", f"{b}=train",
                         "--out", blocked, status=5)["error"]
        self.assertEqual(error["code"], "split_locked")
        self.assertNotIn("out", error["details"])
        self.assertFalse(blocked.exists())
        self.cli("dataset", "freeze", final, "--name", "낡은 계획", "--apply", status=4)
        self.assertEqual(len(versions(self.p)), 1)

    def test_empty_selection_policy_rights_and_saved_plan_integrity(self):
        a = self.original(1)
        self.approved(a, "기록")
        self.p.update(a, rights="local")
        path = self.root / "검토.json"
        problem = self.cli("dataset", "plan", "--out", path, status=5)["error"]
        self.assertEqual(problem["code"], "plan_blocked")
        reason = problem["details"]
        self.assertEqual(reason["out"], str(path.resolve()))
        self.assertEqual(reason["inputs"], 0)
        self.assertTrue(any("--local" in note for note in reason["warnings"]))
        self.cli("dataset", "check", path, status=5)
        self.cli("dataset", "freeze", path, "--name", "차단", "--apply", status=5)
        self.cli("dataset", "plan", "--local", "--no-simulations", status=5)
        self.cli("dataset", "plan", "--ratios", 0, 0, 0, status=2)
        good = self.root / "통과.json"
        self.cli("dataset", "plan", "--local", "--out", good)
        tampered = json.loads(good.read_text())
        tampered["assignment"][a] = "val"
        self.cli("dataset", "freeze", json.dumps(tampered), "--name", "변조", "--apply", status=5)
        self.p.update(a, notes="새 메모")
        self.cli("dataset", "freeze", good, "--name", "변경", "--apply", status=4)
        self.assertFalse(versions(self.p))

    def test_external_exposure_alignment_persists_and_changes_block_freeze(self):
        a = self.original(1)
        self.approved(a, "과거")
        before = plan(self.p)
        prior = Project.create(self.root / "별도 프로젝트")
        other = prior.import_video(self.root / "1.mov")
        prior.update(other, rights="allowed", origin="simulation")
        # Build a separate project's actual release, using different local IDs.
        book = LabelBook(prior)
        r = book.save(other, before.revisions[next(iter(before.included))].label, "작성")
        r = book.transition(r.id, r.rev, "submitted", "작성")
        book.transition(r.id, r.rev, "approved", "검수")
        key = freeze(prior, "과거", plan(prior, assignment={other: "test"}))
        folder = self.root / "이전 출력"
        export_research(prior, key, folder)
        source = folder / "dataset.json"
        blocked, aligned = self.root / "보류.json", self.root / "맞춤.json"
        error = self.cli("dataset", "plan", "--reference", source, "--out", blocked, status=5)["error"]
        self.assertEqual(error["details"]["comparison"]["changes"], {before.graph.groups[a]: "test"})
        diff, = self.cli("dataset", "check", blocked, status=5)["error"]["details"]["evidence"]["items"]
        self.assertEqual((diff["reference"], diff["row"], diff["reason"]), (0, 1, "assignment_diff"))
        self.assertEqual((diff["record"]["event"], diff["record"]["asset"], diff["record"]["release"]),
                         ("과거", other, key))
        self.assertEqual(diff["same_file"][0]["id"], a)
        self.assertIsNone(diff["local_groups"][0]["locked"])
        result = self.cli("dataset", "plan", "--from-plan", blocked, "--align", "--out", aligned)["result"]
        self.assertEqual((result["counts"]["test"]["assets"], result["comparison"]["matched"]), (1, 1))
        self.assertEqual(self.cli("dataset", "check", aligned)["result"]["evidence"]["total"], 0)
        match, = self.cli("dataset", "check", aligned, "--include-matches")["result"]["evidence"]["items"]
        self.assertEqual((match["reason"], match["local_groups"][0]["split"]), ("match", "test"))
        body = source.read_bytes()
        source.write_bytes(body + b" ")
        self.cli("dataset", "freeze", aligned, "--name", "바뀜", "--apply", status=4)
        source.write_bytes(body)
        self.assertFalse(versions(self.p))
        self.cli("dataset", "freeze", aligned, "--name", "일치", "--apply")
        row, = event_rows(snapshot(prior, key))
        conflict = self.root / "다른 기록.csv"
        write_events(conflict, [dict(row, split="train")])
        review = self.root / "충돌.json"
        self.cli("dataset", "plan", "--reference", conflict, "--out", review, status=5)
        locked, = self.cli("dataset", "check", review, status=5)["error"]["details"]["evidence"]["items"]
        self.assertEqual((locked["reason"], locked["local_groups"][0]["locked"]), ("locked_conflict", "test"))
        self.assertEqual(locked["record"]["stop"], row["data"]["stop"])
        two = self.root / "교차.json"
        error = self.cli("dataset", "plan", "--reference", source, "--reference", conflict,
                         "--align", "--out", two, status=5)["error"]
        self.assertTrue(error["details"]["comparison"]["conflicts"])
        for i in range(2):
            part = self.cli("dataset", "check", two, "--limit", 1, "--offset", i, status=5)["error"]["details"]
            evidence = part["evidence"]
            self.assertEqual((evidence["total"], evidence["next_offset"]), (2, None if i else 1))
            joined, = evidence["items"]
            self.assertEqual((joined["reference"], joined["reason"]), (i, "reference_conflict"))
            self.assertEqual(set(joined["reference_splits"]), {"train", "test"})
        self.assertEqual(len(versions(self.p)), 1)

    def test_distribution_export_archive_restore_and_current_eligibility(self):
        a, _, _, _, _, _ = self.scenario()
        key = freeze(self.p, "시점 1", plan(self.p))
        expected = distribution(snapshot(self.p, key))
        report = self.root / "표.csv"
        result = self.cli("dataset", "distribution", "--version", "시점 1", "--out", report)["result"]
        self.assertEqual(result["counts"], expected.counts)
        with report.open(encoding="utf-8-sig") as f:
            rows = {r["metric"]: r for r in csv.DictReader(f)}
        self.assertEqual(rows["events"]["total"], "3")
        self.assertEqual(rows["risk_unknown"]["total"], "1")
        self.assertEqual(rows["simulations"]["total"], "3")
        out, bundle, copy = self.root / "연구", self.root / "개인 보관", self.root / "복원"
        result = self.cli("release", "export", key, "--out", out)["result"]
        self.assertEqual((result["frames"], result["labels"], result["boxes"]), (40, 4, 8))
        self.assertEqual(len(list(out.rglob("*.png"))), 40)
        self.assertTrue((out / "events.csv").is_file())
        self.assertTrue((out / "events.jsonl").is_file())
        self.assertEqual(len(list((out / "annotations").glob("*.json"))), 3)
        self.assertTrue(self.cli("release", "archive", key, "--out", bundle)["result"]["private"])
        restored = self.cli("release", "restore", bundle, "--apply", project=copy)
        self.assertEqual(restored["project"]["id"], self.p.id)
        self.assertEqual(restored["result"]["version"]["sha256"], expected.stamp)
        self.assertEqual(self.cli("project", "verify", project=copy)["result"]["assets"], 5)
        original = self.cli("release", "verify", key, out, project=copy)["result"]
        self.assertTrue(original["files_valid"])
        extended = self.cli("release", "verify", key, out, "--audit-frames", project=copy)["result"]
        audit = extended.pop("frame_audit")
        self.assertEqual(extended, original)
        # The mirror has different PNGs but repeats all ten source ordinals.
        self.assertEqual(audit["total"], dict(frames=40, unique_source_frames=30, unique_png_sha256=40))
        split = snapshot(self.p, key)["assignment"][a]
        self.assertEqual(audit["by_split"][split], dict(frames=20, unique_source_frames=10, unique_png_sha256=20))
        self.assertEqual(audit["cross_split"], {k: dict(count=0, examples=[]) for k in ("source_frames", "png_sha256")})
        self.assertFalse(audit["warnings"])
        self.p.update(a, rights="pending")
        self.assertFalse(self.cli("release", "show", key)["result"]["eligible"])
        self.cli("release", "check", key, status=5)
        details = self.cli("release", "verify", key, out, "--audit-frames", status=5)["error"]["details"]
        self.assertTrue(details["files_valid"])
        self.assertFalse(details["eligible"])
        self.assertNotIn("frame_audit", details)
        failed = self.root / "금지"
        self.cli("release", "export", key, "--out", failed, status=5)
        self.assertFalse(failed.exists())
        (out / "events.csv").write_text("변경")
        self.cli("release", "verify", key, out, project=copy, status=5)
        (bundle / "manifest.sha256").write_text("변경")
        self.cli("release", "restore", bundle, "--apply", project=failed, status=5)
        self.assertFalse(failed.exists())

    def test_same_pngs_in_three_distinct_videos_are_warnings_only(self):
        # Different PTS origins and sessions, identical synthetic image sequences.
        assignment = {}
        for n, split in enumerate(("train", "val", "test")):
            a = self.original(0, session=split, start=n * 3003)
            self.approved(a, f"사건 {n}")
            assignment[a] = split
        key = freeze(self.p, "세 영상", plan(self.p, assignment=assignment))
        folder = self.root / "연구"
        export_research(self.p, key, folder)
        args = ("release", "verify", key, folder, "--audit-frames")
        result = self.cli(*args)["result"]
        self.assertTrue(result["eligible"])
        audit = result["frame_audit"]
        self.assertEqual(audit["total"], dict(frames=30, unique_source_frames=30, unique_png_sha256=10))
        self.assertEqual(audit["cross_split"]["source_frames"]["count"], 0)
        shared = audit["cross_split"]["png_sha256"]
        self.assertEqual((shared["count"], len(shared["examples"])), (10, 5))
        self.assertTrue(audit["warnings"])
        rows = [json.loads(line) for line in (folder / "frames.jsonl").read_text().splitlines()]
        for case in shared["examples"]:
            self.assertCountEqual(case["frames"], [{k: row[k] for k in ("split", "asset", "ordinal")}
                                                   for row in rows if row["sha256"] == case["sha256"]])

        def cancel(phase, i, total):
            if phase == "분할별 원본 장과 PNG 지문 대조":
                raise Cancelled()

        with self.assertRaises(Cancelled):
            verify_research(self.p, key, folder, cancel, audit_frames=True)
        # A late failure after all rows have been checked must withhold the audit.
        extra = folder / "extra"
        extra.touch()
        self.assertEqual(self.cli(*args, status=5)["error"]["code"], "research_invalid")
        extra.unlink()
        (folder / rows[-1]["file_name"]).write_bytes(b"broken")
        error = self.cli(*args, status=5)["error"]
        self.assertEqual(error["code"], "research_invalid")
        self.assertNotIn("frame_audit", error.get("details", {}))

    def test_source_overlap_counts_keys_not_pairs_or_repeated_outputs(self):
        # Normal split planning keeps a source together. Exercise the counter independently.
        audit = _FrameAudit()
        for i, split in enumerate(("test", "train", "test", "val")):
            audit.add(dict(asset=split, ordinal=i, split=split, source_root="root", source_ordinal=9,
                           sha256=f"{i:064x}"))
        result = audit.report()
        self.assertEqual(result["total"], dict(frames=4, unique_source_frames=1, unique_png_sha256=4))
        self.assertEqual(result["by_split"]["test"]["unique_source_frames"], 1)
        shared = result["cross_split"]["source_frames"]
        self.assertEqual(shared["count"], 1)
        example, = shared["examples"]
        self.assertEqual((example["source_root"], example["source_ordinal"]), ("root", 9))
        self.assertEqual({v["split"]: v["ordinal"] for v in example["frames"]}, dict(test=0, train=1, val=3))
        self.assertEqual(result["cross_split"]["png_sha256"]["count"], 0)

    def test_version_comparison_and_exposure_conflict_after_manual_review(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "첫 사건")
        first = freeze(self.p, "첫 판", plan(self.p, assignment={a: "train", b: "val"}))
        self.approved(b, "둘째 사건")
        second = freeze(self.p, "다음 판", plan(self.p, assignment={a: "train", b: "test"}))
        listing = self.cli("release", "list", "--limit", 1)["result"]
        self.assertEqual((listing["items"][0]["id"], listing["next_offset"]), (second, 1))
        diff = self.cli("release", "compare", first, second, "--kind", "added")["result"]
        self.assertEqual(diff["summary"], {"added": 1})
        self.assertEqual(diff["frames"]["test"]["added"], 10)
        self.assertEqual(diff["items"][0]["after"]["event"], "둘째 사건")
        self.cli("duplicates", "decide", a, b, "together", "--note", "같은 촬영", "--apply")
        result = self.cli("release", "check", first, status=5)["error"]
        self.assertIn("충돌", result["message"])
        self.cli("dataset", "plan", status=5)
        self.cli("release", "export", first, "--out", self.root / "누수", status=5)
        self.assertFalse((self.root / "누수").exists())
        for n, record in enumerate(event_rows(snapshot(self.p, second))):
            path = self.root / f"외부{n}.csv"
            write_events(path, [record])
            current = self.root / f"보류{n}.json"
            self.cli("dataset", "plan", "--reference", path, "--out", current, status=5)
            details = self.cli("dataset", "check", current, status=5)["error"]["details"]
            item, = details["evidence"]["items"]
            self.assertEqual(item["reason"], "locked_conflict")
            self.assertTrue(details["comparison"]["conflicts"])
            group, = item["local_groups"]
            self.assertIsNone(group["locked"])
            self.assertEqual(group["locked_splits"], ["train", "test"])

    def test_duplicates_suggestions_never_decide_and_edits_check_timestamp(self):
        a, b = self.original(0), self.original(1)
        suggested = self.cli("duplicates", "list", "--scan", "--pending")["result"]
        self.assertEqual(suggested["total"], 1)
        self.assertNotIn("a_info", suggested["items"][0])
        self.assertNotIn("samples", suggested["items"][0])
        self.assertEqual(self.cli("duplicates", "list")["result"]["total"], 0)
        pair = self.cli("duplicates", "compare", b, a)["result"]
        self.assertEqual((pair["a"], pair["b"], pair["decision"]), (b, a, None))
        self.assertTrue(pair["samples"])
        saved = self.cli("duplicates", "decide", a, b, "separate", "--note", "별도 촬영", "--apply")["result"]
        known, = self.cli("duplicates", "list", "--details")["result"]["items"]
        self.assertEqual((known["sample_basis"], known["note"]), ("relative", "별도 촬영"))
        self.assertTrue(known["samples"])
        self.cli("duplicates", "decide", b, a, "clear", "--apply", status=4)
        self.cli("duplicates", "decide", b, a, "clear", "--apply", "--expected-updated", saved["updated"])
        self.assertEqual(self.cli("duplicates", "list")["result"]["total"], 0)

    def test_cross_split_uses_frozen_inputs_but_current_decisions(self):
        a, b, ref = (self.original(i) for i in range(3))
        self.p.update(ref, role="reference")
        for asset, event in ((a, "A"), (b, "B"), (ref, "A")):
            self.approved(asset, event)
        key = freeze(self.p, "두 분할", plan(self.p, assignment={a: "train", b: "test", ref: "train"}))
        self.assertIn(ref, snapshot(self.p, key)["exposure"])
        self.original(3)  # Not present in the frozen catalog.
        command = ("duplicates", "list", "--cross-split")
        self.cli(*command, "미등록", status=3)
        self.assertEqual(self.cli(*command, key)["result"]["total"], 0)
        result = self.cli(*command, "두 분할", "--scan", "--details", "--pending")["result"]
        self.assertEqual((result["version"], result["snapshot_sha256"]), (key, versions(self.p)[0]["sha256"]))
        self.assertEqual(result["inputs"], {"train": 1, "val": 0, "test": 1})
        self.assertEqual((result["total"], result["pending_count"]), (1, 1))
        pair, = result["items"]
        self.assertTrue(pair["samples"])
        self.assertEqual({pair["a"]: pair["a_split"], pair["b"]: pair["b_split"]}, {a: "train", b: "test"})
        self.cli("duplicates", "decide", a, b, "separate", "--note", "다른 촬영", "--apply")
        current = self.cli(*command, key)["result"]
        self.assertEqual((current["pending_count"], current["items"][0]["decision"]), (0, "separate"))
        self.assertEqual(self.cli(*command, key, "--scan", "--pending")["result"]["total"], 0)
        with self.p.db(True) as db:
            db.execute("UPDATE assets SET sha256=? WHERE id=?", ("a" * 64, b))
        self.assertEqual(self.cli(*command, key, status=5)["error"]["code"], "invalid_release")

    def test_stream_cross_split_counts_unlabelled_assets_and_paginates_after_filter(self):
        a, b, c = (self.original(i) for i in range(3))
        splits = {a: "train", b: "test", c: "train"}
        key = freeze(self.p, "연속", plan(self.p, Policy(task="stream"), assignment=splits))
        for x, y in ((a, c), (a, b), (b, c)):
            self.cli("duplicates", "decide", x, y, "separate", "--apply")
        command = ("duplicates", "list", "--cross-split", key)
        result = self.cli(*command, "--limit", 1)["result"]
        self.assertEqual((result["total"], result["next_offset"], result["by_kind"]), (2, 1, {"manual": 2}))
        self.assertEqual(result["inputs"], {"train": 2, "val": 0, "test": 1})
        second = self.cli(*command, "--offset", 1)["result"]
        both = self.cli(*command, "--scan")["result"]
        for rows in (result["items"] + second["items"], both["items"]):
            self.assertEqual({frozenset((r["a"], r["b"])) for r in rows},
                             {frozenset((a, b)), frozenset((b, c))})
            self.assertTrue(all(r["a_split"] != r["b_split"] for r in rows))

    def test_duplicate_details_show_direct_parent_and_requested_order(self):
        a, _, _, _, mirror, _ = self.scenario()
        listed = self.cli("duplicates", "list", "--scan", "--pending", "--details")["result"]
        self.assertTrue(listed["warnings"])
        item, = [r for r in listed["items"] if {r["a"], r["b"]} == {a, mirror}]
        pair = self.cli("duplicates", "compare", mirror, a)["result"]
        self.assertEqual((pair["a"], pair["b"]), (mirror, a))
        self.assertTrue(pair["warnings"])
        for entry in (item, pair):
            self.assertTrue(entry["mirrored"])
            self.assertEqual(entry["sample_basis"], "visual")
            self.assertTrue(entry["samples"])
            videos = {entry[side]: entry[side + "_info"] for side in ("a", "b")}
            self.assertEqual(videos[a], dict(id=a, name="원본 0", kind="original", session="S-0", parents=[]))
            self.assertEqual(videos[mirror]["kind"], "view")
            self.assertEqual(videos[mirror]["parents"], [dict(parent=a, role="source", start=0, stop=12)])
        page = self.cli("duplicates", "list", "--scan", "--details", "--limit", 1, "--offset", 1)["result"]
        self.assertEqual(page["items"], listed["items"][1:2])

    def test_full_audit_reports_unregistered_media_and_corruption(self):
        a = self.original(0)
        self.approved(a, "시험")
        path = self.root / "계획.json"
        self.cli("dataset", "plan", "--out", path)
        unknown = self.p.root / "media" / "미등록.txt"
        unknown.write_text("검사")
        details = self.cli("project", "verify", status=5)["error"]["details"]
        self.assertEqual(details["unregistered_media"], [unknown.name])
        unknown.unlink()
        self.p.path(a).write_bytes(b"bad")
        self.cli("project", "verify", status=5)
        self.cli("dataset", "freeze", path, "--name", "오류", "--apply", status=5)
        self.assertEqual(versions(self.p), [])

    def test_plan_and_bundle_output_guards(self):
        self.approved(self.original(0), "작업")
        path = self.root / "계획.json"
        self.cli("dataset", "plan", "--out", path)
        before = path.read_bytes()
        self.cli("dataset", "plan", "--from-plan", path, "--out", path, status=4)
        self.assertEqual(path.read_bytes(), before)
        self.cli("dataset", "plan", "--from-plan", path, "--task", "contact", status=2)
        self.cli("dataset", "distribution", "--plan", path, "--out", self.p.root / "불가.csv", status=4)
        self.cli("dataset", "freeze", path, "--name", "첫판", status=2)
        self.assertFalse(versions(self.p))
        self.cli("dataset", "freeze", path, "--name", "첫판", "--apply")
        self.cli("release", "archive", "첫판", "--out", self.p.root / "보관", status=4)
        self.cli("release", "restore", self.root / "외부", "--apply", status=4)

    def test_descriptor_changed_between_review_and_freeze_rolls_back(self):
        self.approved(self.original(0), "작업")
        first = freeze(self.p, "첫판", plan(self.p))
        prior = self.root / "이전"
        export_research(self.p, first, prior)
        reference = prior / "dataset.json"
        path = self.root / "계획.json"
        self.cli("dataset", "plan", "--reference", reference, "--out", path)
        ctx = Context(self.p.root)
        ctx.project = self.p
        args = catalogue().parse_args(["dataset", "freeze", str(path), "--name", "변경 중", "--apply"])

        def changed(*args, **kwargs):
            reference.write_bytes(reference.read_bytes() + b" ")
            return freeze(*args, **kwargs)

        with patch.object(dataset, "freeze", changed), self.assertRaises(Problem) as failure:
            args._fn(ctx, args)
        self.assertEqual(failure.exception.exit, 5)
        self.assertEqual([row["id"] for row in versions(self.p)], [first])
