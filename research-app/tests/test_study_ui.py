"""Independent readings in a real local project using offscreen Qt widgets."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QEventLoop, QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from support import movie, sample
from visualreflex import study
from visualreflex.capture import validate_capture
from visualreflex.dataset import digest
from visualreflex.labels import Label, LabelBook
from visualreflex.project import Project
from visualreflex.study_log import ANSWER, EVIDENCE, SOURCE
from visualreflex.ui import jobs, library, study as ui, window
from visualreflex.ui.guide import Guide
from visualreflex.ui.theme import apply_theme


class ReadingTests(unittest.TestCase):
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
        root = Path(self.enterContext(TemporaryDirectory()))
        self.p = Project.create(root / "연구.vrstudio")
        path = root / "답을 암시하는 이름.mov"
        movie(path, 9)
        self.a = self.p.import_video(path)
        self.p.update(self.a, origin="simulation")
        self.source = dict(SOURCE, recording="R07", camera="A", basis="숨길 메모")
        self.row = study.register_source(self.p, self.a, "관리", self.source)
        self.protocol = dict(name="사전 규약", version="v1", target="모의 판 A", scope="전체",
                             risk_rule="보호 영역 진입", near_rule="접선 거리", anchor_rule="접촉 시각", axes="+X")
        self.evidence = dict(EVIDENCE, kind="simulation", source="자료-01",
                             method="가상 관측", uncertainty="1장", sha256="f" * 64)
        self.errors = []
        for module in (ui, jobs):
            self.enterContext(patch.object(module, "error", lambda _, e: self.errors.append(str(e))))
        self.enterContext(patch.object(sys, "excepthook",
                                       lambda kind, exc, tb: self.errors.append(repr(exc))))
        self.addCleanup(self.assertEqual, self.errors, [])

    def prepare(self, **options):
        return study.prepare_case(self.p, self.a, "의뢰자", self.protocol, self.evidence,
                                  **(options or {"start": 2, "stop": 6}))

    def wait(self, ok):
        limit = monotonic() + 4
        while not ok():
            self.assertLess(monotonic(), limit, self.errors)
            loop = QEventLoop()
            QTimer.singleShot(5, loop.quit)
            loop.exec()

    def dialog(self, *, empty=False, asset=None):
        d = ui.StudyDialog(self.p, asset)

        def finish():
            with patch.object(d, "_discard", return_value=True):
                d.reject()
            self.assertFalse(d.worker.isRunning())
            d.deleteLater()
            self.app.processEvents()

        self.addCleanup(finish)
        d.show()
        d.activateWindow()
        if not empty:
            self.wait(lambda: d.ready)
        return d

    @staticmethod
    def fill(d, actor="첫 판독자", reason="첫 관측 사유", **selections):
        d.tabs.setCurrentWidget(d.form)
        for k, value in selections.items():
            d.choices[k].setCurrentIndex(d.choices[k].findData(value))
        d.actor.setText(actor)
        d.reason.setPlainText(reason)
        d.confirm.setChecked(True)

    def click(self, action, *, yes=True):
        seen = []

        def respond():
            box = self.app.activeModalWidget()
            if isinstance(box, QMessageBox):
                seen.append(box.defaultButton() == box.button(QMessageBox.No))
                box.button(QMessageBox.Yes if yes else QMessageBox.No).click()

        timer = QTimer(singleShot=True)
        timer.timeout.connect(respond)
        timer.start(5)
        action()
        timer.stop()
        self.assertEqual(seen, [True], self.errors)

    def test_empty_refresh_small_window_original_navigation_and_one_based_marks(self):
        d = self.dialog(empty=True, asset=self.a)
        self.assertFalse(d.submit.isEnabled() or d.stage.isEnabled())
        self.prepare()
        d.reload.click()
        self.wait(lambda: d.ready)
        self.assertIn("3~6장", d.interval.text())
        self.assertIn("[2, 6)", d.interval.text())
        self.assertEqual(d.position.spin.value(), 3)
        np.testing.assert_array_equal(d.view._rgb, sample(2))
        for size in ((674, 430), (784, 552), (1190, 720)):
            d.resize(*size)
            for i in (0, 1):
                d.tabs.setCurrentIndex(i)
                self.app.processEvents()
                self.assertEqual(d.size().toTuple(), size)
                self.assertEqual(d.form.horizontalScrollBar().maximum(), 0)
                self.assertGreater(d.view.height(), 90)
                self.assertTrue(d.rect().contains(d.submit.mapTo(d, d.submit.rect().bottomRight())))
        d.view.setFocus()
        QTest.keyClick(d.view, Qt.Key_Left)
        self.wait(lambda: d.ready and d.cursor == 1)
        self.assertIn("의뢰 밖", d.progress.text())
        self.assertFalse(d.marks[0][0].isEnabled())
        d.position.spin.setValue(9)
        self.wait(lambda: d.ready and d.cursor == 8)
        np.testing.assert_array_equal(d.view._rgb, sample(8))
        QTest.keyClick(d.view, Qt.Key_Space)
        self.wait(lambda: not d.playing and d.ready and d.cursor == 5)
        self.assertEqual(d.visited, set(range(2, 6)))
        self.fill(d, outcome="hit", risk="danger", anchor_kind="contact")
        for b, field in d.marks:
            b.click()
            self.assertEqual(field.text(), "6")
        self.assertEqual(d._answer(), dict(ANSWER, outcome="hit", risk="danger", first_seen=5,
                                            contact=[5, 6], anchor_kind="contact", anchor=[5, 6],
                                            reason="첫 관측 사유"))
        self.assertFalse(d.numbers["anchor_ns"][0].isEnabled())
        d.numbers["contact"][0].clear()
        d.submit.click()
        self.assertIn("양쪽", self.errors.pop())
        self.assertEqual(study.cases(self.p)[0]["status"], "pending")

    def test_studio_shortcut_hides_workspace_and_opens_local_help(self):
        self.prepare()
        self.enterContext(patch.object(library, "QSettings", lambda: QSettings(
            str(self.p.root.parent / "test.ini"), QSettings.IniFormat)))
        self.enterContext(patch.object(window, "error", lambda _, e: self.errors.append(str(e))))
        w = window.Studio()
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.close)
        w.show()
        w.set_project(self.p)
        w.activateWindow()
        w.viewer.setFocus()
        self.wait(lambda: w.viewer.rgb is not None)
        observed = []

        def inspect():
            d = self.app.activeModalWidget()
            try:
                if isinstance(d, ui.StudyDialog):
                    observed.append((w.workspace.isVisible(), w.windowTitle()))
                    d.activateWindow()
                    self.app.processEvents()
                    QTest.keyClick(d.view, Qt.Key_F1)
                    self.app.processEvents()
                    guide = self.app.activeModalWidget()
                    if isinstance(guide, Guide):
                        observed.append(guide.text.toPlainText())
                        guide.reject()
            finally:
                if d:
                    d.reject()

        timer = QTimer(singleShot=True)
        timer.timeout.connect(inspect)
        timer.start(10)
        QTest.keyClick(w.viewer, Qt.Key_A, Qt.ShiftModifier)
        timer.stop()
        self.assertEqual(len(observed), 2, self.errors)
        self.assertEqual(observed[0], (False, "독립 판독 · VisualReflex Studio"))
        self.assertIn("원본 독립 판독과 조정", observed[1])
        self.assertTrue(w.workspace.isVisible())
        self.assertIn(self.p.name, w.windowTitle())

    def test_blind_event_confirm_cancel_no_undo_leak_and_agreement(self):
        book = LabelBook(self.p)
        value = Label("이전 사건", "숨길 이름", self.protocol["target"], 2, 6, notes="숨길 메모",
                      criterion=self.protocol["risk_rule"], basis="이전 판단 사유")
        r = book.save(self.a, value, "작성자")
        r = book.transition(r.id, r.rev, "submitted", "작성자")
        r = book.transition(r.id, r.rev, "approved", "검수자")
        c = self.prepare(label=r.id, revision=r.rev)
        study.suggest(self.p, c["id"], "제안자", dict(ANSWER, reason="숨길 초안", first_seen=4))
        d = self.dialog()
        text = d.brief.toPlainText()
        for token in ("사전 규약", "자료-01", "f" * 64, "보호 영역 진입"):
            self.assertIn(token, text)
        for token in ("이전 사건", "숨길 이름", "숨길 메모", "이전 판단 사유", "숨길 초안", r.id, "답을 암시하는 이름"):
            self.assertNotIn(token, text + d.catalog.currentText())
        self.assertFalse(d.numbers["first_seen"][0].text())
        self.fill(d)
        d.confirm.click()
        self.assertFalse(d.submit.isEnabled())
        d.confirm.click()
        self.click(d.submit.click, yes=False)
        self.assertEqual(study.cases(self.p)[0]["readings"], [])
        self.click(d.submit.click)
        self.wait(lambda: d.ready)
        self.assertEqual(d.case["status"], "single")
        d.actor.undo()
        d.reason.undo()
        self.assertFalse(d.reason.toPlainText() or d.actor.text() or d.results.toPlainText())
        self.assertFalse(d.confirm.isChecked() or d.tabs.isTabEnabled(2))
        self.assertFalse(d.case["readings"] or d.case["decision"])
        self.assertFalse(d.findChildren(QMessageBox))
        self.fill(d, "다른 사람", "미상 유지")
        self.click(d.submit.click)
        self.wait(lambda: d.ready)
        self.assertEqual(d.case["status"], "agreed")
        self.assertFalse(d.tabs.isTabEnabled(1) or d.submit.isEnabled())
        self.assertIn("첫 관측 사유", d.results.toPlainText())
        self.assertEqual(book.get(r.id).rev, r.rev)

    def test_case_switch_cancel_then_reset_and_old_result_hidden(self):
        self.prepare()
        other = self.prepare(start=6, stop=9)
        for actor in ("이전 1", "이전 2"):
            study.record_reading(self.p, other["id"], actor, dict(ANSWER, outcome="clear",
                                 risk="safe", reason="앞선 판독 결과"))
        d = self.dialog()
        self.fill(d, outcome="clear")
        self.click(lambda: d.catalog.setCurrentIndex(1), yes=False)
        self.assertEqual(d.catalog.currentIndex(), 0)
        self.assertEqual(d.actor.text(), "첫 판독자")
        self.click(lambda: d.catalog.setCurrentIndex(1))
        self.wait(lambda: d.ready)
        self.assertIn("앞선 판독 결과", d.results.toPlainText())
        self.assertFalse(d.actor.text() or d.confirm.isChecked() or d.submit.isEnabled())
        d.catalog.setCurrentIndex(0)
        self.wait(lambda: d.ready)
        self.assertEqual(d.cursor, 2)
        self.assertFalse(d.results.toPlainText())
        self.assertEqual(d.choices["outcome"].currentData(), "unknown")

    def test_disputed_requires_new_actor_and_reason(self):
        c = self.prepare()
        study.record_reading(self.p, c["id"], "기존 사람", dict(ANSWER, reason="단서 부족"))
        d = self.dialog()
        self.fill(d, outcome="clear", risk="safe", passage="far")
        self.click(d.submit.click)
        self.wait(lambda: d.ready)
        self.assertEqual(d.case["status"], "disputed")
        self.assertIn("서로 다른 판단", d.results.toPlainText())
        self.assertIn("판단 불가 ↔ 비접촉", d.results.toPlainText())
        self.assertEqual(d.choices["outcome"].currentData(), "unknown")
        self.fill(d, "기존 사람", "")
        d.submit.click()
        self.assertIn("사유", self.errors.pop())
        d.reason.setPlainText("판독 설명")
        self.click(d.submit.click)
        self.assertIn("독립 판독", self.errors.pop())
        self.fill(d, "조정자", "궤적을 대조함", outcome="clear", risk="safe", passage="far")
        self.click(d.submit.click)
        self.wait(lambda: d.ready)
        self.assertEqual(d.case["status"], "adjudicated")
        self.assertIn("궤적을 대조함", d.results.toPlainText())
        self.assertFalse(d.submit.isEnabled())

    def test_concurrent_change_discard_cancel_and_stale(self):
        self.prepare()
        d = self.dialog()
        self.fill(d)
        self.click(d.reload.click, yes=False)
        self.assertTrue(d.confirm.isChecked())
        study.register_source(self.p, self.a, "관리", dict(self.source, camera="B"), previous=self.row["id"])
        self.click(d.submit.click)
        self.assertIn("바뀌", self.errors.pop())
        self.click(d.reload.click)
        self.wait(lambda: d.ready)
        self.assertEqual(d.case["status"], "stale")
        self.assertFalse(d.tabs.isTabEnabled(1) or d.submit.isEnabled())
        self.assertEqual(study.cases(self.p)[0]["readings"], [])

    def test_exact_sensor_bounds_and_disallowed_ordinary_result(self):
        epoch = 2**60 + 1
        info, idx = self.p.asset(self.a), self.p.index(self.a)
        clock = dict(version=1, source_sha256=info["sha256"], stream=idx.meta["stream"],
                     time_base=str(idx.timeline.base), clock_id="A07", reference="exposure_start",
                     rows=[[i, t.pts, "measured", epoch + i * 10, epoch + i * 10 + 7, "모의"]
                           for i, t in enumerate(idx.timeline.stamps)])
        clock["sha256"] = digest(clock)
        validate_capture(info, idx, clock)
        self.p.save_work(self.a, "capture", clock)
        self.prepare()
        d = self.dialog()
        bounds = [epoch + 21, epoch + 25]
        for actor in ("첫 사람", "둘째 사람"):
            self.fill(d, actor, "모의 측정 대조", outcome="hit", risk="danger", anchor_kind="contact")
            for k in ("anchor", "contact"):
                for field in d.numbers[k]:
                    field.setText("3")
            for field, bound in zip(d.numbers["anchor_ns"], bounds):
                self.assertTrue(field.isEnabled())
                field.setText(str(bound))
            self.click(d.submit.click)
            self.wait(lambda: d.ready)
        case = study.cases(self.p)[0]
        self.assertEqual(case["status"], "conflict")
        self.assertEqual(case["readings"][0]["answer"]["anchor_ns"], bounds)
        self.assertIn("보류", d.results.toPlainText())
        self.assertIn(f"[{bounds[0]}, {bounds[1]}) ns", d.results.toPlainText())

    def test_replaced_video_and_late_frame_cannot_be_read_as_current(self):
        self.prepare()
        d = self.dialog()
        self.fill(d)
        token = d.token
        self.p.path(self.a).touch()
        d.seek(3)
        d._decoded(token, 2, sample(2))
        self.wait(lambda: not d.stage.isEnabled())
        self.assertIsNone(d.view._rgb)
        self.assertFalse(d.submit.isEnabled())
