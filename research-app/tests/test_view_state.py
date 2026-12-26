"""Check batch recovery after visiting a project in the real Qt viewer."""

from contextlib import closing
import sqlite3

from cli_support import CliCase
from test_cli_batch import jobs
from test_studio import StudioCase
from visualreflex.cli.common import state
from visualreflex.labels import Label, LabelBook
from visualreflex.media import Cancelled


class ViewStateTests(StudioCase, CliCase):
    def partial_batch(self, asset, number):
        missing = self.root / f"missing-{number}.mov"
        out = self.root / f"batch-{number}"
        plan = jobs(
            ("mark", "mark", "add", asset, "--start", "2", "--stop", "4", "--name", f"구간 {number}"),
            ("import", "video", "import", str(missing)),
        )

        def run(*flags, status=0):
            token = self.cli("batch", "check", plan)["result"]["confirmation"]
            return self.cli("batch", "run", plan, "--out", out, "--confirm", token, "--apply",
                            *flags, status=status)

        error = run(status=7)["error"]
        self.assertEqual(error["code"], "batch_incomplete")
        details = error["details"]
        self.assertEqual(details["pending"], ["import"])
        self.assertTrue(details["resumable"])
        return run, missing, out, details["latest_sha256"]

    def test_write_batch_resumes_after_unchanged_studio_visits(self):
        asset = self.p.import_video(self.clip(count=6))
        self.w.home()

        for number, saved in enumerate((None, [3, 2, 5, None]), 1):
            with self.subTest(saved=saved):
                if saved is not None:
                    self.p.save_work(asset, "view", saved)
                run, missing, out, sha = self.partial_batch(asset, number)
                before = state(self.p)
                original = self.cli("batch", "verify", out, "--sha256", sha)["result"]
                self.assertTrue(original["pinned"] and original["same_state"] and original["resumable"])

                for _ in range(2):
                    self.w.set_project(self.p.root)
                    position, start, stop, selected = saved or [0, 0, 6, None]
                    self.ready(position)
                    self.assertEqual((self.v.asset, self.v.start, self.v.stop, self.v.selected),
                                     (asset, start, stop, selected))
                    self.w.home()
                    self.assertIsNone(self.w.project)
                    self.assertEqual(self.p.work(asset, "view"), saved)
                    self.assertEqual(state(self.p), before)

                continued = self.cli("batch", "verify", out, "--sha256", sha)["result"]
                self.assertEqual(continued, original)
                self.clip(variant=number, count=7).rename(missing)
                result = run("--resume")["result"]
                self.assertTrue(result["complete"])
                self.assertEqual([step["id"] for step in result["steps"]], ["import"])
                self.assertEqual(len(self.p.marks(asset)), number)
                self.assertEqual(len(self.p.assets()), number + 1)

    def test_view_changes_are_written_and_block_write_batch_resume(self):
        asset = self.p.import_video(self.clip(count=6))
        self.w.home()
        run, missing, out, sha = self.partial_batch(asset, 1)
        mark = self.p.marks(asset)[0]["id"]
        self.w.set_project(self.p.root)
        self.ready(0)

        for change, saved in (
            (lambda: self.v.change_range(2, 4), [0, 2, 4, None]),
            (lambda: self.v.seek(2), [2, 2, 4, None]),
            (lambda: self.v.goto_mark(mark), [2, 2, 4, mark]),
        ):
            before = state(self.p)
            change()
            self.ready(saved[0])
            self.w.home()
            self.assertEqual(self.p.work(asset, "view"), saved)
            self.assertNotEqual(state(self.p), before)
            self.w.set_project(self.p.root)
            self.ready(saved[0])
            self.assertEqual([self.v.start, self.v.stop, self.v.selected], saved[1:])

        self.w.home()
        result = self.cli("batch", "verify", out, "--sha256", sha)["result"]
        self.assertTrue(result["valid"])
        self.assertFalse(result["same_state"] or result["resumable"])
        self.clip(variant=1, count=7).rename(missing)
        self.assertEqual(run("--resume", status=4)["error"]["code"], "state_changed")
        self.assertEqual(len(self.p.marks(asset)), 1)
        self.assertEqual(len(self.p.assets()), 1)

    def test_cancelled_review_after_revision_insert_keeps_prior_wal_resumable(self):
        asset = self.p.import_video(self.clip(count=8))
        book = LabelBook(self.p)
        draft = book.save(asset, Label("E", "공", "표적", 1, 7, basis="미상"), "작성")
        item = book.transition(draft.id, draft.rev, "submitted", "작성")
        self.w.home()
        with closing(sqlite3.connect(self.p.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        run, missing, out, sha = self.partial_batch(asset, 1)
        before = state(self.p)

        def cancel(phase, count, total):
            if phase == "검수 근거 확인":
                raise Cancelled()

        with self.assertRaises(Cancelled):
            book.transition(item.id, item.rev, "approved", "검수", progress=cancel)
        self.assertEqual(book.get(item.id), item)
        self.assertEqual(state(self.p), before)
        self.assertTrue(self.cli("batch", "verify", out, "--sha256", sha)["result"]["resumable"])
        self.clip(variant=1, count=7).rename(missing)
        self.assertTrue(run("--resume")["result"]["complete"])
        self.assertEqual(len(self.p.marks(asset)), 1)
        self.assertEqual(len(self.p.assets()), 2)

    def test_reading_committed_wal_preserves_resume_and_real_write_still_invalidates(self):
        asset = self.p.import_video(self.clip(count=6))
        self.w.home()
        self.p.save_work(asset, "view", [0, 0, 6, None])
        with closing(sqlite3.connect(self.p.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        run, missing, out, sha = self.partial_batch(asset, 1)
        before = state(self.p)
        self.assertIsNotNone(self.p.catalog_stamp()[1])
        self.w.set_project(self.p.root)
        self.ready(0)
        self.w.home()
        self.assertEqual(before, state(self.p))
        self.p.save_work(asset, "view", [0, 0, 6, None])
        self.assertEqual(before, state(self.p))
        self.assertTrue(self.cli("batch", "verify", out, "--sha256", sha)["result"]["resumable"])
        self.clip(variant=1, count=7).rename(missing)
        self.assertTrue(run("--resume")["result"]["complete"])

        run, missing, out, sha = self.partial_batch(asset, 2)
        self.w.set_project(self.p.root)
        self.ready(0)
        self.v.seek(2)
        self.ready(2)
        self.w.home()
        self.assertFalse(self.cli("batch", "verify", out, "--sha256", sha)["result"]["resumable"])
        self.assertEqual(run("--resume", status=4)["error"]["code"], "state_changed")
        self.assertEqual(len(self.p.marks(asset)), 2)
