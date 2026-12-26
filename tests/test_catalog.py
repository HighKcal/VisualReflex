"""The catalog filters a dataset plan and hands stable IDs back to the workspace."""
from dataclasses import replace
import os
import sys
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest, QSignalSpy
from PySide6.QtWidgets import QApplication

from test_releases import Workspace
from visualreflex.dataset import Policy, plan
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.labels import Label, Observation
from visualreflex.motion import Box
from visualreflex.releases import freeze
from visualreflex.render import render
from visualreflex.ui.catalog import CatalogPanel
from visualreflex.ui.theme import apply_theme


def metric(card):
    return "\n".join(card.layout().itemAt(i).widget().text() for i in range(2))


class CatalogTests(Workspace):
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
        super().setUp()
        self.errors = []
        self.enterContext(patch.object(sys, "excepthook", lambda kind, exc, tb: self.errors.append(repr(exc))))
        self.addCleanup(self.assertEqual, self.errors, [])
        self.panel = panel = CatalogPanel(self.p)
        self.addCleanup(panel.deleteLater)
        self.addCleanup(panel.close)
        panel.resize(1100, 560)
        panel.show()
        self.app.processEvents()

    def load(self, policy=Policy()):
        snapshot = plan(self.p, policy)
        self.panel.set_plan(snapshot)
        self.app.processEvents()
        return snapshot

    @property
    def rows(self):
        return self.panel.model.rows

    def choose(self, key, value):
        box = self.panel.filters[key]
        i = 0 if value is None else box.findData(value)
        self.assertGreaterEqual(i, 0, value)
        box.setCurrentIndex(i)
        self.app.processEvents()

    def pick(self, asset, revision_id=None):
        j = next(j for j, item in enumerate(self.rows)
                 if item.asset == asset and (not revision_id or item.key[1] == revision_id))
        ix = self.panel.model.index(j, 0)
        view = self.panel.table
        view.scrollTo(ix)
        self.app.processEvents()
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(ix).center())
        self.assertEqual(self.panel._current().key, self.rows[j].key)

    def test_empty_and_unworked_do_not_count_as_unknown_or_safe(self):
        panel = self.panel
        self.load()
        self.assertTrue(panel.empty.isVisible())
        self.assertFalse(panel.inspect.isEnabled() or panel.annotate.isEnabled())
        a = self.original(1)
        self.p.update(a, archived=1, role="reference", rights="pending", origin="unspecified")
        self.load()
        self.assertFalse(panel.empty.isVisible())
        self.assertEqual(self.rows[0].key, (a, None))
        self.assertEqual(self.rows[0].primary[4:6], ("—", "—"))
        self.assertIn("미작업 1편", metric(panel.progress))
        self.assertIn("출처 미지정 1", metric(panel.materials))
        self.assertIn("참조용", panel.details.toPlainText())
        self.assertIn("보관함", panel.details.toPlainText())
        for key in ("risk", "outcome"):
            self.choose(key, "unknown")
            self.assertEqual(self.rows, [])
            self.assertFalse(panel.inspect.isEnabled() or panel.annotate.isEnabled())
            self.assertFalse(panel.details.toPlainText())
            panel.reset.click()
        self.choose("role", "archived")
        self.choose("state", "unworked")
        self.choose("usage", "excluded")
        self.assertEqual([x.asset for x in self.rows], [a])

    def test_distinct_events_current_revisions_and_inclusion_per_row(self):
        a, b, c, d, m, approved = self.scenario()
        draft = self.book.save(a, Label("E17", "다른 공", "표적 v2", 3, 11), "정리")
        later = self.book.save(a, replace(draft.label, notes="메모 수정"), "이름",
                               annotation=draft.id, expected=1, reason="정리")
        first = self.load()
        self.assertEqual(len(self.rows), 6)
        self.assertIn("영상 5편", metric(self.panel.materials))
        self.assertIn("사건 ID 3개", metric(self.panel.materials))
        self.assertIn("모의 4", metric(self.panel.materials))
        self.assertIn("파생 1", metric(self.panel.materials))
        self.assertIn("승인 5 / 활성 주석 6개", metric(self.panel.progress))
        self.assertIn("과제 포함   4편", metric(self.panel.candidates))
        self.assertIn("위험 2", metric(self.panel.candidates))
        self.assertIn("비위험 1", metric(self.panel.candidates))
        self.assertIn("판단 불가 1", metric(self.panel.candidates))
        self.pick(a, later.id)
        self.assertIn("검수 미완료", self.panel.details.toPlainText())
        self.assertEqual(self.panel._current().revision.rev, 2)
        self.pick(a, approved.id)
        self.assertIn("같은 사건", self.panel.details.toPlainText())
        self.pick(b)
        self.assertIn("참조용 영상", self.panel.details.toPlainText())
        self.choose("usage", "included")
        self.assertEqual({r.key[1] for r in self.rows}, first.included)
        self.assertEqual({r.asset for r in self.rows}, {a, c, d, m})
        self.choose("usage", "검수 미완료")
        self.assertEqual([r.key for r in self.rows], [(a, later.id)])
        self.assertEqual(plan(self.p).stamp, first.stamp)

    def test_unicode_text_tags_session_and_empty_result_reset(self):
        a, b, c, d, m, r = self.scenario()
        self.p.update(a, name="정면 <A>", tags="실내, BALL", session="겨울 Set-17", notes="이전 기록")
        self.load()
        p = self.panel
        p.search.setText("E17    정면    두 번째")
        p.tags.setText("ball  실내")
        p.session.setText("set-17")
        self.assertEqual([x.key for x in self.rows], [(a, r.id)])
        self.assertIn("<A>", p.name.text())
        p.search.setText("불일치")
        self.assertTrue(p.empty.isVisible())
        self.assertEqual(p.model.rowCount(), 0)
        p.reset.click()
        self.assertEqual(p.model.rowCount(), 5)
        self.assertTrue(all(not x.text() for x in (p.search, p.tags, p.session)))
        self.choose("role", "reference")
        self.assertEqual([x.asset for x in self.rows], [b])

    def test_plan_updates_preserve_selection_sort_and_static_filters(self):
        a, b, c, d, m, r = self.scenario()
        self.load()
        p = self.panel
        self.pick(d)
        self.choose("state", "approved")
        p.search.setText("공")
        header = p.table.horizontalHeader()
        ix = 1
        x = header.sectionViewportPosition(ix) + header.sectionSize(ix) // 2
        point = header.viewport().rect().center()
        point.setX(x)
        QTest.mouseClick(header.viewport(), Qt.LeftButton, pos=point)
        self.assertEqual(header.sortIndicatorSection(), ix)
        order = header.sortIndicatorOrder()
        ids = [entry.revision.label.event.casefold() for entry in self.rows]
        self.assertEqual(ids, sorted(ids, reverse=order == Qt.DescendingOrder))
        key = p._current().key
        self.assertEqual(key[0], d)
        self.load(Policy(task="risk"))
        self.assertEqual(p._current().key, key)
        self.assertEqual(p.search.text(), "공")
        self.assertEqual(p.filters["state"].currentData(), "approved")
        self.assertEqual(header.sortIndicatorOrder(), order)
        self.assertIn("위험 판단 불가", p.details.toPlainText())
        self.choose("usage", "included")
        self.assertEqual({row.asset for row in self.rows}, {a, c, m})
        self.assertNotEqual(p._current().key, key)
        self.choose("risk", "safe")
        self.choose("outcome", "clear")
        self.assertEqual([row.asset for row in self.rows], [c])

    def test_request_signals_for_worked_unworked_and_new_subject(self):
        a, b = self.original(0), self.original(1)
        r = self.approved(a, "E17")
        p = self.panel
        open_label = QSignalSpy(p.annotateRequested)
        inspect = QSignalSpy(p.inspectRequested)
        self.load()
        self.assertEqual(open_label.count() + inspect.count(), 0)
        self.pick(a)
        p.annotate.click()
        p.new.click()
        p.inspect.click()
        self.assertEqual(open_label.at(0), [a, r.id])
        self.assertEqual(open_label.at(1), [a, None])
        self.assertEqual(inspect.at(0), [a])
        self.pick(b)
        self.assertTrue(p.new.isHidden())
        QTest.keyClick(p.table, Qt.Key_Return)
        self.assertEqual(open_label.at(2), [b, None])
        new = self.approved(b, "E18")
        self.load()
        self.assertEqual(p._current().key, (b, new.id))
        self.assertEqual(open_label.count(), 3)

    def test_review_states_method_provenance_stale_and_withdrawn(self):
        a = self.original(1)
        approved = self.approved(a, "사건 A", track={3: Observation(box=(1, 2, 10, 14), method="color")})
        m = render(self.p, a, "화면 반전", Recipe(0, 12, Look(mirror=True)))
        proposed, = self.book.latest(m)
        self.load()
        self.choose("state", "proposed")
        self.choose("method", "mapped")
        self.assertEqual([e.key for e in self.rows], [(m, proposed.id)])
        self.choose("state", None)
        self.choose("method", "color")
        self.assertEqual([e.asset for e in self.rows], [a])
        self.panel.reset.click()
        child = self.accept(proposed)
        self.pick(m)
        self.book.save(a, replace(approved.label, basis="판정 갱신"), "수정", annotation=approved.id,
                       expected=approved.rev, reason="증거 변경")
        self.load()
        self.assertEqual(self.panel._current().key, (m, child.id))
        self.assertIn("재검수", self.panel.details.toPlainText())
        self.assertIn("승인 0 / 활성 주석 2개", metric(self.panel.progress))
        self.choose("state", "stale")
        self.assertEqual([x.asset for x in self.rows], [m])
        self.book.transition(child.id, child.rev, "withdrawn", "관리", "원본 불일치")
        self.load()
        self.assertEqual(len(self.rows), 0)
        self.choose("state", "withdrawn")
        self.assertEqual(self.rows[0].key, (m, child.id))
        self.assertIn("사건 ID 0개", metric(self.panel.materials))
        self.assertIn("활성 주석 0개", metric(self.panel.progress))
        self.assertTrue(self.panel.annotate.isEnabled())

    def test_conflicting_approved_decisions_are_visible_but_not_candidates(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "E17")
        self.approved(b, "e17", safe=True)
        preview = self.load()
        self.assertTrue(preview.issues)
        self.assertIn("판정 충돌", self.panel.details.toPlainText())
        self.assertIn("판본 고정 보류", self.panel.details.toPlainText())
        self.assertIn("승인 2", metric(self.panel.progress))
        self.assertIn("과제 포함   0편", metric(self.panel.candidates))
        self.choose("outcome", "known")
        self.choose("risk", "known")
        self.assertEqual(len(self.rows), 2)
        self.choose("usage", "included")
        self.assertEqual(len(self.rows), 0)

    def test_composite_descendant_does_not_inflate_original_view_count(self):
        a = self.original(2)
        b = self.original(3, blank=True)
        # Only an origin flag is varied here. All fixture pixels are synthetic.
        self.p.update(a, origin="recording")
        self.approved(a, "E17", outcome="unknown", risk="unknown", contact=None, evidence="none")
        move = Motion("remove", {0: Box(11, 34, 18, 18), 8: Box(19, 34, 18, 18)}, {}, (b, 0))
        child = render(self.p, a, "제거", Recipe(0, 9, motion=move))
        proposed, = self.book.latest(child)
        self.accept(self.book.save(child, replace(proposed.label, basis="합성으로 관측 불가"), "작성",
                                   annotation=proposed.id, expected=proposed.rev, reason="근거 추가"))
        grand = render(self.p, child, "다시 편집", Recipe(0, 9, Look(mirror=True)))
        self.load()
        stats = metric(self.panel.materials)
        self.assertIn("실사 1", stats)
        self.assertIn("모의 1", stats)
        self.assertIn("파생 2 (합성 2)", stats)
        self.assertIn("사건 ID 1개", stats)
        self.choose("kind", "composite")
        self.assertEqual({x.asset for x in self.rows}, {child, grand})
        self.pick(child)
        details = self.panel.details.toPlainText()
        for text in ("기준 영상", "빈 배경", "원본 3", "실제 접촉·위험 확정 불가", "물체 합성 제외"):
            self.assertIn(text, details)
        self.choose("kind", "recording")
        self.assertEqual([e.asset for e in self.rows], [a])

    def test_frozen_scope_and_contact_policy_with_missing_assignment(self):
        a, b, c, d, m, _ = self.scenario()
        freeze(self.p, "기준판", plan(self.p))
        scope = self.load(Policy(task="contact"))
        self.choose("split", "locked")
        self.assertEqual({e.asset for e in self.rows}, set(scope.locked))
        self.assertIn("이전 고정", self.panel.details.toPlainText())
        self.assertIn("사건 ID 2개", metric(self.panel.candidates))
        self.assertIn("비접촉 1", metric(self.panel.candidates))
        self.choose("split", None)
        self.choose("usage", "접촉 판단 불가")
        self.assertEqual([e.asset for e in self.rows], [d])
        self.panel.reset.click()
        self.pick(a)
        assignments = dict(scope.assignment)
        del assignments[a]
        invalid = plan(self.p, Policy(task="contact"), assignment=assignments)
        self.panel.set_plan(invalid)
        self.assertTrue(invalid.issues)
        self.assertEqual(self.panel._current().primary[-1], "미배정")
        self.assertIn("판본 고정 보류", self.panel.details.toPlainText())

    def test_archived_role_rights_and_html_as_plain_text(self):
        a = self.original(0)
        self.p.update(a, rights="local", tags="A & B", notes="<b>원본</b>")
        self.approved(a, "E17", notes="<img src='not-loaded'>\n주석 두 번째 줄")
        self.load()
        p = self.panel
        text = p.details.toPlainText()
        self.assertIn("로컬 전용", text)
        self.assertIn("<b>원본</b>", text)
        self.assertIn("<img src='not-loaded'>", text)
        self.choose("role", "local")
        self.load(Policy(local=True))
        self.assertTrue(self.rows[0].included)
        self.p.update(a, archived=1)
        self.load(Policy(local=True))
        self.assertFalse(self.rows[0].included)
        self.assertEqual(self.rows[0].cause, "보관함")
        self.assertTrue(p.inspect.isEnabled() and p.annotate.isEnabled())

    def test_large_snapshot_single_thumbnail_and_read_only_filters(self):
        # A synthetic in-memory Plan isolates widget cost from database planning.
        a = self.original(0)
        r = self.approved(a, "기준")
        baseline = plan(self.p)
        revisions = {}
        for i in range(10_000):
            key = f"R{i}"
            v = replace(r.label, event=f"E{i // 3:05d}", subject=f"B{i % 3}")
            revisions[key] = replace(r, id=key, label=v)
        preview = replace(baseline, revisions=revisions, included=set(revisions))
        p = self.panel
        with patch.object(self.p, "thumbnail", wraps=self.p.thumbnail) as thumb:
            p.set_plan(preview)
            self.app.processEvents()
            self.assertEqual(p.table.horizontalScrollBar().maximum(), 0)
            self.assertEqual(p.model.rowCount(), 10_000)
            self.assertIn("사건 ID 3,334개", metric(p.materials))
            p.search.setText("e00012")
            self.assertEqual({x.key[1] for x in self.rows}, {"R36", "R37", "R38"})
            self.choose("method", "manual")
            self.assertEqual(len(self.rows), 3)
            self.assertEqual(thumb.call_count, 1)
        self.assertEqual(plan(self.p).stamp, baseline.stamp)

    def test_explicit_selection_and_filename_digit_is_not_a_hash_search(self):
        a, b = self.original(0), self.original(5)
        r = self.approved(b, "E17")
        self.load()
        p = self.panel
        asks = QSignalSpy(p.annotateRequested)
        self.assertTrue(p.select_asset(b))
        self.assertEqual(p._current().key, (b, r.id))
        p.search.setText("원본 5")
        self.assertEqual([e.asset for e in self.rows], [b])
        self.assertFalse(p.select_asset(a))
        self.assertEqual(p.search.text(), "원본 5")
        self.assertEqual(p._current().asset, b)
        p.search.setText(a[:8])
        self.assertEqual(p._current().asset, a)
        self.assertFalse(p.select_asset(None))
        self.assertEqual(asks.count(), 0)

    def test_deselected_cursor_never_opens_the_wrong_asset(self):
        a, b = self.original(0), self.original(1)
        r = self.approved(a, "관측 1")
        self.load()
        p = self.panel
        self.pick(a)
        view = p.table
        ix = p.model.index(next(i for i, e in enumerate(self.rows) if e.asset == b), 0)
        for _ in range(2):
            QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier, view.visualRect(ix).center())
        self.assertEqual(p.selected_clips(), [a])
        self.assertIn(a, p.details.toPlainText())
        self.assertTrue(p.new.isVisible())
        inspect, annotate = QSignalSpy(p.inspectRequested), QSignalSpy(p.annotateRequested)
        p.inspect.click()
        p.annotate.click()
        self.assertEqual(inspect.at(0), [a])
        self.assertEqual(annotate.at(0), [a, r.id])
        view.clearSelection()
        self.assertIsNone(p._current())
        self.assertFalse(p.inspect.isEnabled() or p.annotate.isEnabled())
        self.assertFalse(p.new.isVisible())

    def test_small_window_keeps_video_names_and_actions_readable(self):
        self.scenario()
        self.load()
        p = self.panel
        for size in ((978, 413), (782, 473), (1100, 560)):
            p.resize(*size)
            self.app.processEvents()
            self.assertGreaterEqual(p.table.columnWidth(0), 100)
            self.assertTrue(p.annotate.isVisible() and p.inspect.isVisible())
            if size[0] >= 978:
                self.assertEqual(p.table.horizontalScrollBar().maximum(), 0)
