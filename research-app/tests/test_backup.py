"""Real private checkpoints, interrupted publication and non-destructive recovery."""
from contextlib import closing
import errno
import json
import sqlite3
from unittest.mock import patch

from cli_support import CliCase
from support import movie
from test_releases import Workspace
from test_studio import StudioCase
from visualreflex import backup
from visualreflex.audit import verify_project
from visualreflex.dataset import plan
from visualreflex.labels import Label, LabelBook
from visualreflex.media import Cancelled, file_hash
from visualreflex.project import Conflict, Project
from visualreflex.releases import freeze, versions


class BackupTests(Workspace):
    def test_precise_backup_of_wal_drafts_history_and_multiple_versions(self):
        a = self.original(1)
        self.approved(a, "E")
        freeze(self.p, "before", plan(self.p))
        self.original(2)
        freeze(self.p, "after", plan(self.p))
        self.p.save_work(a, "editor", {"unsaved": "편집 조건"})
        folder = self.root / "backup"
        with closing(sqlite3.connect(self.p.db_path)) as observer:
            self.assertEqual(observer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            draft = self.book.save(a, Label("추가", "공", "A", 2, 5), "초안")
            self.p.rename("백업할 원장")
            pin = backup.backup(self.p, folder)["manifest_sha256"]
            self.p.rename("분기")
            self.p.save_work(a, "editor", {})
        self.assertEqual(backup.restore(folder, expected=pin)["verified"], "bytes")
        target = self.root / "복원"
        data = backup.restore(folder, target, expected=pin)
        saved = Project(target)
        self.assertTrue(data["pinned"])
        self.assertEqual(data["verified"]["versions"], 2)
        self.assertEqual(saved.name, "백업할 원장")
        self.assertEqual(saved.id, self.p.id)
        self.assertEqual(versions(saved), versions(self.p))
        self.assertEqual(LabelBook(saved).get(draft.id), draft)
        self.assertEqual(saved.work(a, "editor"), {"unsaved": "편집 조건"})
        self.assertNotEqual(saved.path(a).stat().st_ino, self.p.path(a).stat().st_ino)

    def test_bad_pin_replaced_file_links_omissions_and_extras_never_publish(self):
        a = self.original(0)
        folder, target = self.root / "back", self.root / "copy"
        backup.backup(self.p, folder)
        with self.assertRaises(ValueError):
            backup.restore(folder, target, expected="0"*64)
        p = folder / "media" / self.p.path(a).name
        blob = p.read_bytes()
        p.unlink()
        with self.assertRaises(ValueError):
            backup.restore(folder, target)
        p.symlink_to(self.p.path(a))
        with self.assertRaises(ValueError):
            backup.restore(folder, target)
        p.unlink()
        p.write_bytes(blob[:-1]+bytes([blob[-1] ^ 1]))
        with self.assertRaises(ValueError):
            backup.restore(folder, target)
        p.write_bytes(blob)
        (folder / "file").touch()
        with self.assertRaises(ValueError):
            backup.restore(folder, target)
        (folder / "file").unlink()
        (folder / backup.DB).write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            backup.restore(folder, target)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.root.glob(".vrstage-*")))
        self.assertEqual(self.p.path(a).read_bytes(), blob)

    def test_cancel_no_space_and_source_change_during_backup(self):
        self.original(0)
        target = self.root / "copy"
        def cancel(phase, *_):
            if phase == "원장 백업":
                raise Cancelled()

        def change(phase, *_):
            if phase == "보관본 확인":
                self.p.rename("다른 기록")

        with self.assertRaises(Cancelled):
            backup.backup(self.p, target, cancel)
        with self.assertRaises(Conflict):
            backup.backup(self.p, target, change)
        with patch.object(backup, "_copy", side_effect=OSError(errno.ENOSPC, "full")), self.assertRaises(OSError):
            backup.backup(self.p, target)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.root.glob(".vrstage-*")))
        self.assertEqual(verify_project(self.p)["assets"], 1)
        with self.assertRaises(ValueError):
            backup.backup(self.p, self.p.root / "nested")

    def test_post_commit_exception_cannot_remove_registered_media(self):
        def interrupt(_):
            raise KeyboardInterrupt()

        p = Project(self.p.root, after_commit=interrupt)
        path = self.root / "입력.mov"
        movie(path)
        with self.assertRaises(KeyboardInterrupt):
            p.import_video(path)
        self.assertEqual(verify_project(self.p)["assets"], 1)
        asset = self.p.assets()[0]["id"]
        self.p.update(asset, archived=1)
        self.p.path(asset).unlink()
        with self.assertRaises(KeyboardInterrupt):
            p.import_video(path)
        self.assertFalse(self.p.asset(asset)["archived"])
        self.assertEqual(verify_project(self.p)["assets"], 1)

    def test_damaged_identifier_never_creates_an_unrestorable_backup(self):
        with self.p.db(True) as db:
            db.execute("UPDATE settings SET value='bad' WHERE key='id'")
        with self.assertRaisesRegex(ValueError, "식별자"):
            Project(self.p.root)
        with self.assertRaisesRegex(ValueError, "식별자"):
            backup.backup(self.p, self.root / "bad")
        self.assertFalse((self.root / "bad").exists())

    def test_public_output_does_not_accept_private_backup_or_restore(self):
        self.original(2)
        good = self.root / "archive"
        backup.backup(self.p, good)
        for marker in ["dataset.json", "frames.json", "manifest.json"]:
            root = self.root / marker.split(".")[0]
            root.mkdir()
            (root / marker).touch()
            dest = root / "private"
            with self.assertRaises(ValueError):
                backup.backup(self.p, dest)
            with self.assertRaises(ValueError):
                backup.restore(good, dest)
            self.assertFalse(dest.exists())

    def test_failed_reimport_removes_a_new_staging_link_even_if_row_already_exists(self):
        asset = self.original(1)
        self.p.update(asset, archived=1)
        path = self.p.path(asset)
        path.unlink()
        source = self.root / "1.mov"

        def stop(phase, *_):
            if phase == "등록 확인":
                raise Cancelled()

        with self.assertRaises(Cancelled):
            self.p.import_video(source, stop)
        self.assertFalse(path.exists())
        self.assertTrue(self.p.asset(asset)["archived"])
        self.assertEqual(self.p.import_video(source), asset)
        self.assertEqual(verify_project(self.p)["assets"], 1)

    def test_reimport_failed_sqlite_commit_removes_only_its_owned_link(self):
        a = self.original(0)
        self.p.update(a, archived=1)
        path = self.p.path(a)
        path.unlink()

        def shorten(db=None):
            if db is not None:
                db.execute("PRAGMA busy_timeout=80")

        writer = Project(self.p.root, checkpoint=shorten)
        with Project(self.p.root, read_only=True).db() as reader:
            reader.execute("SELECT count(*) FROM assets").fetchone()
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                writer.import_video(self.root / "0.mov")
        self.assertFalse(path.exists())
        self.assertTrue(self.p.asset(a)["archived"])
        self.assertEqual(self.p.import_video(self.root / "0.mov"), a)

    def test_internal_preview_damage_is_not_a_valid_backup(self):
        self.original(1)
        with self.p.db(True) as db:
            db.execute("UPDATE previews SET jpeg=?", (b"\xff\xd8\x00\xff\xd9",))
        with self.assertRaisesRegex(ValueError, "미리보기"):
            backup.backup(self.p, self.root / "invalid")
        self.assertFalse((self.root / "invalid").exists())

    def test_read_only_batch_receipts_do_not_accept_private_copies(self):
        folder = self.root / "run"
        job = folder / "000001" / "job"
        job.mkdir(parents=True)
        (folder / "jobs.json").write_text("{}")
        with self.assertRaises(ValueError):
            backup.backup(self.p, job / "private")
        self.assertFalse(list(job.iterdir()))

    def test_external_source_changed_after_copy_before_registration(self):
        path = self.root / "input.mov"
        movie(path)
        def change(phase, *_):
            if phase == "등록 확인":
                path.write_bytes(b"replacement")
        with self.assertRaises(ValueError):
            self.p.import_video(path, change)
        self.assertFalse(self.p.assets())
        self.assertEqual(path.read_bytes(), b"replacement")
        self.assertFalse(list((self.p.root / "media").iterdir()))

    def test_interrupted_quarantine_retains_receipt_and_every_byte(self):
        paths = [self.p.root / ".work" / ("tmp%08d.mov" % i) for i in range(2)]
        for i, p in enumerate(paths):
            p.write_text(str(i))
        folder = self.root / "보관"
        def cancel(phase, pos, _):
            if phase == "미등록 파일 분리" and pos == 1:
                raise Cancelled()
        pin = backup.remnants(self.p)["confirmation"]
        with self.assertRaises(Cancelled):
            backup.quarantine(self.p, folder, pin, cancel)
        self.assertEqual(len(json.loads((folder / "manifest.json").read_text())["items"]), 2)
        self.assertEqual((folder / ".work" / paths[0].name).read_text(), "0")
        self.assertEqual(paths[1].read_text(), "1")
        self.assertNotEqual(backup.remnants(self.p)["confirmation"], pin)


