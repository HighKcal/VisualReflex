"""Duplicate hints do not write reviews or assert that two throws are the same."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import shutil
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from support import movie, sample
from visualreflex.dataset import plan
from visualreflex.duplicates import (
    compare_pair, find_duplicates, known_pairs, original_pair, preview, save_decision,
)
from visualreflex.edit import Recipe
from visualreflex.effects import Look
from visualreflex.media import Cancelled
from visualreflex.project import Project
from visualreflex.render import render
from visualreflex.ui.duplicates import DuplicateDialog


class _Catalog(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.p = Project.create(self.folder / "중복 검수")

    def video(self, name, count=40, **options):
        path = self.folder / (name + ".mov")
        movie(path, count=count, **options)
        return self.p.import_video(path)

    def duplicates(self):
        a = self.video("공 던지기")
        recipe = Recipe(3, 19)
        return render(self.p, a, "첫째", recipe), render(self.p, a, "둘째", recipe)


class DuplicateTests(_Catalog):
    def test_file_identity_locked_and_reimport_under_another_name(self):
        a, b = self.duplicates()
        renamed = self.folder / "이름 변경.mov"
        shutil.copyfile(self.p.path(a), renamed)
        self.assertIn(self.p.import_video(renamed), (a, b))
        self.assertEqual(len(self.p.assets()), 3)
        pair, = known_pairs(self.p)
        self.assertEqual(pair.key, tuple(sorted((a, b))))
        self.assertTrue(pair.locked)
        self.assertEqual(pair.decision, "together")
        self.assertEqual(find_duplicates(self.p)[0], pair)
        self.assertFalse(self.p.rows("SELECT * FROM duplicate_links"))
        for decision in ("separate", None):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                save_decision(self.p, b, a, decision)
        note = save_decision(self.p, b, a, "together", "지문 일치 확인")
        self.assertEqual(known_pairs(self.p), [note])

    def test_visual_reencode_partial_resize_flip_and_subsample(self):
        a = self.video("원본")
        b = self.video("다른 이름 · 손실 압축", h264=True)
        self.p.update(b, archived=1, role="reference")
        c = render(self.p, a, "변형", Recipe(5, 26, Look(mirror=True, size=(80, 46)), speed="2"))
        d = render(self.p, a, "두 장마다", Recipe(6, 33, stride=2))
        found = {p.key: p for p in find_duplicates(self.p)}
        for item in (b, c, d):
            pair = found[tuple(sorted((a, item)))]
            self.assertEqual(pair.kind, "visual")
            self.assertTrue(0 < pair.score <= 100)
            self.assertIsNone(pair.decision)
            self.assertEqual(pair.mirrored, item == c)
            for (i, j), (x, y) in zip(pair.samples, pair.samples[1:]):
                self.assertGreater(x, i)
                self.assertGreater(y, j)
        direct = compare_pair(self.p, a, c)
        reverse = compare_pair(self.p, c, a)
        self.assertEqual(direct.samples, tuple((k+5, k) for k in range(21)))
        self.assertEqual(reverse.samples, tuple((j, i) for i, j in direct.samples))
        self.assertEqual(self.p.asset(b)["archived"], 1)
        self.assertFalse(self.p.rows("SELECT * FROM duplicate_links"))

    def test_short_lossless_trim_across_sparse_samples_and_original_preview(self):
        a = self.video("긴 영상", count=132)
        b = render(self.p, a, "짧은 구간", Recipe(41, 48, speed="1/2"))
        pair, = find_duplicates(self.p)
        self.assertEqual(pair.kind, "frames")
        self.assertFalse(pair.locked)
        direct = compare_pair(self.p, a, b)
        self.assertEqual(direct.samples, tuple((i+41, i) for i in range(7)))
        ordinal, small = preview(self.p, a, 41)
        self.assertEqual(ordinal, 40)
        self.assertEqual(small.shape, sample(40).shape)
        images = original_pair(self.p, direct, (41, 0))
        for rgb in images:
            np.testing.assert_array_equal(rgb, sample(41))
        self.assertNotEqual(self.p.index(a).timeline.step, self.p.index(b).timeline.step)

    def test_static_background_and_reverse_order_are_insufficient(self):
        a = self.video("정방향")
        with patch("support.sample", side_effect=lambda n, *args: sample(39-n, *args)):
            backward = self.video("역순")
        still = self.video("빈 배경", blank=True)
        encoded = self.video("빈 배경 압축", blank=True, h264=True)
        self.assertEqual(find_duplicates(self.p), [])
        for key in (backward, still, encoded):
            self.assertEqual(compare_pair(self.p, a, key).kind, "manual")

    def test_similar_scene_is_not_a_decision(self):
        a, b = self.video("첫 투척"), self.video("별도 촬영", variant=2)
        candidate, = find_duplicates(self.p)
        self.assertEqual(candidate.kind, "visual")
        self.assertGreater(candidate.score, 80)
        self.assertIsNone(candidate.decision)
        save_decision(self.p, a, b, "separate", "별도 촬영 기록")
        reviewed, = find_duplicates(self.p)
        self.assertEqual(reviewed.decision, "separate")
        self.assertEqual(reviewed.note, "별도 촬영 기록")
        self.assertEqual(len(self.p.assets()), 2)

    def test_manual_review_is_undirected_persistent_and_clearable(self):
        a, b = self.video("관찰"), self.video("참조", blank=True)
        self.assertEqual(find_duplicates(self.p), [])
        saved = save_decision(self.p, b, a, "together", "시간 동기\n공통 세션", expected_updated=None)
        self.assertLess(saved.a, saved.b)
        reopened = Project(self.p.root)
        self.assertEqual(known_pairs(reopened), [saved])
        self.assertEqual(find_duplicates(reopened), [saved])
        with self.assertRaisesRegex(ValueError, "바뀌"):
            save_decision(reopened, a, b, "separate", expected_updated=None)
        updated = save_decision(reopened, a, b, "separate", "구분", expected_updated=saved.updated)
        self.assertEqual(known_pairs(self.p), [updated])
        for left, right, result in ((a, a, None), (a, "없는 ID", "together"), (b, a, "unknown")):
            with self.assertRaises(ValueError):
                save_decision(self.p, left, right, result)
        with self.assertRaises(ValueError):
            save_decision(self.p, a, b, None, "미결 메모")
        for note in ("너무 김" * 5000, "메모\x00"):
            with self.assertRaises(ValueError):
                save_decision(self.p, a, b, "together", note)
        self.assertEqual(known_pairs(self.p), [updated])
        save_decision(self.p, b, a, None)
        self.assertEqual(known_pairs(reopened), [])

    def test_only_positive_edges_connect_and_other_paths_survive(self):
        a, b, c = self.video("첫째"), self.video("보관 참조", blank=True), self.video("셋째", variant=2)
        self.p.update(b, archived=1, role="reference")
        save_decision(self.p, a, c, "separate")
        self.assertEqual(len(set(plan(self.p).graph.groups.values())), 3)
        save_decision(self.p, a, b, "together")
        save_decision(self.p, b, c, "together")
        self.assertEqual(len(set(plan(self.p).graph.groups.values())), 1)
        save_decision(self.p, b, c, None)
        groups = plan(self.p).graph.groups
        self.assertEqual(groups[a], groups[b])
        self.assertNotEqual(groups[a], groups[c])

    def test_extra_range_thumbnails_bounded_and_missing_preview_allows_manual(self):
        a, b = self.video("원본", 72), self.video("압축", 72, h264=True)
        for k in (a, b):
            for index in range(1, 40, 2):
                self.p.save_mark(k, f"구간 {index}", index, index+1)
            self.assertGreater(len(self.p.index(k).thumbnails), 41)
        pair, = find_duplicates(self.p)
        self.assertLessEqual(len(pair.samples), 41)
        broken = self.p.index(a)
        broken.thumbnails.clear()
        with patch.object(self.p, "index", return_value=broken):
            with self.assertRaisesRegex(ValueError, "미리보기"):
                find_duplicates(self.p)
            manual = compare_pair(self.p, b, a)
        self.assertEqual(manual.kind, "manual")
        self.assertEqual(len(original_pair(self.p, manual, manual.samples[0])), 2)

    def test_cancel_and_broken_original_never_write_or_use_stale_original(self):
        a, b = self.video("원본"), self.video("압축", h264=True)
        pair = save_decision(self.p, a, b, "separate", "보존")

        def cancel_when_matching(phase, *_):
            if "시간순" in phase:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            find_duplicates(self.p, cancel_when_matching)
        with self.assertRaises(Cancelled):
            original_pair(self.p, pair, (0, 0), self.fail_cancel)
        with self.assertRaises(Cancelled):
            compare_pair(self.p, a, b, self.fail_cancel)
        self.p.path(a).write_bytes(b"broken")
        self.assertIsNotNone(preview(self.p, a, 4)[1])
        with self.assertRaisesRegex(ValueError, "지문"):
            original_pair(self.p, pair, (4, 4))
        self.assertEqual(known_pairs(self.p), [pair])

    @staticmethod
    def fail_cancel(*_):
        raise Cancelled()


class DialogTests(_Catalog):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def dialog(self):
        d = DuplicateDialog(self.p)
        d.show()
        self.app.processEvents()

        def cleanup():
            d.drafts.clear()
            d.reject()
            d.deleteLater()
            self.app.processEvents()

        self.addCleanup(cleanup)
        return d

    def test_empty_and_locked_dialog(self):
        empty = self.dialog()
        self.assertFalse(empty.find.isEnabled())
        self.assertFalse(empty.pick.isEnabled())
        empty.accept()
        a, b = self.duplicates()
        d = self.dialog()
        self.assertTrue(d.current.locked)
        self.assertFalse(d.decision.isEnabled())
        self.assertEqual(d.decision.currentData(), "together")
        d.note.setPlainText("파일 확인")
        d.save.click()
        self.assertTrue(d.changed)
        self.assertEqual(compare_pair(self.p, a, b).note, "파일 확인")
        self.assertFalse(d.save.isEnabled())

    def test_manual_picker_save_filter_reopen_and_clear(self):
        a, b = self.video("원본"), self.video("손으로 확인", blank=True)
        self.p.update(b, archived=1, role="reference", session="천안체육관")
        d = self.dialog()

        def pick():
            win = self.app.activeModalWidget()
            for widget, value in zip(win.choices, (b, a)):
                widget.setCurrentIndex(widget.findData(value))
            win.accept()

        QTimer.singleShot(0, pick)
        d.pick.click()
        self.assertEqual((d.current.a, d.current.b), (b, a))
        self.assertIn("참조", d.sides[0].info.text())
        self.assertIn("보관", d.sides[0].info.text())
        d.decision.setCurrentIndex(d.decision.findData("together"))
        d.note.setPlainText("같은 투척의 옆면 영상")
        self.assertEqual(known_pairs(self.p), [])
        d.save.click()
        self.assertEqual(known_pairs(self.p)[0].note, "같은 투척의 옆면 영상")
        d.search.setText("천안체육관")
        self.assertEqual(d.list.count(), 1)
        d.filter.setCurrentIndex(d.filter.findData("separate"))
        self.assertEqual(d.list.count(), 0)
        d.accept()
        other = self.dialog()
        self.assertEqual(other.current.decision, "together")
        other.decision.setCurrentIndex(other.decision.findData(None))
        self.assertFalse(other.note.isEnabled())
        other.save.click()
        self.assertEqual(known_pairs(self.p), [])

    def test_scan_mirror_exact_read_and_drafts(self):
        a = self.video("원본")
        b = render(self.p, a, "반전", Recipe(5, 26, Look(mirror=True)))
        c = self.video("기타", blank=True)
        d = self.dialog()
        d.find.click()
        self.assertTrue(d.searched)
        self.assertTrue(d.mirror.isChecked())
        self.assertTrue(d.current.mirrored)
        d.open_pair(a, b)
        d.sample.setValue(2)
        self.assertEqual([s.spin.value() for s in d.sides], [8, 3])
        d.actual.click()
        for side in d.sides:
            np.testing.assert_array_equal(side.view._rgb, sample(7))
        d.mirror.setChecked(False)
        np.testing.assert_array_equal(d.sides[1].view._rgb, sample(7)[:, ::-1])
        d.decision.setCurrentIndex(d.decision.findData("separate"))
        d.note.setPlainText("검토 중")
        d.open_pair(a, c)
        self.assertIsNone(d.current.decision)
        d.open_pair(a, b)
        self.assertEqual(d.note.toPlainText(), "검토 중")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            d.reject()
        self.assertTrue(d.isVisible())
        selected = d.current
        with patch("visualreflex.ui.duplicates.run_job", return_value=None):
            d.find.click()
        self.assertEqual(d.current, selected)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            d.reject()
        self.assertEqual(known_pairs(self.p), [])
