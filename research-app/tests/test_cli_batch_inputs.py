"""External evidence, partial work and uncertain interruption of actual CLI commands."""
from contextlib import chdir
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from unittest.mock import patch

from cli_support import CliCase
from support import movie
from test_cli_batch import jobs
from visualreflex.cli import batch, batch_inputs
from visualreflex.cli.common import Context, Problem
from visualreflex.cli.main import catalogue, invoke
from visualreflex.dataset import Policy, digest, plan
from visualreflex.exchange import export_research
from visualreflex.media import file_hash
from visualreflex.releases import freeze
from visualreflex.streams import export_stream


class BatchInputsTests(CliCase):
    def setUp(self):
        super().setUp()
        self.a = self.original(0)
        self.out = self.root / "실행 기록"

    def check(self, spec):
        return self.cli("batch", "check", spec, "--details")["result"]

    def test_exclusion_report_does_not_pin_skipped_material_or_duplicate_paths(self):
        folder = self.root / "외부"
        folder.mkdir()
        movie(folder / "first.mov")
        spec = jobs(("read", "video", "inspect", folder.name, "--recursive"),
                    ("ingest", "video", "import", folder.name, "--recursive"))
        before = self.check(spec)
        sub = folder / "보관"
        sub.mkdir()
        (sub / "manifest.json").write_text("{}")
        movie(sub / "next.mov", variant=1)
        check = self.cli("batch", "check", spec, "--summary")["result"]
        self.assertEqual(check["excluded_managed_count"], 1)
        self.assertIn("제외", check["exclusion_note"])
        self.assertEqual(check["input_files"], 1)
        self.assertEqual(check["confirmation"], before["confirmation"])
        result = self.cli("batch", "run", spec, "--out", self.out, "--confirm",
                          check["confirmation"], "--apply")["result"]
        self.assertEqual(result["excluded_managed"], [dict(path=str(sub), marker="manifest.json")])
        self.assertTrue(self.cli("batch", "verify", self.out)["result"]["same_inputs"])
        (sub / "manifest.json").rename(sub / "inventory.json")
        self.assertEqual(self.check(spec)["input_files"], 2)
        self.assertFalse(self.cli("batch", "verify", self.out)["result"]["same_inputs"])

    def test_hash_same_size_replacement_and_original_jobs_file(self):
        data = self.root / "설정.json"
        data.write_text('{"notes":"A"}')
        spec = self.root / "jobs.json"
        spec.write_text(jobs(("draft", "label", "draft", self.a, "--data=설정.json",
                              "--start", "0", "--stop", "3", "--subject", "공", "--event", "e", "--target", "t")))
        before = self.check(spec)
        self.assertEqual(before["input_files"], 2)
        entry = before["inputs"]["draft"][0]["files"][str(data)]
        self.assertEqual(entry["sha256"], file_hash(data))
        args = ("batch", "run", spec, "--out", self.out, "--apply", "--confirm")
        info = data.stat()
        data.write_text('{"notes":"B"}')
        os.utime(data, ns=(info.st_atime_ns, info.st_mtime_ns))
        error = self.cli(*args, before["confirmation"], status=4)["error"]
        self.assertEqual(error["code"], "confirmation_required")
        after = self.check(spec)
        self.assertNotEqual(after["inputs_sha256"], before["inputs_sha256"])
        copy = self.root / "다른 파일"
        copy.write_bytes(data.read_bytes())
        copy.replace(data)
        self.cli(*args, after["confirmation"], status=4)
        current = self.check(spec)
        spec.write_text(spec.read_text() + "\n")
        self.cli(*args, current["confirmation"], status=4)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.book.latest())

    def test_brace_prefixed_event_list_is_a_text_file_in_both_check_and_queue(self):
        events = self.root / "{events}.txt"
        events.write_text("E1")
        spec = jobs(("review", "review", "queue", "--events", events.name, "--out", "sheets"))
        before = self.check(spec)
        self.assertEqual(before["input_files"], 1)
        events.write_text("E2")
        error = self.cli("batch", "run", spec, "--out", self.out, "--confirm",
                         before["confirmation"], status=4)["error"]
        self.assertEqual(error["code"], "confirmation_required")
        self.assertFalse(self.out.exists())

    def test_recursive_candidates_deleted_added_or_changed_after_success(self):
        folder = self.root / "대상"
        nested = folder / "한 단계"
        nested.mkdir(parents=True)
        video = nested / "입력.mov"
        movie(video)
        spec = jobs(("read", "video", "inspect", str(folder), "--recursive"))
        before = self.check(spec)
        run = ("batch", "run", spec, "--out", self.out)
        (nested / ".hidden.mov").write_bytes(b"ignored")
        (folder / "unrelated.json").write_bytes(b"ignored")
        (folder / "링크.mov").symlink_to(video)
        self.cli(*run, "--confirm", before["confirmation"])
        check = ("batch", "verify", self.out)
        self.assertTrue(self.cli(*check)["result"]["same_inputs"])
        extra = nested / "새 영상.mkv"
        extra.write_bytes(b"new")
        report = self.cli(*check)["result"]
        self.assertTrue(report["valid"] and report["complete"])
        self.assertFalse(report["same_inputs"])
        self.assertFalse(report["resumable"])
        self.assertEqual(report["changed_inputs"], ["read"])
        self.assertEqual(report["input_differences"]["added"], dict(count=1, examples=[str(extra)]))
        self.cli(*run, "--resume", "--confirm", self.check(spec)["confirmation"], status=4)
        extra.unlink()
        self.assertTrue(self.cli(*check)["result"]["same_inputs"])
        video.unlink()
        self.assertEqual(self.cli(*check)["result"]["input_differences"]["missing"]["examples"], [str(video)])
        error = self.cli(*run, "--resume", status=4)["error"]
        self.assertEqual(error["code"], "inputs_changed")
        self.assertFalse((self.out / "000002").exists())

    def test_forwarded_manifest_rechecked_but_replaced_job_list_cannot_reuse_a_complete_run(self):
        spec = self.root / "tasks.json"
        request = jobs(("before", "project", "verify", "--out", "검사.json"),
                       ("proof", "project", "verify", "--against", "@before.manifest"),
                       ("again", "project", "verify", "--against", "@proof.manifest"))
        spec.write_text(request)
        run = ("batch", "run", spec, "--out", self.out)
        result = self.cli(*run)["result"]
        self.assertEqual(result["succeeded"], 3)
        spec.write_text(request)
        error = self.cli(*run, "--confirm", self.check(spec)["confirmation"], "--resume", status=4)["error"]
        self.assertEqual(error["details"]["blocked"], ["$jobs"])
        verification = self.cli("batch", "verify", self.out, "--sha256", result["latest_sha256"])["result"]
        self.assertFalse(verification["same_inputs"])
        self.assertEqual(verification["inputs_sha256"], result["inputs_sha256"])

    def test_asset_id_cannot_open_an_arbitrary_local_file(self):
        (self.root / self.a).write_text('{"notes":"외부 파일"}')
        spec = jobs(("item", "video", "info", self.a),
                    ("draft", "label", "draft", self.a, "--data", "@item.id"),
                    ("later", "video", "inspect", self.a))
        result = self.cli("batch", "run", spec, "--out", self.out, "--apply",
                          "--confirm", self.check(spec)["confirmation"], status=7)["error"]["details"]
        self.assertEqual(result["steps"][-1]["error"], "unverified_path")
        self.assertFalse(self.book.latest())

    def test_max_files_uses_the_union_of_candidates_at_check_time(self):
        for name in ("a.mov", "b.mov"):
            movie(self.root / name)
        request = ("load", "video", "import", "a.mov", "b.mov", "--max-files", "1")
        spec = jobs(("before", "project", "rename", "changed"), request)
        problem = self.cli("batch", "check", spec, status=2)["error"]
        self.assertEqual(problem["code"], "too_many_files")
        self.assertEqual(self.check(jobs(("load", "video", "import", "a.mov", "a.mov",
                                         "--max-files", "1")))["input_files"], 1)

    def test_nested_plan_pins_descriptor_and_events_even_when_plan_is_inline(self):
        self.approved(self.a, "첫 사건")
        version = freeze(self.p, "첫 판본", plan(self.p))
        folder = self.root / "연구용"
        export_research(self.p, version, folder)
        doc, events = folder / "dataset.json", folder / "events.jsonl"
        saved = self.root / "계획.json"
        self.cli("dataset", "plan", "--reference", doc, "--out", saved)
        spec = jobs(("source", "dataset", "plan", "--reference", str(doc)),
                    ("check", "dataset", "check", saved.read_text()),
                    ("load", "dataset", "plan", "--from-plan", str(saved)),
                    ("freeze", "dataset", "freeze", str(saved), "--name", "두 번째"))
        before = self.check(spec)
        self.assertEqual(before["input_files"], 3)
        for key, entries in before["inputs"].items():
            self.assertEqual(set(entries[-1]["files"]), {str(doc), str(events)}, key)
        events.write_bytes(events.read_bytes() + b"\n")
        self.cli("batch", "run", spec, "--out", self.out, "--confirm", before["confirmation"], "--apply", status=4)
        self.assertFalse(self.out.exists())

    def test_configuration_files_and_selected_directory_members(self):
        for name in ("events.txt", "motion.json", "queue.json", "clock.csv", "pairs.json", "coco.json",
                     "frames/frames.json", "frames/frame-1.png", "frames/skip.txt", "sheet/manifest.json",
                     "sheet/0.png", "release/dataset.json", "release/train/1.png"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"example")
        spec = jobs(("motion", "edit", "plan", self.a, "--motion", "motion.json"),
                    ("render", "edit", "render", self.a, "--queue=queue.json"),
                    ("clock", "clock", "import", self.a, "clock.csv"),
                    ("sync", "sync", "set", self.a, "other", "--pairs", "pairs.json"),
                    ("literal", "sync", "set", self.a, "other", "--pairs", "[[0,1]]"),
                    ("queue", "review", "queue", "--events", "events.txt", "--out", "queue"),
                    ("frames", "frame", "verify", self.a, "frames/frames.json"),
                    ("labels", "label", "import", "coco.json", "--frames", "frames", "--video", self.a),
                    ("verify", "review", "verify", "sheet/manifest.json"),
                    ("release", "release", "verify", "version", "release"))
        result = self.check(spec)
        self.assertEqual(result["input_files"], 12)
        self.assertNotIn("literal", result["inputs"])
        self.assertEqual({key: sum(len(row["files"]) for row in rows) for key, rows in result["inputs"].items()},
                         dict(motion=1, render=1, clock=1, sync=1, queue=1, frames=2, labels=3, verify=2, release=2))

    def test_stream_directory_changes_block_reuse_even_with_a_fresh_confirmation(self):
        version = freeze(self.p, "연속", plan(self.p, Policy(task="stream")))
        folder = self.root / "연속.vrstream"
        pin = export_stream(self.p, version, folder)["manifest_sha256"]
        verify = ("stream", "verify", version, folder.name, "--sha256", pin)
        spec = jobs(("proof", *verify), ("clip", "video", "inspect", "clip.mov"),
                    ("rename", "project", "rename", "완료"))
        run = ("batch", "run", spec, "--out", self.out, "--apply", "--confirm")
        before = self.check(spec)
        result = self.cli(*run, before["confirmation"], status=7)["error"]["details"]
        check = ("batch", "verify", self.out, "--sha256", result["latest_sha256"])
        self.assertTrue(self.cli(*check)["result"]["same_inputs"])
        inputs = folder / "inputs"
        extra = inputs / "추가"
        empty = next(split for split in inputs.iterdir() if not any(split.iterdir()))
        extra.mkdir()
        self.assertEqual(self.cli(*verify, status=5)["error"]["code"], "stream_invalid")
        current = self.check(spec)
        self.assertNotEqual(current["confirmation"], before["confirmation"])
        self.assertEqual(current["input_files"], before["input_files"])
        report = self.cli(*check)["result"]
        self.assertTrue(report["valid"] and report["pinned"])
        self.assertFalse(report["same_inputs"] or report["resumable"])
        self.assertEqual(report["changed_inputs"], ["proof"])
        self.assertEqual(report["input_differences"]["added"], dict(count=1, examples=[str(extra)]))
        extra.rmdir()
        empty.rmdir()
        self.cli(*verify, status=5)
        report = self.cli(*check)["result"]
        self.assertEqual(report["input_differences"]["missing"], dict(count=1, examples=[str(empty)]))
        movie(self.root / "clip.mov")
        error = self.cli(*run, self.check(spec)["confirmation"], "--resume", status=4)["error"]
        self.assertEqual(error["details"]["blocked"], ["proof"])
        self.assertFalse((self.out / "000002").exists())
        self.assertEqual(self.cli("project", "status")["project"]["name"], self.p.name)
        empty.mkdir()
        resumed = self.cli(*run, self.check(spec)["confirmation"], "--resume")
        self.assertEqual([row["id"] for row in resumed["result"]["steps"]], ["clip", "rename"])
        self.assertEqual(resumed["project"]["name"], "완료")

    def test_stream_output_directories_are_covered_by_the_producer_receipt(self):
        version = freeze(self.p, "연속", plan(self.p, Policy(task="stream")))
        spec = jobs(("export", "stream", "export", version, "--out", "입력"),
                    ("proof", "stream", "verify", version, "@export.out"),
                    ("clip", "video", "inspect", "clip.mov"))
        run = ("batch", "run", spec, "--out", self.out)
        result = self.cli(*run, status=7)["error"]["details"]
        self.assertEqual(result["succeeded"], 2)
        folder = self.out / "000001/export/files/입력"
        (folder / "inputs/extra").mkdir()
        check = ("batch", "verify", self.out, "--sha256", result["latest_sha256"])
        self.assertEqual(self.cli(*check, status=5)["error"]["code"], "invalid_run")
        movie(self.root / "clip.mov")
        self.assertEqual(self.cli(*run, "--resume", status=5)["error"]["code"], "invalid_run")
        self.assertFalse((self.out / "000002").exists())

    def test_verification_folders_cannot_be_links_even_when_given_a_manifest(self):
        folder = self.root / "자료"
        folder.mkdir()
        for name in ("manifest.json", "frames.json"):
            (folder / name).write_text("{}")
        link = self.root / "링크"
        link.symlink_to(folder)
        for command in (("stream", "verify", "version", link.name),
                        ("release", "verify", "version", link.name),
                        ("frame", "verify", self.a, "링크/frames.json"),
                        ("review", "verify", "링크/manifest.json")):
            with self.subTest(command=command):
                error = self.cli("batch", "check", jobs(("proof", *command)), status=2)["error"]
                self.assertIn("링크", error["message"])

    def test_missing_layout_in_earlier_receipt_allows_verification_but_not_reuse(self):
        version = freeze(self.p, "연속", plan(self.p, Policy(task="stream")))
        export_stream(self.p, version, self.root / "연속")
        spec = jobs(("proof", "stream", "verify", version, "연속"), ("clip", "video", "inspect", "clip.mov"))
        run = ("batch", "run", spec, "--out", self.out)
        result = self.cli(*run, status=7)["error"]["details"]
        path = Path(result["report"])
        report = json.loads(path.read_text())
        del report["inputs"]["proof"][0]["directories"]
        report["inputs_sha256"] = digest(report["inputs"])
        del report["sha256"]
        report["sha256"] = digest(report)
        path.write_text(json.dumps(report))
        check = ("batch", "verify", self.out, "--sha256", report["sha256"])
        old = self.cli(*check)["result"]
        self.assertTrue(old["valid"] and old["pinned"])
        self.assertFalse(old["same_inputs"] or old["resumable"])
        self.assertIn("하위 폴더", old["input_error"])
        movie(self.root / "clip.mov")
        error = self.cli(*run, "--resume", "--confirm", self.check(spec)["confirmation"], status=4)["error"]
        self.assertEqual(error["details"]["blocked"], ["proof"])
        self.assertIn("새 폴더", error["hint"])
        self.assertFalse((self.out / "000002").exists())
        Path(report["steps"][0]["response"]).write_text("{}")
        self.cli(*check, status=5)

    def test_research_tree_guard_detects_empty_directory_without_rehashing(self):
        folder = self.root / "판본"
        folder.mkdir()
        (folder / "dataset.json").write_text("{}")
        spec = jobs(("first", "release", "verify", "version", folder.name),
                    ("second", "release", "verify", "version", folder.name))
        args = catalogue().parse_args(["batch", "check", spec, "--details"])
        with chdir(self.root), patch.object(batch_inputs, "file_hash", wraps=file_hash) as calls:
            result = invoke(Context(self.p.root), args, {})
            (folder / "new").mkdir()
            with self.assertRaises(Problem) as changed:
                batch_inputs.guard(result["inputs"])
        self.assertEqual(changed.exception.code, "inputs_changed")
        self.assertEqual((result["input_files"], calls.call_count), (1, 1))

    def test_recheck_required_for_failed_existing_file_and_changed_read_confirm(self):
        broken = self.root / "영상.mov"
        broken.write_bytes(b"bad")
        spec = jobs(("read", "video", "inspect", str(broken)), ("ok", "project", "status"))
        run = ("batch", "run", spec, "--out", self.out, "--keep-going")
        initial = self.check(spec)
        self.cli(*run, status=7)
        movie(broken)
        self.cli(*run, "--resume", "--confirm", initial["confirmation"], status=4)
        self.cli(*run, "--resume", status=4)
        fresh = self.check(spec)
        result = self.cli(*run, "--resume", "--confirm", fresh["confirmation"])["result"]
        self.assertEqual([r["id"] for r in result["steps"]], ["read"])
        self.assertEqual(result["changed_inputs"], ["read"])

    def test_commit_checkpoint_rolls_back_changed_source_and_stops_writes(self):
        source = self.root / "원본"
        source.mkdir()
        movie(source / "첫.mov", variant=1)
        spec = jobs(("read", "video", "import", str(source)), ("after", "project", "rename", "바뀌면 안 됨"))
        token = self.check(spec)["confirmation"]
        args = catalogue().parse_args(["batch", "run", spec, "--confirm", token, "--apply", "--out", str(self.out)])
        ctx = Context(self.p.root)

        def change(phase, count, total):
            if phase == "등록 확인":
                (source / "추가.mov").write_bytes(b"added")

        ctx.progress = change
        with chdir(self.root), self.assertRaises(Problem) as error:
            invoke(ctx, args, {})
        details = error.exception.details
        self.assertEqual(details["steps"][0]["error"], "inputs_changed")
        self.assertFalse(details["resumable"])
        self.assertEqual(len(self.p.assets()), 1)
        self.assertEqual(len(list((self.p.root / "media").iterdir())), 1)
        self.assertFalse(self.cli("batch", "verify", self.out)["result"]["same_inputs"])

    def test_change_while_saving_last_output_is_not_reported_as_success(self):
        spec = jobs(("inspect", "video", "inspect", "0.mov"))
        args = catalogue().parse_args(["batch", "run", spec, "--out", str(self.out)])
        original = batch._tree

        def change(*args):
            stamp = original(*args)
            (self.root / "0.mov").unlink()
            return stamp

        with chdir(self.root), patch.object(batch, "_tree", change), self.assertRaises(Problem) as error:
            invoke(Context(self.p.root), args, {})
        self.assertEqual(error.exception.code, "inputs_changed")
        self.assertFalse(error.exception.details["resumable"])
        verification = self.cli("batch", "verify", self.out)["result"]
        self.assertTrue(verification["valid"] and verification["complete"])
        self.assertFalse(verification["same_inputs"] or verification["resumable"])

    def test_changed_response_cannot_redirect_a_later_write_or_receive_a_valid_receipt(self):
        other = self.original(1)
        spec = jobs(("which", "video", "info", self.a),
                    ("change", "video", "set", "@which.id", "--name", "wrong"))
        token = self.check(spec)["confirmation"]
        args = catalogue().parse_args(["batch", "run", spec, "--confirm", token, "--apply", "--out", str(self.out)])
        original = batch._save

        def tamper(path, body):
            result = original(path, body)
            if path.name == "response.json" and path.parent.name == "which":
                path.write_text(path.read_text().replace(self.a, other))
            return result

        with chdir(self.root), patch.object(batch, "_save", tamper), self.assertRaises(Problem) as exc:
            invoke(Context(self.p.root), args, {})
        self.assertEqual(exc.exception.code, "invalid_run")
        self.assertNotIn("wrong", [a["name"] for a in self.p.assets()])
        self.cli("batch", "verify", self.out, status=5)

    def test_batch_binds_exported_edit_queue_to_the_producers_exact_bytes(self):
        spec = jobs(("plan", "edit", "plan", self.a, "--brightness", "8", "--out", "queue.json"),
                    ("create", "edit", "render", self.a, "--queue", "@plan.queue"))
        token = self.check(spec)["confirmation"]
        args = catalogue().parse_args(["batch", "run", spec, "--confirm", token, "--apply", "--out", str(self.out)])
        original = batch._save

        def change(path, body):
            if path.name == "response.json" and path.parent.name == "plan":
                output = path.parent / "files" / "queue.json"
                data = json.loads(output.read_text())
                data["items"][0][1]["look"]["brightness"] = 15
                output.write_text(json.dumps(data))
            return original(path, body)

        with chdir(self.root), patch.object(batch, "_save", change), self.assertRaises(Problem) as exc:
            invoke(Context(self.p.root), args, {})
        self.assertEqual(exc.exception.code, "invalid_run")
        self.assertEqual(len(self.p.assets()), 1)

    def test_recheck_earlier_receipt_at_the_end_of_verification(self):
        spec = jobs(("first", "video", "info", self.a), ("second", "project", "status"))
        self.cli("batch", "run", spec, "--out", self.out)
        file = self.out / "000001" / "first" / "response.json"
        args = catalogue().parse_args(["batch", "verify", str(self.out)])
        original = batch._tree

        def change(folder, *args):
            if folder.name == "second":
                file.write_text("{}")
            return original(folder, *args)

        with chdir(self.root), patch.object(batch, "_tree", change), self.assertRaises(Problem) as exc:
            invoke(Context(self.p.root), args, {})
        self.assertEqual(exc.exception.code, "invalid_run")

    def test_input_change_reports_prior_commits_during_a_multi_video_step(self):
        source = self.root / "새 자료"
        source.mkdir()
        for n in (1, 2):
            movie(source / f"{n}.mov", variant=n)
        spec = jobs(("load", "video", "import", str(source)), ("after", "project", "rename", "stop"))
        token = self.check(spec)["confirmation"]
        args = catalogue().parse_args(["batch", "run", spec, "--confirm", token, "--apply", "--out", str(self.out)])
        ctx = Context(self.p.root)

        def change(phase, *_):
            if phase == "등록 확인" and len(self.p.assets()) == 2:
                (source / "추가.mov").write_bytes(b"late")

        ctx.progress = change
        with chdir(self.root), self.assertRaises(Problem):
            invoke(ctx, args, {})
        error = json.loads((self.out / "000001" / "load" / "response.json").read_text())["error"]
        self.assertEqual(error["code"], "inputs_changed")
        self.assertEqual(error["details"]["remaining"], 1)
        self.assertEqual(error["details"]["items"][0]["id"], self.p.assets()[-1]["id"])
        self.assertEqual(len(self.p.assets()), 2)

    def test_partial_import_does_not_allow_replacing_an_already_used_collection(self):
        source = self.root / "가져오기"
        source.mkdir()
        movie(source / "a.mov", variant=1)
        broken = source / "b.mov"
        broken.write_bytes(b"bad")
        spec = jobs(("many", "video", "import", str(source)))
        run = ("batch", "run", spec, "--out", self.out, "--apply", "--confirm")
        old = self.cli(*run, self.check(spec)["confirmation"], status=7)["error"]["details"]
        failure = json.loads(Path(old["steps"][0]["response"]).read_text())
        self.assertEqual(failure["error"]["details"]["counts"], {"created": 1, "failed": 1})
        movie(broken, variant=2)
        issue = self.cli(*run, self.check(spec)["confirmation"], "--resume", status=4)["error"]
        self.assertEqual(issue["details"]["blocked"], ["many"])
        self.assertEqual(len(self.p.assets()), 2)

    def test_same_path_sha256_once_per_capture_and_unreviewed_commands_denied(self):
        root = catalogue()
        spec = jobs(*[(f"i{i}", "video", "inspect", "0.mov") for i in range(256)])
        args = root.parse_args(["batch", "check", spec, "--summary"])
        with chdir(self.root), patch.object(batch_inputs, "file_hash", wraps=file_hash) as calls:
            result = invoke(Context(self.p.root), args, {})
        self.assertEqual((result["input_files"], calls.call_count), (1, 1))
        for group, action in (("project", "backup"), ("study", "run"), ("stream", "start"), ("label", "approve")):
            root.commands.setdefault(group, root.commands["project"]).commands[action] = root.commands["video"].commands["list"]
            args = root.parse_args(["batch", "run", jobs(("x", group, action)), "--out", str(self.out)])
            with self.assertRaises(ValueError):
                batch.parse_jobs(args)

    def test_legacy_receipt_remains_verifiable_but_cannot_be_reused(self):
        spec = jobs(("read", "project", "status"))
        result = self.cli("batch", "run", spec, "--out", self.out)["result"]
        path = self.out / "jobs.json"
        saved = json.loads(path.read_text())
        saved["format"] = batch.LEGACY
        path.write_text(json.dumps(saved))
        path = Path(result["report"])
        report = json.loads(path.read_text())
        for field in ("inputs", "inputs_sha256", "changed_inputs", "sha256"):
            del report[field]
        report.update(format=batch.LEGACY, jobs_sha256=digest(saved))
        report["sha256"] = digest(report)
        path.write_text(json.dumps(report))
        legacy = self.cli("batch", "verify", self.out, "--sha256", report["sha256"])["result"]
        self.assertTrue(legacy["valid"])
        self.assertIsNone(legacy["same_inputs"])
        self.assertFalse(legacy["resumable"])
        self.cli("batch", "run", spec, "--out", self.out, "--resume", status=5)
        saved["format"] = "visualreflex.batch/999"
        (self.out / "jobs.json").write_text(json.dumps(saved))
        self.assertIn("999", self.cli("batch", "verify", self.out, status=5)["error"]["message"])

    def test_sigkill_after_actual_import_commit_before_response_blocks_blind_replay(self):
        movie(self.root / "1.mov", variant=1)
        spec = jobs(("import", "video", "import", "1.mov"), ("next", "project", "rename", "실행 금지"))
        run = ["batch", "run", spec, "--out", str(self.out), "--apply", "--confirm"]
        # A separate process stops exactly between publication and writing its first receipt.
        script = """
import os, signal, sys
from visualreflex.cli import batch
from visualreflex.cli.main import main
save = batch._save
def interrupt(path, body):
    if path.name == 'response.json' and body['ok']:
        os.kill(os.getpid(), signal.SIGKILL)
    return save(path, body)
batch._save = interrupt
sys.exit(main())
"""
        env = {**os.environ, "PYTHONPATH": str(Path(batch.__file__).resolve().parents[2])}
        child = subprocess.run([sys.executable, "-B", "-c", script, "--json", "-p", self.p.root,
                                *run, self.check(spec)["confirmation"]], env=env, cwd=self.root,
                               text=True, capture_output=True, timeout=30)
        self.assertEqual(child.returncode, -signal.SIGKILL, child.stderr)
        self.assertEqual(len(self.p.assets()), 2)
        self.assertFalse((self.out / "000001/import/response.json").exists())
        issue = self.cli(*run, self.check(spec)["confirmation"], "--resume", status=5)["error"]
        self.assertEqual(issue["code"], "invalid_run")
        self.assertEqual(issue["details"], dict(resumable=False, unverified_steps=["import"], missing_responses=["import"]))
        self.assertEqual(len(self.p.assets()), 2)
        self.assertFalse((self.out / "000002").exists())
        self.cli("project", "verify")
