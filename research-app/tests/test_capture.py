"""External camera records remain optional, exact and tied to one original stream."""
import csv
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from support import movie
from visualreflex.capture import capture_source, read_capture, validate_capture, write_capture
from visualreflex.edit import Motion, Recipe
from visualreflex.media import Cancelled, Index
from visualreflex.motion import Box
from visualreflex.project import Project, dumps
from visualreflex.render import render
from visualreflex.timing import Stamp, Timeline
from visualreflex.ui.capture import CaptureDialog


EPOCH = 2**60 + 1


def save_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as out:
        csv.writer(out).writerows(rows)


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        path = self.root / "원본.mov"
        movie(path, 5, start=571)
        self.p = Project.create(self.root / "기록")
        self.a = self.p.import_video(path)
        self.info = self.p.asset(self.a)
        self.idx = self.p.index(self.a)
        self.path = self.root / "센서.csv"
        self.fill(self.idx)

    def fill(self, idx):
        template = self.root / "양식.csv"
        template.unlink(missing_ok=True)
        write_capture(template, self.info, idx)
        with template.open(encoding="utf-8-sig", newline="") as inp:
            rows = list(csv.reader(inp))
        for i, row in enumerate(rows[1:]):
            lo = EPOCH + i * 10
            row[5:11] = ["cam-A", "exposure_start", "measured", lo, lo + 12, f"로그 14, 행 {i}"]
        rows[2][7:11] = ["missing", "", "", "신호 누락"]
        rows[3][7:11] = ["unknown", "", "", "프레임 대응 불확실"]
        save_csv(self.path, rows)
        self.data = read_capture(self.path, self.info, idx)


