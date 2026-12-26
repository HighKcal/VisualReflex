"""Run the Studio fitness checks with only local synthetic projects."""
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog

from test_releases import Workspace
from test_studio import StudioCase
from visualreflex.dataset import plan
from visualreflex.exchange import event_rows, write_events
from visualreflex.labels import LabelBook
from visualreflex.releases import _inputs, _selection, freeze, versions
from visualreflex.ui.datasets import DatasetDialog
from visualreflex.ui.exposure import ReferenceDialog
from visualreflex.ui.fitness import FitnessDialog


class FitnessStudioTests(StudioCase, Workspace):
    def setUp(self):
        super().setUp()
        self.book = LabelBook(self.p)

    def open_dataset(self, action):
        self.modal(lambda: self.key(Qt.Key_B), DatasetDialog, action)

    def open_report(self, panel):
        QTest.mouseClick(panel.fitness, Qt.LeftButton)
        self.app.processEvents()
        report = self.app.activeModalWidget()
        self.assertIsInstance(report, FitnessDialog, self.errors)
        return report

    def test_applied_preview_honors_manual_assignment_and_supports_small_window(self):
        a = self.original(0)
        self.approved(a, "모의 사건")

        def inspect(workbench):
            panel = workbench.splits
            self.assertFalse(workbench.versions.fitness.isEnabled())
            workbench.tabs.setCurrentWidget(panel)
            workbench.resize(784, 492)
            self.app.processEvents()
            self.assertEqual(panel.fitness.visibleRegion().boundingRect().size(), panel.fitness.size())
            panel.seed.setText("87")
            self.assertFalse(panel.fitness.isEnabled())
            panel.recalc.click()
            panel.choice.setCurrentIndex(panel.choice.findData("test"))
            panel.move.click()
            stamp = panel.current.stamp
            report = self.open_report(panel)
            try:
                self.assertIsNone(report.report["version"])
                self.assertEqual(report.report["stamp"], stamp)
                self.assertEqual(report.report["counts"]["test"]["assets"], 1)
                self.assertEqual(report.report["counts"]["train"]["assets"], 0)
                self.assertTrue(report.report["catalog"]["eligible"])
                self.assertIn("조건 충족", report.catalog_status.text())
                self.assertFalse(report.report["questions"]["early"]["meets_checks"])
                self.assertIn("event_cut", report.question_details.toPlainText())
                self.check_guide(report, "FITNESS.md")
                report.resize(784, 492)
                self.app.processEvents()
                self.assertEqual(report.close_button.visibleRegion().boundingRect().size(), report.close_button.size())
                report.questions.setFocus()
                QTest.keyClick(report.questions, Qt.Key_Up)
                self.assertEqual(report.questions.currentRow(), 0)
                self.assertIn("보류 사유가 없습니다", report.question_details.toPlainText())
                report.tabs.setCurrentIndex(1)
                self.app.processEvents()
                self.assertEqual(report.counts.horizontalScrollBar().maximum(), 0)
                self.assertEqual(report.counts.item(0, 3).text(), "1")
                report.tabs.setCurrentIndex(2)
                self.assertIn("simulation", report.findings.toPlainText())
                self.assertIn(a, report.findings.toPlainText())
                report.tabs.setCurrentIndex(3)
                self.assertIn("통계적 충분성", report.catalog.toPlainText())
                self.assertIn("vr dataset fitness --help", report.catalog.toPlainText())
            finally:
                QTest.keyClick(report, Qt.Key_Escape)
            self.assertIs(self.app.activeModalWidget(), workbench)
            self.assertEqual(panel.current.stamp, stamp)
            self.assertEqual(versions(self.p), [])

        self.open_dataset(inspect)

    def test_frozen_counts_are_preserved_when_current_export_is_blocked(self):
        a = self.original(0)
        self.approved(a, "초기 모의 사건")
        first = freeze(self.p, "첫 판본", plan(self.p))
        b = self.original(1)
        self.approved(b, "후속 모의 사건")
        second = freeze(self.p, "둘째 판본", plan(self.p))
        self.p.update(a, rights="pending")
        before = self.p.catalog_stamp()

        def inspect(workbench):
            panel = workbench.versions
            workbench.tabs.setCurrentWidget(panel)
            panel.refresh(first)
            self.assertFalse(panel.export.isEnabled())
            self.assertTrue(panel.fitness.isEnabled())
            report = self.open_report(panel)
            try:
                self.assertEqual(report.report["version"], first)
                self.assertIn("첫 판본", report.scope.text())
                self.assertNotIn("둘째 판본", report.scope.text())
                self.assertEqual(sum(c["assets"] for c in report.report["counts"].values()), 1)
                self.assertIn("보류", report.catalog_status.text())
                self.assertIn("고정 이후 사용권", report.catalog.toPlainText())
                self.assertIn(first, report.catalog.toPlainText())
                self.assertFalse(report.report["questions"]["visual"]["meets_checks"])
            finally:
                report.close()
            self.assertEqual(panel.key(), first)
            self.assertFalse(panel.export.isEnabled())
            self.assertEqual([v["id"] for v in versions(self.p)], [second, first])

        self.open_dataset(inspect)
        self.assertEqual(self.p.catalog_stamp(), before)

    def test_pending_and_changed_external_comparison_block_the_preview_report(self):
        a = self.original(0)
        self.approved(a, "대조할 모의 사건")
        prior = self.root / "기존 사건표.csv"
        with self.p.db() as db:
            value = dict(format="visualreflex.local/2", id="b" * 32, **_inputs(db), **_selection(plan(self.p)))
        write_events(prior, [dict(event_rows(value)[0], split="test")])

        def attach(dialog):
            with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(prior)], "")):
                dialog.add.click()
            dialog.keep.click()

        def inspect(workbench):
            panel = workbench.splits
            workbench.tabs.setCurrentWidget(panel)
            self.modal(panel.cross.click, ReferenceDialog, attach)
            report = self.open_report(panel)
            try:
                self.assertIn("배정 차이", report.catalog.toPlainText())
                self.assertFalse(report.report["catalog"]["eligible"])
                self.assertEqual(report.report["counts"]["train"]["assets"], 1)
            finally:
                report.close()
            self.modal(panel.cross.click, ReferenceDialog, lambda dialog: dialog.apply.click())
            self.assertTrue(panel.freeze.isEnabled())
            self.assertFalse(panel.current.issues)
            prior.write_bytes(prior.read_bytes() + b"\n")
            report = self.open_report(panel)
            try:
                self.assertFalse(report.report["catalog"]["eligible"])
                self.assertEqual(report.report["counts"]["test"]["assets"], 1)
                self.assertIn("대조 파일이 변경되거나 사라졌습니다.", report.catalog.toPlainText())
            finally:
                report.close()
            self.assertFalse(panel.current.issues)
            self.assertEqual(panel.current.assignment[a], "test")

        self.open_dataset(inspect)

    def test_detects_a_catalog_change_before_using_a_preview(self):
        a = self.original(0)
        self.approved(a, "갱신할 모의 사건")

        def inspect(workbench):
            panel = workbench.splits
            workbench.tabs.setCurrentWidget(panel)
            self.p.update(a, rights="pending")
            panel.fitness.click()
            self.assertIs(self.app.activeModalWidget(), workbench)
            self.assertIn("새로 고침", self.errors.pop())
            workbench.refresh.click()
            report = self.open_report(panel)
            try:
                self.assertFalse(report.report["catalog"]["eligible"])
                self.assertEqual(sum(c["assets"] for c in report.report["counts"].values()), 0)
            finally:
                report.close()

        self.open_dataset(inspect)
