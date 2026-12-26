"""Exercise real catalog edits, encoded derivatives, ledger selection and local exports."""
import csv
from fractions import Fraction
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from support import movie, sample, without_pts
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look, measurements
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.project import Project
from visualreflex.render import render
from visualreflex.timing import Stamp, Timeline
from visualreflex.ui.inspector import Inspector


class InspectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        clip = self.root / "정면.mov"
        movie(clip, count=8, start=900)
        self.project = Project.create(self.root / "검사.vrstudio")
        self.source = self.project.import_video(clip)

    def dialog(self, asset=None, index=0, rgb=None):
        dialog = Inspector(self.project, asset or self.source, index, rgb)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        return dialog

    def test_metadata_clock_and_current_rgb(self):
        d = self.dialog(index=2, rgb=sample(2))
        r = d.record
        self.assertTrue(r.t.variable)
        self.assertTrue(r.verified_rgb)
        self.assertEqual(r.frame(2)["pts"], 8403)
        self.assertEqual(r.frame(2)["elapsed_seconds"], str(Fraction(7503, 90000)))
        self.assertEqual(r.frame(2)["hold_seconds"], str(Fraction(1500, 90000)))
        self.assertEqual(r.colors["histogram"], measurements(sample(2))["histogram"])
        self.assertEqual(sum(r.colors["red"]), 160 * 90)
        self.assertIn("50.000 ms", " ".join(w.text() for w in d.findChildren(QLabel)))
        for i in range(d.tabs.count()):
            d.tabs.setCurrentIndex(i)
            self.app.processEvents()
            self.assertFalse(d.grab().isNull())
        with patch.object(self.project, "update") as update:
            d.accept()
            update.assert_not_called()
        self.assertIsNone(d.jump_to)

    def test_apply_reopen_cancel_and_invalid_name(self):
        d = self.dialog()
        d.name.setText("   ")
        d.accept()
        self.assertTrue(d.isVisible())
        self.assertTrue(d.status.text())
        d.name.setText("  옆면 촬영  ")
        d.tags.setText("공, 실내")
        d.session.setText("실험 5")
        d.notes.setPlainText("첫 장\n마지막 장")
        for combo, key in ((d.origin, "simulation"), (d.role, "reference"), (d.rights, "local")):
            combo.setCurrentIndex(combo.findData(key))
        d.archived.setChecked(True)
        QTest.mouseClick(d.findChild(QPushButton, "applyInspector"), Qt.LeftButton)
        self.assertEqual(d.result(), QDialog.Accepted)
        info = Project(self.project.root).asset(self.source)
        self.assertEqual((info["name"], info["tags"], info["session"], info["notes"]),
                         ("옆면 촬영", "공, 실내", "실험 5", "첫 장\n마지막 장"))
        self.assertEqual((info["origin"], info["role"], info["rights"], info["archived"]),
                         ("simulation", "reference", "local", 1))
        other = self.dialog()
        other.name.setText("취소할 변경")
        other.archived.setChecked(False)
        other.reject()
        self.assertEqual(self.project.asset(self.source), info)

    def test_select_row_and_jump_one_based_display(self):
        d = self.dialog(index=3)
        d.tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertIsNone(d.jump_to)
        self.assertEqual(d.number.value(), 4)
        self.assertEqual(d.table.currentIndex().row(), 3)
        d.number.setValue(8)
        self.assertEqual(d.table.currentIndex().row(), 7)
        first = d.table.model().index(0, 0)
        self.assertEqual(first.data(), "1")
        QTest.mouseClick(d.table.viewport(), Qt.LeftButton, pos=d.table.visualRect(first).center())
        self.assertEqual(d.number.value(), 1)
        QTest.mouseClick(d.findChild(QPushButton, "jumpToFrame"), Qt.LeftButton)
        self.assertEqual(d.jump_to, 0)
        self.assertEqual(d.result(), QDialog.Accepted)

    def test_missing_and_reversed_pts_kept_separate_from_elapsed_time(self):
        media = self.project.index(self.source)
        media.timeline = Timeline((Stamp(i) for i in [100, None, 140, 140, 115, 175, 190, 215]),
                                  Fraction(1, 1000))
        with patch.object(self.project, "index", return_value=media):
            d = self.dialog(index=1)
        self.assertIsNone(d.record.colors)
        self.assertIsNone(d.record.frame(1)["pts"])
        self.assertEqual(d.record.frame(1)["elapsed_seconds"], "1/50")
        self.assertEqual(d.record.frame(4)["pts"], 115)
        self.assertIn("길이 추정", d.record.frame(0)["issue"])
        self.assertIn("PTS 누락", d.record.frame(1)["issue"])
        self.assertFalse(d.record.frame(5)["issue"])
        self.assertIn("추정", d.record.frame(7)["issue"])
        self.assertEqual(d.record.details()["timestamp_issues"],
                         {"PTS 누락": 1, "PTS 중복": 1, "PTS 역행": 1})

    def test_time_estimates_survive_two_renders_in_ledger_and_export(self):
        original = self.project.import_video(without_pts(self.root / "raw.h264"))
        child = render(self.project, original, "격자", Recipe(0, 6, fps="30"))
        grandchild = render(self.project, child, "편집", Recipe(0, 6))
        for asset in (child, grandchild):
            d = self.dialog(asset, index=3)
            self.assertFalse(d.record.t.issues)
            self.assertTrue(any("상위 시각 추정" in w.text() for w in d.findChildren(QLabel)))
            path = self.root / (asset + ".csv")
            d.record.save(path)
            with path.open(encoding="utf-8-sig") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 6)
            for i, row in enumerate(rows):
                self.assertEqual(int(row["pts"]), d.record.t.stamps[i].pts)
                self.assertIn("상위 시각 추정", row["issue"])
                self.assertEqual(row["estimated_time"], "True")
        self.assertFalse(self.dialog().record.frame(2)["estimated_time"])

    def test_repeat_omission_and_nested_source_ledger(self):
        recipe = Recipe(0, 8, Look(noise=2, seed=123), fps="60", stride=2)
        child = render(self.project, self.source, "시간 조정", recipe)
        d = self.dialog(child)
        mapping = self.project.mapping(child)
        r = d.record
        self.assertEqual(r.counts, dict(unique=4, omitted=4, repeated=len(mapping) - 4))
        self.assertEqual(r.details()["recipe"]["edit"]["look"]["seed"], 123)
        self.assertIsNone(d.origin)
        d.name.setText("이름만 변경")
        d.accept()
        self.assertEqual(self.project.asset(child)["name"], "이름만 변경")
        grandchild = render(self.project, child, "일부 추출", Recipe(2, 7))
        g = self.dialog(grandchild, index=2)
        frame = g.record.frame(2)
        self.assertEqual((frame["source_id"], frame["source_ordinal"]), (child, 4))
        self.assertEqual((frame["root_id"], frame["root_ordinal"]), (self.source, mapping[4][0]))
        src = self.project.index(self.source).timeline
        self.assertEqual(frame["root_pts"], src.stamps[mapping[4][0]].pts)

    def test_foreground_and_plate_relationships(self):
        clip = self.root / "빈 배경.mov"
        movie(clip, count=3, blank=True)
        plate = self.project.import_video(clip)
        observed = {0: Box(11, 34, 18, 18), 7: Box(18, 34, 18, 18)}
        target = {0: Box(65, 34, 18, 18), 7: Box(80, 34, 18, 18)}
        motion = Motion("move", observed, target, (plate, 1), tempo="2")
        child = render(self.project, self.source, "합성", Recipe(0, 8, motion=motion))
        d = self.dialog(child)
        early, tail = d.record.frame(2), d.record.frame(7)
        self.assertEqual(early["plate_id"], plate)
        self.assertEqual(early["plate_ordinal"], 1)
        self.assertEqual(early["plate_pts"], 3003)
        self.assertGreater(early["foreground_ordinal"], early["source_ordinal"])
        self.assertIsNone(tail["foreground_pts"])
        self.assertTrue(any("실제 이동" in w.text() for w in d.findChildren(QLabel)))

    def test_json_csv_and_cancel_never_overwrite(self):
        d = self.dialog(index=4, rgb=sample(0))
        detail = self.root / "정보.json"
        log = self.root / "기록.csv"
        d.record.save(detail)
        payload = json.loads(detail.read_text())
        self.assertFalse(payload["rgb_matches_index"])
        self.assertEqual(payload["frame"]["number"], 5)
        self.assertEqual(payload["media"]["base"], "1/90000")
        with self.assertRaises(FileExistsError):
            d.record.save(detail)

        def stop(*args):
            raise Cancelled()

        with self.assertRaises(Cancelled):
            d.record.save(log, stop)
        self.assertFalse(log.exists())
        d.record.save(log)
        with log.open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 8)
        self.assertEqual((rows[0]["ordinal"], rows[0]["number"], rows[0]["pts"]), ("0", "1", "900"))
        self.assertEqual(rows[4]["elapsed_seconds"], payload["frame"]["elapsed_seconds"])

    def test_large_table_formats_only_visible_rows(self):
        media = self.project.index(self.source)
        media.timeline = Timeline((Stamp(i, 1) for i in range(20000)), Fraction(1, 120))
        with patch.object(self.project, "index", return_value=media):
            d = self.dialog(index=15000)
        self.assertEqual(d.table.model().rowCount(), 20000)
        with patch.object(d.record, "frame", wraps=d.record.frame) as frame:
            d.tabs.setCurrentIndex(2)
            d.number.setValue(20000)
            self.app.processEvents()
            d.table.grab()
            self.assertLess(frame.call_count, 500)
            self.assertGreater(frame.call_count, 0)
        self.assertEqual(d.table.currentIndex().row(), 19999)

    def test_corrupt_mapping_and_invalid_color_input(self):
        child = render(self.project, self.source, "구간", Recipe(0, 2))
        with patch.object(self.project, "mapping", return_value=[[-1, None], [0, None]]):
            with self.assertRaises(ValueError):
                Inspector(self.project, child, 0, None)
        with self.assertRaises(ValueError):
            Inspector(self.project, self.source, 0, np.empty((2, 4), np.uint8))
