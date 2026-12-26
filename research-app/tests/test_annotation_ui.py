"""Review and point/box editing through real Qt controls and a temporary project."""
from dataclasses import replace
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QPointF, QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from support import movie, sample, without_pts
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.labels import Label, LabelBook, Observation
from visualreflex.motion import Box
from visualreflex.project import Project
from visualreflex.render import render
from visualreflex.trace import Trace
from visualreflex.ui import annotation, jobs, library, window
from visualreflex.ui.annotation_track import CoordinateDialog, between
from visualreflex.ui.theme import apply_theme


def select(combo, value):
    i = combo.findData(value)
    if i < 0:
        raise AssertionError(value)
    combo.setCurrentIndex(i)


class AnnotationTests(unittest.TestCase):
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
        self.p = Project.create(self.root / "두 시점.vrstudio")
        self.a = self.source(0)
        self.book = LabelBook(self.p)
        self.errors = []
        self.enterContext(patch.object(annotation, "error", lambda _, e: self.errors.append(str(e))))
        self.enterContext(patch.object(jobs, "error", lambda _, e: self.errors.append(str(e))))
        self.enterContext(patch.object(sys, "excepthook",
                                       lambda kind, exc, tb: self.errors.append(repr(exc))))
        self.addCleanup(self.assertEqual, self.errors, [])

    def source(self, variant, count=9):
        path = self.root / f"시점-{variant}.mov"
        movie(path, count=count, variant=variant, start=900)
        a = self.p.import_video(path)
        self.p.update(a, origin="simulation")
        return a

    def dialog(self, asset=None, *, key=None, start=0, stop=9, i=0):
        d = annotation.AnnotationDialog(self.p, asset or self.a, start, stop, i, annotation=key)
        self.addCleanup(self.finish, d)
        d.show()
        d.activateWindow()
        self.until(lambda: d.rgb is not None)
        return d

    def finish(self, d):
        # Do not let a failed assertion open a confirmation modal in cleanup.
        with patch.object(d, "_confirm", return_value=True):
            if d.isVisible() or d.worker.isRunning():
                d.reject()
        self.assertFalse(d.worker.isRunning())
        d.deleteLater()
        self.app.processEvents()

    def until(self, predicate):
        limit = monotonic() + 4
        while not predicate():
            self.assertLess(monotonic(), limit, self.errors)
            loop = QEventLoop()
            QTimer.singleShot(4, loop.quit)
            loop.exec()

    def test_compact_window_and_hidden_dialog_teardown(self):
        d = self.dialog()
        for size in ((784, 552), (945, 505), (1280, 740)):
            d.resize(*size)
            for i in range(d.tabs.count()):
                d.tabs.setCurrentIndex(i)
                self.app.processEvents()
                self.assertEqual(d.size().toTuple(), size)
                for w in (d.new, d.reset, d.save, d.close_btn, d.detail, d.ordinal, d.i_btn, d.o_btn):
                    self.assertTrue(d.rect().contains(w.rect().translated(w.mapTo(d, w.rect().topLeft()))))
        extra = annotation.AnnotationDialog(self.p, self.a, 0, 9, 1, d)
        extra.show()
        self.until(lambda: extra.rgb is not None)
        extra.hide()
        stopped = []
        extra.worker.finished.connect(lambda: stopped.append(True), Qt.DirectConnection)
        extra.deleteLater()
        QCoreApplication.sendPostedEvents(extra, QEvent.DeferredDelete)
        self.assertEqual(stopped, [True])

    def modal(self, trigger, action):
        seen, failures = [], []

        def answer():
            w = self.app.activeModalWidget()
            seen.append(w)
            try:
                action(w)
            except Exception as exc:
                failures.append(exc)
            finally:
                if w and w.isVisible():
                    w.reject()

        timer = QTimer(singleShot=True)
        timer.timeout.connect(answer)
        timer.start(5)
        trigger()
        timer.stop()
        if failures:
            raise failures[0]
        self.assertEqual(len(seen), 1)

    def confirm(self, trigger, text):
        def choose(box):
            self.assertIsInstance(box, QMessageBox)
            next(b for b in box.buttons() if b.text() == text).click()

        self.modal(trigger, choose)

    @staticmethod
    def fill(d):
        d.event_id.setEditText("E17")
        d.subject.setText("공 B1")
        d.target.setText("모의 판 P1-v1")
        d.actor.setText("작업자")
        d.basis.setPlainText("깊이 정보가 없어 판정 보류")

    def approved(self):
        value = Label("E17", "공", "판", 0, 9, direction="left", movement="right",
                      basis="시점 밖 접촉 미확인", track={0: Observation(point=(20, 43))})
        r = self.book.save(self.a, value, "작성자")
        r = self.book.transition(r.id, r.rev, "submitted", "작성자")
        return self.book.transition(r.id, r.rev, "approved", "검수자")

    def test_ancestor_estimates_are_visible_beside_derived_pts(self):
        original = self.p.import_video(without_pts(self.root / "raw.h264"))
        child = render(self.p, original, "격자", Recipe(0, 6, fps="30"))
        d = self.dialog(child, stop=6, i=3)
        self.assertIn("상위 시각 추정", d.pts.text())
        self.assertIn("PTS 3", d.pts.text())
        self.assertTrue(Trace(d.index, d.info, {}, 0, 6).uncertain(3))

    def test_observation_inspection_uses_current_track_and_links_back(self):
        d = self.dialog(i=3)
        d.tabs.setCurrentWidget(d.track)
        self.assertFalse(d.track.analyze.isEnabled())
        d.track.load({0: Observation(point=(10, 10), box=(8, 8, 6, 6)),
                      1: Observation(point=(10, 15), box=(8, 8, 8, 7)),
                      3: Observation("partial", box=(8, 8, 6, 6))})
        d._changed()
        prior = d._label().to_dict()

        def inspect(t):
            self.assertIsInstance(t, annotation.TraceDialog)
            self.assertEqual((t.plot.i, t.model.rowCount(), t.model.columnCount()), (3, 9, 11))
            self.assertEqual(t.model.data(t.model.index(0, 3)), "10.500")
            self.assertEqual(t.model.data(t.model.index(2, 3)), "—")
            self.assertEqual(set(t.plot.values), {0, 1, 3})
            for size in ((784, 456), (1056, 640)):
                t.resize(*size)
                self.app.processEvents()
                self.assertEqual(t.size().toTuple(), size)
                self.assertTrue(t.grab().width())
                self.assertGreater(t.table.viewport().height(), 32)
            select(t.kind, "point")
            self.assertEqual(t.model.columnCount(), 7)
            self.assertEqual(t.plot.i, 3)
            t._column(6)
            self.assertEqual(set(t.plot.values), {1})
            self.assertGreater(t.plot.values[1], 0)
            target = QPointF(t.plot._x(6), 32).toPoint()
            QTest.mouseClick(t.plot, Qt.LeftButton, pos=target)
            self.assertEqual(t.plot.i, 6)
            t.go.click()

        self.modal(d.track.analyze.click, inspect)
        self.until(lambda: d.rgb is not None and d.position == 6)
        self.assertEqual(d._label().to_dict(), prior)
        self.assertEqual(self.book.latest(self.a), [])

    def test_unworked_is_not_unknown_or_safe_and_multiple_targets(self):
        d = self.dialog(start=1, stop=8, i=2)
        self.assertEqual(d.state.text(), "미작업")
        self.assertFalse(d.save.isEnabled())
        self.assertEqual(self.book.latest(), [])
        self.assertEqual((d.a.value(), d.b.value(), d.ordinal.value()), (2, 8, 3))
        d.event_id.setEditText("E17")
        d.save.click()
        self.assertIn("물체", self.errors.pop())
        self.assertEqual(self.book.latest(), [])
        self.fill(d)
        d.save.click()
        first = d.revision
        self.assertEqual((first.state, first.label.risk, first.label.outcome), ("draft", "unknown", "unknown"))
        d.new.click()
        self.assertEqual(d.event_id.currentText(), "")
        d.event_id.setCurrentIndex(d.event_id.findText("E17"))
        d.subject.setText("공 B1")
        d.target.setText("다른 판 P2-v1")
        d.save.click()
        self.assertEqual(len(self.book.latest(self.a)), 2)
        self.assertEqual(self.book.events(), ["E17"])
        d.catalog.activated.emit(d.catalog.findData(first.id))
        self.assertEqual(d.target.text(), "모의 판 P1-v1")
        self.assertEqual(d.revision, first)
        d.close()
        side = self.dialog(self.source(1))
        side.event_id.setCurrentIndex(side.event_id.findText("E17"))
        self.assertEqual(side.event_id.currentText(), "E17")
        self.assertIsNone(side.revision)
        self.assertEqual(side.subject.text(), "")

    def test_complete_event_roundtrip_and_separate_reference(self):
        other = self.source(1)
        self.p.update(other, role="reference")
        d = self.dialog(start=1, stop=8, i=2)
        self.fill(d)
        d.mark_seen.click()
        d.notes.setPlainText("보호 대상의 앞면\n장 번호는 화면 기준")
        choices = dict(outcome="hit", risk="danger", direction="left", movement="right",
                       approach="approach", intervention="none", coverage="full", evidence="reference")
        for key, value in choices.items():
            select(d.choices[key], value)
        self.assertEqual(d.reference.findData(self.a), -1)
        select(d.reference, other)
        d.contact.setChecked(True)
        d.lo.setValue(5)
        d.hi.setValue(6)
        d.region.setText("앞면 우측 ±1 cm")
        d.basis.setPlainText("모의 판의 접촉 표시")
        d.criterion.setText("모의 기준 A")
        d.track.draw(point=(22, 43))
        d.save.click()
        expected = Label("E17", "공 B1", "모의 판 P1-v1", 1, 8, **choices, reference=other,
                         first_seen=2, contact=(4, 6), contact_region="앞면 우측 ±1 cm",
                         criterion="모의 기준 A", basis="모의 판의 접촉 표시",
                         notes="보호 대상의 앞면\n장 번호는 화면 기준", track={2: Observation(point=(22, 43))})
        key = d.revision.id
        self.assertEqual(self.book.get(key).label, expected)
        d.reject()
        reopened = self.dialog(key=key, i=5)
        self.assertEqual(reopened._label(), expected)
        self.assertFalse(reopened._dirty())
        self.assertIn("접촉", reopened.moment.text())
        select(reopened.choices["evidence"], "simulation")
        reopened.reason.setText("모의 출처")
        reopened.actor.setText("주석자")
        reopened.save.click()
        self.assertIsNone(reopened.revision.label.reference)
        reopened.history.actions["submitted"].click()
        self.assertEqual(reopened.revision.state, "submitted")

    def test_review_waits_for_decoded_frame_and_can_request_changes_while_offline(self):
        draft = self.book.save(self.a, Label("E", "공", "판", 0, 9, basis="미확인"), "작성자")
        d = self.dialog(key=draft.id)
        d.tabs.setCurrentWidget(d.history)
        actions = d.history.actions
        d.actor.setText("작성자")
        d.seek(2)
        self.assertFalse(actions["submitted"].isEnabled())
        d.transition("submitted")
        self.assertEqual(self.book.get(draft.id), draft)
        self.until(lambda: d.rgb is not None)
        actions["submitted"].click()
        self.assertEqual(d.revision.state, "submitted")
        d.actor.setText("검수자")
        self.p.path(self.a).rename(self.root / "offline.mov")
        d.seek(3)
        self.until(lambda: bool(self.errors))
        self.errors.clear()
        self.assertIsNone(d.rgb)
        self.assertFalse(actions["approved"].isEnabled())
        self.assertTrue(actions["returned"].isEnabled())
        d.transition("approved")
        self.assertEqual(self.book.get(draft.id).state, "submitted")
        d.reason.setText("영상 누락")
        actions["returned"].click()
        self.assertEqual(self.book.get(draft.id).state, "returned")

    def test_reference_disappearing_after_submission_blocks_approval_until_restored(self):
        b = self.source(1)
        self.p.update(b, role="reference", origin="recording")
        self.p.update(self.a, origin="recording")
        value = Label("E", "공", "판", 0, 9, risk="safe", outcome="clear", intervention="none",
                      coverage="full", basis="모의", criterion="모의", evidence="reference", reference=b)
        r = self.book.save(self.a, value, "작성")
        r = self.book.transition(r.id, r.rev, "submitted", "작성")
        d = self.dialog(key=r.id)
        d.actor.setText("검수")
        path = self.p.path(b)
        offline = path.rename(self.root / "offline.mov")
        d.history.actions["approved"].click()
        self.assertIn("보관본 누락", self.errors.pop())
        self.assertEqual(self.book.get(r.id), r)
        offline.rename(path)
        d.history.actions["approved"].click()
        self.assertEqual(self.book.get(r.id).state, "approved")

    def test_review_return_edit_approve_withdraw_and_history(self):
        d = self.dialog()
        self.fill(d)
        d.basis.clear()
        d.save.click()
        d.tabs.setCurrentWidget(d.history)
        buttons = d.history.actions
        buttons["submitted"].click()
        self.assertIn("근거", self.errors.pop())
        d.basis.setPlainText("접촉 시점 가림")
        self.assertFalse(buttons["submitted"].isEnabled())
        d.save.click()
        self.assertIn("사유", self.errors.pop())
        d.reason.setText("근거 추가")
        d.save.click()
        buttons["submitted"].click()
        self.assertEqual(d.revision.state, "submitted")
        buttons["approved"].click()
        self.assertIn("자체", self.errors.pop())
        d.actor.setText("검수자")
        d.reason.setText("대상 확인")
        buttons["returned"].click()
        self.assertEqual(d.revision.state, "returned")
        self.assertIn("대상 확인", d.feedback.text())
        d.actor.setText("작업자")
        d.target.setText("판 P2")
        d.reason.setText("대상 바로잡음")
        d.save.click()
        buttons["submitted"].click()
        d.actor.setText("검수자")
        buttons["approved"].click()
        r = d.revision
        self.assertEqual((r.rev, r.state, r.label.risk), (7, "approved", "unknown"))
        d.history.versions.setCurrentIndex(0)
        model = d.history.diff
        row = model.keys.index("target")
        self.assertEqual(model.data(model.index(row, 1)), "모의 판 P1-v1")
        self.assertEqual(model.data(model.index(row, 2)), "판 P2")
        self.assertIsNotNone(model.data(model.index(row, 0), Qt.ForegroundRole))
        d.reason.setText("중복 사건")
        buttons["withdrawn"].click()
        self.assertFalse(d.event_id.isEnabled() or d.mode_buttons["point"].isEnabled())
        self.assertEqual(self.book.get(r.id).state, "withdrawn")
        self.assertEqual(len(self.book.history(r.id)), 8)
        self.assertEqual(d.history.records[-1].reason, "중복 사건")

    def test_dirty_cancel_switch_save_on_close_and_conflict(self):
        d = self.dialog()
        self.fill(d)
        self.confirm(d.reject, "돌아가기")
        self.assertTrue(d.isVisible())
        self.assertEqual(self.book.latest(), [])
        self.confirm(d.new.click, "변경 버리기")
        self.assertFalse(d._dirty())
        self.fill(d)
        self.confirm(d.reject, "초안 저장")
        self.assertFalse(d.isVisible())
        self.assertFalse(d.worker.isRunning())
        first, = self.book.latest()
        d = self.dialog(key=first.id)
        d.actor.setText("다른 창")
        d.notes.setPlainText("같은 판본의 수정")
        d.reason.setText("비교")
        self.book.save(self.a, replace(first.label, notes="새 판본"), "창 1",
                       annotation=first.id, expected=1, reason="수정")
        d.save.click()
        self.assertIn("다른 작업", self.errors.pop())
        self.assertTrue(d._dirty())
        self.assertEqual(self.book.get(first.id).label.notes, "새 판본")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            d.reset.click()
        self.assertFalse(d._dirty())

    def test_pixel_selection_box_drag_numeric_edit_visibility_and_undo(self):
        d = self.dialog()
        self.fill(d)
        d.mode_buttons["point"].click()
        self.assertIs(d.tabs.currentWidget(), d.track)
        t = d.view._transform()
        p = t.map(QPointF(20.25, 43.25)).toPoint()
        QTest.mouseClick(d.view, Qt.LeftButton, pos=p)
        self.assertEqual(d.track.track[0].point, (20, 43))
        d.mode_buttons["box"].click()
        a = t.map(QPointF(12, 35)).toPoint()
        b = t.map(QPointF(29, 52)).toPoint()
        QTest.mousePress(d.view, Qt.LeftButton, pos=b)
        QTest.mouseMove(d.view, a)
        QTest.mouseRelease(d.view, Qt.LeftButton, pos=a)
        obs = d.track.track[0]
        self.assertEqual(obs.point, (20, 43))
        np.testing.assert_allclose(obs.box, (12, 35, 17, 17), atol=.6)

        def write(w):
            self.assertIsInstance(w, CoordinateDialog)
            select(w.visibility, "partial")
            for (_, fields), values in zip(w.inputs, [(159, 89), (12.125, 0, 148, 90)], strict=True):
                for field, value in zip(fields, values, strict=True):
                    field.setText(str(value))
            w.commit.click()
            self.assertIn("박스", w.message.text())
            w.inputs[1][1][2].setText("147.875")
            w.commit.click()

        self.modal(d.track.numeric.click, write)
        exact = Observation("partial", (159, 89), (12.125, 0, 147.875, 90))
        self.assertEqual(d.track.track[0], exact)
        d.track.remove.click()
        self.assertEqual(d.track.track, {})
        d.track.undo.click()
        self.until(lambda: d.rgb is not None)
        self.assertEqual(d.track.track, {0: exact})
        d.seek(1)
        self.until(lambda: d.rgb is not None)

        def hidden(w):
            w.commit.click()
            self.assertIn("지점", w.message.text())
            select(w.visibility, "occluded")
            w.commit.click()

        self.modal(d.track.numeric.click, hidden)
        self.assertEqual(d.track.track[1], Observation("occluded"))
        self.assertIsNone(d.view._box)
        self.assertIsNone(d.view._point)
        d.save.click()
        self.assertEqual(self.book.get(d.revision.id).label.track, {0: exact, 1: Observation("occluded")})

    def test_vfr_proposal_requires_review_and_respects_occlusion(self):
        d = self.dialog()
        self.fill(d)
        d.tabs.setCurrentWidget(d.track)
        d.track.draw(point=(20, 43), box=(11, 34, 18, 18))
        d.seek(2)
        self.until(lambda: d.rgb is not None)
        d.track.draw(point=(30, 43), box=(21, 34, 18, 18))
        d.seek(1)
        self.until(lambda: d.rgb is not None)
        d.track.linear.click()
        i, obs, score = d.track.pending
        self.assertEqual((i, score, obs.method), (1, None, "linear"))
        self.assertAlmostEqual(obs.point[0], 20 + 10 * 3003 / 7503)
        self.assertAlmostEqual(obs.box[0], 11 + 10 * 3003 / 7503)
        self.assertEqual(set(d.track.track), {0, 2})
        self.assertFalse(d.save.isEnabled())
        self.assertFalse(d.save_draft())
        self.assertEqual(self.book.latest(), [])
        self.confirm(d.reject, "돌아가기")
        d.hide_marks.click()
        self.assertFalse(d.track.adopt.isEnabled())
        d.hide_marks.click()
        self.assertTrue(d.track.adopt.isEnabled())
        d.seek(3)
        self.until(lambda: d.rgb is not None)
        self.assertFalse(d.track.adopt.isEnabled())
        d.track.jump.click()
        self.until(lambda: d.rgb is not None)
        d.track.adopt.click()
        self.assertIsNone(d.track.pending)
        self.assertEqual(d.track.track[1], obs)
        d.save.click()
        self.assertEqual(d.revision.label.track[1], obs)
        for visibility in ("partial", "occluded", "outside", "unknown"):
            anchors = {0: d.track.track[0], 1: Observation(visibility), 4: d.track.track[2]}
            with self.assertRaisesRegex(ValueError, "가림"):
                between(anchors, 2, d.timeline.times)

    def test_drawing_a_point_keeps_the_existing_interpolated_box_source(self):
        d = self.dialog()
        self.fill(d)
        d.tabs.setCurrentWidget(d.track)
        d.track.draw(box=(12, 35, 17, 17))
        d.seek(2)
        self.until(lambda: d.rgb is not None)
        d.track.draw(box=(14, 35, 17, 17))
        d.seek(1)
        self.until(lambda: d.rgb is not None)
        d.track.linear.click()
        d.track.adopt.click()
        original = d.track.track[1]

        d.mode_buttons["point"].click()
        point = d.view._transform().map(QPointF(21.5, 43.5)).toPoint()
        QTest.mouseClick(d.view, Qt.LeftButton, pos=point)
        self.assertEqual(d.track.track[1], replace(original, point=(21, 43)))
        self.assertIn("출처를 유지", d.track.note.text())
        d.save.click()
        saved = self.book.get(d.revision.id).label.track
        self.assertEqual(saved[1], replace(original, point=(21, 43)))
        trace = Trace(d.index, d.info, saved, 0, 3)
        self.assertEqual(trace.record(1, "box")["method"], "linear")

    def test_numeric_coordinates_keep_source_until_replaced_or_explicitly_corrected(self):
        d = self.dialog()
        self.fill(d)
        d.tabs.setCurrentWidget(d.track)
        original = Observation(point=(21, 43), box=(12.125, 35, 17, 17), method="template")
        d.track.record(original)

        def edit_x(w, kind, value):
            field = w.inputs[kind][1][0]
            field.selectAll()
            QTest.keyClicks(field, value)

        def partial(w):
            edit_x(w, 0, "24")
            self.assertEqual(w.method.currentData(), "template")
            w.commit.click()

        self.modal(d.track.numeric.click, partial)
        self.assertEqual(d.track.track[0], replace(original, point=(24, 43)))
        self.assertIn("출처를 유지", d.track.note.text())
        d.track.undo.click()
        self.until(lambda: d.rgb is not None)
        self.assertEqual(d.track.track[0], original)

        def full(w):
            edit_x(w, 0, "24")
            edit_x(w, 1, "13.125")
            self.assertEqual(w.method.currentData(), "manual")
            w.commit.click()

        self.modal(d.track.numeric.click, full)
        self.assertEqual(d.track.track[0], Observation(point=(24, 43), box=(13.125, 35, 17, 17)))
        d.track.undo.click()
        self.until(lambda: d.rgb is not None)

        def explicit(w):
            QTest.keyClick(w.method, Qt.Key_Home)
            self.assertEqual(w.method.currentData(), "manual")
            edit_x(w, 0, "24")
            self.assertEqual(w.method.currentData(), "manual")
            w.commit.click()

        self.modal(d.track.numeric.click, explicit)
        self.assertEqual(d.track.track[0], replace(original, point=(24, 43), method="manual"))

    def test_template_color_follow_and_discard(self):
        d = self.dialog()
        self.fill(d)
        d.tabs.setCurrentWidget(d.track)
        d.track.draw(box=(11, 34, 18, 18))
        d.track.template.click()
        self.until(lambda: d.rgb is not None)
        self.assertEqual(d.position, 1)
        self.assertEqual(d.track.pending[1].method, "template")
        self.assertGreater(d.track.pending[2], 0)
        self.assertNotIn(1, d.track.track)
        d.track.discard.click()
        self.assertNotIn(1, d.track.track)
        d.seek(0)
        self.until(lambda: d.rgb is not None)
        for n, name in ((1, "color"), (2, "template")):
            getattr(d.track, name).click()
            self.until(lambda: d.rgb is not None)
            self.assertEqual(d.track.pending[1].method, name)
            self.assertIsNotNone(d.view._target)
            self.assertIsNone(d.view._box)
            d.track.adopt.click()
            self.assertEqual(d.track.track[n].method, name)
            self.assertIsNotNone(d.view._box)
        d.track.draw(box=(70, 35, 20, 20))
        d.track.color.click()
        self.until(lambda: d.rgb is not None)
        self.assertIn("찾지 못", d.track.note.text())
        self.assertIsNone(d.track.pending)
        self.assertNotIn(3, d.track.track)
        d.save.click()
        self.assertEqual(d.revision.label.track[1].method, "color")

    def test_playback_range_keyboard_and_one_frame(self):
        d = self.dialog()
        d.view.setFocus()
        QTest.keyClick(d.view, Qt.Key_Right)
        self.until(lambda: d.rgb is not None)
        self.assertEqual(d.position, 1)
        QTest.keyClick(d.view, Qt.Key_I)
        d.strip.rangeChanged.emit(1, 4)
        self.assertEqual((d.a.value(), d.b.value()), (2, 4))
        QTest.keyClick(d.view, Qt.Key_Space)
        self.assertTrue(d.playing)
        self.until(lambda: not d.playing)
        self.assertEqual(d.position, 3)
        np.testing.assert_array_equal(d.rgb, sample(3))
        self.assertIn("PTS 9903", d.pts.text())
        self.fill(d)
        QTest.keyClick(d.view, Qt.Key_S, Qt.ControlModifier)
        self.assertEqual(d.revision.label.stop, 4)
        small = self.dialog(self.source(2, count=1), stop=1)
        self.assertFalse(small.prev.isEnabled() or small.next.isEnabled())
        small.play.click()
        self.until(lambda: not small.playing)
        self.assertEqual(small.ordinal.value(), 1)
        small.track.draw(point=(0, 0))
        small.mark_seen.click()
        self.assertEqual(small._label().first_seen, 0)

    def test_derived_mapping_needs_review_and_fresh_parent(self):
        original = self.approved()
        child = render(self.p, self.a, "좌우 반전", Recipe(0, 9, look=Look(mirror=True)))
        proposed, = self.book.latest(child)
        d = self.dialog(child, key=proposed.id)
        self.assertEqual(d.revision.state, "proposed")
        self.assertEqual(d.revision.parent, original.id)
        self.assertIn("상위", d.feedback.text())
        self.assertEqual(d.choices["direction"].currentData(), "right")
        self.assertEqual(d.choices["movement"].currentData(), "left")
        self.assertEqual(d.track.track[0], Observation(point=(139, 43), method="mapped"))
        d.actor.setText("작업자")
        d.notes.setPlainText("이미지 반전 확인")
        d.reason.setText("다른 장 확인")
        d.save.click()
        child_revision = d.revision
        d.reject()
        new = self.book.save(self.a, replace(original.label, notes="원본 판본 갱신"),
                             "원본 작업자", annotation=original.id, expected=original.rev, reason="보완")
        d = self.dialog(child, key=child_revision.id)
        self.assertTrue(d.revision.stale)
        self.assertFalse(d.history.actions["submitted"].isEnabled())
        self.assertTrue(d.save.isEnabled())
        d.actor.setText("파생 검수")
        d.history.actions["refresh"].click()
        self.assertIn("상위", self.errors.pop())
        new = self.book.transition(new.id, new.rev, "submitted", "원본 작업자")
        new = self.book.transition(new.id, new.rev, "approved", "원본 검수자")
        d.history.actions["refresh"].click()
        self.assertFalse(d.revision.stale)
        self.assertEqual(d.revision.parent_rev, new.rev)
        self.assertEqual(d.revision.state, "proposed")
        self.assertEqual(d.notes.toPlainText(), "원본 판본 갱신")
        self.assertEqual(d.history.records[1], child_revision)

    def test_composite_and_grandchild_keep_physical_fields_locked(self):
        self.approved()
        boxes = {i: Box(11 + i, 34, 18, 18) for i in (0, 8)}
        moved = {i: Box(41 + i, 34, 18, 18) for i in (0, 8)}
        child = render(self.p, self.a, "경로 변경", Recipe(0, 9, motion=Motion("move", boxes, moved)))
        second = render(self.p, child, "합성 후손", Recipe(0, 9, Look(mirror=True)))
        for asset in (child, second):
            d = self.dialog(asset)
            self.assertTrue(d.synthetic)
            for name in ("outcome", "risk"):
                self.assertEqual(d.choices[name].currentData(), "unknown")
                self.assertFalse(d.choices[name].isEnabled())
            self.assertFalse(d.contact.isEnabled())
            self.assertFalse(d.region.isEnabled())
            self.assertTrue(d.mode_buttons["point"].isEnabled())
            d.reject()
        proposal, = self.book.latest(child)
        d = self.dialog(child, key=proposal.id)
        self.assertEqual(d.track.track, {})
        self.assertIn("합성", d.feedback.toolTip())
        self.assertEqual(d.revision.state, "proposed")

    def test_range_errors_keep_all_unsaved_observations(self):
        d = self.dialog()
        self.fill(d)
        d.track.draw(point=(20, 43))
        d.first_seen.setValue(2)
        d.save.click()
        self.assertIn("첫 가시", self.errors.pop())
        d.first_seen.setValue(0)
        d.strip.rangeChanged.emit(1, 3)
        d.save.click()
        self.assertIn("구간", self.errors.pop())
        self.assertEqual(d.track.track[0].point, (20, 43))
        d.i_btn.click()
        d.save.click()
        self.assertEqual(d.revision.label.start, 0)
        self.assertEqual(d.revision.label.stop, 3)
        self.assertEqual(d.revision.label.track, {0: Observation(point=(20, 43))})

    def test_studio_keyboard_open_and_resume_exact_saved_revision(self):
        def settings():
            return QSettings(str(self.root / "test.ini"), QSettings.IniFormat)

        self.enterContext(patch.object(library, "QSettings", settings))
        self.enterContext(patch.object(window, "error", lambda parent, msg: self.errors.append(str(msg))))
        studio = window.Studio()
        self.addCleanup(studio.deleteLater)
        self.addCleanup(studio.close)
        studio.show()
        studio.activateWindow()
        studio.set_project(self.p)
        v = studio.viewer
        self.until(lambda: v.rgb is not None)
        v.change_range(1, 5)
        v.seek(3)
        self.until(lambda: v.position == 3)
        v.setFocus()

        def write(d):
            self.assertIsInstance(d, annotation.AnnotationDialog)
            self.until(lambda: d.rgb is not None)
            self.assertEqual((d.a.value(), d.b.value(), d.ordinal.value()), (2, 5, 4))
            self.fill(d)
            d.save.click()
            self.assertIsNotNone(d.revision)
            d.close()

        self.modal(lambda: QTest.keyClick(v, Qt.Key_A), write)
        saved, = self.book.latest(self.a)
        self.assertEqual((saved.label.start, saved.label.stop), (1, 5))

        def inspect(d):
            self.until(lambda: d.rgb is not None)
            self.assertEqual(d.revision, saved)
            self.assertEqual(d._label(), saved.label)
            d.close()

        self.modal(lambda: studio.annotate(annotation=saved.id), inspect)
        self.assertEqual(v.position, 3)

    def test_hidden_marks_do_not_replace_pixel_data_and_scrubbing_cancels_tracking(self):
        d = self.dialog()
        d.tabs.setCurrentWidget(d.track)
        d.track.draw(box=(11, 34, 18, 18))
        self.assertIsNotNone(d.view._box)
        d.hide_marks.click()
        self.assertIsNone(d.view._box)
        np.testing.assert_array_equal(d.rgb, sample(0))
        d.hide_marks.click()
        d.track.color.click()
        d.seek(5)
        self.until(lambda: d.rgb is not None)
        self.assertEqual(d.position, 5)
        self.assertIsNone(d.track.pending)
        self.assertEqual(set(d.track.track), {0})

    def test_ctrl_s_in_number_field_commits_visible_text_without_blur(self):
        d = self.dialog(self.source(1, count=24), stop=24)
        self.fill(d)
        d.a.setFocus()
        d.a.selectAll()
        QTest.keyClicks(d.a, "13")
        QTest.keyClick(d.a, Qt.Key_S, Qt.ControlModifier)
        self.assertEqual(d.revision.label.start, 12)
        d.reason.setText("관측 끝 수정")
        d.b.setFocus()
        d.b.selectAll()
        QTest.keyClicks(d.b, "17")
        self.assertTrue(d.save.isEnabled())
        QTest.keyClick(d.b, Qt.Key_S, Qt.ControlModifier)
        self.assertEqual((d.revision.rev, d.revision.label.stop), (2, 17))

    def test_distinct_event_prefix_is_not_autocompleted_at_save(self):
        self.book.save(self.a, Label("E1700", "공", "표적", 0, 4), "작성")
        d = self.dialog()
        self.fill(d)
        d.event_id.clearEditText()
        d.event_id.setFocus()
        QTest.keyClicks(d.event_id, "E17")
        QTest.keyClick(d.event_id, Qt.Key_S, Qt.ControlModifier)
        self.assertEqual(d.revision.label.event, "E17")
        self.assertEqual(self.book.events(), ["E17", "E1700"])
