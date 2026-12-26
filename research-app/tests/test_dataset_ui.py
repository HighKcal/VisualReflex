"""From Studio's real controls through research projection and private restore."""
import json
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from test_releases import Workspace
from test_studio import StudioCase
from visualreflex.dataset import Policy, plan
from visualreflex.exchange import export_research
from visualreflex.frames import extract
from visualreflex.labels import LabelBook
from visualreflex.project import Project
from visualreflex.releases import freeze, versions, snapshot
from visualreflex.ui import annotation, datasets
from visualreflex.ui.annotation import AnnotationDialog
from visualreflex.ui.catalog import OrganizeDialog
from visualreflex.ui.datasets import CocoSource, DatasetDialog
from visualreflex.ui.duplicates import DuplicateDialog
from visualreflex.ui.distribution import DistributionDialog
from visualreflex.ui.exposure import ReferenceDialog
from visualreflex.ui.inspector import Inspector


class DatasetStudioTests(StudioCase, Workspace):
    def setUp(self):
        super().setUp()
        self.book = LabelBook(self.p)
        for module in (annotation, datasets):
            self.enterContext(patch.object(module, "error", lambda _, e: self.errors.append(str(e))))

    def open_catalog(self, action, *, shortcut=False):
        trigger = (lambda: self.key(Qt.Key_B)) if shortcut else self.w.dataset_btn.click
        self.modal(trigger, DatasetDialog, action)

    def test_dataset_help_follows_active_task(self):
        def check(d):
            self.check_guide(d, "CATALOG.md")
            d.tabs.setCurrentWidget(d.splits)
            self.check_guide(d, "SPLIT.md")
            d.tabs.setCurrentWidget(d.versions)
            self.check_guide(d, "DATASETS.md", "4. 고정하고 복원하기")

        self.open_catalog(check)

    def test_external_footprint_counts_unmarked_exposed_assets(self):
        from visualreflex.footprint import save

        self.original(0)
        key = freeze(self.p, "연속", plan(self.p, Policy(task="stream")))
        ref = self.root / "previous.vrref"
        save(self.p, key, ref)
        self.w.set_project(self.p)
        self.ready()

        def attach(r):
            with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(ref)], "")) as dialog:
                r.add.click()
            self.assertIn("*.vrref", dialog.call_args.args[-1])
            self.assertEqual(r.report.matched, 1)
            self.assertIn("노출 영상 1편", r.listing.item(0).text())
            self.assertFalse(r.report.blocked)
            r.keep.click()

        def compare(d):
            d.tabs.setCurrentWidget(d.splits)
            self.modal(d.splits.cross.click, ReferenceDialog, attach)
            self.assertEqual(d.references[0].release, key)

        self.open_catalog(compare)

    def test_keep_external_assignment_until_freeze_and_remove_explicitly(self):
        from visualreflex.exchange import event_rows, write_events
        a = self.original(0)
        self.approved(a, "수입 자료")
        prior = self.root / "사건표.csv"
        from visualreflex.releases import _inputs, _selection
        with self.p.db() as db:
            data = dict(format="visualreflex.local/2", id="b"*32, **_inputs(db), **_selection(plan(self.p)))
        write_events(prior, [dict(event_rows(data)[0], split="test")])
        self.w.set_project(self.p)
        self.ready()

        def attach(r):
            self.check_guide(r, "SPLIT.md", "다른 프로젝트의 기존 분할 대조")
            with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(prior)], "")):
                r.add.click()
            self.assertEqual(r.report.matched, 1)
            self.assertTrue(r.apply.isEnabled())
            r.keep.click()

        def detach(r):
            r.remove.click()
            self.assertFalse(r.references)
            r.keep.click()

        def compare(d):
            panel = d.splits
            d.tabs.setCurrentWidget(panel)
            self.modal(panel.cross.click, ReferenceDialog, attach)
            self.assertFalse(panel.freeze.isEnabled())
            self.assertEqual(panel.current.assignment[a], "train")
            self.modal(panel.cross.click, ReferenceDialog, lambda r: r.apply.click())
            self.assertTrue(panel.freeze.isEnabled())
            self.assertEqual(panel.current.assignment[a], "test")
            self.assertEqual(versions(self.p), [])
            original = prior.read_bytes()
            prior.write_bytes(original + b"\n")
            for _ in range(50):
                if not panel.freeze.isEnabled():
                    break
                QTest.qWait(10)
            self.assertFalse(panel.freeze.isEnabled())
            self.assertIn("다시 추가", panel.warning.toPlainText())
            prior.write_bytes(original)

            def update(r):
                self.assertTrue(r.report.stale)
                self.assertFalse(r.keep.isEnabled())
                with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(prior)], "")):
                    r.add.click()
                self.assertTrue(r.keep.isEnabled())
                r.keep.click()

            self.modal(panel.cross.click, ReferenceDialog, update)
            self.assertTrue(panel.freeze.isEnabled())
            panel.task.setCurrentIndex(1)
            self.assertFalse(panel.cross.isEnabled())
            panel.recalc.click()
            self.assertFalse(panel.freeze.isEnabled())
            self.modal(panel.cross.click, ReferenceDialog, lambda r: r.apply.click())
            with patch.object(QInputDialog, "getText", return_value=("기존 배정", True)):
                panel.freeze.click()
            self.assertEqual(plan(self.p).locked[a], "test")
            d.tabs.setCurrentWidget(panel)
            self.modal(panel.cross.click, ReferenceDialog, detach)
            self.assertFalse(d.references)
            self.assertEqual(panel.current.assignment[a], "test")

        self.open_catalog(compare)

    def test_distribution_dialog_tracks_policy_edits_and_frozen_scope(self):
        a = self.original(0)
        self.approved(a, "초기")
        key = freeze(self.p, "처음", plan(self.p))
        self.p.update(a, rights="pending")
        self.w.set_project(self.p)
        self.ready()

        def open_table(owner, tab):
            owner.tabs.setCurrentWidget(tab)
            tab.stats.click()
            self.app.processEvents()
            d = self.app.activeModalWidget()
            self.assertIsInstance(d, DistributionDialog)
            d.resize(784, 492)
            self.app.processEvents()
            self.assertEqual(d.table.horizontalScrollBar().maximum(), 0)
            self.assertEqual(d.save.visibleRegion().boundingRect().height(), d.save.height())
            return d

        def check(w):
            w.splits.seed.setText("87")
            self.assertFalse(w.splits.stats.isEnabled())
            w.splits.recalc.click()
            d = open_table(w, w.splits)
            try:
                self.assertTrue(d.report.blocked)
                self.assertEqual(d.report.values("labels")[-1], 0)
                self.check_guide(d, "DATASETS.md", "분할 구성표 읽기")
            finally:
                d.close()
            d = open_table(w, w.versions)
            try:
                self.assertEqual(d.report.version, key)
                self.assertEqual(d.report.values("frames")[-1], 10)
                self.assertIn("고정 당시", d.scope.text())
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.root / "표"), "")):
                    d.save.click()
                self.assertIn("frozen,"+key, (self.root / "표.csv").read_text(encoding="utf-8-sig"))
            finally:
                d.close()
            self.assertFalse(w.versions.export.isEnabled())

        self.open_catalog(check)

    def test_empty_project_and_inspector_uses_current_video(self):
        def empty(d):
            self.assertFalse(d.import_button.isEnabled())
            self.assertFalse(d.duplicates.isEnabled())
            self.assertFalse(d.splits.freeze.isEnabled())
            self.assertFalse(d.versions.export.isEnabled())

        self.open_catalog(empty)
        self.import_clips(self.clip(0), self.clip(1))
        self.click_row(self.v.left_list, 1)
        key = self.v.asset
        self.v.seek(8)
        self.ready(8)

        def metadata(w):
            self.assertEqual(w.asset, key)
            w.origin.setCurrentIndex(w.origin.findData("simulation"))
            w.rights.setCurrentIndex(w.rights.findData("allowed"))
            w.session.setText("실험 날 2")
            w.accept()

        def check(d):
            self.assertEqual(d.catalog._current().asset, key)
            self.modal(d.catalog.inspect.click, Inspector, metadata)
            self.assertEqual(d.splits.current.assets[key]["session"], "실험 날 2")
            self.modal(d.duplicates.click, DuplicateDialog, lambda w: self.assertTrue(w.find.isEnabled()))
            d.audit.click()
            self.assertIn("영상 2편", d.status.text())

        self.open_catalog(check, shortcut=True)
        self.ready(8)
        self.assertEqual(self.v.asset, key)
        self.assertEqual(self.p.asset(key)["origin"], "simulation")

    def test_select_visible_clips_and_confirm_group_changes(self):
        a, b, other = [self.original(i) for i in range(3)]
        self.approved(a, "사건1")
        self.approved(a, "사건2")
        for key in (a, b):
            self.p.update(key, tags="일괄 후보")
        self.w.set_project(self.p)
        self.ready()

        def organize(d):
            self.assertEqual(len(d.selection), 2)
            self.assertFalse(d.save.isEnabled())
            d.apply_session.click()
            d.session.setText("묶음 20")
            d.tags.setText("낮, 공, 낮")
            d.picks["rights"].setCurrentIndex(d.picks["rights"].findData("local"))
            self.assertFalse(d.save.isEnabled())
            d.confirm.click()
            self.assertTrue(d.save.isEnabled())
            d.picks["rights"].setCurrentIndex(d.picks["rights"].findData("allowed"))
            self.assertFalse(d.confirm.isChecked() or d.save.isEnabled())
            d.picks["rights"].setCurrentIndex(d.picks["rights"].findData("local"))
            d.confirm.click()
            d.save.click()
            self.assertTrue(d.result())

        def check(d):
            c = d.catalog
            c.tags.setText("일괄")
            self.assertEqual(c.model.rowCount(), 3)
            c.table.setFocus()
            QTest.keyClick(c.table, Qt.Key_A, Qt.ControlModifier)
            self.assertEqual(set(c.selected_clips()), {a, b})
            self.assertTrue(c.organize.isVisible())
            self.modal(c.organize.click, OrganizeDialog, organize)
            self.assertTrue(c.inspect.isVisible())
            self.assertEqual(c.model.rowCount(), 3)
            for key in (a, b):
                info = d.splits.current.assets[key]
                self.assertEqual(info["tags"], "일괄 후보, 낮, 공")
                self.assertEqual(info["session"], "묶음 20")
                self.assertEqual(info["rights"], "local")
            self.assertNotEqual(d.splits.current.assets[other]["session"], "묶음 20")
            self.assertEqual(d.splits.current.graph.groups[a], d.splits.current.graph.groups[b])
            self.assertFalse(d.splits.current.inputs)

        self.open_catalog(check)

    def test_catalog_to_review_and_back_updates_inclusion_and_range(self):
        key = self.import_clips(self.clip())
        self.p.update(key, origin="simulation", rights="allowed")
        self.v.change_range(5, 12)
        self.v.seek(8)
        self.ready(8)

        def fill(w):
            self.until(lambda: w.rgb is not None)
            self.assertEqual((w.a.value(), w.b.value(), w.position), (6, 12, 8))
            w.event_id.setEditText("E205")
            w.subject.setText("공")
            w.target.setText("보호체 A")
            w.actor.setText("작성")
            w.basis.setPlainText("모의 화면만 사용")
            w.save.click()
            w.transition("submitted")
            w.actor.setText("검수")
            w.transition("approved")
            self.assertEqual(w.revision.state, "approved")
            w.reject()

        def check(d):
            self.assertFalse(d.splits.current.included)
            self.modal(d.catalog.annotate.click, AnnotationDialog, fill)
            preview = d.splits.current
            self.assertEqual(preview.inputs, {key})
            self.assertIn("1편 (100.0%)", d.splits.counts.text())
            self.assertTrue(d.catalog.select_asset(key))
            self.modal(d.catalog.annotate.click, AnnotationDialog,
                       lambda w: self.assertEqual(w.revision.state, "approved"))
            d.tabs.setCurrentWidget(d.splits)
            d.splits.task.setCurrentIndex(d.splits.task.findData("risk"))
            self.assertFalse(d.splits.freeze.isEnabled())
            d.splits.recalc.click()
            self.assertFalse(d.splits.current.included)
            self.assertIn("위험 판단 불가", d.splits.current.excluded.values())
            self.assertNotIn("%", d.splits.counts.text())

        with patch.object(AnnotationDialog, "_confirm", return_value=True):
            self.open_catalog(check)
        self.ready(8)
        self.assertEqual((self.v.start, self.v.stop), (5, 12))
        self.assertFalse(self.errors)

    def test_validate_freeze_export_restore_from_start_screen(self):
        a, b, c, d, child, r = self.scenario()
        self.w.set_project(self.p)
        self.ready()
        research, backup = self.root / "학습 폴더", self.root / "비공개.vrset"

        def build(w):
            w.resize(980, 540)
            w.tabs.setCurrentWidget(w.splits)
            t = w.splits
            t.ratios[0].setValue(0)
            t.ratios[1].setValue(0)
            t.ratios[2].setValue(0)
            t.recalc.click()
            self.assertIn("비중", t.warning.toPlainText())
            self.assertFalse(t.freeze.isEnabled())
            for field, value in zip(t.ratios, (60, 20, 20)):
                field.setValue(value)
            t.recalc.click()
            self.assertEqual(t.groups.rowCount(), 3)
            self.assertEqual(t.current.inputs, {a, c, d, child})
            self.assertIn("학습  2편 (50.0%)", t.counts.text())
            chosen = set(t._group())
            self.assertEqual(chosen, {a, b, child})
            t.choice.setCurrentIndex(t.choice.findData("test"))
            t.move.click()
            self.assertEqual({t.current.assignment[k] for k in chosen}, {"test"})
            self.assertIn("시험  3편 (75.0%)", t.counts.text())
            w.refresh.click()
            self.assertEqual({t.current.assignment[k] for k in chosen}, {"test"})
            t.reset.click()
            self.assertEqual(len(set(t.current.assignment.values())), 3)
            with patch.object(QInputDialog, "getText", return_value=("기준판", True)):
                QTest.mouseClick(t.freeze, Qt.LeftButton)
            v = w.versions
            self.assertEqual(w.tabs.currentWidget(), v)
            self.assertEqual(v.list.count(), 1)
            self.assertFalse(t.move.isEnabled())
            self.assertTrue(v.export.isEnabled())
            self.assertIn("SHA-256", v.readout.toPlainText())
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(research), "")):
                QTest.mouseClick(v.export, Qt.LeftButton)
            self.assertIn("검증 통과", v.result.text())
            self.assertIn("40장", v.result.text())
            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(research)):
                v.verify.click()
            self.assertIn("검증 통과", v.result.text())
            with (patch.object(QMessageBox, "question", return_value=QMessageBox.Yes),
                  patch.object(QFileDialog, "getSaveFileName", return_value=(str(backup), ""))):
                v.backup.click()
            self.assertIn("저장 완료", v.result.text())

        self.open_catalog(build)
        self.assertTrue((research / "events.jsonl").is_file())
        self.assertTrue((backup / "manifest.json").is_file())
        self.w.home()
        self.assertTrue(self.w.welcome.restore_button.isVisible())
        with (patch.object(QFileDialog, "getExistingDirectory", return_value=str(backup)),
              patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.root / "복원"), ""))):
            self.w.welcome.restore_button.click()
        self.ready()
        restored = self.w.project
        self.assertEqual(restored.root, self.root / "복원.vrstudio")
        self.assertEqual(versions(restored), versions(self.p))
        self.assertEqual(LabelBook(restored).get(r.id), r)

        def check(w):
            w.tabs.setCurrentWidget(w.versions)
            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(research)):
                w.versions.verify.click()
            self.assertIn("검증 통과", w.versions.result.text())

        self.open_catalog(check)

    def test_coco_extraction_binding_resets_when_switching_source(self):
        a, b = self.original(0), self.original(1)
        self.w.set_project(self.p)
        self.ready()
        folder = self.root / "작업용"
        extract(self.p, a, 1, 4, folder)
        path = self.root / "일반.json"
        path.write_text(json.dumps(dict(
            images=[dict(id=1, file_name="frame-00000002.png", width=160, height=90)],
            categories=[dict(id=1, name="공")],
            annotations=[dict(id=1, image_id=1, category_id=1, bbox=[13, 35, 17, 17])])))
        manifest = folder / "frames.json"

        def select(w):
            self.assertLessEqual(w.minimumSizeHint().width(), 784)
            self.assertLessEqual(w.minimumSizeHint().height(), 492)
            w.actor.setText("관찰")
            w.source.setCurrentIndex(w.source.findData(a))
            w.confirm.setChecked(True)
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(manifest), "")):
                w.pick.click()
                self.assertFalse(w.confirm.isChecked())
                self.assertEqual(w.path.text(), str(manifest))
                w.confirm.setChecked(True)
                self.assertFalse(w.save.isEnabled())
                w.event_id.setText("E-1")
                w.target.setText("보호면")
                self.assertTrue(w.save.isEnabled())
                w.source.setCurrentIndex(w.source.findData(b))
                self.assertIsNone(w.manifest)
                self.assertFalse(w.save.isEnabled())
                w.source.setCurrentIndex(w.source.findData(a))
                w.pick.click()
                w.clear.click()
                self.assertIsNone(w.manifest)
                w.pick.click()
                w.confirm.setChecked(True)
                w.save.click()

        def load_boxes(d):
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                self.modal(d.load_coco, CocoSource, select)
            self.assertIn("추출 PNG 대조 통과", d.status.text())

        self.open_catalog(load_boxes)
        r, = self.book.latest()
        self.assertEqual((r.asset, r.label.start, r.state), (a, 1, "draft"))

    def test_import_coco_and_events_through_dialog(self):
        a = self.original(0)
        self.approved(a, "사건 1")
        version = freeze(self.p, "내보내기", plan(self.p))
        out = self.root / "연구"
        export_research(self.p, version, out)
        copy = Project.create(self.root / "같은 영상")
        target = copy.import_video(self.p.path(a))
        copy.update(target, origin="simulation")
        self.w.set_project(copy)
        self.ready()

        def select(w):
            self.assertEqual(w.source.currentData(), target)
            self.assertFalse(w.save.isEnabled())
            w.actor.setText("옮김")
            self.assertFalse(w.save.isEnabled())
            w.confirm.setChecked(True)
            self.assertTrue(w.save.isEnabled())
            w.save.click()

        def load_csv(w):
            with (patch.object(QFileDialog, "getOpenFileName", return_value=(str(out / "events.csv"), "")),
                  patch.object(QInputDialog, "getText", return_value=("자동 검증", True))):
                w.load_events()
            self.assertIn("초안 1개", w.status.text())

        def load_boxes(w):
            path = out / "annotations" / "instances_train.json"
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                self.modal(w.load_coco, CocoSource, select)
            self.assertIn("박스 초안 1개", w.status.text())
            self.assertEqual(len(w.splits.current.revisions), 1)

        self.open_catalog(load_csv)
        second = Project.create(self.root / "박스 복원")
        target = second.import_video(self.p.path(a))
        second.update(target, origin="simulation")
        self.w.set_project(second)
        self.ready()
        self.open_catalog(load_boxes)
        event, = LabelBook(copy).latest()
        box, = LabelBook(second).latest()
        self.assertEqual(box.id, event.id)
        self.assertEqual((event.state, box.state, box.label.event), ("draft", "draft", "사건 1"))

    def test_restore_last_conditions_and_do_not_mask_revocations(self):
        a = self.original(2)
        self.approved(a, "사건 3")
        first = freeze(self.p, "첫 판본", plan(self.p))
        self.p.update(a, rights="local")
        policy = Policy(task="risk", ratios=(3, 1, 1), seed=-(2**63-1), local=True, derivatives=False)
        key = freeze(self.p, "내부 검수판", plan(self.p, policy))
        folder = self.root / "오프라인"
        export_research(self.p, key, folder)

        def check(w):
            panel = w.versions
            self.assertEqual(w.splits.policy(), policy)
            self.assertEqual(w.splits.current.inputs, {a})
            self.assertEqual(panel.key(), key)
            self.assertTrue(panel.export.isEnabled())
            self.assertIn("고정 시각", panel.readout.toPlainText())
            self.assertIn("현재 자료와 대조", panel.readout.toPlainText())
            panel.refresh(first)
            self.assertFalse(panel.export.isEnabled())
            panel.compare.click()
            self.assertEqual(w.tabs.currentWidget(), w.splits)
            self.assertEqual(w.splits.policy(), Policy())
            panel.refresh(key)
            panel.compare.click()
            self.assertEqual(w.splits.policy(), policy)
            self.p.update(a, rights="pending")
            w.reload()
            self.assertFalse(panel.export.isEnabled())
            self.assertIn("사용권", panel.result.text())
            self.assertTrue(panel.verify.isEnabled())
            with patch.object(QFileDialog, "getExistingDirectory", return_value=str(folder)):
                panel.verify.click()
            self.assertIn("고정 판본 파일 검증 통과", panel.result.text())
            self.assertIn("출력 보류", panel.result.text())
            self.assertFalse(panel.export.isEnabled())
            with (patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.root / "local.vrset"), "")),
                  patch.object(QMessageBox, "question", return_value=QMessageBox.Yes)):
                panel.backup.click()
            self.assertIn("저장 완료", panel.result.text())
            self.assertIn("출력 보류", panel.result.text())
            self.assertFalse(panel.export.isEnabled())

        self.open_catalog(check)

    def test_compare_frozen_versions_without_reenabling_held_releases(self):
        from visualreflex.ui.release_compare import ReleaseComparison
        a, *_ = self.scenario()
        first = freeze(self.p, "첫 판본", plan(self.p))
        latest = freeze(self.p, "접촉 과제", plan(self.p, Policy(task="contact", derivatives=False)))
        self.p.update(a, rights="pending")
        before = versions(self.p)

        def compare(d):
            self.assertEqual(d.base.currentData(), first)
            self.assertEqual(d.target.currentData(), latest)
            d.run.click()
            self.assertIn("4 → 2개", d.summary.text())
            self.assertIn("접촉 여부 확정", d.policy.text())
            self.assertEqual(d.items.count(), 2)
            d.query.setText("E19")
            self.assertEqual(d.items.count(), 1)
            self.assertIn("E19", d.details.toPlainText())
            self.assertIn("연구 입력에 없음", d.details.toPlainText())
            d.kind.setCurrentIndex(d.kind.findData("added"))
            self.assertEqual(d.items.count(), 0)
            d.target.setCurrentIndex(d.base.currentIndex())
            self.assertFalse(d.run.isEnabled())
            self.assertFalse(d.details.toPlainText())
            d.base.setCurrentIndex(d.base.findData(latest))
            d.run.click()
            self.assertIn("포함 2", d.summary.text())
            self.assertEqual(d.items.count(), 2)

        def check(d):
            d.tabs.setCurrentWidget(d.versions)
            d.resize(784, 492)
            self.app.processEvents()
            self.assertTrue(d.versions.changes.isEnabled())
            self.modal(d.versions.changes.click, ReleaseComparison, compare)
            self.assertEqual(d.versions.key(), latest)
            self.assertFalse(d.versions.export.isEnabled())
            self.assertEqual(d.splits.policy().task, "contact")

        self.open_catalog(check)
        self.assertEqual(versions(self.p), before)

    def test_small_split_window_shows_move_controls_and_full_warning_text(self):
        self.original(3)

        def check(d):
            t = d.splits
            d.tabs.setCurrentWidget(t)
            d.resize(944, 498)
            self.app.processEvents()
            for widget in (t.choice, t.move):
                self.assertTrue(widget.isVisible())
                self.assertEqual(widget.visibleRegion().boundingRect().height(), widget.height())
            self.assertIn("분할", t.warning.toPlainText())
            t.seed.setText(str(2**63))
            t.recalc.click()
            self.assertIn("시드", t.warning.toPlainText())
            self.assertFalse(t.freeze.isEnabled())
            t.seed.setText("-72365855555")
            t.recalc.click()
            self.assertEqual(t.current.policy.seed, -72365855555)

        self.open_catalog(check)

    def test_old_version_blocks_after_manual_link_and_fresh_assignments(self):
        a = self.original(1)
        self.approved(a, "사건 A")
        first = freeze(self.p, "이전", plan(self.p, Policy(group_sessions=False)))
        b = self.original(2)
        self.approved(b, "사건 B")
        freeze(self.p, "다음", plan(self.p))
        self.p.update(b, session=self.p.asset(a)["session"])
        self.w.set_project(self.p)
        self.ready()

        def check(w):
            w.versions.refresh(first)
            self.assertIn("충돌", w.versions.result.text())
            self.assertFalse(w.versions.export.isEnabled())
            self.assertTrue(w.versions.backup.isEnabled())
            self.assertFalse(w.splits.freeze.isEnabled())
            self.assertEqual(len(snapshot(self.p, first)["included"]), 1)

        self.open_catalog(check)
