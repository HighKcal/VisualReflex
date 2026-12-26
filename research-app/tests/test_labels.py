from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from support import movie
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.labels import LabelBook, Label, Observation, validate_label
from visualreflex.motion import Box
from visualreflex.project import Project, dumps
from visualreflex.render import render


class LabelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = p = Project.create(self.root / "관찰실")
        self.book = LabelBook(p)
        self.a = self.asset(0)
        self.label = Label("E17", "공1", "모의 표적 v1", 2, 18, outcome="hit", risk="danger",
            direction="left", movement="right", approach="approach", intervention="none",
            evidence="simulation", basis="모의 판 접촉", coverage="full", criterion="모의 접촉 발생",
            first_seen=3, contact=(10, 12), contact_region="판 A면",
            track={3: Observation(point=(23., 43.), box=(15., 35., 17., 17.)),
                   4: Observation("partial", box=(16., 35., 16., 17.)), 7: Observation("occluded")})

    def asset(self, variant, role="input"):
        f = self.root / f"상황-{variant}.mov"
        movie(f, variant=variant)
        asset = self.project.import_video(f)
        self.project.update(asset, origin="simulation", role=role, rights="allowed")
        return asset

    def approve(self, r=None):
        if not r:
            r = self.book.save(self.a, self.label, "주석자")
        submitted = self.book.transition(r.id, r.rev, "submitted", "주석자")
        return self.book.transition(r.id, submitted.rev, "approved", "검수자")

    def test_old_workspace_migrates_without_replacing_video(self):
        p = self.project
        path = p.path(self.a)
        with p.db(True) as db:
            for table in ("revisions", "annotations", "duplicate_links", "releases", "import_groups"):
                db.execute("DROP TABLE " + table)
            db.execute("UPDATE settings SET value='1' WHERE key='schema'")
            db.execute("PRAGMA user_version = 1")
        migrated = Project(p.root)
        self.assertEqual(migrated.id, p.id)
        self.assertEqual(migrated.verify_file(self.a), path)
        self.assertEqual(LabelBook(migrated).latest(), [])
        self.assertEqual(migrated.rows("PRAGMA foreign_key_check"), [])
        self.assertEqual(migrated.rows("PRAGMA user_version")[0]["user_version"], 3)

    def test_second_catalog_keeps_reviews_during_migration(self):
        r = self.approve()
        with self.project.db(True) as db:
            db.execute("DROP TABLE import_groups")
            db.execute("UPDATE settings SET value='2' WHERE key='schema'")
            db.execute("PRAGMA user_version = 2")
        migrated = Project(self.project.root)
        self.assertEqual(LabelBook(migrated).get(r.id), r)
        self.assertEqual(migrated.rows("SELECT * FROM import_groups"), [])
        self.assertEqual(migrated.rows("PRAGMA user_version")[0]["user_version"], 3)

    def test_unknown_safe_and_unworked_are_separate(self):
        self.assertEqual(self.book.latest(self.a), [])
        unknown = Label("이름", "물체", "표적", 0, 1)
        r = self.book.save(self.a, unknown, "작업")
        with self.assertRaisesRegex(ValueError, "판단 근거"):
            self.approve(r)
        self.assertEqual(len(self.book.history(r.id)), 1)
        updated = replace(unknown, basis="접촉 여부 확인 불가")
        r = self.book.save(self.a, updated, "작업", annotation=r.id, expected=r.rev, reason="미확인")
        r = self.approve(r)
        self.assertEqual((r.state, r.label.risk), ("approved", "unknown"))
        self.assertEqual(Label.from_dict(json.loads(dumps(self.label.to_dict()))), self.label)
        good = replace(unknown, event="E2", risk="safe", outcome="clear", evidence="simulation",
                       intervention="none", basis="검사구간 1장", criterion="재현용 기준", coverage="full")
        for change in (dict(coverage="partial"), dict(intervention="intervened"), dict(outcome="unknown"),
                       dict(evidence="none"), dict(criterion="")):
            with self.assertRaises(ValueError):
                validate_label(replace(good, **change), self.project.asset(self.a), strict=True)
        safe = self.approve(self.book.save(self.a, good, "작업"))
        self.assertEqual(safe.label.risk, "safe")
        self.assertEqual(len(self.book.latest()), 2)

    def test_reference_needs_separate_source_role_and_live_origin(self):
        p = self.project
        b = self.asset(1)
        p.update(self.a, origin="recording")
        p.update(b, origin="recording")
        label = replace(self.label, evidence="reference", reference=b)
        draft = self.book.save(self.a, label, "작업")
        with self.assertRaisesRegex(ValueError, "참조용"):
            self.approve(draft)
        p.update(b, role="reference")
        self.assertTrue(self.book.get(draft.id).stale)
        draft = self.book.save(self.a, label, "작업", annotation=draft.id, expected=1, reason="근거 변경")
        r = self.approve(draft)
        p.update(b, name="측면")
        self.assertFalse(self.book.get(r.id).stale)
        p.update(b, origin="simulation")
        self.assertTrue(self.book.get(r.id).stale)

    def test_actor_history_returns_revisions_and_optimistic_conflict(self):
        book = self.book
        r = book.save(self.a, self.label, "작업")
        with self.assertRaisesRegex(ValueError, "이미"):
            book.save(self.a, self.label, "다른 작업")
        with self.assertRaisesRegex(ValueError, "검수 단계"):
            book.transition(r.id, r.rev, "approved", "나")
        r = book.transition(r.id, 1, "submitted", "작업")
        with self.assertRaisesRegex(ValueError, "자체"):
            book.transition(r.id, 2, "approved", "작업")
        with self.assertRaisesRegex(ValueError, "다른 작업"):
            book.save(self.a, self.label, "작업", annotation=r.id, expected=1, reason="동시 수정")
        r = book.transition(r.id, 2, "returned", "검수", "메모 확인")
        label = replace(self.label, notes="교정함")
        r = book.save(self.a, label, "작업", annotation=r.id, expected=3, reason="메모")
        r = self.approve(r)
        self.assertEqual(self.book.history(r.id)[0].label.notes, "")
        self.assertEqual(r.rev, 6)
        r = book.transition(r.id, 6, "withdrawn", "검수", "영상 오류")
        self.assertEqual([x.state for x in book.history(r.id)],
                         ["draft", "submitted", "returned", "draft", "submitted", "approved", "withdrawn"])
        self.assertEqual(book.events(), [])
        with self.assertRaises(ValueError):
            book.save(self.a, label, "작업", annotation=r.id, expected=7, reason="취소")

    def test_both_creation_orders_and_correct_mirror_geometry(self):
        p = self.project
        b = render(p, self.a, "미리 만든 반전", Recipe(1, 20, Look(mirror=True)))
        self.assertEqual(self.book.latest(b), [])
        source = self.approve()
        c = render(p, self.a, "나중에 만든 반전", Recipe(1, 20, Look(mirror=True)))
        for video in [b, c]:
            r, = self.book.latest(video)
            self.assertEqual((r.state, r.parent_rev, r.parent), ("proposed", 3, source.id))
            x = r.label
            self.assertEqual((x.start, x.stop, x.first_seen, x.contact), (1, 17, 2, (9, 11)))
            self.assertEqual((x.direction, x.movement), ("right", "left"))
            self.assertEqual(x.track[2].point, (136, 43))
            self.assertEqual(x.track[2].box, (128, 35, 17, 17))
            self.assertEqual(x.contact_region, "판 A면")
            self.assertTrue(r.warnings)

    def test_cover_crop_timing_and_dropped_contact(self):
        self.approve()
        for look, visibility in [(Look(crop=(40, 0, 100, 90)), "outside"),
                                 (Look(cover=(10, 20, 41, 50)), "occluded")]:
            b = render(self.project, self.a, "가려짐", Recipe(0, 24, look))
            r, = self.book.latest(b)
            self.assertEqual(r.label.outcome, "hit")
            self.assertIsNone(r.label.first_seen)
            self.assertEqual(r.label.track[3], Observation(visibility, method="mapped"))
        for recipe in (Recipe(3, 15), Recipe(0, 24, stride=3)):
            b = render(self.project, self.a, "생략", recipe)
            r, = self.book.latest(b)
            self.assertEqual((r.label.outcome, r.label.risk), ("unknown", "unknown"))
            self.assertIsNone(r.label.contact)
            self.assertFalse(r.label.basis)
        b = render(self.project, self.a, "늘림", Recipe(1, 19, speed="1/2", fps="60"))
        r, = self.book.latest(b)
        keep = [i for i, (s, _) in enumerate(self.project.mapping(b)) if 10 <= s < 12]
        self.assertEqual(r.label.contact, (keep[0], keep[-1]+1))
        self.assertEqual(r.label.risk, "unknown")
        self.assertEqual(r.label.track[r.label.first_seen].point, (23.,43.))
        b = render(self.project, self.a, "겹치지 않음", Recipe(18,24))
        self.assertFalse(self.book.latest(b))

    def test_composite_descendants_never_claim_physical_truth(self):
        self.approve()
        m = Motion("remove", {0: Box(11, 34, 18, 18), 23: Box(34, 34, 18, 18)}, {})
        p = self.project
        b = render(p, self.a, "제거", Recipe(0, 24, motion=m))
        c = render(p, b, "후손", Recipe(0, 24, Look(brightness=20)))
        proposed, = self.book.latest(b)
        self.assertEqual(proposed.label.track, {})
        self.assertEqual(proposed.label.outcome, "unknown")
        for a in (b, c):
            with self.assertRaisesRegex(ValueError, "물체를 편집"):
                self.book.save(a, self.label, "잘못된 판정")

    def test_stride_drops_middle_of_contact_bracket(self):
        self.approve(self.book.save(self.a, replace(self.label, contact=(4, 9)), "작업"))
        b = render(self.project, self.a, "빠진 근거", Recipe(0, 24, stride=2))
        r, = self.book.latest(b)
        self.assertIsNone(r.label.contact)
        self.assertEqual(r.label.outcome, "unknown")

    def test_source_edit_does_not_overwrite_review_and_stale_is_transitive(self):
        b = self.book
        src = self.approve()
        child = render(self.project, self.a, "반전", Recipe(0, 24, Look(mirror=True)))
        first = self.approve(b.latest(child)[0])
        grand = render(self.project, child, "한 번 더", Recipe(0, 24, Look(mirror=True)))
        second = self.approve(b.latest(grand)[0])
        corrected = b.save(self.a, replace(src.label, movement="still"), "다른 작업",
                           annotation=src.id, expected=3, reason="방향 정정")
        self.assertTrue(b.get(first.id).stale)
        self.assertTrue(b.get(second.id).stale)
        with self.assertRaises(ValueError):
            b.refresh(first.id, first.rev, "검토")
        self.approve(corrected)
        self.assertEqual(b.get(first.id).rev, 3)
        latest = b.refresh(first.id, first.rev, "검토")
        self.assertEqual(latest.label.movement, "still")
        self.assertEqual(latest.parent_rev, 6)
        self.assertEqual(b.history(first.id)[2].label.movement, "left")
        self.assertTrue(b.get(second.id).stale)
        self.approve(latest)
        self.assertTrue(b.get(second.id).stale)

    def test_validate_geometry_and_contradictions(self):
        info = self.project.asset(self.a)
        for obs in (Observation(box=(159, 0, 2, 5)), Observation("outside", point=(3,3)),
                    Observation(point=(160, 2)), Observation(point=(True, 1)),
                    Observation(point=(float("nan"), 1)), Observation(), Observation(method="fake")):
            with self.assertRaises(ValueError):
                validate_label(replace(self.label, track={3: obs}), info)
        for bad in (dict(first_seen=4), dict(risk="safe"), dict(contact=(15, 15)), dict(outcome="clear"),
                    dict(first_seen=18), dict(event=""), dict(start=True), dict(start=5), dict(contact=(0,4))):
            with self.assertRaises(ValueError):
                validate_label(replace(self.label, **bad), info)

    def test_withdrawal_keeps_the_original_evidence(self):
        b = self.book
        src = self.approve()
        child = render(self.project, self.a, "반전", Recipe(0, 24, Look(mirror=True)))
        first = self.approve(b.latest(child)[0])
        b.save(self.a, replace(src.label, movement="still"), "작업자",
               annotation=src.id, expected=src.rev, reason="정정")
        retired = b.transition(first.id, first.rev, "withdrawn", "검수", "원본 수정")
        self.assertEqual(retired.parent_rev, src.rev)
        self.assertTrue(retired.stale)
