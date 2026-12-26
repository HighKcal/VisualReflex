"""Exercise Studio with local VFR fixtures, real Qt workers and a private settings file."""
from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QSettings, Qt, QTimer, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMenu, QMessageBox

from cli_support import VR
from support import movie, sample, two_streams, without_pts
from visualreflex.edit import Recipe
from visualreflex.media import Reader, file_hash
from visualreflex.render import render
from visualreflex.ui import editor, jobs, library, viewer, window
from visualreflex.ui.inspector import Inspector
from visualreflex.ui.theme import apply_theme


class StudioCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            app = cls.app = QApplication.instance() or QApplication([])
        cls.addClassCleanup(app.setWindowIcon, app.windowIcon())
        cls.addClassCleanup(app.setFont, app.font())
        cls.addClassCleanup(app.setPalette, app.palette())
        cls.addClassCleanup(app.setStyleSheet, app.styleSheet())
        cls.addClassCleanup(app.setStyle, app.style().objectName())
        apply_theme(app)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

        # Exercise serialization with a real QSettings file, without touching
        # the user's recent projects or redirecting Qt settings process-wide.
        self.settings = lambda: QSettings(str(self.root / "prefs.ini"), QSettings.IniFormat)
        self.enterContext(patch.object(library, "QSettings", self.settings))
        self.errors = []
        for module in (window, viewer, jobs, editor):
            self.enterContext(patch.object(module, "error", lambda _, e: self.errors.append(str(e))))
        # PySide routes exceptions from event handlers to sys.excepthook.
        self.enterContext(patch.object(sys, "excepthook",
                                       lambda kind, exc, tb: self.errors.append(repr(exc))))
        self.addCleanup(self.assertEqual, self.errors, [])
        self.open_window()
        with (patch.object(QInputDialog, "getText", return_value=("관찰 실험", True)),
              patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root))):
            QTest.mouseClick(self.w.welcome.new_button, Qt.LeftButton)
        self.p = self.w.project
        self.assertEqual(self.p.root, self.root / "관찰 실험.vrstudio")
        self.assertFalse(self.v.console.isEnabled())

    def open_window(self):
        self.w = window.Studio()
        self.v = self.w.viewer
        self.w.resize(1280, 768)
        self.w.show()
        self.addCleanup(self.close_window, self.w)
        self.app.processEvents()

    def close_window(self, w):
        if w.isVisible() or w.viewer.worker.isRunning():
            w.close()
        self.assertFalse(w.viewer.worker.isRunning())
        w.deleteLater()
        self.app.processEvents()

    def until(self, predicate):
        limit = monotonic() + 5
        while not predicate():
            self.assertLess(monotonic(), limit, f"Qt 작업 대기 시간 초과 · {self.errors}")
            QTest.qWait(3)

    def ready(self, expected=None):
        self.until(lambda: not self.v.waiting)
        self.assertIsNotNone(self.v.rgb, self.v.empty_note.text())
        self.assertEqual(self.v.cursor, self.v.position)
        if expected is not None:
            self.assertEqual(self.v.position, expected)
        self.assertEqual(int(self.v.frame_number.text()), self.v.position + 1)

    def clip(self, variant=0, count=24):
        path = self.root / f"시점-{variant}.mov"
        movie(path, count=count, variant=variant, start=900)
        return path

    def import_clips(self, *paths):
        with patch.object(QFileDialog, "getOpenFileNames", return_value=(list(map(str, paths)), "")):
            QTest.mouseClick(self.w.import_btn, Qt.LeftButton)
        self.ready()
        return self.v.asset

    def key(self, key, modifiers=Qt.NoModifier):
        # The offscreen platform can leave a top-level window inactive after
        # a nested modal event loop has closed.
        self.w.activateWindow()
        self.v.setFocus()
        self.app.processEvents()
        QTest.keyClick(self.v, key, modifiers)

    def click_row(self, reel, i):
        item = reel.item(i)
        reel.scrollToItem(item)
        self.app.processEvents()
        QTest.mouseClick(reel.viewport(), Qt.LeftButton, pos=reel.visualItemRect(item).center())
        self.ready()

    def modal(self, open_dialog, cls, action):
        """Drive a real exec() and forward any assertion out of the nested loop."""
        seen, failures = [], []
        timer = QTimer(self.w)

        def respond():
            d = self.app.activeModalWidget()
            if d is None:
                return
            timer.stop()
            seen.append(type(d))
            try:
                self.assertIsInstance(d, cls)
                action(d)
            except Exception as exc:
                failures.append(exc)
            finally:
                if d.isVisible():
                    d.reject()

        timer.timeout.connect(respond)
        timer.start(3)
        try:
            open_dialog()
        finally:
            timer.stop()
            timer.deleteLater()
        if failures:
            raise failures[0]
        self.assertEqual(len(seen), 1, self.errors)

    def check_guide(self, owner, document, heading=None):
        from visualreflex.ui.guide import Guide
        owner.activateWindow()
        self.app.processEvents()
        QTest.keyClick(owner.focusWidget() or owner, Qt.Key_F1)
        self.app.processEvents()
        guide = self.app.activeModalWidget()
        try:
            self.assertIsInstance(guide, Guide)
            self.assertIn(document, guide.status.text())
            if heading:
                self.assertEqual(guide.text.textCursor().block().text(), heading)
                bar = guide.text.verticalScrollBar()
                self.assertTrue(guide.text.cursorRect().top() <= 12 or bar.value() == bar.maximum())
        finally:
            if isinstance(guide, Guide):
                QTest.keyClick(guide, Qt.Key_Escape)
                self.app.processEvents()
        self.assertIs(self.app.activeModalWidget(), owner)

    def cancel_second(self, trigger, phase):
        """Synchronize at item 2. The real cancel button must stop the worker."""
        reached, resume = Event(), Event()
        update = jobs.Task.update

        def gate(worker, message, i, n):
            if message.startswith("2/") and phase in message and i == 2:
                reached.set()
                if not resume.wait(5):
                    raise TimeoutError("취소 조작 대기 시간 초과")
            update(worker, message, i, n)

        timer = QTimer(self.w)

        def cancel():
            if reached.is_set():
                timer.stop()
                dialog = self.app.activeModalWidget()
                try:
                    QTest.mouseClick(dialog.cancel, Qt.LeftButton)
                finally:
                    resume.set()

        timer.timeout.connect(cancel)
        timer.start(2)
        try:
            with patch.object(jobs.Task, "update", gate):
                trigger()
            self.assertTrue(reached.is_set() and resume.is_set())
        finally:
            timer.stop()
            timer.deleteLater()
            resume.set()


