"""Exercise the executable, project access rules, and ordinary failure/retry paths."""
import csv
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from cli_support import CliCase, VR
from support import movie, two_streams
from visualreflex.cli.common import Context, Problem, encode, new_path, read_json
from visualreflex.cli.main import catalogue, invoke
from visualreflex.media import file_hash, file_identity
from visualreflex.project import Project


class AccessTests(CliCase):
    def waiting_process(self, *args):
        proc = subprocess.Popen([VR, "--json", "-p", self.p.root, *args, "--apply"],
                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(proc.communicate, timeout=5)
        self.addCleanup(proc.kill)
        fd = os.open(self.p.root, os.O_DIRECTORY)
        try:
            for _ in range(500):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    time.sleep(.12)
                    return proc
                fcntl.flock(fd, fcntl.LOCK_UN)
                time.sleep(.01)
            self.fail("CLI가 변경 잠금을 얻지 못했습니다.")
        finally:
            os.close(fd)

    def test_interrupt_waiting_for_stdin_or_database_cannot_commit(self):
        a, b = self.original(0), self.original(1)
        proc = self.waiting_process("sync", "set", a, b, "--pairs", "-")
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(timeout=4), 130)
        self.assertEqual(json.loads(proc.communicate()[0])["error"]["code"], "cancelled")
        self.assertEqual(self.p.alignment(a, b), [])
        with self.p.db(True):
            proc = self.waiting_process("project", "rename", "뒤늦게 실행")
            proc.send_signal(signal.SIGTERM)
        stdout, _ = proc.communicate(timeout=7)
        self.assertEqual(json.loads(stdout)["error"]["code"], "cancelled")
        self.assertEqual(proc.returncode, 130)
        self.assertEqual(Project(self.p.root).name, self.p.name)

    def test_gui_changed_alignment_while_reading_and_broken_reverse(self):
        a, b = self.original(0), self.original(1)
        self.p.align(a, b, [[0, 0]])
        expected = self.cli("project", "status")["project"]["state"]
        process = self.waiting_process("sync", "set", a, b, "--pairs", "-", "--expect", expected)
        self.p.align(a, b, [[1, 2]])
        result = json.loads(process.communicate("[[0,0]]", timeout=5)[0])
        self.assertEqual((process.returncode, result["error"]["code"]), (4, "state_changed"))
        with self.p.db(True) as db:
            db.execute("DELETE FROM alignments WHERE left_asset=?", (a,))
        self.cli("sync", "show", a, b, status=5)
        self.cli("sync", "set", a, b, "--pairs", "[[0,1]]", "--apply", status=5)
        self.assertEqual(self.p.alignment(b, a), [[2, 1]])

    def test_help_and_machine_contract(self):
        help_result = self.cli("project", "--help")["result"]["commands"]
        self.assertEqual(help_result["verify"]["mode"], "file")
        self.assertEqual(help_result["create"]["mode"], "create")
        parser = catalogue()
        for group in parser.commands.values():
            for p in group.commands.values():
                self.assertIn("usage:", p.format_help(), p.prog)
                self.assertTrue(encode(p.describe()), p.prog)
        self.assertEqual(self.cli("video", "l", status=2)["error"]["code"], "usage")
        self.assertIn("vr video info", self.cli("video", "show", status=2)["error"]["hint"])
        self.assertIn("vr label show", self.cli("label", "info", status=2)["error"]["hint"])
        self.assertEqual(self.cli("video", "list", "--lim", "2", status=2)["error"]["code"], "usage")
        self.assertEqual(self.cli("project", "rename", "새 이름", status=2)["error"]["code"], "apply_required")
        self.assertEqual(Project(self.p.root).name, self.p.name)
        result = subprocess.run([VR, "video", "list", "--json", "-p", self.p.root], cwd=self.root,
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["result"]["items"], [])
        result = subprocess.run([VR, "project", "status"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(result.stdout)
        self.assertIn("project_required", result.stderr)

    def test_human_views_keep_ids_pagination_and_unknown_visible(self):
        key = self.original(0)
        self.original(1)
        r = self.approved(key, "첫 사건", outcome="unknown", risk="unknown", contact=None)
        self.p.save_mark(key, "첫 장", 0, 1)

        def show(*args):
            return subprocess.check_output([VR, "-p", self.p.root, *args], cwd=self.root, text=True)

        self.assertIn("판단 불가 1", show("project", "status"))
        self.assertIn("--offset 1", show("video", "list", "--limit", "1"))
        self.assertIn(r.id[:12], show("label", "list"))
        self.assertIn("첫 사건", show("label", "events"))
        self.assertIn("[0,1)", show("mark", "list", key))
        self.assertIn("전체 0건", show("release", "list"))
        self.assertIn("review verify", show("system", "commands", "--query", "review"))

    def test_state_and_empty_creation(self):
        root = self.root / "새 실험.vrstudio"
        result = self.cli("project", "create", "--apply", project=root)
        self.assertEqual(result["result"]["name"], "새 실험")
        before = result["project"]["state"]
        self.cli("project", "create", "--apply", project=root, status=4)
        new = self.cli("project", "--apply", "rename", "회전", "--expect", before, project=root)
        self.assertNotEqual(before, new["project"]["state"])
        changed = self.cli("project", "rename", "잃어버림", "--expect", before, "--apply", project=root, status=4)
        self.assertEqual(changed["error"]["code"], "state_changed")
        self.assertEqual(Project(root).name, "회전")
        with self.assertRaises(ValueError):
            Project(root).rename("이름", expected="다른 이름")
        self.assertFalse(list(root.parent.glob(".vrstage-*")))

    def test_readonly_files_busy_and_concurrent_change(self):
        self.original(0)
        files = lambda: {p: file_identity(p) for p in self.p.root.rglob("*")}
        before = files()
        fd = os.open(self.p.root, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.cli("project", "status")
            self.assertEqual(self.cli("project", "rename", "A", "--apply", status=4)["error"]["code"], "busy")
        finally:
            os.close(fd)
        self.assertEqual(before, files())
        args = catalogue().parse_args(["project", "status"])
        def query(ctx, _):
            self.assertTrue(ctx.project.read_only)
            self.p.rename("다른 창")
            return {"id": self.p.id}
        args._fn = query
        with self.assertRaises(Problem) as error:
            invoke(Context(self.p.root), args, {})
        self.assertEqual(error.exception.code, "state_changed")

    def test_protected_targets_and_duplicate_json_keys(self):
        for name in ("manifest.json", "dataset.json", "frames.json"):
            folder = self.root / name.split(".")[0]
            folder.mkdir()
            (folder / name).write_text("{}")
            with self.assertRaises(Problem):
                new_path(folder / "leak.png")
        alias = self.root / "alias"
        alias.symlink_to(self.p.root)
        with self.assertRaises(Problem):
            new_path(alias / "media" / "leak.mov")
        dangling = self.root / "dangling"
        dangling.symlink_to(self.root / "missing")
        with self.assertRaises(FileExistsError):
            new_path(dangling)
        for invalid in ('{"k":1,"k":2}', '[1e900]', '[NaN]'):
            with self.assertRaises((ValueError, Problem)):
                read_json(invalid)

    def test_input_missing_and_no_implicit_migration(self):
        self.cli("project", "status", project=self.root / "missing", status=3)
        with self.p.db(True) as db:
            db.execute("PRAGMA user_version=2")
            db.execute("UPDATE settings SET value='2' WHERE key='schema'")
        before = file_hash(self.p.db_path)
        self.cli("project", "rename", "다른 이름", "--apply", status=2)
        self.assertEqual(file_hash(self.p.db_path), before)


class SourceTests(CliCase):
    def test_explicit_inspection_identifies_protected_ancestors_without_importing(self):
        source = self.root / "source"
        camera = source / "cam"
        camera.mkdir(parents=True)
        (source / "manifest.json").write_text("{}")
        path = camera / "clip.mov"
        movie(path)
        control = self.root / "other.mov"
        movie(control, variant=1)
        for candidate in (path, camera):
            result = self.cli("video", "inspect", candidate, control)["result"]
            blocked, normal = result["items"]
            self.assertEqual(blocked["status"], "inspected")
            self.assertEqual(blocked["import_blocked"], dict(path=str(source), marker="manifest.json"))
            self.assertNotIn("import_blocked", normal)
            self.assertNotIn("excluded_managed_count", result)
            self.cli("video", "import", control, candidate, "--apply", status=2)
            self.assertEqual(self.p.assets(), [])

    def test_managed_subfolders_are_reported_without_becoming_candidates(self):
        folder = self.root / "원본"
        markers = ["dataset.json", "frames.json", "manifest.json", "studio.sqlite3", "jobs.json", "manifest.json"]
        for i, marker in enumerate(markers):
            sub = folder / str(i)
            sub.mkdir(parents=True)
            (sub / marker).write_text('{"format":"visualreflex.batch/2"}')
            (sub / "private.mov").write_text("열지 않음")
        paths = [folder, folder, "--recursive"]
        missing = self.cli("video", "inspect", *paths, status=3)["error"]
        self.assertEqual(missing["code"], "no_videos")
        excluded = missing["details"]
        self.assertEqual(excluded["excluded_managed_count"], 6)
        self.assertEqual(excluded["excluded_managed"], [
            {"path": str(folder / str(i)), "marker": marker} for i, marker in enumerate(markers[:5])])
        movie(folder / "source.mov")
        for verb, option in [("inspect", "--deep"), ("import", "--apply")]:
            result = self.cli("video", verb, *paths, option, "--max-files", 1)["result"]
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["excluded_managed"], excluded["excluded_managed"])
        self.assertEqual(len(self.p.assets()), 1)
        (folder / "broken.mov").touch()
        partial = self.cli("video", "inspect", *paths, status=7)["error"]["details"]
        self.assertEqual((partial["total"], partial["excluded_managed_count"]), (2, 6))
        self.assertIn("manifest.json", self.cli("video", "inspect", sub, status=2)["error"]["message"])
        self.cli("video", "import", sub / "private.mov", "--apply", status=2)

    def test_distinct_streams_in_partial_folder_and_retry(self):
        movie(self.root / "a.mov")
        (self.root / "b.mov").write_text("손상")
        (self.root / "c.mov").write_bytes((self.root / "a.mov").read_bytes())
        for verb, option in (("inspect", "--deep"), ("import", "--apply"), ("import", "--apply")):
            result = self.cli("video", verb, self.root, option, status=7)["error"]["details"]
            self.assertEqual((result["total"], result["unique_streams"]), (3, 1))
            rows = result["items"]
            self.assertNotIn("duplicate_of", rows[0])
            self.assertEqual(rows[1]["status"], "failed")
            self.assertEqual(rows[2]["duplicate_of"], 0)
        self.assertEqual(len(self.p.assets()), 1)

    def test_folder_sort_duplicate_import_new_metadata_and_provenance(self):
        folder = self.root / "원본"
        sub = folder / "한글"
        sub.mkdir(parents=True)
        movie(folder / "first.MOV")
        two_streams(sub / "second.mov")
        (folder / "copy.mov").symlink_to(folder / "first.MOV")
        (folder / ".broken.mov").touch()
        self.assertEqual(self.cli("video", "inspect", folder)["result"]["total"], 1)
        data = self.cli("video", "inspect", folder, "--recursive", "--deep")["result"]
        self.assertEqual(len(data["items"][1]["tracks"]), 2)
        self.assertTrue(data["items"][0]["timeline"]["variable_step"])
        source = ["video", "import", folder, "--recursive", "--apply"]
        self.cli(*source, "--max-files", 1, status=2)
        self.assertEqual(self.p.assets(), [])
        result = self.cli(*source, "--tags", "낮", "--session", "S", "--origin", "simulation", "--rights", "local")
        self.assertEqual(result["result"]["counts"], {"created": 2})
        a, b = [row["id"] for row in result["result"]["items"]]
        self.assertEqual(data["items"][0]["sha256"], self.p.asset(a)["sha256"])
        self.cli("video", "set", a, "--archive", "--apply")
        before = self.p.asset(a)
        repeated = self.cli(*source, "--rights", "allowed", "--session", "T")
        self.assertEqual(repeated["result"]["counts"], {"existing": 2})
        self.assertEqual(self.p.asset(a), before)
        self.assertEqual(self.p.asset(b)["session"], "S")
        self.cli("video", "import", sub / "second.mov", "--stream", "1", "--apply")
        self.assertEqual(len(self.p.assets(archived=True)), 3)
        self.cli("video", "set", a, b, "--restore", "--add-tags", "밤, 낮", "--apply")
        rows = self.cli("video", "list", "--tag", "밤", "--session", "S", "--sort", "name", "--unworked",
                        "--limit", 1)["result"]
        self.assertEqual((rows["total"], rows["next_offset"], rows["items"][0]["tags"]), (2, 1, "낮, 밤"))
        self.cli("video", "set", a, "--name", "양쪽", "--apply")
        self.cli("video", "set", b, "--name", "양쪽", "--apply")
        self.assertEqual(self.cli("video", "info", "양쪽", status=4)["error"]["code"], "ambiguous")
        self.assertEqual(self.cli("video", "info", b[:7], "--verify")["result"]["id"], b)

    def test_batch_bad_file_atomic_metadata_and_relink(self):
        src, bad = self.root / "a.mov", self.root / "b.mov"
        movie(src, 7)
        bad.write_text("입력 손상")
        result = self.cli("video", "import", src, bad, "--apply", status=7)["error"]["details"]
        self.assertEqual(result["counts"], {"created": 1, "failed": 1})
        a = self.p.assets()[0]["id"]
        dest = self.root / "출력.mov"
        self.cli("video", "copy", a, "--out", dest)
        self.assertEqual(file_hash(dest), file_hash(src))
        self.cli("video", "copy", a, "--out", dest, status=4)
        self.p.path(a).unlink()
        self.cli("video", "info", a, "--verify", status=5)
        self.cli("video", "import", src, "--apply", status=3)
        self.assertFalse(self.p.path(a).exists())
        self.cli("video", "relink", a, bad, "--apply", status=2)
        self.cli("video", "relink", a, dest, "--apply")
        self.assertEqual(file_hash(self.p.path(a)), file_hash(src))
        movie(src, 8)
        with self.assertRaises(ValueError):
            self.p.import_video(src, initial={"rights": "invalid"})
        self.assertEqual(len(self.p.assets()), 1)
        self.assertEqual(list((self.p.root / "media").iterdir()), [self.p.path(a)])
        self.cli("video", "import", self.p.root / "media", "--apply", status=2)
        self.assertFalse(list((self.p.root / ".work").iterdir()))


class ObservationTests(CliCase):
    def test_pts_mark_stats_extract_verify_and_track(self):
        a = self.original(1, start=700)
        args = ("mark", "add", a, "--name", "비행", "--start", "1", "--stop", "7", "--apply")
        first = self.cli(*args)["result"]
        self.assertEqual(first["id"], self.cli(*args)["result"]["id"])
        mark = self.cli("mark", "list", a)["result"]["items"][0]
        self.assertEqual(mark["start_s"], "1001/30000")
        result = self.cli("frame", "list", a, "--mark", "비행", "--histogram", "--step", 2)["result"]
        self.assertEqual([row["ordinal"] for row in result["items"]], [1, 3, 5])
        self.assertEqual(sum(result["items"][0]["stats"]["histogram"]), 160 * 90)
        row = self.cli("frame", "list", a, "--time", "1001/30000")["result"]["items"][0]
        self.assertEqual((row["ordinal"], row["frame_number"], row["pts"]), (1, 2, 3703))
        self.cli("frame", "list", a, "--time", result["duration_s"], status=2)
        self.cli("frame", "list", a, "--start", 2, "--at", 1, status=2)
        path = self.root / "관측"
        self.cli("frame", "extract", a, "--out", path, status=2)
        output = self.cli("frame", "extract", a, "--out", path, "--mark", "비행")["result"]
        self.assertEqual(output["count"], 6)
        self.assertEqual(self.cli("frame", "verify", a, path)["result"]["count"], 6)
        Path(output["first"]).write_bytes(Path(output["last"]).read_bytes())
        self.cli("frame", "verify", a, path, status=5)
        motion = self.root / "제안.json"
        self.cli("frame", "track", a, "--box", "0,0,4,4", "--method", "color", "--out", motion, status=5)
        self.assertFalse(motion.exists())
        tracked = self.cli("frame", "track", a, "--box", "12,35,17,17", "--method", "color", "--out", motion)
        self.assertEqual(tracked["result"]["count"], 12)
        self.assertEqual(json.loads(motion.read_text())["source"]["asset"], a)
        self.assertEqual(self.book.latest(), [])

    def test_display_sync_validation_and_missing_overlap(self):
        a, b = self.original(0), self.original(1)
        params = ("sync", "set", a, b, "--apply", "--pairs")
        self.cli(*params, "[[true,1]]", status=2)
        self.cli(*params, "[[0,2],[1,1]]", status=2)
        self.assertFalse(self.p.alignment(a, b))
        paired = self.cli(*params, "-", stdin="[[1,0],[2,1]]")
        self.assertEqual(self.p.alignment(b, a), [[0, 1], [1, 2]])
        self.assertIsNone(self.cli("sync", "show", a, b, "--at", 0)["result"]["other_ordinal"])
        self.cli(*params, "[[0,0]]", status=4)
        self.cli(*params, "[[0,0]]", "--expect", paired["project"]["state"])
        with self.assertRaises(ValueError):
            self.p.align(a, b, [[1, 2]], expected=[])
        self.assertEqual(self.p.alignment(a, b), [[0, 0]])

    def test_capture_requires_evidence_and_confirms_replacement(self):
        a, template = self.original(0), self.root / "시각.csv"
        self.cli("clock", "export", a, "--out", template, "--template")
        self.cli("clock", "import", a, template, "--apply", status=2)
        with template.open(encoding="utf-8-sig") as stream:
            rows = list(csv.reader(stream))
        for i, row in enumerate(rows[1:]):
            row[5:] = ["cam-A", "exposure_end", "measured", 2**60 + 10*i, 2**60 + 10*i + 5, "rawlog", ""]
        def save():
            with template.open("w", newline="") as out:
                csv.writer(out).writerows(rows)
        save()
        cmd = ("clock", "import", a, template, "--apply")
        self.cli(*cmd)
        result = self.cli("clock", "show", a, "--start", 2, "--stop", 3)
        self.assertEqual(result["result"]["items"][0]["lower_ns"], 2**60 + 20)
        rows[1][10] = "newlog"
        save()
        self.cli(*cmd, status=4)
        self.cli(*cmd, "--expect", result["project"]["state"])
        self.assertEqual(self.p.work(a, "capture")["rows"][0][5], "newlog")
        self.p.save_work(a, "capture", None)  # The UI disconnected the earlier clock.
        self.assertTrue(self.cli(*cmd)["result"]["recorded"])
