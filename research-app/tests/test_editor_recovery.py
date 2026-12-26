"""Editing recovery, queue portability and keyboard paths on local synthetic MOVs."""
from bisect import bisect_right
from dataclasses import replace
from fractions import Fraction
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QPushButton

from support import movie, two_streams
from visualreflex.audit import verify_project
from visualreflex.dataset import digest
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.media import Reader
from visualreflex.motion import Box
from visualreflex.project import Project, dumps
from visualreflex.registration import PlateFit
from visualreflex.render import render
from visualreflex.ui import editor, jobs
from visualreflex.ui.editor import Editor, SeriesDialog
from visualreflex.ui.theme import apply_theme
from visualreflex.ui.variations import VariationsDialog


class EditorRecovery(unittest.TestCase):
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
        self.project = Project.create(self.root / "시험.vrstudio")
        src = self.root / "실험.mov"
        movie(src, count=24, start=4500, rotate=90, sar=Fraction(4, 3))
        self.asset = self.project.import_video(src)
        self.errors = []
        for module in (editor, jobs):
            self.enterContext(patch.object(module, "error", lambda _, exc: self.errors.append(str(exc))))
        self.enterContext(patch.object(sys, "excepthook",
                                       lambda _, exc, tb: self.errors.append(repr(exc))))
        self.addCleanup(self.assertEqual, self.errors, [])

    def open(self, start=1, stop=17, asset=None):
        d = Editor(self.project, asset or self.asset, start, stop, start)
        self.addCleanup(d.deleteLater)
        self.addCleanup(self.close, d)
        d.show()
        d.activateWindow()
        self.app.processEvents()
        return d

    def close(self, d):
        if d.isVisible():
            if d.discard.isVisible():
                d.discard.click()
            else:
                d.reject()

    def state(self):
        return self.project.work(self.asset, "batch")

    def read_queue(self, d, source):
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")):
            d.load_queue()

    def write_queue(self, d):
        path = self.root / "생성 조건.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            d.save_queue()
        return path

    def legacy(self, asset, **kwargs):
        return {"source_sha256": self.project.asset(asset)["sha256"], "items": [], **kwargs}

    def test_small_editor_keeps_preview_and_optional_queue(self):
        d = self.open()
        d.index.meta["warnings"].append("두 번째 스트림")
        d.preview()
        d.resize(944, 456)
        self.app.processEvents()
        self.assertLessEqual(d.height(), 456)
        self.assertFalse(d.table.isVisible())
        self.assertTrue(d.show_list.isVisible())
        self.assertGreaterEqual(min(d.a.height(), d.b.height()), 135)
        d.add.click()
        self.assertTrue(d.batch.isEnabled())
        d.show_list.click()
        self.app.processEvents()
        self.assertTrue(d.table.isVisible())
        self.assertGreaterEqual(min(d.a.height(), d.b.height()), 100)
        self.assertLessEqual(d.height(), 456)
        d.table.selectRow(0)
        d.delete.click()
        self.assertFalse(d.queue)
        self.assertTrue(d.show_list.isChecked())
        d.show_list.click()
        self.assertFalse(d.table.isVisible())

    def test_separate_ranges_shared_queue_no_writes_on_open_and_close(self):
        first = self.open()
        first.name.setText("실험 A")
        first.values["brightness"].setValue(48)
        first.speed.setText("3/2")
        first.stride.setValue(2)
        first.enqueue()
        first.reject()
        self.project = Project(self.project.root)
        saved = self.state()
        with patch.object(self.project, "save_work", wraps=self.project.save_work) as save:
            other = self.open(12, 19)
            self.assertEqual(other.queue[0][0], "실험 A")
            self.assertEqual(other.values["brightness"].value(), 0)
            self.assertEqual(self.state(), saved)
            other.reject()
            save.assert_not_called()
        other = self.open(12, 19)
        other.name.setText("실험 B")
        other.flip.setChecked(True)
        other.enqueue()
        other.reject()
        first = self.open()
        self.assertEqual((first.name.text(), first.values["brightness"].value(),
                          first.speed.text(), first.stride.value()), ("실험 A", 48, "3/2", 2))
        self.assertEqual([n for n, r in first.queue], ["실험 A", "실험 B"])
        first.load_entry(1)
        self.assertIn("구간", first.warning.text())
        self.assertEqual(first.name.text(), "실험 A")
        first.name.setText("실험 A2")
        first.reject()
        other = self.open(12, 19)
        self.assertEqual(other.name.text(), "실험 B")
        self.assertTrue(other.flip.isChecked())

    def test_legacy_state_survives_opening_another_range_first(self):
        data = self.legacy(self.asset, title="이전 초안", draft=Recipe(1, 17, stride=3).to_dict())
        self.project.save_work(self.asset, "batch", data)
        w = self.open(0, 24)
        w.name.setText("전체")
        w.reject()
        self.assertEqual(self.state()["title"], "전체")
        d = self.open()
        self.assertEqual((d.name.text(), d.stride.value()), ("이전 초안", 3))

    def test_invalid_input_keeps_last_valid_before_preview_even_when_queue_changes(self):
        d = self.open()
        d.name.setText("직전 유효")
        d.enqueue()
        d.values["brightness"].setValue(36)
        d.speed.setText("3/2")
        d.speed.clear()
        d.preview()
        self.assertFalse(d.single.isEnabled())
        d.table.selectRow(0)
        d.delete_entry()
        d.reject()
        self.assertEqual(self.state()["items"], [])
        self.assertEqual(self.state()["draft"]["speed"], "3/2")
        d = self.open()
        self.assertEqual((d.name.text(), d.values["brightness"].value()), ("직전 유효", 36))
        d.name.clear()
        d.speed.setText("4")
        d.reject()
        self.assertEqual(self.state()["title"], "직전 유효")
        self.assertEqual(self.state()["draft"]["speed"], "3/2")

    def test_keyboard_spin_save_load_and_delete(self):
        d = self.open()
        spin = d.values["brightness"]
        spin.setFocus()
        spin.selectAll()
        QTest.keyClicks(spin, "62")
        QTest.keyClick(spin, Qt.Key_S, Qt.ControlModifier)
        self.assertEqual(self.state()["draft"]["look"]["brightness"], 62)
        d.enqueue()
        d.reset()
        if not d.table.isVisible():
            d.show_list.click()
            self.app.processEvents()
        d.table.setFocus()
        d.table.selectRow(0)
        QTest.keyClick(d.table, Qt.Key_Return)
        self.assertEqual(spin.value(), 62)
        QTest.keyClick(d.table, Qt.Key_Delete)
        self.assertEqual(d.queue, [])
        self.assertEqual(self.state()["items"], [])

    def test_failed_save_keeps_dialog_and_work_for_retry(self):
        d = self.open()
        d.name.setText("저장 보류")
        with patch.object(self.project, "save_work", side_effect=OSError("공간 부족")):
            d.reject()
            self.assertTrue(d.isVisible())
            self.assertIn("공간 부족", self.errors.pop())
        d.reject()
        self.assertEqual(self.state()["title"], "저장 보류")
        self.assertFalse(d.isVisible())

    def test_small_screen_all_tabs(self):
        d = self.open()
        d.resize(784, 620)
        d.series()
        for i in range(d.tabs.count()):
            d.tabs.setCurrentIndex(i)
            self.app.processEvents()
            self.assertLessEqual(d.minimumSizeHint().width(), 784)
            self.assertEqual(d.width(), 784)
            tab = d.tabs.currentWidget()
            self.assertEqual(tab.horizontalScrollBar().maximum(), 0)
            for b in d.findChildren(QPushButton):
                if b.isVisible():
                    self.assertLess(b.mapTo(d, QPoint(b.width()-1, 0)).x(), d.width(), b.text())

    def test_same_mov_two_streams_rejects_mismatched_and_legacy_lists(self):
        src = self.root / "두 시점.mov"
        two_streams(src)
        a, b = [self.project.import_video(src, stream=i) for i in range(2)]
        self.assertEqual(self.project.asset(a)["sha256"], self.project.asset(b)["sha256"])
        self.assertNotEqual(self.project.index(a).signatures, self.project.index(b).signatures)
        d = self.open(0, 10, a)
        d.name.setText("왼쪽")
        d.enqueue()
        path = self.write_queue(d)
        d.reject()
        other = self.open(0, 10, b)
        self.read_queue(other, path)
        self.assertIn("스트림", self.errors.pop())
        self.assertEqual(other.queue, [])
        old = self.legacy(a, items=json.loads(path.read_text())["items"])
        path.write_text(dumps(old))
        self.read_queue(other, path)
        self.assertIn("구형", self.errors.pop())
        self.assertEqual(other.queue, [])
        self.assertIsNone(self.project.work(b, "batch"))

    def test_strict_display_and_timing_identity_single_stream_legacy_compatible(self):
        d = self.open()
        d.name.setText("구간 예시")
        path = self.write_queue(d)
        obj = json.loads(path.read_text())
        meta = d.index.meta
        self.assertEqual(obj["timeline_sha256"], digest([meta["base"], d.index.records()]))
        self.assertEqual((obj["width"], obj["height"], obj["sar"]), (90, 160, "3/4"))
        self.read_queue(d, path)
        self.assertEqual(d.queue, [("구간 예시", d.recipe())])
        original = self.state()
        for key, value in (("turns", 0), ("height", 169), ("mirror", 0), ("sar", "1"),
                           ("time_base", "1/30"), ("timeline_sha256", "0"*64), ("stream", None)):
            with self.subTest(key=key):
                altered = dict(obj)
                if value is None:
                    del altered[key]
                else:
                    altered[key] = value
                path.write_text(dumps(altered))
                self.read_queue(d, path)
                self.assertIn(key, self.errors.pop())
                self.assertEqual(self.state(), original)
                self.assertEqual(len(d.queue), 1)
        old = self.legacy(self.asset, title="구형", draft=Recipe(1, 17, stride=4).to_dict())
        path.write_text(dumps(old))
        self.read_queue(d, path)
        self.assertEqual(d.queue[-1], ("구형", Recipe(1, 17, stride=4)))

    def test_external_values_exact_or_editor_refuses_without_mutating_queue(self):
        d = self.open()
        path = self.root / "외부.json"
        exact = Recipe(1, 17, look=Look(brightness=.75, hue=1.9, contrast=1.125))
        large = Recipe(1, 17, look=Look(seed=4294967296, noise=1))
        precise = Recipe(1, 17, look=Look(contrast=1.1234567))
        long_stride = Recipe(1, 17, stride=100)
        entries = [("소수", exact), ("큰 시드", large), ("고정밀", precise), ("큰 간격", long_stride)]
        data = self.legacy(self.asset, items=[[n, r.to_dict()] for n, r in entries])
        payload = dumps(data)
        path.write_text(payload)
        self.read_queue(d, path)
        d.load_entry(0)
        self.assertEqual(d.recipe(), exact)
        for i in (1, 2, 3):
            d.table.cellDoubleClicked.emit(i, 0)
            self.assertIn("정확히", d.warning.text())
            self.assertEqual(d.recipe(), exact)
            self.assertEqual(d.name.text(), "소수")
            self.assertEqual(d.queue, entries)
        saved = self.write_queue(d)
        self.assertEqual(json.loads(saved.read_text())["items"], data["items"])
        self.assertEqual(path.read_text(), payload)
        d.reject()
        restored = self.open()
        self.assertEqual(restored.queue, entries)
        self.assertEqual(restored.recipe(), exact)
        restored.render_queue()
        self.assertEqual(len(restored.created), len(entries))
        for asset, (_, recipe) in zip(restored.created, entries, strict=True):
            result = json.loads(self.project.asset(asset)["recipe"])["edit"]
            self.assertEqual(Recipe.from_dict(result), recipe)

    def test_same_bytes_and_appearance_different_lineage_reject_queue(self):
        cover = Look(cover=(0, 0, 90, 160))
        erase = Motion("remove", {1: Box(35, 130, 17, 17), 16: Box(35, 115, 17, 17)}, {})
        plain, composite = [render(self.project, self.asset, "같은 화면", Recipe(1, 17, cover, motion=m))
                            for m in (None, erase)]
        self.assertEqual(self.project.asset(plain)["sha256"], self.project.asset(composite)["sha256"])
        d = self.open(0, 16, composite)
        d.speed.setText("3/2")
        path = self.write_queue(d)
        d.reject()
        obj = json.loads(path.read_text())
        other = self.open(0, 16, plain)
        self.read_queue(other, path)
        self.assertIn("계보", self.errors.pop())
        self.assertFalse(other.queue)
        other.reject()
        self.project.update(self.asset, origin="simulation", role="reference")
        self.project.update(composite, name="합성의 새 이름")
        d = self.open(0, 16, composite)
        self.read_queue(d, path)
        self.assertEqual(len(d.queue), 1)
        self.assertEqual(d.queue[0][1].speed, "3/2")
        for key in ("inputs", "format"):
            obj.pop(key)
        path.write_text(dumps(obj))
        self.read_queue(d, path)
        self.assertIn("구형", self.errors.pop())
        self.assertEqual(len(d.queue), 1)
        d.batch.click()
        self.assertEqual(json.loads(self.project.asset(d.created[0])["recipe"])["physical_truth"], "invalid")

    def test_queue_requires_all_plate_proofs_but_not_an_unused_draft_plate(self):
        d = self.series_editor()
        plate = d.motion.plate[0]
        d.enqueue()
        d.set_motion(None)
        path = self.write_queue(d)
        obj = json.loads(path.read_text())
        self.assertEqual(set(obj["inputs"]["plates"]), {plate})
        obj["inputs"]["plates"][plate] = "a" * 64
        path.write_text(dumps(obj))
        self.read_queue(d, path)
        self.assertIn("계보", self.errors.pop())
        self.assertEqual(len(d.queue), 1)
        d.table.selectRow(0)
        d.delete_entry()
        d.enqueue()
        d.set_motion(Recipe.from_dict(obj["items"][0][1]).motion)
        target = self.root / "별도.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            d.save_queue()
        self.assertEqual(json.loads(target.read_text())["inputs"]["plates"], {})
        self.read_queue(d, target)
        self.assertEqual(len(d.queue), 2)

    def test_invalid_queue_does_not_append_first_item_or_overwrite_file(self):
        d = self.open()
        d.enqueue()
        before = d.queue.copy()
        path = self.root / "일부 오류.json"
        payload = dumps(self.legacy(self.asset, items=[
            ["정상", Recipe(1, 17).to_dict()], ["오류", Recipe(1, 19, speed="0").to_dict()]]))
        path.write_text(payload)
        self.read_queue(d, path)
        self.assertIn("배속", self.errors.pop())
        self.assertEqual(d.queue, before)
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            QTest.keyClick(d, Qt.Key_S, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertTrue(self.errors.pop())
        self.assertEqual(path.read_text(), payload)

    def test_queue_save_failure_blocks_render_until_retry(self):
        d = self.open()
        d.name.setText("재시도")
        d.enqueue()
        d.name.setText("다른 초안")
        with patch.object(self.project, "save_work", side_effect=OSError("쓰기 실패")), \
                patch.object(editor, "render") as render:
            d.render_queue()
            self.assertIn("쓰기 실패", self.errors.pop())
            render.assert_not_called()
            self.assertTrue(d.isVisible())
        self.assertEqual(self.state()["title"], "재시도")
        d.render_queue()
        self.assertEqual(len(d.created), 1)
        self.assertEqual(self.state()["title"], "다른 초안")
        self.assertEqual(self.state()["items"], [])

    def test_finished_items_not_rendered_twice_after_queue_write_failure(self):
        d = self.open()
        d.name.setText("완료")
        d.enqueue()
        with patch.object(self.project, "save_work", side_effect=OSError("쓰기 실패")):
            d.render_queue()
            self.assertIn("쓰기 실패", self.errors.pop())
            self.assertEqual(d.queue, [])
            self.assertEqual(len(d.created), 1)
            self.assertTrue(d.isVisible())
        d.save_draft()
        d.reject()
        self.assertEqual(self.state()["items"], [])
        self.assertEqual(len(self.project.assets()), 2)

    def test_parallel_editor_conflict_preserves_first_and_recovers_second_from_json(self):
        a = self.open()
        self.project = Project(self.project.root)
        b = self.open(12, 19)
        a.name.setText("관찰 A")
        a.values["brightness"].setValue(22)
        a.enqueue()
        original = self.state()
        b.name.setText("관찰 B")
        b.values["brightness"].setValue(-44)
        b.save_draft()
        self.assertIn("다른 창", self.errors.pop())
        self.assertTrue(b.isVisible() and b.discard.isVisible() and b.export_draft.isVisible())
        self.assertEqual(self.state(), original)
        path = self.root / "두 번째 초안.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")):
            b.export_draft.click()
        self.assertEqual(json.loads(path.read_text())["items"], [])
        b.discard.click()
        self.assertFalse(b.isVisible())
        a.reject()
        current = self.open(12, 19)
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
            QTest.keyClick(current, Qt.Key_O, Qt.ControlModifier)
        self.assertEqual([name for name, _ in current.queue], ["관찰 A", "관찰 B"])
        current.load_entry(1)
        self.assertEqual(current.values["brightness"].value(), -44)
        current.reject()
        restored = self.open()
        self.assertEqual(restored.name.text(), "관찰 A")
        self.assertEqual(restored.values["brightness"].value(), 22)
        restored.reject()
        self.assertEqual(self.open(12, 19).name.text(), "관찰 B")

    def test_stale_queue_cannot_render_or_delete_another_windows_entries(self):
        a = self.open()
        a.name.setText("첫 항목")
        a.enqueue()
        b = self.open()
        a.name.setText("둘째 항목")
        a.enqueue()
        original = self.state()
        with patch.object(editor, "render") as render:
            b.render_queue()
            self.assertIn("다른 창", self.errors.pop())
            render.assert_not_called()
        b.table.selectRow(0)
        b.delete_entry()
        self.assertIn("다른 창", self.errors.pop())
        self.assertEqual(self.state(), original)
        b.discard.click()
        self.assertFalse(b.isVisible())
        self.assertEqual(self.state(), original)

    def test_reopen_motion_with_numeric_key_sort_order(self):
        d = self.open()
        box = Box(12, 24, 16, 16)
        observed = {1: box, 2: box, 11: box, 16: box}
        motion = Motion("restore", observed, {}, shape="rect")
        d.set_motion(motion)
        d.enqueue()
        d.reject()
        restored = self.open()
        self.assertEqual(restored.motion, motion)
        restored.name.setText("키 순서 유지")
        restored.save_draft()
        restored.reject()
        self.assertEqual(self.state()["title"], "키 순서 유지")
        self.assertEqual(self.open().motion, motion)

    def test_no_redundant_writes_on_preview_and_unchanged_repeated_saves(self):
        with patch.object(self.project, "save_work", wraps=self.project.save_work) as save:
            d = self.open()
            d.rebuild()
            d.move_by(3)
            d.move_by(-1)
            save.assert_not_called()
            d.save_draft()
            d.save_draft()
            self.assertEqual(save.call_count, 1)
            d.enqueue()
            d.save_draft()
            d.reject()
            self.assertEqual(save.call_count, 2)

    def test_default_over_output_limit_can_still_be_edited_and_reopened(self):
        with patch("visualreflex.edit.MAX_OUTPUT_FRAMES", 8):
            d = self.open()
            self.assertFalse(d.single.isEnabled())
            self.assertIsNone(self.state())
            d.stride.setValue(2)
            d.preview()
            self.assertTrue(d.single.isEnabled())
            d.reject()
            restored = self.open()
            self.assertEqual(restored.stride.value(), 2)
            self.assertTrue(restored.single.isEnabled())

    def test_legacy_unreadable_queue_is_never_replaced_with_empty_list(self):
        old = self.legacy(self.asset, items=[["새 버전", {"version": 999}]])
        self.project.save_work(self.asset, "batch", old)
        d = self.open()
        self.assertIn("목록", d.status.text())
        d.name.setText("다른 초안")
        d.reject()
        self.assertEqual(self.state()["items"], old["items"])
        self.assertEqual(self.state()["title"], "다른 초안")

    def series_editor(self):
        d = self.open()
        d.resize(784, 552)
        d.tabs.setCurrentIndex(3)
        self.assertFalse(d.series_btn.isEnabled())
        path = self.root / "빈 배경.mov"
        movie(path, count=3, blank=True, rotate=90, sar=Fraction(4, 3))
        plate = self.project.import_video(path)
        # The input rotates counter-clockwise. Boxes are in the 90 × 160 display grid.
        keys = {i: Box(35, 131 - i, 17, 17) for i in range(1, 17)}
        targets = {1: Box(52, 20, 18, 18), 16: Box(58, 20, 18, 18)}
        d.set_motion(Motion("move", keys, targets, plate=(plate, 2), difference=20,
                            padding=1, methods={1: "manual", 16: "color"}))
        d.name.setText("검토한 공")
        d.preview()
        self.assertTrue(d.series_btn.isEnabled() and d.single.isEnabled(), d.warning.text())
        return d

    def choose_series(self, d, configure, *, shortcut=False, variations=False):
        failures, opened = [], []

        def interact():
            dialog = self.app.activeModalWidget()
            try:
                self.assertIsInstance(dialog, VariationsDialog if variations else SeriesDialog)
                opened.append(True)
                configure(dialog)
            except Exception as exc:
                failures.append(exc)
            finally:
                if dialog and dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, interact)
        if shortcut:
            QTest.keyClick(d, Qt.Key_J if variations else Qt.Key_M, Qt.ControlModifier)
        else:
            (d.variants_btn if variations else d.series_btn).click()
        self.app.processEvents()
        if failures:
            raise failures[0]
        self.assertEqual(opened, [True])

    def test_variations_exact_output_preview_motion_and_file_round_trip(self):
        d = self.series_editor()
        d.flip.setChecked(True)
        d.slider.setValue(7)
        d.preview()
        draft = d.recipe()
        previews = []

        def choose(s):
            s.resize(784, 552)
            self.app.processEvents()
            self.assertLessEqual(s.width(), 784)
            self.assertLessEqual(s.height(), 552)
            self.assertIn("3편", s.summary.text())
            self.assertTrue(s.viewer.isVisible())
            np.testing.assert_array_equal(s.viewer._rgb, d.b._rgb)
            s.clear.click()
            self.assertFalse(s.confirm.isEnabled())
            self.assertIsNone(s.viewer._rgb)
            s.mode.setCurrentIndex(1)
            s.baseline.click()
            for key, value in dict(noise="0,6", seed="41", size="45x80", speed="1,2", fps="15").items():
                s.fields[key].setText(value)
            self.assertFalse(s.confirm.isEnabled())
            s.refresh()
            self.assertIn("4편", s.summary.text())
            self.assertIn("무효", s.warning.text())
            for row in range(s.listing.count()):
                s.listing.setCurrentRow(row)
                s.slider.setValue(s.slider.maximum())
                self.assertEqual(s.viewer._rgb.shape, (80, 45, 3))
                previews.append((s.slider.value(), s.viewer._rgb.copy()))
            s.fields["fps"].setFocus()
            QTest.keyClick(s.fields["fps"], Qt.Key_Return)
            self.assertFalse(s.isVisible())

        self.choose_series(d, choose, shortcut=True, variations=True)
        self.assertEqual(d.recipe(), draft)
        self.assertEqual(len(d.queue), 4)
        self.assertEqual(d.table.currentRow(), 0)
        entries = d.queue.copy()
        output = self.write_queue(d)
        d.reject()
        d = self.open()
        self.assertEqual(d.queue, entries)
        d.batch.click()
        self.assertEqual(len(d.created), 4)
        for asset, (j, expected), (name, recipe) in zip(d.created, previews, entries, strict=True):
            stored = json.loads(self.project.asset(asset)["recipe"])
            self.assertEqual(stored["physical_truth"], "invalid")
            self.assertEqual(Recipe.from_dict(stored["edit"]), recipe)
            with Reader(self.project.path(asset), self.project.index(asset)) as reader:
                np.testing.assert_array_equal(reader.frame(j), expected)
        d = self.open()
        self.assertFalse(d.queue)
        self.read_queue(d, output)
        self.assertEqual(d.queue, entries)
        self.assertTrue(verify_project(self.project)["replayed"])

    def test_variations_rate_changes_restore_the_held_output_and_noise(self):
        d = self.open()
        d.fps.setText("120")
        d.values["noise"].setValue(7)
        d.preview()
        d.slider.setValue(8)
        expected = d.b._rgb.copy()
        for rate in ("2", "24", "120"):
            d.fps.setText(rate)
            d.preview()
        self.assertEqual(d.slider.value(), 8)
        np.testing.assert_array_equal(d.b._rgb, expected)

        def choose(s):
            s.clear.click()
            s.fields["fps"].setText("원래, 2, 24, 120")
            s.refresh()
            self.assertEqual(s.listing.count(), 4)
            for row in (1, 2, 3, 2, 0):
                s.listing.setCurrentRow(row)
            self.assertEqual(s.slider.value(), 8)
            np.testing.assert_array_equal(s.viewer._rgb, expected)
            QTest.keyClick(s, Qt.Key_Escape)

        self.choose_series(d, choose, variations=True)
        self.assertEqual(d.queue, [])
        self.assertEqual(d.slider.value(), 8)

    def test_variations_invalid_inputs_and_rollback(self):
        d = self.open()
        d.enqueue()
        state, queue = self.state(), d.queue.copy()

        def invalid(s):
            for text in ("0.5,1/2", "1/0", " " * 511 + "1,2"):
                s.fields["speed"].setText(text)
                s.refresh()
                self.assertFalse(s.confirm.isEnabled())
                self.assertEqual(s.listing.count(), 0)
                self.assertTrue(s.warning.text())
            s.fields["speed"].setText("2")
            QTest.qWait(220)
            self.assertTrue(s.confirm.isEnabled())
            s.confirm.click()

        with patch.object(self.project, "save_work", side_effect=OSError("조합 저장 실패")):
            self.choose_series(d, invalid, variations=True)
        self.assertIn("조합 저장 실패", self.errors.pop())
        self.assertEqual((self.state(), d.queue, d.table.rowCount()), (state, queue, 1))

    def test_variant_with_coarse_draft_and_conditions_keep_held_ordinal(self):
        recipe = Recipe(1, 17, Look(noise=14.25, seed=63), fps="120")
        asset = render(self.project, self.asset, "고정 시간표", recipe)
        with Reader(self.project.path(asset), self.project.index(asset)) as reader:
            expected = reader.frame(10).copy()
            self.assertFalse(np.array_equal(expected, reader.frame(8)))
        self.assertEqual(self.project.mapping(asset)[8], self.project.mapping(asset)[10])

        def choose(s):
            s.clear.click()
            s.fields["fps"].setText("120")
            s.refresh()
            s.listing.setCurrentRow(1)
            self.assertEqual(s.slider.value(), 10)
            np.testing.assert_array_equal(s.viewer._rgb, expected)

        for reopen in (False, True):
            d = Editor.from_derivative(self.project, asset, 10)
            self.addCleanup(d.deleteLater)
            self.addCleanup(self.close, d)
            d.show()
            self.app.processEvents()
            if not reopen:
                d.fps.setText("12")
                d.preview()
            self.assertEqual(d.fps.text(), "12")
            self.choose_series(d, choose, variations=True)
            d.reset_btn.click()
            d.preview()
            self.assertEqual(d.slider.value(), 10)
            np.testing.assert_array_equal(d.b._rgb, expected)
            d.fps.setText("12")
            d.save_draft()
            d.reject()

    def test_clip_scope_and_quality_review_jump_to_transition_and_invalidate_after_edits(self):
        d = self.series_editor()
        d.speed.setText("3/2")

        def choose(s):
            for key, check in s.paths.items():
                check.setChecked(key in ("front", "remove"))
            self.assertEqual(s.scope.currentData(), "object")
            self.assertIn("4편", s.summary.text())
            s.scope.setFocus()
            QTest.keyClick(s.scope, Qt.Key_Down)
            self.assertEqual(s.scope.currentData(), "clip")
            self.assertIn("6편", s.summary.text())
            self.assertIn("3/2", s.timing_hint.text())
            self.assertLessEqual(s.height(), 552)
            s.confirm.click()

        self.choose_series(d, choose, shortcut=True)
        self.assertEqual([item.speed for _, item in d.queue], ["3/4", "3/2", "3"] * 2)
        d.load_entry(2)
        d.quality_btn.click()
        self.app.processEvents()
        self.assertIn("경로 끝 도달", d.quality_note.text())
        self.assertEqual(d.tabs.currentWidget().horizontalScrollBar().maximum(), 0)
        self.assertTrue(d.next_review.isEnabled())
        self.assertEqual((d.review_ordinals[0], d.review_ordinals[-1]), (0, 15))
        d.next_review.click()
        self.assertEqual(d.slider.value(), d.review_ordinals[1])
        self.assertIn("물체", d.readout.text())
        d.stride.setValue(2)
        self.assertFalse(d.quality_note.isVisible() or d.next_review.isEnabled())
        d.quality_btn.click()
        self.assertIn("경로 끝 미도달", d.quality_note.text())
        self.assertIn("원본 생략 8장", d.quality_note.text())
        d.values["contrast"].setValue(0)
        d.quality_btn.click()
        self.assertIn("물체를 넣어도 RGB가 같습니다", d.warning.text())
        d.load_entry(5)
        d.quality_btn.click()
        self.assertNotIn("경로 끝", d.quality_note.text())
        self.assertIn("배경만", d.readout.text())
        d.set_motion(None)
        self.assertFalse(d.quality_btn.isEnabled() or d.next_review.isEnabled())

    def test_inspect_path_distinguishes_extraction_from_removal(self):
        d = self.series_editor()
        # Source 7 samples donor 4 on this VFR grid starting at ordinal 1.
        fit = PlateFit(1, 8, ((0, 0),) * 16, (4,))
        d.set_motion(replace(d.motion, tempo="1/2", alignment=fit, difference=None))
        d.stride.setValue(2)
        d.quality_btn.click()
        self.app.processEvents()
        self.assertIn("주변 보간 0장", d.quality_note.text())
        self.assertIn("물체 · 빈 배경 없이 분리 · 직접 제외 1장", d.quality_note.text())
        self.assertIn(3, d.review_ordinals)
        self.assertEqual(d.tabs.currentWidget().horizontalScrollBar().maximum(), 0)

    def test_motion_series_keyboard_preflight_reopen_and_render_mapping(self):
        d = self.series_editor()
        d.flip.setChecked(True)
        d.speed.setText("3/2")
        d.stride.setValue(2)
        draft = d.recipe()

        def choose(s):
            self.assertLessEqual(s.width(), 784)
            self.assertLessEqual(s.height(), 552)
            self.assertIn("9편", s.summary.text())
            for key in ("left", "right", "restore", "remove"):
                s.paths[key].setFocus()
                QTest.keyClick(s.paths[key], Qt.Key_Space)
            self.assertIn("5편", s.summary.text())
            s.centre_y.setValue(25)
            s.tempos.setFocus()
            QTest.keyClick(s.tempos, Qt.Key_Return)
            self.assertFalse(s.isVisible())

        self.choose_series(d, choose, shortcut=True)
        self.assertEqual((d.width(), d.height()), (784, 552))
        self.assertEqual(d.tabs.currentWidget().horizontalScrollBar().maximum(), 0)
        self.assertEqual(d.recipe(), draft)
        self.assertEqual(len(d.queue), 5)
        self.assertEqual(len(set(name for name, _ in d.queue)), 5)
        entries = d.queue.copy()
        d.reject()
        self.project = Project(self.project.root)
        d = self.open()
        self.assertEqual(d.recipe(), draft)
        self.assertEqual(d.queue, entries)
        self.assertEqual([r.motion.tempo for _, r in entries], ["1/2", "1", "2", "1", "1"])
        self.assertEqual([r.motion.mode for _, r in entries], ["move"] * 3 + ["restore", "remove"])
        self.assertEqual([r.motion.target[1].center[1] for _, r in entries[:3]], [40] * 3)
        d.render_queue()
        self.assertEqual(len(d.created), 5)
        self.assertEqual(self.state()["items"], [])
        timeline = self.project.index(self.asset).timeline
        t0 = timeline.times[1]
        for asset, (name, recipe) in zip(d.created, entries, strict=True):
            info = self.project.asset(asset)
            self.assertEqual(info["name"], name)
            data = json.loads(info["recipe"])
            self.assertEqual(Recipe.from_dict(data["edit"]), recipe)
            self.assertEqual(data["physical_truth"], "invalid")
            self.assertEqual({r["role"]: r["parent"] for r in self.project.parents(asset)},
                             {"source": self.asset, "plate": draft.motion.plate[0]})
            expected = []
            times = []
            for i in range(1, 17, 2):
                delay = timeline.times[i] - t0
                times.append(delay / Fraction(3, 2))
                sought = t0 + delay * Fraction(recipe.motion.tempo)
                foreground = None
                if recipe.motion.mode != "remove" and sought < timeline.times[17]:
                    foreground = bisect_right(timeline.times, sought) - 1
                expected.append([i, foreground])
            self.assertEqual(self.project.mapping(asset), expected)
            self.assertEqual(list(self.project.index(asset).timeline.times), times)
        self.assertTrue(verify_project(Project(self.project.root))["replayed"])

    def test_motion_series_invalid_input_hidden_late_variant_cancel_and_retry(self):
        d = self.series_editor()
        d.enqueue()
        entries, state = d.queue.copy(), self.state()
        d.set_motion(replace(d.motion, occluder=(0, 65, 90, 35)))

        def fail_then_cancel(s):
            for check in s.paths.values():
                check.setChecked(False)
            self.assertFalse(s.confirm.isEnabled())
            s.paths["copy"].setChecked(True)
            s.paths["front"].setChecked(True)
            s.tempos.setText("0.5,1/2")
            self.assertFalse(s.confirm.isEnabled())
            s.tempos.setText("1")
            s.confirm.click()
            self.assertIn("보호 영역", self.errors.pop())
            self.assertTrue(s.isVisible())
            self.assertEqual((d.queue, self.state()), (entries, state))
            QTest.keyClick(s, Qt.Key_Escape)

        self.choose_series(d, fail_then_cancel)
        self.assertEqual((d.queue, self.state()), (entries, state))

        def retry(s):
            s.tempos.setText("1")
            s.centre_y.setValue(25)
            s.confirm.click()

        with patch.object(editor, "run_job", return_value=None):
            self.choose_series(d, retry)
        self.assertEqual((d.queue, self.state()), (entries, state))
        self.choose_series(d, retry)
        self.assertEqual(d.queue[:1], entries)
        self.assertEqual(len(d.queue), 4)
        self.assertEqual(len(self.state()["items"]), 4)

    def test_motion_series_write_conflict_never_partially_appends(self):
        d = self.series_editor()
        d.enqueue()
        entries, state = d.queue.copy(), self.state()

        def choose(s):
            for key, check in s.paths.items():
                check.setChecked(key == "restore")
            self.assertFalse(s.centre_y.isEnabled() or s.tempos.isEnabled())
            s.confirm.click()

        with patch.object(self.project, "save_work", side_effect=OSError("쓰기 실패")):
            self.choose_series(d, choose)
        self.assertIn("쓰기 실패", self.errors.pop())
        self.assertEqual((d.queue, self.state()), (entries, state))
        self.assertEqual(d.table.rowCount(), 1)
        self.choose_series(d, choose)
        self.assertEqual(len(d.queue), 2)
        self.assertEqual(d.queue[-1][1].motion.mode, "restore")
        self.assertEqual(len(self.state()["items"]), 2)
        before = d.queue.copy()
        other = dict(self.state(), title="다른 창의 수정")
        self.project.save_work(self.asset, "batch", other)
        self.choose_series(d, choose)
        self.assertIn("다른 창", self.errors.pop())
        self.assertEqual((d.queue, self.state()), (before, other))
        self.assertEqual(d.table.rowCount(), 2)