class StudioTests(StudioCase):
    def test_time_warning_follows_active_clip_and_hover(self):
        raw = self.p.import_video(without_pts(self.root / "raw.h264"))
        child = render(self.p, raw, "격자", Recipe(0, 6, fps="30"))
        control = self.p.import_video(self.clip())
        for asset, warning in [(raw, "PTS 누락"), (child, "상위 시각 추정"), (control, "")]:
            self.v.select(asset, frame=2)
            self.ready(2)
            self.v._hovered(0, 0)
            self.assertIn("RGB", self.v.position_info.text())
            self.v._hovered(-1, -1)
            text = self.v.position_info.text()
            self.assertEqual("추정" in text, bool(warning))
            if warning:
                self.assertEqual(text.count(warning), 1)

    def test_project_switch_rejected_on_link_keeps_previous_frame_and_session(self):
        from visualreflex.project import Project, ProjectBusy, writer_lock
        a = self.import_clips(self.clip())
        rgb = self.v.rgb
        broken = Project.create(self.root / "invalid")
        bad = broken.path(broken.import_video(self.clip(2)))
        bad.unlink()
        bad.symlink_to(self.p.path(a))
        self.w.open_project(broken.root)
        self.assertIn("심볼릭", self.errors.pop())
        self.assertIs(self.w.project, self.p)
        self.assertIs(self.v.project, self.p)
        self.assertIs(self.v.rgb, rgb)
        self.assertEqual(self.v.asset, a)
        with writer_lock(broken.root), self.assertRaises(ProjectBusy), writer_lock(self.p.root):
            self.fail()

    def test_bad_preview_keeps_previous_project_and_is_reported_by_verify(self):
        from visualreflex.audit import verify_project
        from visualreflex.project import Project, ProjectBusy, writer_lock
        a = self.import_clips(self.clip())
        bad = Project.create(self.root / "broken")
        bad.import_video(self.clip(3))
        with bad.db(True) as db:
            db.execute("UPDATE previews SET jpeg='broken' WHERE ordinal=0")
        with self.assertRaisesRegex(ValueError, "미리보기"):
            verify_project(bad)
        self.w.open_project(bad.root)
        self.assertIn("미리보기", self.errors.pop())
        self.assertIs(self.w.project, self.p)
        self.assertIs(self.v.project, self.p)
        self.assertEqual(self.v.asset, a)
        with writer_lock(bad.root), self.assertRaises(ProjectBusy), writer_lock(self.p.root):
            self.fail()

    def test_project_session_serializes_windows_and_cli_writes_but_allows_queries(self):
        def cli(*args, code=0):
            r = subprocess.run([VR, "--json", "-p", self.p.root, *args],
                               text=True, capture_output=True, timeout=20)
            self.assertEqual(r.returncode, code, (r.stdout, r.stderr))
            return json.loads(r.stdout)

        self.import_clips(self.clip())
        other = window.Studio()
        self.addCleanup(self.close_window, other)
        other.open_project(self.p.root)
        self.assertIsNone(other.project)
        self.assertIn("사용 중", self.errors.pop())
        self.assertEqual(cli("project", "status")["result"]["videos"]["total"], 1)
        self.assertEqual(cli("project", "rename", "허용 안 됨", "--apply", code=4)["error"]["code"], "busy")
        self.w.open_project(self.root / "없음")
        self.assertTrue(self.errors.pop())
        self.assertIs(self.w.project, self.p)
        self.assertEqual(cli("project", "rename", "여전히 잠김", "--apply", code=4)["error"]["code"], "busy")
        self.w.home()
        self.assertIsNone(self.v.project)
        self.assertEqual(cli("project", "rename", "변경", "--apply")["result"]["name"], "변경")
        other.open_project(self.p.root)
        self.assertEqual(other.project.name, "변경")
        other.close()
        cli("project", "rename", "다시 열기", "--apply")
        self.w.open_project(self.p.root)
        self.ready()
        self.assertEqual(self.w.project.name, "다시 열기")

    def test_recent_projects_selection_search_archive_and_restore(self):
        a, b = self.clip(), self.clip(2)
        first = self.import_clips(a, b, a)
        self.assertEqual(self.v.left_list.count(), 2)
        self.assertTrue(self.w.compare_btn.isEnabled())
        self.click_row(self.v.left_list, 1)
        self.assertNotEqual(self.v.asset, first)
        second = self.v.asset
        np.testing.assert_array_equal(self.v.rgb, sample(0, variant=2))

        def change(d):
            d.name.setText("두 번째 시점")
            d.tags.setText("side view")
            d.origin.setCurrentIndex(d.origin.findData("simulation"))
            d.accept()

        self.modal(lambda: self.key(Qt.Key_D), Inspector, change)
        self.assertEqual(self.w.clip.text(), "두 번째 시점")
        self.click_row(self.v.left_list, 0)
        self.key(Qt.Key_Slash)
        self.assertTrue(self.v.search.hasFocus())
        QTest.keyClicks(self.v.search, "SIDE view")
        self.assertTrue(self.v.left_list.item(0).isHidden())
        self.assertFalse(self.v.left_list.item(1).isHidden())
        QTest.keyClick(self.v.search, Qt.Key_Return)
        self.ready(0)
        self.assertEqual(self.v.asset, second)
        self.assertEqual(self.v.search.text(), "SIDE view")

        def archive(d):
            d.archived.setChecked(True)
            d.accept()

        self.modal(self.w.inspect_btn.click, Inspector, archive)
        self.ready()
        self.assertEqual(self.v.asset, first)
        self.assertEqual(self.v.left_list.count(), 1)
        self.assertFalse(self.v.left_list.item(0).isHidden())
        self.assertEqual(self.v.search.text(), "")
        self.key(Qt.Key_Escape)
        self.assertFalse(self.v.search.isVisible())
        self.assertTrue(self.p.path(second).is_file())
        with patch.object(QInputDialog, "getItem", return_value=("1. 두 번째 시점", True)):
            self.v.archive.click()
        self.ready()
        self.assertEqual(self.v.asset, second)
        self.assertEqual(self.p.asset(second)["archived"], 0)
        with patch.object(QInputDialog, "getText", return_value=("재확인 실험", True)):
            self.w.rename_project()
        self.w.home()
        self.assertEqual(self.settings().value("recent", [], type=list), [str(self.p.root)])
        link = self.w.welcome.links.itemAt(1).widget()
        self.assertIn("재확인 실험", link.text())
        link.click()
        self.ready()
        self.assertEqual(self.w.project.id, self.p.id)
        self.assertEqual(self.w.project.name, "재확인 실험")
        self.assertEqual(self.v.left_list.count(), 2)
        self.assertEqual(self.v.asset, second)

    def test_small_window_retains_actions_and_last_frame_across_sessions(self):
        self.w.resize(784, 552)
        self.app.processEvents()
        self.import_clips(self.clip(1), self.clip(2))
        self.click_row(self.v.left_list, 1)
        second = self.v.asset
        self.v.seek(8)
        self.ready(8)
        self.v.change_range(3, 10)
        for b in (self.w.edit_btn, self.w.compare_btn, self.w.label_btn, self.w.dataset_btn,
                  self.v.loop, self.v.save):
            self.assertTrue(b.isVisible() and b.isEnabled())
            self.assertFalse(b.icon().isNull())
            self.assertTrue(self.w.rect().contains(b.mapTo(self.w, b.rect().center())))
            self.assertTrue(b.accessibleName())
        self.assertFalse(self.w.dataset_btn.text())
        self.w.close()
        self.open_window()
        self.w.open_project(self.p.root)
        self.ready(8)
        self.assertTrue(self.w.dataset_btn.text())
        self.assertEqual((self.v.asset, self.v.start, self.v.stop), (second, 3, 10))

    def test_restore_and_live_workspace_selection_are_independent(self):
        from types import SimpleNamespace
        other = SimpleNamespace(root=self.root / "복원.vrstudio", id=self.p.id)
        library.last_selection(self.p, "a")
        self.assertIsNone(library.last_selection(other))
        library.last_selection(other, "b")
        self.assertEqual(library.last_selection(self.p), "a")
        self.assertEqual(library.last_selection(other), "b")

    def test_choose_track_and_reimport_existing_first_video(self):
        from visualreflex.dataset import plan
        path = self.root / "양안.mov"
        two_streams(path)
        a = self.import_clips(path)
        self.assertIn("#0", self.w.clip.text())
        self.assertIn("스트림", self.w.statusBar().currentMessage())
        with (patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")),
              patch.object(QInputDialog, "getItem", side_effect=lambda *args: (args[3][1], True))):
            self.w.choose_stream()
        self.ready(0)
        b = self.v.asset
        self.assertNotEqual(a, b)
        self.assertIn("#1", self.w.clip.text())
        np.testing.assert_array_equal(self.v.rgb, sample(0, variant=8))
        groups = plan(self.p).graph.groups
        self.assertEqual(groups[a], groups[b])
        self.assertEqual(self.import_clips(path), a)
        self.assertEqual(len(self.p.assets()), 2)

    def test_help_in_nested_editors_preserves_draft_and_pauses_motion(self):
        self.import_clips(self.clip())

        def motion(m):
            m.tabs.setCurrentIndex(2)
            m.play_button.click()
            self.assertTrue(m._play.isActive())
            self.check_guide(m, "MOTION.md", "조금 흔들린 빈 배경 맞추기")
            self.assertFalse(m._play.isActive())

        def adjust(d):
            d.name.setText("작성 중인 제목")
            d.name.setFocus()
            self.check_guide(d, "VIDEO.md", "비교와 편집")
            self.assertEqual(d.name.text(), "작성 중인 제목")
            d.tabs.setCurrentIndex(3)
            self.check_guide(d, "MOTION.md")
            self.modal(d.motion_btn.click, editor.MotionEditor, motion)

        self.modal(self.w.edit_btn.click, editor.Editor, adjust)

    def test_help_opens_supplied_guide_searches_and_follows_only_local_topics(self):
        from visualreflex.ui.guide import TOPICS
        self.key(Qt.Key_F1)
        guide = self.w.guide
        self.assertTrue(guide.isVisible())
        for index, key in enumerate(TOPICS):
            guide.topics.setCurrentRow(index)
            self.assertGreater(len(guide.text.toPlainText()), 500, key)
            self.assertIn(key, guide.status.text())
        guide.text.anchorClicked.emit(QUrl("DATASETS.md"))
        self.assertIn("자료까지", guide.text.toPlainText())
        guide.query.setText("검수")
        guide.find()
        self.assertEqual(guide.text.textCursor().selectedText(), "검수")
        guide.find(True)
        self.assertEqual(guide.text.textCursor().selectedText(), "검수")
        guide.query.setText("없는문서내용123")
        guide.find()
        self.assertIn("없습니다", guide.status.text())
        for url in ("https://example.invalid/VIDEO.md", "../AGENTS.md", "file:///tmp/VIDEO.md"):
            guide.text.anchorClicked.emit(QUrl(url))
            self.assertIn("참고 위치", guide.status.text())
            self.assertEqual(guide.topics.currentRow(), list(TOPICS).index("DATASETS.md"))
        guide.close()
        self.w.home()
        self.w.welcome.guide_button.click()
        self.assertTrue(self.w.guide.isVisible())
        self.w.close()
        self.assertFalse(guide.isVisible())

    def test_welcome_demo_in_fresh_location(self):
        self.w.home()
        path = self.root / "내 모의"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            QTest.mouseClick(self.w.welcome.demo_button, Qt.LeftButton)
            self.ready(26)
            self.assertEqual(self.w.project.root, path.with_suffix(".vrstudio"))
            self.assertEqual(len(self.w.project.assets()), 7)
            self.assertEqual((self.v.start, self.v.stop), (16, 40))
            self.w.make_demo()
            self.assertIn("덮어쓰지", self.errors.pop())
            self.assertEqual(len(self.w.project.assets()), 7)

    def test_bad_import_duplicate_missing_and_matching_relink(self):
        a, b = self.clip(), self.clip(1)
        broken = self.root / "불완전.mov"
        broken.write_bytes(b"not a video")
        asset = self.import_clips(broken, a)
        self.assertIn(broken.name, self.errors.pop())
        self.assertEqual(self.import_clips(a), asset)
        self.assertEqual(len(self.p.assets()), 1)
        managed = self.p.path(asset)
        managed.unlink()
        self.v.select(asset)
        self.assertIsNone(self.v.rgb)
        self.assertFalse(self.w.edit_btn.isEnabled())
        self.assertIn("누락", self.v.empty_note.text())
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(b), "")):
            self.v.empty_button.click()
        self.assertIn("지문", self.errors.pop())
        self.assertFalse(managed.exists())
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(a), "")):
            self.v.empty_button.click()
        self.ready(0)
        self.assertEqual(file_hash(a), file_hash(managed))
        self.assertEqual(list((self.p.root / ".work").iterdir()), [])

    def test_cancel_multi_import_keeps_only_completed_sources(self):
        paths = [self.clip(i) for i in range(3)]
        self.cancel_second(lambda: self.import_clips(*paths), "프레임 색인")
        self.assertEqual([a["name"] for a in self.p.assets()], [paths[0].name])
        self.assertEqual(list((self.p.root / ".work").iterdir()), [])
        self.import_clips(*paths)
        self.assertEqual(self.v.left_list.count(), 3)

    def test_shortcuts_seek_and_unchanged_fractional_timestamp(self):
        self.import_clips(self.clip())
        self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.ready(10)
        self.key(Qt.Key_End)
        self.ready(23)
        self.key(Qt.Key_Home)
        self.ready(0)
        for _ in range(3):
            self.key(Qt.Key_Right)
        self.ready(3)
        self.assertEqual(self.v.elapsed.text(), "00:00:00.100")
        # 100.03333… ms rounds down in the four-decimal input. Confirming
        # the unmodified value must not seek to the immediately previous frame.
        self.modal(lambda: self.key(Qt.Key_T), QInputDialog, lambda d: d.accept())
        self.ready(3)
        with patch.object(QInputDialog, "getDouble", return_value=(75., True)):
            self.key(Qt.Key_T)
        self.ready(1)
        with patch.object(QInputDialog, "getInt", return_value=(7, True)):
            self.key(Qt.Key_G)
        self.ready(6)
        np.testing.assert_array_equal(self.v.rgb, sample(6))
        self.v.view.set_zoom(2.5)
        self.key(Qt.Key_F)
        self.assertEqual(self.v.zoom.currentData(), 0)
        self.key(Qt.Key_Z)
        self.assertTrue(self.v.detail.isChecked())
        self.key(Qt.Key_V)
        self.assertFalse(self.v.left.isVisible() or self.v.right.isVisible())
        self.key(Qt.Key_Escape)
        self.assertTrue(self.v.left.isVisible() and self.v.right.isVisible())

    def test_loop_and_playback_use_every_selected_frame(self):
        self.import_clips(self.clip(count=10))
        v = self.v
        for i, key in ((2, Qt.Key_I), (4, Qt.Key_O)):
            v.seek(i)
            self.ready(i)
            self.key(key)
        self.assertEqual((v.start, v.stop), (2, 5))
        self.key(Qt.Key_Home)
        self.ready(0)
        self.key(Qt.Key_L)
        self.ready(2)
        self.assertTrue(v.loop.isChecked())
        v.speed.setCurrentIndex(v.speed.findData(4))
        # Count commits to the visible viewport on the GUI thread. Decoder
        # signals may include superseded requests or still be queued.
        draw = self.enterContext(patch.object(v.view, "set_frame", wraps=v.view.set_frame))
        self.key(Qt.Key_Space)
        self.until(lambda: draw.call_count >= 7)
        self.key(Qt.Key_Space)
        self.ready()
        self.assertFalse(v.timer.isActive())
        self.assertEqual([int(c.args[0][2, 2, 0]) for c in draw.call_args_list[:7]],
                         [3, 4, 2, 3, 4, 2, 3])
        v.clear_range()
        self.key(Qt.Key_End)
        self.ready(9)
        draw.reset_mock()
        self.key(Qt.Key_Space)
        self.until(lambda: not v.timer.isActive())
        self.ready(9)
        self.assertEqual([int(c.args[0][2, 2, 0]) for c in draw.call_args_list], list(range(10)))

    def test_immediate_boundary_after_seek_rejects_stale_actions(self):
        self.import_clips(self.clip(count=40))
        v = self.v
        v.seek(39)
        self.assertTrue(v.waiting)
        v.set_in()
        self.assertFalse(self.w.edit_btn.isEnabled())
        self.assertFalse(self.w.label_btn.isEnabled())
        self.assertFalse(self.w.export_btn.isEnabled())
        self.assertFalse(v.save.isEnabled())
        with patch.object(QFileDialog, "getExistingDirectory") as dialog:
            v.export_frames()
            dialog.assert_not_called()
        self.ready(39)
        self.assertEqual((v.start, v.stop), (39, 40))
        self.assertTrue(self.w.export_btn.isEnabled())
        v.seek(1)
        v.set_out()
        self.ready(1)
        self.assertEqual((v.start, v.stop), (1, 2))
        v.seek(25)
        v.set_in()
        v.seek(5)
        self.ready(5)
        self.assertEqual((v.start, v.stop), (1, 2))

    def test_cached_frame_does_not_hide_deleted_copy(self):
        key = self.import_clips(self.clip())
        self.v.seek(5)
        self.ready(5)
        self.p.path(key).unlink()
        self.v.seek(0)
        self.until(lambda: not self.v.waiting)
        self.assertIsNone(self.v.rgb)
        self.assertFalse(self.w.edit_btn.isEnabled())

    def test_save_edit_navigate_marks_and_reopen(self):
        asset = self.import_clips(self.clip(count=48))
        v = self.v
        for i, key in ((5, Qt.Key_I), (10, Qt.Key_O)):
            v.seek(i)
            self.ready(i)
            self.key(key)

        def save(d):
            self.assertEqual((d.a.value(), d.b.value()), (6, 11))
            d.a.setValue(13)
            self.assertFalse(d.submit.isEnabled())
            d.a.setValue(6)
            d.name.setText("접근")
            d.note.setPlainText("메모")
            d.submit.click()

        self.modal(lambda: self.key(Qt.Key_S), library.MarkDialog, save)
        first = v.selected
        self.assertIn(5, self.p.index(asset).thumbnails)
        self.assertEqual(v.right_list.count(), 1)

        def edit(d):
            self.assertEqual(d.note.toPlainText(), "메모")
            d.name.setText("빠른 접근")
            d.note.setPlainText("끝 경계 수정")
            d.a.setValue(7)
            d.b.setValue(9)
            d.submit.click()

        def select_menu_item(index):
            # Native popup menus cannot grab the keyboard offscreen. Choose
            # the real action without entering a platform-specific menu loop.
            class Menu(QMenu):
                def exec(self, pos):
                    return self.actions()[index]

            point = v.right_list.visualItemRect(v.right_list.item(0)).center()
            with patch.object(viewer, "QMenu", Menu):
                v.right_list.customContextMenuRequested.emit(point)

        self.modal(lambda: select_menu_item(0), library.MarkDialog, edit)
        mark = self.p.marks(asset)[0]
        self.assertEqual((mark["id"], mark["start"], mark["stop"], mark["name"], mark["note"]),
                         (first, 6, 9, "빠른 접근", "끝 경계 수정"))
        v.change_range(14, 15)
        self.modal(v.save.click, library.MarkDialog, lambda d: d.submit.click())
        second = v.selected
        self.assertEqual(len(v.marks), 2)
        self.key(Qt.Key_BracketLeft)
        self.ready(6)
        self.assertEqual(v.selected, first)
        self.key(Qt.Key_BracketRight)
        self.ready(14)
        self.assertEqual(v.selected, second)
        self.click_row(v.right_list, 0)
        self.assertEqual((v.position, v.start, v.stop), (6, 6, 9))
        self.key(Qt.Key_Right)
        self.ready(7)
        self.w.close()
        self.open_window()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.p.root)):
            self.w.welcome.open_button.click()
        self.ready(7)
        v = self.v
        self.assertEqual((v.start, v.stop, v.selected), (6, 9, first))
        self.assertEqual(v.right_list.count(), 2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            select_menu_item(1)
        self.assertEqual([m["id"] for m in self.p.marks(asset)], [second])
        self.assertEqual(self.p.verify_file(asset), self.p.path(asset))

    def test_export_single_range_repeat_and_movie_copy(self):
        source = self.clip()
        asset = self.import_clips(source)
        self.v.change_range(2, 5)
        self.v.seek(3)
        self.ready(3)
        self.v.view.set_overlay(point=(15, 15))
        export = self.w.export_btn.menu().actions()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            self.key(Qt.Key_E, Qt.ControlModifier)
            export[1].trigger()
            export[1].trigger()
        manifests = sorted(self.root.glob("frames-*/frames.json"))
        self.assertEqual(len(manifests), 3)
        found = []
        for path in manifests:
            info = json.loads(path.read_text())
            self.assertEqual(info["asset"], asset)
            self.assertEqual(info["time_base"], "1/90000")
            found.append([r["ordinal"] for r in info["frames"]])
            for r in info["frames"]:
                image = path.parent / r["file"]
                self.assertEqual(file_hash(image), r["sha256"])
                np.testing.assert_array_equal(cv2.imread(str(image))[:, :, ::-1], sample(r["ordinal"]))
        self.assertEqual(sorted(found), [[2, 3, 4], [2, 3, 4], [3]])
        messages = []
        self.v.status.connect(messages.append)
        path = manifests[found.index([2, 3, 4])]
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            export[-1].trigger()
            self.assertIn("추출 PNG 3장 대조 통과", messages[-1])
            (path.parent / "frame-00000004.png").write_bytes(b"truncated")
            export[-1].trigger()
            self.assertIn("PNG 지문", self.errors.pop())
        dest = self.root / "외부 복사.mov"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(dest), "")):
            export[2].trigger()
            self.assertEqual(dest.read_bytes(), source.read_bytes())
            export[2].trigger()
        self.assertEqual(len(self.errors), 1)
        self.errors.pop()
        self.assertEqual(dest.read_bytes(), source.read_bytes())

    def test_preview_preserves_source_after_stride_change_and_reopen(self):
        src = self.import_clips(self.clip())
        self.v.seek(6)
        self.ready(6)

        def check(d):
            self.assertEqual(d.slider.value(), 3)
            np.testing.assert_array_equal(d.a._rgb, sample(6))
            np.testing.assert_array_equal(d.b._rgb, sample(6))

        def set_stride(d):
            self.assertEqual(d.slider.value(), 6)
            d.stride.setValue(2)
            self.until(lambda: not d.refresh_timer.isActive())
            check(d)

        self.modal(lambda: self.key(Qt.Key_E), editor.Editor, set_stride)
        self.assertEqual(self.p.work(src, "batch")["draft"]["stride"], 2)
        self.modal(self.w.edit_btn.click, editor.Editor, check)

    def test_invalid_preview_recovers_and_render_matches_reproduction(self):
        src = self.import_clips(self.clip())
        self.v.change_range(2, 14)
        self.v.seek(6)
        self.ready(6)
        expected = np.clip(sample(4)[4:54, 10:120][:, ::-1].astype(int) + 20, 0, 255).astype(np.uint8)

        def render(d):
            d.name.setText("잘라낸 좌우 반전")
            d.values["brightness"].setValue(20)
            d.flip.setChecked(True)
            d.crop_check.setChecked(True)
            for field, value in zip(d.crop, [10, 4, 110, 50], strict=True):
                field.setValue(value)
            d.speed.setText("3/2")
            d.stride.setValue(2)
            d.fps.setText("잘못된 속도")
            self.until(lambda: not d.refresh_timer.isActive())
            self.assertIsNone(d.b._rgb)
            self.assertFalse(d.single.isEnabled() or d.add.isEnabled())
            d.fps.setText("30")
            self.until(lambda: not d.refresh_timer.isActive())
            self.assertTrue(d.single.isEnabled(), d.warning.text())
            self.assertEqual(d.slider.maximum(), 8)
            d.slider.setValue(2)
            np.testing.assert_array_equal(d.a._rgb, sample(4))
            np.testing.assert_array_equal(d.b._rgb, expected)
            d.single.click()

        self.modal(self.w.edit_btn.click, editor.Editor, render)
        self.ready(0)
        child = self.v.asset
        self.assertNotEqual(child, src)
        self.assertEqual(self.p.asset(child)["name"], "잘라낸 좌우 반전")
        index = self.p.index(child)
        self.assertEqual(len(index.timeline), 9)
        self.assertEqual(index.timeline.times[2], Fraction(1, 15))
        self.assertEqual(self.p.mapping(child)[2], [4, None])
        with Reader(self.p.path(child), index) as reader:
            np.testing.assert_array_equal(reader.frame(2), expected)
        self.w.replay.trigger()
        self.ready(0)
        self.assertNotIn(self.v.asset, (src, child))
        self.assertEqual(self.v.index.signatures, index.signatures)
        self.assertEqual(self.v.index.timeline.times, index.timeline.times)
        self.assertEqual(self.p.mapping(child), self.p.mapping(self.v.asset))

    def test_reedit_held_frame_from_direct_parent_keeps_both_workspaces(self):
        src = self.import_clips(self.clip())
        self.assertFalse(self.w.variant.isEnabled())
        self.v.change_range(1, 7)

        def create(d):
            d.name.setText("저장해 둘 목록")
            d.add.click()
            d.name.setText("밝은 조건")
            d.values["brightness"].setValue(19)
            d.fps.setText("120")
            d.single.click()

        self.modal(self.w.edit_btn.click, editor.Editor, create)
        self.ready(0)
        child = self.v.asset
        stored = self.p.asset(child)
        batch = self.p.work(src, "batch")
        self.assertEqual(len(batch["items"]), 1)
        self.assertTrue(self.w.variant.isEnabled())
        self.v.seek(2)
        self.ready(2)
        self.assertEqual(self.p.mapping(child)[0][0], self.p.mapping(child)[2][0])

        def revise(d):
            self.assertEqual((d.asset, d.start, d.stop), (src, 1, 7))
            self.assertEqual(d.slider.value(), 2)
            self.assertEqual(d.values["brightness"].value(), 19)
            np.testing.assert_array_equal(d.b._rgb, self.v.rgb)
            self.assertFalse(d.queue)
            d.values["brightness"].setValue(25)
            d.add.click()
            d.name.setText("재개할 초안")
            d.save_draft()

        self.modal(lambda: self.key(Qt.Key_E, Qt.ShiftModifier), editor.Editor, revise)
        self.assertEqual(self.p.work(src, "batch"), batch)

        def resume(d):
            self.assertEqual(d.name.text(), "재개할 초안")
            self.assertEqual(len(d.queue), 1)
            self.assertEqual(d.values["brightness"].value(), 25)
            d.reset_btn.click()
            self.assertEqual(d.values["brightness"].value(), 19)
            self.assertEqual(d.fps.text(), "120")
            d.values["brightness"].setValue(-15)
            d.single.click()

        self.modal(self.w.variant.trigger, editor.Editor, resume)
        self.ready(0)
        self.assertNotIn(self.v.asset, (src, child))
        self.assertEqual(self.p.parents(self.v.asset)[0]["parent"], src)
        self.assertEqual(self.p.mapping(self.v.asset), self.p.mapping(child))
        np.testing.assert_array_equal(self.v.rgb, np.maximum(sample(1).astype(int)-15, 0))
        self.assertEqual(self.p.work(src, "batch"), batch)
        self.assertEqual(len(self.p.work(src, "variant:" + child)["items"]), 1)
        self.assertEqual(self.p.asset(child)["recipe"], stored["recipe"])
        self.assertEqual(file_hash(self.p.path(child)), stored["sha256"])

    def test_queue_json_roundtrip_and_refuse_wrong_source(self):
        self.import_clips(self.clip(), self.clip(1))
        path = self.root / "편집 조건.json"

        def save(d):
            d.name.setText("표본 3")
            d.stride.setValue(3)
            d.values["noise"].setValue(5)
            d.values["seed"].setValue(345)
            d.add.click()
            self.assertEqual(d.table.rowCount(), 1)
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
                d.save_queue()
            d.table.selectRow(0)
            d.delete_entry()
            self.assertEqual(d.queue, [])
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                d.load_queue()
            self.assertEqual(d.queue[0][1].look.seed, 345)
            d.reset()
            d.table.cellDoubleClicked.emit(0, 1)
            self.assertEqual((d.name.text(), d.stride.value()), ("표본 3", 3))

        self.modal(self.w.edit_btn.click, editor.Editor, save)
        self.click_row(self.v.left_list, 1)

        def fail(d):
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                d.load_queue()
            self.assertIn("지문", self.errors.pop())
            self.assertEqual(d.queue, [])

        self.modal(self.w.edit_btn.click, editor.Editor, fail)

    def test_cancel_second_render_keeps_finished_first_and_retries_rest(self):
        src = self.import_clips(self.clip(count=8))

        def cancel(d):
            d.name.setText("조도")
            d.series()
            self.assertEqual(d.table.rowCount(), 3)
            self.cancel_second(d.batch.click, "파생 영상 생성")
            self.assertEqual(len(d.created), 1)
            self.assertEqual([r.look.brightness for _, r in d.queue], [0, 35])
            self.assertEqual(d.table.rowCount(), 2)
            self.assertTrue(d.isVisible())

        self.modal(self.w.edit_btn.click, editor.Editor, cancel)
        self.ready()
        self.assertNotEqual(self.v.asset, src)
        self.assertEqual(len(self.p.assets()), 2)
        self.assertEqual(len(self.p.work(src, "batch")["items"]), 2)
        self.assertEqual(list((self.p.root / ".work").iterdir()), [])
        self.click_row(self.v.left_list, 0)

        def retry(d):
            self.assertEqual(d.table.rowCount(), 2)
            d.batch.click()
            self.assertEqual(len(d.created), 2)

        self.modal(self.w.edit_btn.click, editor.Editor, retry)
        self.ready()
        children = self.p.assets()[1:]
        self.assertEqual([json.loads(a["recipe"])["edit"]["look"]["brightness"] for a in children],
                         [-35, 0, 35])
        self.assertEqual(self.p.work(src, "batch")["items"], [])
        self.assertEqual(self.v.asset, children[-1]["id"])
        self.assertEqual(len(list((self.p.root / "media").iterdir())), 4)

    def test_unrepresentable_mov_timebase_only_fails_its_own_entry(self):
        src = self.import_clips(self.clip(count=8))

        def render(d):
            for name, rate in (("기본", "1"), ("정밀도 초과", "999983/999979"), ("두 배", "2")):
                d.name.setText(name)
                d.speed.setText(rate)
                d.add.click()
            d.batch.click()
            self.assertEqual(len(d.created), 2)
            self.assertEqual([name for name, _ in d.queue], ["정밀도 초과"])
            self.assertIn("정밀도 초과", self.errors.pop())

        self.modal(self.w.edit_btn.click, editor.Editor, render)
        self.ready()
        self.assertEqual([a["name"] for a in self.p.assets()[1:]], ["기본", "두 배"])
        self.assertEqual(self.p.work(src, "batch")["items"][0][0], "정밀도 초과")
        self.assertEqual(list((self.p.root / ".work").iterdir()), [])

    def test_switch_during_decode_never_displays_the_old_clip(self):
        self.import_clips(self.clip(), self.clip(1))
        reached, resume = Event(), Event()
        original = Reader.frame

        def hold(reader, i):
            if i == 12:
                reached.set()
                if not resume.wait(5):
                    raise TimeoutError("다음 영상 선택 대기 시간 초과")
            return original(reader, i)

        v = self.v
        draw = self.enterContext(patch.object(v.view, "set_frame", wraps=v.view.set_frame))
        with patch.object(Reader, "frame", hold):
            try:
                v.seek(12)
                self.until(reached.is_set)
                v.seek(13)
                v.seek(14)
                item = v.left_list.item(1)
                QTest.mouseClick(v.left_list.viewport(), Qt.LeftButton,
                                 pos=v.left_list.visualItemRect(item).center())
                self.assertIsNone(v.rgb)
            finally:
                resume.set()
            self.ready(0)
        shown = [c.args[0] for c in draw.call_args_list if c.args[0] is not None]
        self.assertEqual(len(shown), 1)
        np.testing.assert_array_equal(shown[0], sample(0, variant=1))

    def test_motion_dialog_to_preview_and_published_clip(self):
        plate_path = self.root / "빈 배경.mov"
        movie(plate_path, count=4, blank=True)
        source = self.import_clips(self.clip(count=6), plate_path)
        plate = self.p.assets()[1]["id"]
        previews = []

        def move(m):
            for i in (0, 5):
                m.frame_no.setValue(i + 1)
                transform = m.view._transform()
                a = transform.map(QPointF(11 + i, 34)).toPoint()
                b = transform.map(QPointF(29 + i, 52)).toPoint()
                QTest.mousePress(m.view, Qt.LeftButton, pos=a)
                QTest.mouseMove(m.view, b)
                QTest.mouseRelease(m.view, Qt.LeftButton, pos=b)
            m.tabs.setCurrentIndex(1)
            m.preset.setCurrentIndex(m.preset.findData("shift_right"))
            m.generate.click()
            m.tabs.setCurrentIndex(2)
            m.plate_asset.setCurrentIndex(m.plate_asset.findData(plate))
            m.frame_no.setValue(1)
            m.preview_result.click()
            self.assertIsNotNone(m.view._rgb, m.message.text())
            previews.append(m.view._rgb.copy())
            m.apply_button.click()
            self.assertIsNotNone(m.motion, m.message.text())

        def publish(d):
            d.tabs.setCurrentIndex(3)
            self.modal(d.motion_btn.click, editor.MotionEditor, move)
            self.until(lambda: not d.refresh_timer.isActive())
            self.assertIsNotNone(d.motion)
            np.testing.assert_array_equal(d.b._rgb, previews[0])
            d.single.click()

        self.modal(self.w.edit_btn.click, editor.Editor, publish)
        self.ready(0)
        self.assertNotIn(self.v.asset, (source, plate))
        np.testing.assert_array_equal(self.v.rgb, previews[0])
        np.testing.assert_array_equal(self.v.rgb[43, 20], sample(0, blank=True)[43, 20])
        self.assertGreater(self.v.rgb[43, 44, 0], 200)
        parents = {p["role"]: p["parent"] for p in self.p.parents(self.v.asset)}
        self.assertEqual(parents, {"source": source, "plate": plate})
        recipe = json.loads(self.p.asset(self.v.asset)["recipe"])
        self.assertEqual(recipe["physical_truth"], "invalid")
