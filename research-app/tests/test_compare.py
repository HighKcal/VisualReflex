"""CompareDialog regression checks using real local, variable-rate PNG MOVs."""
import os
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from support import movie, sample, without_pts
from visualreflex.edit import Recipe
from visualreflex.project import Project
from visualreflex.render import render
from visualreflex.ui.compare import CompareDialog


class CompareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = Project.create(self.root / "studio")
        self.a = self.add_video("정면", 12, variant=0, start=1500)

    def add_video(self, name, count, **kwargs):
        file = self.root / (name + ".mov")
        movie(file, count, **kwargs)
        return self.project.import_video(file)

    def until(self, predicate):
        end = monotonic() + 4
        while not predicate():
            self.app.processEvents()
            self.assertLess(monotonic(), end, "Decoder or playback did not finish")
            sleep(.003)  # Allow the worker to execute Python between Qt events.
        self.app.processEvents()

    def wait(self, dialog):
        self.until(lambda: dialog._future is None and dialog._pending is None)

    def open(self, asset, index=0, wait=True):
        d = CompareDialog(self.project, asset, index)
        self.addCleanup(d.close)
        d.show()
        if wait:
            self.wait(d)
        return d

    def test_empty_archived_and_invalid_index(self):
        b = self.add_video("보관", 6, variant=1)
        self.project.update(b, archived=1)
        d = self.open(self.a)
        self.assertEqual(d.choice.count(), 0)
        self.assertFalse(d.play.isEnabled())
        self.assertIn("비교할 영상", d.notice.text())
        self.assertFalse(self.open(self.a, -1).play.isEnabled())

    def test_comparison_distinguishes_raw_missing_and_inherited_time(self):
        original = self.project.import_video(without_pts(self.root / "raw.h264"))
        child = render(self.project, original, "격자", Recipe(0, 6, fps="30"))
        d = self.open(child, 2)
        self.assertIn("상위 시각 추정", d.pos_a.pts.text())
        self.assertIn("PTS 누락", d.pos_b.pts.text())
        d.choice.setCurrentIndex(d.choice.findData(self.a))
        self.wait(d)
        self.assertNotIn("추정", d.pos_b.pts.text())

    def test_time_linked_and_independent_one_based_controls(self):
        b = self.add_video("측면", 5, variant=1, start=12000)
        d = self.open(self.a, 2)
        self.assertEqual((d.a, d.b, d.other), (2, 2, b))
        self.assertEqual((d.pos_a.spin.value(), d.pos_b.spin.value()), (3, 3))
        self.assertIn("PTS 9003 × 1/90000", d.pos_a.pts.text())
        self.assertIn("PTS 19503 × 1/90000", d.pos_b.pts.text())
        self.assertEqual(d.pos_a.time.text(), "00:00:00.083")
        np.testing.assert_array_equal(d._images[1], sample(2, variant=1))
        d.pos_b.spin.setValue(2)
        self.assertFalse(d.linked.isChecked())
        d.forward.click()
        self.wait(d)
        self.assertEqual((d.a, d.b), (3, 1))
        d.linked.click()
        self.assertEqual(d.b, 3)
        d.pos_a.spin.setValue(6)
        self.wait(d)
        self.assertIsNone(d.b)
        self.assertIsNone(d._images[1])
        self.assertIsNone(d.view_b._rgb)
        self.assertEqual(d.pos_b.spin.text(), "—")
        self.assertFalse(d.save.isEnabled())
        QTest.keyClick(d, Qt.Key_Left)
        self.wait(d)
        self.assertEqual((d.a, d.b), (4, 4))

    def test_anchors_save_restore_residual_reset_and_invalid_pair(self):
        b = self.add_video("측면", 14, variant=1)
        d = self.open(self.a)
        for i, j in [(1, 3), (4, 6), (9, 10)]:
            d.pos_a.spin.setValue(i + 1)
            d.pos_b.spin.setValue(j + 1)
            self.wait(d)
            d.save.click()
            self.assertEqual(d.pairs[-1], [i, j])
            if len(d.pairs) == 1:
                self.assertEqual(d.sync.scale, 1)
                self.assertEqual(d.sync.offset, Fraction(6000, 90000))
                self.assertIn("시차", d.fit.text())
            else:
                self.assertIn("기울기", d.fit.text())
        self.assertNotEqual(d.sync.scale, 1)
        self.assertNotIn("최대 잔차 0.000", d.fit.text())
        self.assertIn("잔차", d.anchors.itemText(2))
        self.assertEqual(self.project.alignment(b, self.a), [[3, 1], [6, 4], [10, 9]])
        d.pos_a.spin.setValue(12)
        d.pos_b.spin.setValue(1)
        self.wait(d)
        d.save.click()
        self.assertIn("시간 순서", d.notice.text())
        self.assertEqual(self.project.alignment(self.a, b), d.pairs)
        d.close()
        restored = self.open(self.a)
        self.assertEqual(restored.sync, d.sync)
        restored.anchors.setCurrentIndex(1)
        restored.anchors.activated.emit(1)
        self.wait(restored)
        self.assertEqual((restored.a, restored.b), (4, 6))
        restored.remove.click()
        self.assertEqual(self.project.alignment(self.a, b), [[1, 3], [9, 10]])
        restored.reset.click()
        self.assertEqual(self.project.alignment(self.a, b), [])
        self.assertEqual(self.project.alignment(b, self.a), [])
        self.assertEqual(restored.sync.offset, 0)

    def test_direct_parent_and_reverse_drops_replicas(self):
        child = render(self.project, self.a, "두 배 표본", Recipe(2, 9, fps="60", stride=2))
        mapping = self.project.mapping(child)
        d = self.open(child, 1)
        self.assertEqual(d.other, self.a)
        self.assertEqual(d.mode.currentData(), "source")
        self.assertEqual(d.b, mapping[1][0])
        self.assertEqual(d.b, 2)
        np.testing.assert_array_equal(*d._images)
        d.pos_a.spin.setValue(len(mapping))
        self.wait(d)
        self.assertEqual(d.b, mapping[-1][0])
        d.mode.setCurrentIndex(d.mode.findData("time"))
        self.assertTrue(d.calibration.isVisible())
        d.close()
        d = self.open(self.a, 0)
        self.assertIn("구간 밖", d.relation.text())
        self.assertIsNone(d.b)
        d.pos_a.spin.setValue(3)
        self.wait(d)
        self.assertEqual(d.b, 0)
        self.assertTrue(d.copy.isVisible())
        self.assertGreater(d.copy.maximum(), 1)
        d.copy.setValue(2)
        self.wait(d)
        self.assertEqual(d.b, 1)
        self.assertTrue(d.linked.isChecked())
        np.testing.assert_array_equal(*d._images)
        d.forward.click()
        self.wait(d)
        self.assertIsNone(d.b)
        self.assertIn("생략", d.relation.text())
        self.assertIsNone(d.view_b._rgb)
        d.forward.click()
        self.wait(d)
        self.assertEqual(d.b, next(i for i, row in enumerate(mapping) if row[0] == 4))

    def test_zoom_blend_difference_and_other_dimensions(self):
        self.add_video("측면", 9, variant=1)
        small = self.add_video("잘린 영상", 6, variant=2, size=(80, 60))
        d = self.open(self.a, 3)
        d.view_a.set_zoom(2.5)
        self.assertEqual(d.zoom.currentData(), 2.5)
        self.assertEqual(d.view_b._zoom, 2.5)
        d.zoom.setCurrentIndex(0)
        self.assertEqual(d.view_a._zoom, 0)
        d.view_mode.setCurrentIndex(1)
        np.testing.assert_array_equal(d.view_a._rgb, cv2.absdiff(*d._images))
        self.assertFalse(d.view_b.isVisible())
        d.view_mode.setCurrentIndex(2)
        d.opacity.setValue(100)
        np.testing.assert_array_equal(d.view_a._rgb, sample(3, variant=1))
        d.choice.setCurrentIndex(d.choice.findData(small))
        self.wait(d)
        self.assertFalse(d.view_mode.model().item(1).isEnabled())
        self.assertEqual(d.view_a._rgb.shape, (90, 160, 3))
        np.testing.assert_array_equal(d.view_a._rgb[:, :20], sample(3)[:, :20])
        d.pos_a.spin.setValue(11)
        self.wait(d)
        self.assertIsNone(d.view_a._rgb)

    def test_switch_files_late_result_and_missing_source(self):
        b = self.add_video("이전", 8, variant=1)
        c = self.add_video("신규", 5, variant=2)
        entered, release = Event(), Event()
        check_file = self.project.verify_file

        def delayed(asset, progress):
            if asset == b:
                entered.set()
                release.wait(3)
            return check_file(asset, progress)

        with patch.object(self.project, "verify_file", delayed):
            d = self.open(self.a, wait=False)
            self.assertTrue(entered.wait(2))
            d.choice.setCurrentIndex(d.choice.findData(c))
            d.pos_a.spin.setValue(3)
            release.set()
            self.wait(d)
            np.testing.assert_array_equal(d.view_b._rgb, sample(2, variant=2))
        self.project.path(b).unlink()
        d.choice.setCurrentIndex(d.choice.findData(b))
        self.wait(d)
        self.assertIn("누락", d.notice.text())
        self.assertIsNone(d.view_b._rgb)
        self.assertFalse(d.save.isEnabled())
        d.choice.setCurrentIndex(d.choice.findData(c))
        self.wait(d)
        self.assertTrue(d.save.isEnabled())

    def test_playback_end_and_shutdown(self):
        self.add_video("비교", 12, variant=1)
        d = self.open(self.a, 8)
        QTest.keyClick(d, Qt.Key_Space)
        self.until(lambda: not d.play.isChecked())
        self.assertEqual((d.a, d.b), (11, 11))
        d.play.click()
        self.assertEqual(d.a, 0)
        d.reject()
        self.assertTrue(d.frames.stopped.is_set())
        self.assertFalse(d._poller.isActive() or d._timer.isActive())
        self.until(lambda: not d.frames.readers)

    def test_keyboard_with_focus_file_replacement_and_recovery(self):
        b = self.add_video("측면", 12, variant=1)
        d = self.open(self.a, 3)
        d.linked.setFocus()
        QTest.keyClick(d.linked, Qt.Key_Right, Qt.ShiftModifier)
        self.wait(d)
        self.assertEqual((d.a, d.b), (3, 4))
        self.assertFalse(d.linked.isChecked())
        path = self.project.path(b)
        source = path.read_bytes()
        path.write_bytes(b"wrong content")
        QTest.keyClick(d.linked, Qt.Key_Space)
        self.assertTrue(d.play.isChecked())
        self.wait(d)
        self.assertFalse(d.play.isChecked())
        self.assertIn("지문 불일치", d.notice.text())
        self.assertIsNone(d.view_b._rgb)
        self.assertFalse(d.save.isEnabled())
        path.write_bytes(source)
        d.linked.click()
        self.wait(d)
        np.testing.assert_array_equal(d.view_b._rgb, sample(3, variant=1))

    def test_unmatched_negative_time_and_distinct_foreground(self):
        b = self.add_video("측면", 12, variant=1)
        self.project.align(self.a, b, [[4, 0]])
        d = self.open(self.a, 0)
        self.assertEqual(d.sync.offset, -d.left.timeline.times[4])
        self.assertIsNone(d.b)
        d.pos_a.spin.setValue(5)
        self.wait(d)
        self.assertEqual(d.b, 0)
        d.close()
        child = render(self.project, self.a, "분리", Recipe(2, 6))
        with patch.object(self.project, "mapping", return_value=[[2, 3], [3, 4], [4, 5], [5, None]]):
            d = self.open(child)
            self.assertEqual((d.other, d.b), (self.a, 2))
            self.assertIn("물체 원본 4번", d.relation.text())
            d.close()
        with patch.object(self.project, "mapping", return_value=[[5, None]] * 3):
            d = self.open(child)
            self.assertFalse(d.play.isEnabled())
            self.assertIn("대응", d.notice.text())

    def test_delayed_read_blanks_stale_pixels_and_close(self):
        self.add_video("측면", 12, variant=1)
        d = self.open(self.a)
        original = d.frames.load
        entered, release = Event(), Event()

        def blocked(requests):
            if requests:
                entered.set()
                release.wait(3)
            return original(requests)

        with patch.object(d.frames, "load", blocked):
            d.forward.click()
            self.assertTrue(entered.wait(2))
            try:
                self.until(lambda: d.view_a._rgb is None)
                self.assertIn("확인 중", d.relation.text())
                self.assertFalse(d.save.isEnabled())
                d.reject()
                self.assertFalse(d._loading.isActive())
            finally:
                release.set()
            self.until(lambda: not d.frames.readers)