class CaptureTests(Fixture):
    def test_portable_csv_and_json_round_trip(self):
        self.assertIsNone(validate_capture(self.info, self.idx, None))
        self.assertEqual(self.data["rows"][0], [0, 571, "measured", EPOCH, EPOCH+12, "로그 14, 행 0"])
        self.assertEqual(self.data["rows"][1][2:5], ["missing", None, None])
        self.assertEqual(self.data["rows"][2][2:5], ["unknown", None, None])
        copy = json.loads(dumps(self.data))
        validate_capture(dict(self.info, id="new-id"), self.idx, copy)
        digest = copy.pop("sha256")
        self.assertEqual(hashlib.sha256(dumps(copy).encode()).hexdigest(), digest)
        stored = write_capture(self.root / "재검사.csv", self.info, self.idx, self.data)
        self.assertNotIn(str(self.root), stored.read_text())
        self.assertEqual(read_capture(stored, self.info, self.idx), self.data)
        original = stored.read_bytes()
        with self.assertRaises(FileExistsError):
            write_capture(stored, self.info, self.idx)
        self.assertEqual(stored.read_bytes(), original)
        stored.write_bytes(original.replace(str(EPOCH).encode(), str(EPOCH - 1).encode()))
        with self.assertRaisesRegex(ValueError, "내용 지문"):
            read_capture(stored, self.info, self.idx)

    def test_missing_duplicate_and_negative_pts_keep_ordinals(self):
        pts = [None, -2, -2, 0, 7]
        timeline = Timeline([Stamp(i, 5) for i in pts], Fraction(1, 90000))
        idx = Index(self.idx.meta, timeline, self.idx.signatures, {})
        self.fill(idx)
        self.assertEqual([r[1] for r in self.data["rows"]], pts)
        with self.assertRaisesRegex(ValueError, "PTS"):
            validate_capture(self.info, self.idx, self.data)

    def test_csv_rejects_misalignment_unmeasured_rows_and_false_precision(self):
        with self.path.open(encoding="utf-8", newline="") as inp:
            template = list(csv.reader(inp))
        for col, value in [(0, "0"*64), (1, "1"), (2, "1/30"), (3, "0"), (4, ""),
                           (5, "other"), (6, "exposure_end"), (7, "measured!"),
                           (8, "123.0"), (8, "1e9"), (8, ""), (9, ""), (10, ""),
                           (10, "/home/sample.csv"), (11, "a"*64)]:
            with self.subTest(column=col, value=value), self.assertRaises(ValueError):
                rows = [r[:] for r in template]
                rows[4][col] = value
                save_csv(self.path, rows)
                read_capture(self.path, self.info, self.idx)
        for rows in ([], template[:1], template[:-1], template + [[]], template + [template[-1]],
                     template[:2] + [template[3], template[2]] + template[4:]):
            save_csv(self.path, rows)
            with self.assertRaises(ValueError):
                read_capture(self.path, self.info, self.idx)
        for row in template[1:]:
            row[7:10] = ["unknown", "", ""]
        save_csv(self.path, template)
        with self.assertRaisesRegex(ValueError, "측정된 구간"):
            read_capture(self.path, self.info, self.idx)

    def test_invalid_json_even_with_recalculated_checksum(self):
        for i, col, value in [(0, 0, False), (0, 1, 571.0), (0, 3, EPOCH+12), (0, 4, EPOCH-1),
                              (1, 3, 123), (2, 4, True), (3, 3, EPOCH), (0, 4, EPOCH+42),
                              (4, 4, float(EPOCH)), (4, 2, []), (0, 5, "  ")]:
            with self.subTest(i=i, col=col, value=value), self.assertRaises(ValueError):
                data = json.loads(dumps(self.data))
                data["rows"][i][col] = value
                del data["sha256"]
                data["sha256"] = hashlib.sha256(dumps(data).encode()).hexdigest()
                validate_capture(self.info, self.idx, data)
        for field, value in (("version", True), ("clock_id", None), ("stream", False),
                             ("reference", "PTS"), ("rows", None), ("sha256", "0"*64)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_capture(self.info, self.idx, dict(self.data, **{field: value}))

    def test_cancelled_export_is_removed(self):
        def stop(phase, current, total):
            if current == total:
                raise Cancelled()

        path = self.root / "중단.csv"
        with self.assertRaises(Cancelled):
            write_capture(path, self.info, self.idx, self.data, stop)
        self.assertFalse(path.exists())


class CaptureDialogTests(Fixture):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def dialog(self, asset=None, position=0):
        dialog = CaptureDialog(self.p, asset or self.a, position)
        self.addCleanup(dialog.close)
        dialog.show()
        self.app.processEvents()
        return dialog

    def preview(self, dialog):
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.path), "")):
            dialog.load.click()
        self.app.processEvents()

    def test_preview_approval_reopen_and_explicit_unlink(self):
        dialog = self.dialog(position=2)
        self.assertEqual(dialog.state.text(), "기록 없음")
        self.assertEqual(dialog.table.currentIndex().row(), 2)
        self.assertFalse(dialog.save.isEnabled())
        self.preview(dialog)
        self.assertIsNone(self.p.work(self.a, "capture"))
        self.assertFalse(dialog.save.isEnabled())
        self.assertIn(self.data["sha256"], dialog.digest.text())
        self.assertEqual(dialog.model.index(2, 2).data(), "미상")
        self.assertEqual(dialog.model.index(0, 3).data(), str(EPOCH))
        dialog.discard.click()
        self.assertIsNone(self.p.work(self.a, "capture"))
        self.preview(dialog)
        dialog.approve.click()
        dialog.save.click()
        self.assertEqual(dialog.state.text(), "연결됨")
        dialog.close()
        self.p = Project(self.p.root)
        self.assertEqual(self.p.work(self.a, "capture"), self.data)
        reopened = self.dialog()
        reopened.number.setValue(5)
        self.assertEqual(reopened.table.currentIndex().row(), 4)
        exported = self.root / "송부용.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(exported), "")):
            reopened.export.click()
        self.assertEqual(read_capture(exported, self.info, self.idx), self.data)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            reopened.clear.click()
        self.assertEqual(self.p.work(self.a, "capture"), self.data)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            reopened.clear.click()
        self.assertIsNone(self.p.work(self.a, "capture"))
        self.assertTrue(self.path.is_file() and self.p.verify_file(self.a).is_file())

    def test_bad_input_or_media_cannot_replace_a_saved_table(self):
        self.p.save_work(self.a, "capture", self.data)
        dialog = self.dialog()
        self.preview(dialog)
        dialog.approve.click()
        self.p.path(self.a).write_bytes(b"changed")
        with patch("visualreflex.ui.jobs.error") as error:
            dialog.save.click()
            self.assertIn("지문", str(error.call_args.args[-1]))
            self.path.write_text("bad header\n")
            self.preview(dialog)
            self.assertEqual(error.call_count, 2)
        self.assertIsNone(dialog.pending)
        self.assertFalse(dialog.save.isEnabled())
        self.assertEqual(self.p.work(self.a, "capture"), self.data)

    def test_corrupt_stored_table_is_never_displayed(self):
        self.p.save_work(self.a, "capture", dict(self.data, sha256="f"*64))
        dialog = self.dialog()
        self.assertEqual(dialog.state.text(), "기록 검증 실패")
        self.assertEqual(dialog.model.index(0, 3).data(), "—")
        self.assertFalse(dialog.export.isEnabled())
        self.assertTrue(dialog.clear.isEnabled())

    def test_derived_frames_reference_only_the_base_original(self):
        self.p.save_work(self.a, "capture", self.data)
        plate_path = self.root / "plate.mov"
        movie(plate_path, 5, blank=True)
        plate = self.p.import_video(plate_path)
        observed = {0: Box(11, 34, 18, 18), 4: Box(15, 34, 18, 18)}
        m = Motion("remove", observed, {}, (plate, 3))
        b = render(self.p, self.a, "물체 제거", Recipe(0, 5, motion=m))
        c = render(self.p, b, "재표본", Recipe(1, 5, fps="120", speed="2", stride=2))
        dialog = self.dialog(c, 1)
        self.assertEqual(dialog.source, self.a)
        self.assertIn("합성", dialog.notice.text())
        self.assertIn("재표본", dialog.notice.text())
        self.assertFalse(dialog.load.isVisible() or dialog.save.isVisible() or dialog.clear.isVisible())
        self.assertIsNone(self.p.work(c, "capture"))
        self.assertEqual(dialog.ordinals[:2], [1, 1])
        for i, (n, _) in enumerate(self.p.mapping(c)):
            self.assertEqual(dialog.model.index(i, 1).data(), str(n+1))
            self.assertEqual(dialog.model.index(i, 3).data(), "기록 누락" if n == 1 else "측정됨")
        with self.assertRaises(ValueError):
            validate_capture(self.p.asset(c), self.p.index(c), self.data)
        mapping = self.p.mapping(c)
        mapping[-1][0] = -1
        with patch.object(self.p, "mapping", return_value=mapping), self.assertRaises(ValueError):
            capture_source(self.p, c)
