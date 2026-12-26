"""Crash points in a child process. No real volume exhaustion or system-wide changes."""
from contextlib import closing
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import unittest

from cli_support import CliCase
from visualreflex.audit import verify_project
from visualreflex.cli.common import classify
from visualreflex.media import file_hash
from visualreflex.project import CATALOG, Project

CHILD = """
import os, signal, sys
from pathlib import Path
from visualreflex.edit import Recipe
from visualreflex.project import Project, writer_lock
from visualreflex.render import render

path, phase, asset = sys.argv[1:]
def stop():
    print('stopped at', phase, flush=True)
    os.kill(os.getpid(), signal.SIGKILL)

def progress(name, i, count):
    if name == phase and (name != '파생 영상 생성' or i == 5):
        stop()

with writer_lock(Path(path)):
    p = Project(Path(path))
    if phase == 'journal':
        with p.db(True) as db:
            db.execute("PRAGMA cache_size = 4")
            db.execute("UPDATE settings SET value='uncommitted' WHERE key='name'")
            db.execute("UPDATE previews SET jpeg=zeroblob(1048576)")
            stop()
    elif phase == 'wal':
        import sqlite3
        observer = sqlite3.connect(p.db_path)
        assert observer.execute('PRAGMA journal_mode=WAL').fetchone()[0]=='wal'
        observer.execute("BEGIN")
        observer.execute("SELECT value FROM settings WHERE key='name'").fetchone()
        p.rename("committed to wal")
        stop()
    elif phase == '프로젝트에 복사':
        p.import_video(p.path(asset), progress)
    elif phase == 'after-commit':
        render(Project(Path(path), after_commit=lambda _: stop()), asset, "확정된 영상", Recipe(0, 12))
    else:
        render(p, asset, "중단", Recipe(0, 12), progress)
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux의 로컬 프로젝트 시험")
class RecoveryTests(CliCase):
    def interrupt(self, phase, asset):
        lib = str(Path(__file__).resolve().parents[1] / "src")
        proc = subprocess.run([sys.executable, "-B", "-c", CHILD, self.p.root, phase, asset],
                              env=dict(os.environ, PYTHONPATH=lib), cwd=self.root, capture_output=True,
                              timeout=15, text=True)
        self.assertEqual(proc.returncode, -signal.SIGKILL, proc.stderr)
        self.assertIn(phase, proc.stdout)

    def test_kill_during_copy_encode_and_link_then_resume_in_new_output(self):
        a = self.original(1)
        before = file_hash(self.p.path(a))
        for n, phase in enumerate(("프로젝트에 복사", "파생 영상 생성", "등록 확인")):
            with self.subTest(phase=phase):
                self.interrupt(phase, a)
                preview = self.cli("project", "remnants")["result"]
                self.assertEqual(len(preview["items"]), 1 + int(phase == "등록 확인"))
                out = self.root / f"{n}.vrquarantine"
                self.cli("project", "quarantine", "--out", out, "--confirm", preview["confirmation"], "--apply")
                for row in preview["items"]:
                    self.assertEqual(file_hash(out / row["path"]), row["sha256"])
                self.assertEqual(file_hash(self.p.path(a)), before)
                self.assertFalse(list((self.p.root / ".work").iterdir()))
                self.assertEqual(self.cli("project", "verify")["result"]["assets"], 1)
        self.cli("edit", "render", a, "--start", 0, "--stop", 12, "--brightness", "5", "--apply")
        self.assertEqual(verify_project(self.p)["assets"], 2)

    def test_kill_after_commit_never_offers_a_second_link_to_a_registered_video(self):
        self.interrupt("after-commit", self.original(2))
        self.assertEqual(verify_project(self.p)["assets"], 2)
        preview = self.cli("project", "remnants")["result"]
        self.assertEqual(preview["items"], [])
        self.assertEqual(len(preview["manual"]), 1)
        link = self.p.root / preview["manual"][0]
        self.assertTrue(any(link.samefile(self.p.path(r["id"])) for r in self.p.assets()))

    def raw_files(self):
        return {p.relative_to(self.p.root): file_hash(p) for p in self.p.root.rglob("*") if p.is_file()}

    def test_hot_rollback_journal_recovered_only_in_new_project(self):
        a = self.original(0)
        self.interrupt("journal", a)
        journal = self.p.root / (CATALOG + "-journal")
        self.assertGreater(journal.stat().st_size, 512)
        before = self.raw_files()
        out = self.root / "복구"
        self.cli("project", "rescue", self.p.root, "--apply", project=out)
        self.assertEqual(self.raw_files(), before)
        saved = Project(out)
        self.assertEqual(saved.name, self.p.name)
        self.assertEqual(verify_project(saved)["assets"], 1)
        self.assertLess(len(saved.thumbnail(a)), 1048576)

    def test_killed_writer_with_committed_wal_and_unregistered_data(self):
        a = self.original(0)
        self.interrupt("wal", a)
        self.assertGreater((self.p.root / (CATALOG + "-wal")).stat().st_size, 0)
        (self.p.root / "media" / "extra").write_bytes(b"unregistered")
        before = self.raw_files()
        out = self.root / "복구"
        self.cli("project", "rescue", self.p.root, "--apply", project=out)
        self.assertEqual(before, self.raw_files())
        self.assertEqual(Project(out).name, "committed to wal")
        self.assertFalse((out / "media" / "extra").exists())

    def test_sqlite_size_limit_fails_cleanly_and_retries(self):
        a = self.original(0)
        thumb = self.p.thumbnail(a)
        with closing(sqlite3.connect(self.p.db_path)) as db:
            pages = db.execute("PRAGMA page_count").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={pages}")
            with self.assertRaises(sqlite3.OperationalError) as issue, db:
                db.execute("UPDATE previews SET jpeg=zeroblob(1048576)")
            self.assertEqual(issue.exception.sqlite_errorcode, sqlite3.SQLITE_FULL)
            self.assertEqual(classify(issue.exception).code, "io_error")
        self.assertEqual(self.p.thumbnail(a), thumb)
        self.p.rename("공간 확인 후 다시 실행")
        self.assertEqual(verify_project(self.p)["assets"], 1)
