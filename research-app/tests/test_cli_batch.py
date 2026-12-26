"""Real command plans, mixed reads and writes, artifacts, fail-closed retry."""
from contextlib import chdir, closing
import json
from pathlib import Path
import shutil
import sqlite3

from cli_support import CliCase
from support import movie
from visualreflex.cli.common import Context, Problem
from visualreflex.cli.main import catalogue, invoke
from visualreflex.media import file_hash


def jobs(*steps):
    return json.dumps([dict(id=k, args=args) for k, *args in steps])


class BatchTests(CliCase):
    def setUp(self):
        super().setUp()
        self.a = self.original(0)
        self.out = self.root / "연구 기록"

    def test_search_and_check_reject_bad_last_step_before_writes(self):
        result = self.cli("system", "commands", "--group", "video", "--query", "가져")["result"]
        self.assertEqual([x["command"] for x in result["items"]], ["video import"])
        self.assertEqual(self.cli("system", "info")["result"]["schema"], "visualreflex.cli/1")
        for failure in (
            ("read", "video", "info", self.a, "-p/tmp"),
            ("read", "frame", "extract", self.a, "--all", "--out", "../x"),
            ("read", "frame", "extract", self.a, "--all", "--out=/tmp/x"),
            ("read", "video", "list", "--bad-flag"),
            ("read", "video", "list", "--apply"),
            ("read", "video", "list", "--help"),
            ("read", "label", "draft", self.a, "--data", "-"),
            ("read", "video", "info", "@unknown.id"),
            ("read", "batch", "run", "more"),
            ("read", "project", "create"),
            ("read", "bash", "-c", "exit 0"),
            ("change", "project", "status"),
            ("../bad", "project", "status"),
        ):
            request = jobs(("change", "video", "set", self.a, "--name", "의도하지 않은 변경"), failure)
            root = catalogue()
            with self.assertRaises((Problem, ValueError)):
                args = root.parse_args(["batch", "run", request, "--out", str(self.out), "--apply"])
                invoke(Context(self.p.root), args, {})
        self.assertFalse(self.out.exists())
        self.assertEqual(self.p.asset(self.a)["name"], "원본 0")

    def test_two_video_workflow_bound_to_confirmed_project_and_output(self):
        request = jobs(
            ("source", "video", "info", self.a, "--verify"),
            ("edit", "edit", "plan", "@source.id", "--brightness=-15,15", "--out", "편집.json"),
            ("make", "edit", "render", "@source.id", "--queue", "@edit.queue"),
            ("view", "review", "compare", "@source.id", "@make.items.0.id", "--at", "0", "--out", "확인"),
            ("confirm", "review", "verify", "@view.manifest", "--sha256", "@view.manifest_sha256"),
            ("verify", "project", "verify"),
        )
        args = ("batch", "run", request, "--out", self.out)
        self.cli(*args, status=2)
        self.cli(*args, "--apply", status=4)
        self.cli(*args, "--apply", "--keep-going", status=2)
        first = self.cli("batch", "check", request)["result"]
        self.assertTrue(first["changes_project"])
        self.p.rename("작업 중 변경")
        self.cli(*args, "--apply", "--confirm", first["confirmation"], status=4)
        self.assertFalse(self.out.exists())
        token = self.cli("batch", "check", "-", stdin=request)["result"]["confirmation"]
        result = self.cli(*args, "--apply", "--confirm", token)["result"]
        self.assertEqual(len(self.p.assets()), 3)
        self.assertTrue(result["complete"])
        payload = json.loads(Path(result["steps"][3]["response"]).read_text())
        sheet = Path(payload["result"]["sheets"][0])
        self.assertTrue(sheet.is_file())
        self.assertEqual(self.cli("batch", "verify", self.out)["result"]["attempts"], 1)
        sheet.write_bytes(b"changed")
        self.cli("batch", "verify", self.out, status=5)

    def test_collection_excludes_own_and_previous_runs_and_protects_receipts(self):
        self.p.update(self.a, rights="pending", archived=1)
        source = self.root / "원본"
        source.mkdir()
        out = source / "작업"
        request = jobs(
            ("copy", "video", "copy", self.a, "--out", "copy.mov"),
            ("reg", "video", "import", str(source), "--recursive"),
            ("tag", "video", "set", "@reg.items.0.id", "--rights", "allowed"),
        )
        (source / "jobs.json").write_text(request)
        token = self.cli("batch", "check", request)["result"]["confirmation"]
        result = self.cli("batch", "run", request, "--out", out, "--apply", "--confirm", token,
                          status=7)["error"]["details"]
        self.assertEqual([s["exit"] for s in result["steps"]], [0, 3])
        self.assertEqual(self.p.asset(self.a)["rights"], "pending")
        self.cli("video", "inspect", source, "--recursive", status=3)
        folder = out / "000001/copy/files"
        self.cli("video", "copy", self.a, "--out", folder / "new.mov", status=4)
        self.cli("video", "import", folder / "copy.mov", "--apply", status=2)
        self.assertTrue(self.cli("batch", "verify", out)["result"]["valid"])
        movie(source / "new.mov", variant=2)
        self.assertEqual(self.cli("video", "inspect", source, "--recursive")["result"]["total"], 1)
        resume = ("batch", "run", request, "--out", out, "--apply", "--resume", "--confirm")
        self.assertEqual(self.cli(*resume, token, status=4)["error"]["code"], "confirmation_required")
        self.assertFalse((out / "000002").exists())
        fresh = self.cli("batch", "check", request)["result"]["confirmation"]
        self.assertEqual(self.cli(*resume, fresh)["result"]["changed_inputs"], ["reg"])
        self.assertTrue(self.cli("batch", "verify", out)["result"]["complete"])
        self.assertEqual(self.p.asset(self.a)["rights"], "pending")
        self.assertEqual([item["rights"] for item in self.p.assets()], ["allowed"])

    def test_bounded_summary_and_pinned_attempt_at_job_limit(self):
        missing = self.root / "new.mov"
        rows = [(f"a{i}", "video", "inspect", str(missing)) for i in range(6)]
        rows += [(f"b{i}", "video", "list") for i in range(250)]
        spec = self.root / "input.json"
        spec.write_text(jobs(*rows))
        short = self.cli("batch", "check", spec, "--summary")["result"]
        self.assertEqual(short["commands"], {"video inspect": 6, "video list": 250})
        self.assertEqual(short["count"], 256)
        self.assertEqual((short["unavailable_count"], len(short["unavailable"])), (6, 5))
        self.assertNotIn("items", short)
        self.cli("batch", "check", spec, "--details", "--summary", status=2)
        self.cli("batch", "check", jobs(*rows, ("extra", "video", "list")), status=2)
        argv = ("batch", "run", spec, "--out", self.out, "--keep-going", "--summary")
        old = self.cli(*argv, status=7)["error"]["details"]
        self.assertEqual((old["succeeded"], old["failed_count"], old["pending_count"]), (250, 6, 6))
        self.assertEqual(len(old["failures"]), 5)
        self.assertNotIn("steps", old)
        self.assertEqual(len(json.loads(Path(old["report"]).read_text())["steps"]), 256)
        check = ("batch", "verify", self.out, "--summary", "--sha256")
        self.assertFalse(self.cli(*check, old["latest_sha256"])["result"]["complete"])
        movie(missing)
        new = self.cli(*argv, "--resume")["result"]
        self.assertEqual((new["succeeded"], new["reused_count"], new["pending_count"]), (256, 250, 0))
        self.assertEqual((new["input_changes"], len(new["changed_inputs"])), (6, 5))
        self.assertEqual(self.cli(*check, old["latest_sha256"], status=5)["error"]["code"], "run_changed")
        report = self.cli(*check, new["latest_sha256"])["result"]
        self.assertTrue(report["pinned"] and report["complete"] and report["same_inputs"])
        self.assertEqual(report["succeeded_count"], 256)
        same = self.cli(*argv, "--resume")["result"]
        self.assertEqual(same["reused_count"], 256)
        self.assertEqual((same["report"], same["latest_sha256"]), (new["report"], new["latest_sha256"]))

    def test_missing_input_and_resume_keep_success_receipt(self):
        temp = self.root / "입력.mov"
        request = jobs(
            ("get", "frame", "extract", self.a, "--at", "0", "--out", "sample"),
            ("file", "video", "inspect", str(temp)),
            ("check", "frame", "verify", self.a, "@get.manifest"),
        )
        args = ("batch", "run", request, "--keep-going", "--out", self.out)
        result = self.cli(*args, status=7)["error"]["details"]
        self.assertEqual([r["exit"] for r in result["steps"]], [0, 3, 0])
        self.assertFalse(self.cli("batch", "verify", self.out)["result"]["complete"])
        stamp = file_hash(Path(result["report"]))
        temp.write_bytes(self.p.path(self.a).read_bytes())
        second = self.cli(*args, "--resume")["result"]
        self.assertEqual([r["id"] for r in second["steps"]], ["file"])
        self.assertEqual(file_hash(Path(result["report"])), stamp)
        self.assertTrue(second["complete"])
        same = self.cli(*args, "--resume")["result"]
        self.assertEqual((same["steps"], same["pending"]), ([], []))
        self.assertEqual(same["report"], second["report"])
        self.assertEqual(json.loads(Path(same["report"]).read_text())["sha256"], same["latest_sha256"])
        self.assertEqual(self.cli("batch", "verify", self.out)["result"]["attempts"], 2)
        self.cli("batch", "run", jobs(("other", "project", "status")), "--out", self.out, "--resume", status=5)
        self.p.rename("새 프로젝트 이름")
        self.cli(*args, "--resume", status=4)

    def test_concurrent_change_between_two_commits_blocks_later_jobs_and_resume(self):
        for i in (1, 2):
            movie(self.root / f"{i}.mov", 12, variant=i)
        request = jobs(
            ("pick", "video", "info", self.a),
            ("get", "video", "import", "1.mov", "2.mov"),
            ("set", "video", "set", "@pick.id", "--rights", "allowed"),
        )
        token = self.cli("batch", "check", request)["result"]["confirmation"]
        run = ["batch", "run", request, "--out", str(self.out), "--apply"]
        args = catalogue().parse_args([*run, "--confirm", token])
        ctx = Context(self.p.root)

        def during_import(phase, i, count):
            if phase == "영상 수집" and i == 2:
                self.p.update(self.a, rights="local")

        ctx.progress = during_import
        with chdir(self.root), self.assertRaises(Problem) as error:
            invoke(ctx, args, {})
        info = error.exception.details
        self.assertFalse(info["resumable"])
        self.assertEqual(info["pending"], ["get", "set"])
        self.assertEqual(info["steps"][-1]["error"], "state_changed")
        self.assertEqual(self.p.asset(self.a)["rights"], "local")
        self.assertEqual(len(self.p.assets()), 2)
        fresh = self.cli("batch", "check", request)["result"]["confirmation"]
        self.cli(*run, "--resume", "--confirm", fresh, status=4)
        self.assertFalse(self.cli("batch", "verify", self.out)["result"]["complete"])

    def test_reject_relocated_and_malformed_records(self):
        request = jobs(("status", "project", "status"))
        result = self.cli("batch", "run", request, "--out", self.out)["result"]
        other = self.root / "복사"
        shutil.copytree(self.out, other)
        self.cli("batch", "verify", other, status=5)
        for invalid in ("null", "[]", "{}", "{", '{"steps":42}'):
            Path(result["report"]).write_text(invalid)
            issue = self.cli("batch", "verify", self.out, status=5)["error"]
            self.assertEqual(issue["code"], "invalid_run")

    def test_wal_guard_distinguishes_own_commits_from_an_external_change(self):
        with closing(sqlite3.connect(self.p.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        for i in (1, 2):
            movie(self.root / f"{i}.mov", 12, variant=i)
        request = jobs(("get", "video", "import", "1.mov", "2.mov"),
                       ("rename", "project", "rename", "반입"), ("list", "video", "list"))
        run = ["batch", "run", request, "--out", self.out, "--apply"]
        token = self.cli("batch", "check", request)["result"]["confirmation"]
        result = self.cli(*run, "--confirm", token)
        self.assertTrue(result["result"]["complete"])
        self.assertTrue(self.cli("batch", "verify", self.out)["result"]["same_state"])
        self.assertEqual(self.cli("project", "status")["project"], result["project"])
        fresh = self.cli("batch", "check", request)["result"]["confirmation"]
        self.p.rename("외부 변경")
        self.cli(*run, "--resume", "--confirm", fresh, status=4)
        self.assertEqual(len(self.p.assets()), 3)

    def test_job_failures_and_incomplete_report_block_blind_retry(self):
        request = jobs(("one", "video", "info", "없는 입력"),
                       ("depends", "video", "info", "@one.id"),
                       ("independent", "video", "list"))
        result = self.cli("batch", "run", request, "--out", self.out, "--keep-going", status=7)["error"]["details"]
        self.assertEqual([r["exit"] for r in result["steps"]], [3, 4, 0])
        Path(result["report"]).unlink()
        self.cli("batch", "run", request, "--out", self.out, "--resume", status=5)
        self.cli("batch", "verify", self.out, status=5)
        self.assertEqual(len(list(self.out.glob("*/report.json"))), 0)

    def test_cancelled_step_can_be_resumed_after_recheck(self):
        plan = jobs(("mark", "mark", "add", self.a, "--name", "시작", "--start", "0", "--stop", "1"),
                    ("extract", "frame", "extract", self.a, "--all", "--out", "결과"))
        token = self.cli("batch", "check", plan)["result"]["confirmation"]
        parser = catalogue()
        args = parser.parse_args(["batch", "run", plan, "--out", str(self.out), "--confirm", token, "--apply"])
        ctx = Context(self.p.root)
        real = ctx.progress
        def cancel(phase, i, count):
            if phase == "프레임 추출" and i == 2:
                ctx.cancelled = True
            real(phase, i, count)
        ctx.progress = cancel
        with chdir(self.root), self.assertRaises(Problem) as error:
            invoke(ctx, args, {})
        self.assertEqual(error.exception.exit, 130)
        self.assertEqual(error.exception.details["pending"], ["extract"])
        self.assertEqual(len(self.p.marks(self.a)), 1)
        fresh = self.cli("batch", "check", plan)["result"]["confirmation"]
        result = self.cli("batch", "run", plan, "--out", self.out, "--confirm", fresh, "--apply", "--resume")["result"]
        self.assertEqual((result["succeeded"], len(result["steps"])), (2, 1))
        self.assertEqual(len(self.p.marks(self.a)), 1)
        self.assertTrue(self.cli("batch", "verify", self.out)["result"]["complete"])
