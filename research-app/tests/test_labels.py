from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from support import movie
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.labels import LabelBook, Label, Observation, validate_label
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.project import IntegrityError, Project, dumps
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

    def test_review_verifies_current_and_reference_bytes_but_can_return_or_withdraw(self):
        p = self.project
        ref = self.asset(1, role="reference")
        for asset in (self.a, ref):
            p.update(asset, origin="recording")
        label = replace(self.label, evidence="reference", reference=ref)
        r = self.book.save(self.a, label, "작성")
        for state in ("submitted", "approved"):
            for key in (self.a, ref):
                path = p.path(key)
                data = path.read_bytes()
                path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
                with self.assertRaisesRegex(IntegrityError, "지문"):
                    self.book.transition(r.id, r.rev, state, "검수", "원본 대조")
                self.assertEqual(self.book.get(r.id), r)
                path.write_bytes(data)
            if state == "submitted":
                r = self.book.transition(r.id, r.rev, state, "작성")
        p.path(ref).rename(self.root / "offline.mov")
        with self.assertRaises(FileNotFoundError):
            self.book.transition(r.id, r.rev, "approved", "검수")
        r = self.book.transition(r.id, r.rev, "returned", "검수", "근거 누락")
        r = self.book.transition(r.id, r.rev, "withdrawn", "작성", "자료 재수집")
        self.assertEqual(r.rev, 4)

    def test_review_protects_nested_source_and_plate_without_requiring_unrelated_media(self):
        p = self.project
        plate = self.asset(1)
        motion = Motion("remove", {0: Box(11, 34, 18, 18), 23: Box(34, 34, 18, 18)}, {}, (plate, 0))
        edited = render(p, self.a, "제거", Recipe(0, 24, motion=motion))
        child = render(p, edited, "후손", Recipe(0, 12))
        r = self.book.save(child, Label("E", "공", "판", 0, 10, basis="화면 관측"), "작성")
        for key in (self.a, edited, plate):
            path = p.path(key)
            offline = path.rename(self.root / "missing.mov")
            with self.assertRaises(FileNotFoundError):
                self.book.transition(r.id, r.rev, "submitted", "작성")
            offline.rename(path)
        p.path(self.asset(2)).rename(self.root / "unrelated.mov")
        self.assertEqual(self.approve(r).rev, 3)

    def test_review_cancellation_and_late_media_change_roll_back_approval_and_proposals(self):
        p = self.project
        child = render(p, self.a, "편집", Recipe(0, 24))
        r = self.book.save(self.a, self.label, "작성")
        r = self.book.transition(r.id, r.rev, "submitted", "작성")
        with self.assertRaises(Cancelled):
            self.book.transition(r.id, r.rev, "approved", "검수", progress=Mock(side_effect=Cancelled()))
        path = p.path(self.a)
        verify = p.verify_file

        def replace_after_read(*args, **kwargs):
            verify(*args, **kwargs)
            path.rename(self.root / "offline.mov")
            return path

        with patch.object(p, "verify_file", replace_after_read), self.assertRaisesRegex(ValueError, "사라졌"):
            self.book.transition(r.id, r.rev, "approved", "검수")
        self.assertEqual(self.book.get(r.id), r)
        self.assertFalse(self.book.latest(child))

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

    def test_scoped_reads_match_catalog_and_decode_only_the_required_chain(self):
        book = self.book
        self.approve()
        child = render(self.project, self.a, "편집", Recipe(0, 24))
        self.approve(book.latest(child)[0])
        grand = render(self.project, child, "후손", Recipe(0, 24))
        leaf, = book.latest(grand)
        other = self.asset(1)
        book.save(other, self.label, "다른 영상")
        book.save(self.a, replace(self.label, event="E18"), "다른 사건")
        self.project.update(self.a, origin="recording")
        expected = [r for r in book.latest() if r.asset == grand]
        self.assertEqual(expected, [replace(leaf, stale=True)])
        with patch.object(Label, "from_dict", wraps=Label.from_dict) as decode:
            self.assertEqual(book.get(leaf.id), expected[0])
            self.assertEqual(decode.call_count, 3)
            decode.reset_mock()
            self.assertEqual(book.latest(grand), expected)
            self.assertEqual(decode.call_count, 3)
        self.assertEqual(book.history(leaf.id)[-1], expected[0])
        with self.assertRaisesRegex(ValueError, "다른 영상"):
            book.save(other, leaf.label, "편집", annotation=leaf.id, expected=leaf.rev, reason="오선택")

    def test_reapproval_revises_only_open_proposals_and_checks_sibling_duplicates(self):
        book = self.book
        source = self.approve()
        child, retired = [render(self.project, self.a, title, Recipe(0, 24)) for title in ("편집", "철회")]
        proposal, = book.latest(child)
        old, = book.latest(retired)
        book.transition(old.id, old.rev, "withdrawn", "검수", "철회")
        edit = book.save(self.a, replace(source.label, notes="수정"), "작성",
                         annotation=source.id, expected=source.rev, reason="메모")
        approved = self.approve(edit)
        revised, = book.latest(child)
        self.assertEqual((revised.id, revised.rev, revised.parent_rev, revised.stale),
                         (proposal.id, 2, approved.rev, False))
        self.assertEqual(book.get(old.id).state, "withdrawn")
        with self.assertRaisesRegex(ValueError, "다른 작업"):
            book.transition(proposal.id, proposal.rev, "submitted", "검수")
        book.save(child, replace(revised.label, event=revised.label.event.lower()), "별도 초안")
        with self.assertRaisesRegex(ValueError, "이미"):
            book.transition(revised.id, revised.rev, "submitted", "검수")

    def test_scoped_reads_and_writes_reject_cycles_and_missing_parent_revisions(self):
        source = self.approve()
        child = render(self.project, self.a, "편집", Recipe(0, 24))
        book = self.book
        leaf, = book.latest(child)
        for cycle in (True, False):
            with self.subTest(cycle=cycle):
                with self.project.db(True) as db:
                    db.execute("UPDATE annotations SET parent=? WHERE id=?", (leaf.id if cycle else None, source.id))
                    if not cycle:
                        db.execute("DELETE FROM revisions WHERE annotation=?", (source.id,))
                for action in (lambda: book.get(leaf.id), lambda: book.latest(child),
                               lambda: book.history(leaf.id), lambda: book.refresh(leaf.id, 1, "검수"),
                               lambda: book.transition(leaf.id, 1, "submitted", "검수"),
                               lambda: book.save(child, self.label, "작성")):
                    with self.assertRaisesRegex(ValueError, "상위 기록"):
                        action()
                self.assertEqual(self.project.rows("SELECT rev FROM revisions WHERE annotation=?", (leaf.id,)),
                                 [{"rev": 1}])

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
