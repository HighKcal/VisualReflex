"""Exercise the editor through Qt and the same local renderer as export."""
from dataclasses import asdict
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog

from support import movie, sample
from visualreflex.edit import Motion, MotionRenderer
from visualreflex.labels import Label, LabelBook, Observation
from visualreflex.motion import Box, interpolate
from visualreflex.project import Project
from visualreflex.registration import PlateFit
from visualreflex.ui.motion_editor import MotionEditor


def box(i):
    return Box(12 + i, 35, 17, 17)


class EditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.project = Project.create(self.folder / "상자 편집")
        self.asset = self.video("원본")
        self.plate = self.video("빈 장면", blank=True)
        self.obs = {i: box(i) for i in range(2, 10)}
        self.dest = {2: Box(92, 15, 17, 17), 9: Box(102, 34, 35, 35)}
        self.motion = Motion("move", self.obs, self.dest, plate=(self.plate, 0))

    def video(self, name, **options):
        path = self.folder / (name + ".mov")
        movie(path, 12, **options)
        return self.project.import_video(path)

    def open(self, motion=None, start=2, stop=10):
        d = MotionEditor(self.project, self.asset, start, stop, motion)
        self.addCleanup(d.close)
        d.show()
        self.app.processEvents()
        return d

    def finish(self, timer):
        end = monotonic() + 4
        while timer.isActive():
            self.app.processEvents()
            self.assertLess(monotonic(), end)

    def test_feather_retains_cli_precision_until_explicit_change(self):
        from dataclasses import replace
        exact = replace(self.motion, feather=.55555555)
        d = self.open(exact)
        self.assertEqual(d._draft("move").feather, exact.feather)
        self.assertIn(str(exact.feather), d.feather.toolTip())
        d.feather.setValue(.555)
        self.assertEqual(d._draft("move").feather, .555)
        self.assertFalse(d.feather.toolTip())

    def test_aligned_plate_changes_only_with_source_geometry_and_plate(self):
        from dataclasses import replace
        fit = PlateFit(2, 12, ((2, -1),)*8)
        d = self.open(replace(self.motion, alignment=fit))
        d.tabs.setCurrentIndex(2)
        self.assertEqual(d.alignment, fit)
        self.assertIn("X +2", d.fit_note.text())
        d._seek(5)
        self.assertTrue(d.reset_fit.isEnabled())
        d.target[5] = Box(60, 30, 19, 19)
        d._changed()
        self.assertEqual(d.alignment, fit)
        d.observed[5] = Box(10, 22, 17, 17)
        d._changed()
        self.assertIsNone(d.alignment)
        self.assertIn("해제", d.fit_note.text())
        for change in (lambda: d.padding.setValue(4), lambda: d.plate_frame.setValue(2),
                       lambda: d.align_radius.setValue(5), d.reset_fit.click,
                       lambda: d.plate_asset.setCurrentIndex(0)):
            d._set_fit(fit)
            change()
            self.assertIsNone(d.alignment)
        self.assertFalse(d.align_plate.isEnabled())

    def test_fallback_rejection_keeps_prior_plate_and_difference(self):
        from PySide6.QtWidgets import QMessageBox
        d = self.open(self.motion)
        d.tabs.setCurrentIndex(2)
        d.difference.setValue(15)
        fit = PlateFit(2, 12, ("protected",) + ((2, -1),)*7)
        with patch("visualreflex.ui.motion_editor.run_job", return_value=fit), patch.object(
                QMessageBox, "exec", return_value=QMessageBox.Cancel):
            d.align_plate.click()
        self.assertIsNone(d.alignment)
        self.assertEqual(d.difference.value(), 15)
        self.assertEqual(d._plate(), self.motion.plate)

    def test_check_sampled_plate_area_without_tinting_the_copied_pixels(self):
        from dataclasses import replace
        fit = PlateFit(2, 24, ("protected",) + ((20, -11),)*7)
        d = self.open(replace(self.motion, alignment=fit, shape="rect", padding=1))
        d.tabs.setCurrentIndex(2)
        d.plate_view.click()
        d.mask.click()
        blank = sample(0, blank=True)
        self.assertIn("주변 보간", d.readout.text())
        np.testing.assert_array_equal(d.view._rgb, blank)
        d._seek(3)
        self.assertIn("361 px", d.readout.text())
        # [15,32) × [35,52) padded by one, then shifted by (+20,-11).
        np.testing.assert_array_equal(d.view._rgb[23:42, 34:53], blank[23:42, 34:53])
        np.testing.assert_array_equal(d.view._rgb[22, 34], [99, 236, 225])
        d.mask.click()
        np.testing.assert_array_equal(d.view._rgb, blank)
        np.testing.assert_array_equal(d._background(), blank)

    def test_review_automatic_and_manual_inpainting_and_restore_after_reopening(self):
        from dataclasses import replace
        fit = PlateFit(2, 12, ("protected",) + ((2, -1),)*7)
        d = self.open(replace(self.motion, alignment=fit))
        d.tabs.setCurrentIndex(2)
        self.assertFalse(d.veto_plate.isEnabled())
        self.assertFalse(d.difference.isEnabled())
        d._seek(6)
        d.veto_plate.click()
        self.assertEqual(d.alignment.omitted, (6,))
        self.assertIn("직접 제외", d.fit_note.text())
        self.assertEqual(d._preview, "remove")
        d.next_gap.click()
        self.assertEqual(d.i, 2)
        self.assertFalse(d.veto_plate.isEnabled())
        d.next_gap.click()
        self.assertEqual(d.i, 6)
        d.apply_button.click()
        self.assertEqual(d.motion.alignment.omitted, (6,))
        reopened = self.open(d.motion)
        reopened.tabs.setCurrentIndex(2)
        reopened.next_gap.click()
        self.assertEqual(reopened.i, 6)
        reopened.veto_plate.click()
        self.assertEqual(reopened.alignment, fit)
        self.assertIn("X +2", reopened.fit_note.text())

    def test_review_of_tainted_sample_requires_consent_to_clear_difference(self):
        from dataclasses import replace
        from PySide6.QtWidgets import QMessageBox
        fit = PlateFit(2, 12, ((0, 0),)*8)
        d = self.open(replace(self.motion, alignment=fit, difference=19))
        d.tabs.setCurrentIndex(2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            d.veto_plate.click()
        self.assertEqual(d.alignment, fit)
        self.assertEqual(d.difference.value(), 19)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            d.veto_plate.click()
        self.assertEqual(d.alignment.step(2), "manual")
        self.assertFalse(d.difference.isEnabled())
        self.assertEqual(d.difference.value(), -1)
        d.veto_plate.click()
        self.assertTrue(d.difference.isEnabled())
        self.assertFalse(d.next_gap.isEnabled())

    def test_manual_veto_survives_realignment_and_settings_invalidation(self):
        from dataclasses import replace
        from PySide6.QtWidgets import QMessageBox
        fit = PlateFit(2, 12, ((2, -1),)*8, (4,))
        d = self.open(replace(self.motion, alignment=fit))
        d.tabs.setCurrentIndex(2)
        d._seek(4)
        candidate = PlateFit(2, 12, ((0, 1),)*8)
        with patch("visualreflex.ui.motion_editor.run_job", return_value=candidate):
            d.align_plate.click()
        self.assertEqual(d.alignment.omitted, (4,))
        self.assertEqual(d.alignment.at(3), (0, 1))
        self.assertIsNone(d.alignment.at(4))
        d.align_radius.setValue(14)
        self.assertIsNone(d.alignment)
        self.assertFalse(d.difference.isEnabled())
        self.assertIn("직접 제외", d.fit_note.text())
        self.assertIsNone(d.view._rgb)
        d.apply_button.click()
        self.assertIsNone(d.motion)
        self.assertIn("직접 제외", d.message.text())
        d._check_clip()
        self.assertIn("직접 제외", d.message.text())
        d.plate_view.click()
        self.assertIn("다시 적용", d.readout.text())
        with patch("visualreflex.ui.motion_editor.run_job", return_value=replace(candidate, radius=14)):
            d.align_plate.click()
        self.assertEqual(d.alignment.omitted, (4,))
        d.padding.setValue(3)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            d.reset_fit.click()
        d.apply_button.click()
        self.assertIsNone(d.motion)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            d.reset_fit.click()
        d.apply_button.click()
        self.assertIsNone(d.motion.alignment)
        self.assertEqual(d.motion.plate, self.motion.plate)

    def drag(self, d, a, b):
        transform = d.view._transform()
        start = transform.map(QPointF(*a)).toPoint()
        stop = transform.map(QPointF(*b)).toPoint()
        QTest.mousePress(d.view, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseMove(d.view, stop)
        QTest.mouseRelease(d.view, Qt.LeftButton, Qt.NoModifier, stop)
        self.app.processEvents()

    def test_changing_frame_or_tab_cancels_an_unfinished_box_drag(self):
        for tab, action in ((0, "key"), (1, "playback"), (0, "tab")):
            with self.subTest(action=action):
                d = self.open(self.motion)
                d.tabs.setCurrentIndex(tab)
                if action == "playback":
                    d.play_button.click()
                elif action == "tab":
                    d.tabs.setFocus()
                transform = d.view._transform()
                start = transform.map(QPointF(72, 20)).toPoint()
                stop = transform.map(QPointF(88, 35)).toPoint()
                QTest.mousePress(d.view, Qt.LeftButton, pos=start)
                frame = d.i
                if action == "playback":
                    self.finish(d._play)
                    self.assertGreater(d.i, frame)
                elif action == "tab":
                    QTest.keyClick(d.tabs, Qt.Key_Right)
                    self.assertEqual((d.tabs.currentIndex(), d.i), (1, frame))
                else:
                    QTest.keyClick(d, Qt.Key_Right)
                    self.assertEqual(d.i, frame + 1)
                QTest.mouseMove(d.view, stop)
                QTest.mouseRelease(d.view, Qt.LeftButton, pos=stop)
                self.assertEqual(d.observed, self.obs)
                self.assertEqual(d.target, self.dest)
                self.assertEqual(d.methods, self.motion.methods)
                self.assertFalse(d.undo_button.isEnabled())
                self.drag(d, (72, 20), (88, 35))
                keys = d.observed if d.tabs.currentIndex() == 0 else d.target
                self.assertAlmostEqual(keys[d.i].x, 72, delta=.3)
                self.assertTrue(d.undo_button.isEnabled())

    def test_manual_number_drag_jump_delete_undo_and_cancel(self):
        d = self.open()
        self.assertEqual((d.i, d.frame_no.value(), d.rail.minimum(), d.rail.maximum()), (2, 3, 2, 9))
        d.apply_button.click()
        self.assertIsNone(d.motion)
        self.assertIn("키프레임", d.message.text())
        self.drag(d, (14, 35), (31, 52))
        self.assertAlmostEqual(d.observed[2].x, 14, delta=.3)
        self.assertAlmostEqual(d.observed[2].h, 17, delta=.3)
        d.fields[0].setValue(14.25)
        self.assertEqual(d.observed[2].x, 14.25)
        d.frame_no.setValue(10)
        d.view.boxDrawn.emit(box(9))
        d.frame_no.setValue(6)
        self.assertEqual(d.i, 5)
        self.assertIn("시간 보간", d.readout.text())
        d.put_button.click()
        self.assertEqual(d.methods[5], "manual")
        self.assertEqual(len(d.observed), 3)
        d.delete_button.click()
        self.assertNotIn(5, d.observed)
        d.undo_button.click()
        self.assertIn(5, d.observed)
        d.key_list.setCurrentCell(0, 0)
        self.assertEqual(d.i, 2)
        QTest.keyClick(d, Qt.Key_Right)
        self.assertEqual(d.i, 3)
        QTest.mouseClick(d.rail, Qt.LeftButton, Qt.NoModifier, QPoint(d.rail.width() - 14, 22))
        self.assertEqual(d.i, 9)
        d.reject()
        self.assertIsNone(d.motion)
        self.assertIsNone(d.reader._container)
        self.assertIsNone(self.project.work(self.asset, "motion"))

    def test_only_complete_reviewed_boxes_become_undoable_edit_keys(self):
        d = self.open()
        d.copy_boxes.click()
        self.assertIn("승인 주석이 없습니다", d.message.text())
        book = LabelBook(self.project)
        track = {i: Observation(box=(12 + i, 35, 17, 17)) for i in range(2, 11)}
        track[10] = Observation("partial", box=(21, 35, 15, 14))
        rev = book.save(self.asset, Label("공 1", "공", "표적", 1, 12, basis="미상", track=track), "A")
        self.assertEqual(book.box_tracks(self.asset, 2, 10), [])
        rev = book.transition(rev.id, rev.rev, "submitted", "A")
        rev = book.transition(rev.id, rev.rev, "approved", "B")
        self.assertFalse(book.box_tracks(self.asset, 1, 10))
        self.assertFalse(book.box_tracks(self.asset, 2, 11))
        self.assertFalse(book.box_tracks(self.plate, 2, 10))
        self.assertEqual(book.box_tracks(self.asset, 2, 10), [rev])
        d.view.boxDrawn.emit(box(5))

        def pick(*args):
            return args[3][0], True

        with patch.object(QInputDialog, "getItem", side_effect=pick):
            d.copy_boxes.click()
        self.assertEqual(d.observed, self.obs)
        self.assertEqual(set(d.methods.values()), {f"label:{rev.id}:r{rev.rev}"})
        self.assertEqual(d.key_list.item(1, 2).text(), "주석 복사")
        self.assertIn("주석에서 복사", d.readout.text())
        d.undo_button.click()
        self.assertEqual(d.observed, {2: box(5)})

        def withdraw(*args):
            book.transition(rev.id, rev.rev, "withdrawn", "B", "수정")
            return pick(*args)

        with patch.object(QInputDialog, "getItem", side_effect=withdraw):
            d.copy_boxes.click()
        self.assertIn("바뀌었습니다", d.message.text())
        self.assertEqual(d.observed, {2: box(5)})
        self.assertFalse(book.box_tracks(self.asset, 2, 10))

    def test_proposals_are_separate_and_preserve_manual_keys(self):
        d = self.open()
        d.view.boxDrawn.emit(box(2))
        d.frame_no.setValue(8)
        d.view.boxDrawn.emit(box(7))
        d.frame_no.setValue(3)
        d.next_proposal.click()
        self.assertEqual(d.i, 3)
        self.assertIn(3, d.pending)
        self.assertNotIn(3, d.observed)
        d.use_one.click()
        self.assertEqual(d.methods[3], "suggested")
        d.track_button.click()
        self.finish(d._track)
        self.assertEqual(set(d.pending), {4, 5, 6, 8, 9})
        d.apply_button.click()
        self.assertIn("검수", d.message.text())
        self.assertIsNone(d.motion)
        d.use_all.click()
        self.assertEqual(d.methods[7], "manual")
        self.assertEqual(d.observed, self.obs)
        self.assertFalse(d.pending)
        d.undo_button.click()
        d.discard.click()
        self.assertEqual(set(d.observed), {2, 3, 7})
        self.assertFalse(d.pending)

    def test_color_proposals_keep_method_until_reviewed(self):
        d = self.open()
        d.view.boxDrawn.emit(box(2))
        d.tracker.setCurrentIndex(d.tracker.findData("color"))
        d.track_button.click()
        self.finish(d._track)
        self.assertEqual(len(d.pending), 7)
        d.tracker.setCurrentIndex(0)
        d.use_all.click()
        self.assertEqual(d.methods[3], "suggested_color")
        self.assertEqual(d.observed, self.obs)

    def test_low_score_and_stop_never_add_observations(self):
        d = self.open()
        d.view.boxDrawn.emit(box(2))
        with patch("visualreflex.ui.motion_editor.suggest", return_value=(box(3), .05)):
            d.track_button.click()
            self.finish(d._track)
            self.assertIn("추적 중지", d.message.text())
        self.assertFalse(d.pending)
        d.track_button.click()
        d.track_button.click()
        self.assertFalse(d._track.isActive())
        self.assertEqual(d.observed, {2: box(2)})

    def test_presets_and_target_key_edit(self):
        d = self.open(self.motion)
        d.tabs.setCurrentIndex(1)
        for preset in ("front", "left", "right", "miss_left", "miss_right"):
            d.preset.setCurrentIndex(d.preset.findData(preset))
            d.generate.click()
            first, end = d.target[2], d.target[9]
            self.assertGreater(end.w, first.w)
            if preset.startswith("miss"):
                self.assertTrue(end.x + end.w <= 0 or end.x >= 160)
            else:
                self.assertEqual(end.center[0], 80)
                self.assertEqual(np.sign(first.center[0] - 80),
                                 {"front": 0, "left": -1, "right": 1}[preset])
        d.preset.setCurrentIndex(d.preset.findData("copy"))
        d.generate.click()
        self.assertEqual(d.target, self.obs)
        d.frame_no.setValue(7)
        self.drag(d, (77, 12), (108, 38))
        self.assertAlmostEqual(d.target[6].x, 77, delta=.3)
        d.fields[0].setValue(-9.25)
        self.assertEqual(d.target[6].x, -9.25)
        d.delete_button.click()
        self.assertNotIn(6, d.target)
        self.assertEqual(self.motion.target, self.dest)
        self.assertEqual(d.observed, self.obs)

    def test_plate_is_not_constrained_by_edit_range(self):
        mismatched = self.video("다른 크기", size=(168, 92))
        d = self.open(self.motion)
        d.tabs.setCurrentIndex(2)
        d.plate_asset.setCurrentIndex(d.plate_asset.findData(self.asset))
        d.plate_frame.setValue(12)
        d.plate_view.click()
        np.testing.assert_array_equal(d.view._rgb, sample(11))
        self.assertEqual(d.i, 2)
        d.plate_asset.setCurrentIndex(d.plate_asset.findData(mismatched))
        self.assertIsNone(d.view._rgb)
        self.assertIn("종횡비", d.message.text())
        d.apply_button.click()
        self.assertIsNone(d.motion)
        d.plate_asset.setCurrentIndex(d.plate_asset.findData(self.plate))
        d.plate_frame.setValue(2)
        np.testing.assert_array_equal(d.view._rgb, sample(1, blank=True))
        d.difference.setValue(12)
        d.padding.setValue(4)
        d.feather.setValue(.5)
        d.apply_button.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        self.assertEqual(d.motion.plate, (self.plate, 1))
        self.assertEqual((d.motion.difference, d.motion.padding, d.motion.feather), (12, 4, .5))

    def test_polygon_and_occluder_draw_preview_reopen(self):
        d = self.open(self.motion)
        d.tabs.setCurrentIndex(2)
        d.shape.setCurrentIndex(d.shape.findData("polygon"))
        d.view.pointPicked.emit(110, 10)
        self.assertFalse(d.polygon)
        for p in [(15, 40), (22, 36), (29, 40), (22, 49)]:
            d.view.pointPicked.emit(*p)
        self.assertEqual(len(d.polygon), 4)
        self.assertFalse(np.array_equal(d.view._rgb, sample(2)))
        d.protect.click()
        self.drag(d, (95, 18), (101, 33))
        self.assertIsNotNone(d.occluder)
        self.assertFalse(d.protect.isChecked())
        d.views["move"].click()
        self.assertIsNotNone(d.view._rgb, d.message.text())
        np.testing.assert_array_equal(d.view._rgb[19:32, 96:100], sample(2)[19:32, 96:100])
        preview = d.view._rgb.copy()
        d.apply_button.click()
        restored = self.open(Motion.from_dict(asdict(d.motion)))
        restored.preview_result.click()
        self.assertFalse(restored.overlay.isChecked())
        np.testing.assert_array_equal(restored.view._rgb, preview)
        restored.tabs.setCurrentIndex(2)
        restored.clear_protection.click()
        self.assertIsNone(restored.occluder)
        restored._clear_points()
        restored.apply_button.click()
        self.assertIsNone(restored.motion)
        self.assertIn("다각형", restored.message.text())

    def test_each_preview_matches_renderer_and_retimed_end(self):
        d = self.open(self.motion)
        d.tabs.setCurrentIndex(1)
        d.tempo.setText("2")
        d.frame_no.setValue(5)
        for mode in ("restore", "remove", "move"):
            d.views[mode].click()
            with MotionRenderer(self.project, self.asset, d._draft(mode), d.start, d.stop) as r:
                np.testing.assert_array_equal(d.view._rgb, r.frame(4))
        actual = d._draft("move")
        j, original, target = actual.indices(d.timeline, 2, 10, 4)
        self.assertGreater(j, 4)
        self.assertEqual(original, self.obs[4])
        self.assertEqual(target, interpolate(self.dest, j, d.timeline.times))
        d.frame_no.setValue(10)
        self.assertIn("물체 없음", d.readout.text())
        np.testing.assert_array_equal(d.view._rgb[43, 29], sample(9, blank=True)[43, 29])
        d.tempo.setText("0")
        d.apply_button.click()
        self.assertIsNone(d.motion)
        self.assertIn("배속", d.message.text())
        d.tempo.setText("3/2")
        d.apply_button.click()
        self.assertEqual(d.motion.tempo, "3/2")
        self.assertIsNone(d._renderer)

    def test_single_frame_restore_and_short_playback(self):
        d = self.open(start=4, stop=5)
        d.view.boxDrawn.emit(box(4))
        d.mode.setCurrentIndex(d.mode.findData("restore"))
        d.preview_result.click()
        self.assertIsNotNone(d.view._rgb)
        self.assertFalse(d.play_button.isEnabled())
        d.apply_button.click()
        self.assertEqual(d.motion.mode, "restore")
        self.assertEqual(d.motion.target, {})
        other = self.open(self.motion, start=3, stop=6)
        other.play_button.click()
        self.finish(other._play)
        self.assertEqual(other.i, 5)
        self.assertFalse(other._elapsed.isValid())
        other.play_button.click()
        other.reject()
        self.assertFalse(other._play.isActive())

    def test_cropped_source_stops_invalid_result(self):
        clipped = Motion("move", {2: Box(-4, 5, 10, 10), 9: box(9)}, self.dest)
        d = self.open(clipped)
        d.preview_result.click()
        self.assertIsNone(d.view._rgb)
        self.assertIn("잘린", d.message.text())
        d.apply_button.click()
        self.assertIsNone(d.motion)
        d.mode.setCurrentIndex(d.mode.findData("remove"))
        d.apply_button.click()
        self.assertEqual(d.motion.mode, "remove")

    def test_range_check_finds_hidden_failure_and_allows_repair(self):
        observed = dict(self.obs)
        observed[6] = Box(-2, 30, 14, 18)
        d = self.open(Motion("move", observed, self.dest, plate=(self.plate, 0)))
        d.check_button.click()
        self.assertEqual(d.i, 6)
        self.assertIn("잘린", d.message.text())
        self.assertEqual(d._preview, "original")
        d.view.boxDrawn.emit(box(6))
        d.check_button.click()
        self.assertIn("8장 렌더링 성공", d.message.text())
        self.assertEqual(d._preview, "move")
        self.assertIsNone(d.motion)

    def test_retimed_source_crosses_protection_before_current_object(self):
        t = self.project.index(self.asset).timeline
        observed = dict(self.obs)
        m = Motion("move", observed, self.dest, plate=(self.plate, 0),
                   occluder=(65, 25, 5, 15), tempo="2")
        j, original, target = m.indices(t, 2, 10, 4)
        self.assertGreater(j, 4)
        observed[j] = Box(58, 24, 16, 16)
        self.assertLess(original.x + original.w, 65)
        self.assertGreater(target.x, 70)
        d = self.open(m)
        d.frame_no.setValue(5)
        d.preview_result.click()
        self.assertIn("가려진", d.message.text())
        self.assertIsNone(d.view._rgb)
        d.apply_button.click()
        self.assertIsNone(d.motion)

    def test_all_targets_hidden_warning_does_not_block_single_apply_or_removal(self):
        hidden = Motion("move", self.obs, self.dest, plate=(self.plate, 0), occluder=(85, 0, 75, 90))
        d = self.open(hidden)
        d.check_button.click()
        self.assertIn("전 구간에서 보이지", d.message.text())
        self.assertEqual(d._preview, "move")
        d.apply_button.click()
        self.assertEqual(d.motion, hidden)
        remove = self.open(hidden)
        remove.mode.setCurrentIndex(remove.mode.findData("remove"))
        remove.check_button.click()
        self.assertIn("8장 렌더링 성공", remove.message.text())
        self.assertEqual(remove._preview, "remove")

    def test_one_target_visible_suppresses_whole_clip_warning(self):
        track = {i: Box(170, 25, 12, 12) for i in self.obs}
        track[9] = Box(155, 25, 12, 12)
        d = self.open(Motion("move", self.obs, track, plate=(self.plate, 0)))
        d.check_button.click()
        self.assertIn("8장 렌더링 성공", d.message.text())

    def test_background_replacement_warning_and_keyboard_stop(self):
        d = self.open(self.motion)
        d.tabs.setCurrentIndex(2)
        d.padding.setValue(160)
        self.assertIn("화면 전체", d.message.text())
        d.mask.click()
        np.testing.assert_array_equal(d.view._rgb, sample(d.i))
        QTest.keyClick(d, Qt.Key_Space)
        self.assertTrue(d._play.isActive())
        QTest.keyClick(d, Qt.Key_Space)
        self.assertFalse(d._play.isActive())


if __name__ == "__main__":
    unittest.main()