class CliBackupTests(CliCase):
    def test_non_destructive_local_backup_and_restore_without_release(self):
        self.original(1)
        folder, target = self.root / "백업", self.root / "사본"
        data = self.cli("project", "backup", "--out", folder)["result"]
        pin = data["manifest_sha256"]
        self.cli("project", "backup-check", folder, "--sha256", pin)
        args = ("project", "restore", folder, "--sha256", pin)
        self.cli(*args, project=target, status=2)
        self.cli(*args, "--apply", project=target)
        self.cli(*args, "--apply", project=target, status=4)
        self.assertEqual(Project(target).assets(), self.p.assets())
        self.cli("project", "backup-check", folder, "--sha256", "1"*64, status=5)

    def test_quarantine_requires_a_matching_plan_and_ignores_user_files(self):
        p = self.p
        source = p.path(self.original(0))
        before = file_hash(source)
        extra = p.root / "media" / ("c"*32 + ".mov")
        user = p.root / ".work" / "important.txt"
        link = p.root / ".work" / "tmpabcdefgh.mov"
        extra.write_bytes(b"lost")
        user.write_bytes(b"user")
        link.symlink_to(source)
        output = self.root / "격리"
        cmd = ("project", "quarantine", "--out", output, "--confirm")
        preview = self.cli("project", "remnants")["result"]
        self.assertEqual(len(preview["manual"]), 2)
        self.assertEqual(len(preview["items"]), 1)
        extra.write_bytes(b"replaced")
        self.cli(*cmd, preview["confirmation"], "--apply", status=4)
        self.assertFalse(output.exists())
        pin = self.cli("project", "remnants")["result"]["confirmation"]
        self.cli(*cmd, pin, "--apply")
        self.assertTrue(link.is_symlink())
        self.assertEqual(user.read_bytes(), b"user")
        self.assertEqual(file_hash(source), before)
        self.assertEqual((output / "media" / extra.name).read_bytes(), b"replaced")
        self.cli("project", "verify")


class StudioBackupTests(StudioCase):
    def test_full_backup_and_reopen_with_no_frozen_version(self):
        from PySide6.QtWidgets import QFileDialog
        self.import_clips(self.clip())
        folder = self.root / "전체.vrbackup"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(folder), "")):
            self.w.backup()
        self.assertTrue((folder / "manifest.json").is_file(), self.errors)
        self.w.home()
        with (patch.object(QFileDialog, "getExistingDirectory", return_value=str(folder)),
              patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.root / "새 사본"), ""))):
            self.w.restore()
        self.ready()
        self.assertEqual(self.w.project.root, self.root / "새 사본.vrstudio")
        self.assertEqual(self.w.project.assets(), self.p.assets())
