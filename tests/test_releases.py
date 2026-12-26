from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from support import movie
from visualreflex.audit import verify_project
from visualreflex.dataset import plan, Policy, digest
from visualreflex.edit import Recipe, Motion
from visualreflex.effects import Look
from visualreflex.labels import LabelBook, Label, Observation, _Context
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.project import Project, dumps, pack
from visualreflex.releases import (
    audit_version, freeze, snapshot, versions, export_bundle, restore_bundle, review_export,
)
from visualreflex.render import render


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = Project.create(self.root / "연구.vrstudio")
        self.book = LabelBook(self.p)

    def original(self, variant, *, session=None, **options):
        f = self.root / f"{variant}.mov"
        movie(f, 12, variant=variant, **options)
        a = self.p.import_video(f)
        self.p.update(a, name=f"원본 {variant}", rights="allowed", origin="simulation",
                      session=session or f"S-{variant}")
        return a

    def approved(self, a, event, *, safe=False, **overrides):
        x = Label(event, "공", "표적 v1", 0, 10, risk="safe" if safe else "danger",
                  outcome="clear" if safe else "hit", evidence="simulation",
                  basis="모의 접촉 지정", criterion="모의 실험", coverage="full", intervention="none",
                  first_seen=0, contact=None if safe else (7, 9),
                  track={0: Observation(point=(20, 43), box=(12, 35, 17, 17)),
                         1: Observation(box=(13, 35, 17, 17))})
        r = self.book.save(a, replace(x, **overrides), "주석")
        return self.accept(r)

    def accept(self, r):
        b = self.book
        r = b.transition(r.id, r.rev, "submitted", "주석")
        return b.transition(r.id, r.rev, "approved", "검수")

    def scenario(self):
        a, b, c, d = [self.original(i) for i in range(4)]
        self.p.update(b, role="reference")
        r = self.approved(a, "E17", notes="판정 보완, 두 줄\n두 번째 줄")
        self.approved(b, "e17")
        self.approved(c, "E18", safe=True)
        self.approved(d, "E19", outcome="unknown", risk="unknown", contact=None,
                      evidence="none", basis="기록 종료")
        self.p.align(a, b, [[1, 2], [9, 10]])
        self.p.save_mark(a, "출발", 0, 4)
        m = render(self.p, a, "좌우 반전", Recipe(0, 12, Look(mirror=True)))
        self.p.update(m, rights="allowed")
        self.accept(self.book.latest(m)[0])
        return a, b, c, d, m, r


class BackgroundReviewTests(Workspace):
    def composite(self, source, plate):
        m = Motion("remove", {0: Box(11, 34, 18, 18), 11: Box(22, 34, 18, 18)}, {}, (plate, 0))
        child = render(self.p, source, "합성", Recipe(0, 12, motion=m))
        self.p.update(child, rights="allowed")
        return child

    def observe(self, a):
        return self.accept(self.book.save(a, Label("화면", "공", "기준 1", 0, 10, basis="모의 합성 관찰"), "작성"))

    def test_nested_background_clock_holds_approval_and_export(self):
        from visualreflex.exchange import export_research, import_events
        a, b, c = self.original(0), self.original(1), self.original(2)
        first = self.composite(b, c)
        second = self.composite(a, first)
        mirror = render(self.p, second, "반전", Recipe(0, 12, Look(mirror=True)))
        self.p.update(mirror, rights="allowed")
        observation = self.observe(mirror)
        policy = Policy(composites=True)
        version = freeze(self.p, "고정", plan(self.p, policy))
        stable = snapshot(self.p, version)
        bg = stable["tables"]["revisions"][-1]["evidence_context"]["backgrounds"]
        self.assertEqual([r[0] for r in bg], sorted([b, c]))
        folder = self.root / "배경 사용"
        export_research(self.p, version, folder)
        timeline = self.p.index(c).timeline
        capture = dict(version=1, source_sha256=self.p.asset(c)["sha256"], stream=0,
                       time_base=str(timeline.base), clock_id="bg", reference="exposure_start",
                       rows=[[i, s.pts, "measured", i*10, i*10+1, "모의"] for i, s in enumerate(timeline.stamps)])
        capture["sha256"] = digest(capture)
        self.p.save_work(c, "capture", capture)
        self.assertTrue(self.book.get(observation.id).stale)
        self.assertEqual(verify_project(self.p)["stale"], 1)
        self.assertTrue(review_export(self.p, stable)[1])
        with self.assertRaisesRegex(ValueError, "사용권·승인·근거 변경"):
            export_research(self.p, version, self.root / "재출력")
        with self.assertRaisesRegex(ValueError, "계보·편집·역할·촬영"):
            import_events(self.p, folder / "events.jsonl", "검수")
        self.p.save_work(c, "capture", None)
        self.assertFalse(self.book.get(observation.id).stale)
        self.p.update(b, origin="recording")
        self.assertTrue(self.book.get(observation.id).stale)
        self.assertFalse(plan(self.p, policy).inputs)

    def test_older_archive_restores_without_reactivating_an_unbound_approval(self):
        a, b = self.original(0), self.original(1)
        child = self.composite(a, b)
        policy = Policy(composites=True)
        with patch.object(_Context, "background_roots", return_value=()):
            event = self.observe(child)
            v = freeze(self.p, "이전", plan(self.p, policy))
            folder = export_bundle(self.p, v, self.root / "이전 보관")
        old = snapshot(self.p, v)
        copy = restore_bundle(folder, self.root / "다시 열기")
        self.assertEqual(snapshot(copy, v), old)
        self.assertTrue(review_export(copy, old)[1])
        book = LabelBook(copy)
        self.assertTrue(book.get(event.id).stale)
        self.assertFalse(plan(copy, policy).inputs)
        draft = book.save(child, event.label, "작성", annotation=event.id, expected=event.rev, reason="배경 확인")
        self.assertFalse(draft.stale)
        submitted = book.transition(event.id, draft.rev, "submitted", "작성")
        book.transition(event.id, submitted.rev, "approved", "검수")
        self.assertEqual(plan(copy, policy).inputs, {child})
        self.assertTrue(review_export(copy, old)[1])
        self.assertEqual(verify_project(copy)["stale"], 0)

    def test_reused_source_needs_no_extra_camera_and_wrong_proof_is_rejected(self):
        source, other = self.original(0), self.original(1)
        same = self.observe(self.composite(source, source))
        separate = self.observe(self.composite(source, other))
        with self.p.db(True) as db:
            def proof(r):
                row = db.execute("SELECT evidence_context FROM revisions WHERE annotation=? AND rev=1", (r.id,))
                return json.loads(row.fetchone()[0])
            self.assertNotIn("backgrounds", proof(same))
            invalid = proof(separate)
            invalid["backgrounds"][0][0] = source
            db.execute("UPDATE revisions SET evidence_context=? WHERE annotation=?", (dumps(invalid), separate.id))
        with self.assertRaisesRegex(ValueError, "원본 식별자"):
            verify_project(self.p)


class ReleaseTests(Workspace):
    def test_roundtrip_full_project_and_splits(self):
        a, b, c, d, m, _ = self.scenario()
        preview = plan(self.p)
        self.assertEqual(preview.assignment[a], preview.assignment[b])
        self.assertEqual(preview.assignment[a], preview.assignment[m])
        self.assertEqual(preview.inputs, {a, c, d, m})
        self.assertEqual(len(set(preview.assignment.values())), 3)
        self.assertEqual(preview.graph.audit(preview.assignment), [])
        self.assertEqual(len(preview.events), 3)
        self.assertEqual(plan(self.p, Policy(task="risk")).inputs, {a, c, m})
        release = freeze(self.p, "검증판", preview)
        with self.assertRaises(ValueError):
            freeze(self.p, "검증판", preview)
        values = snapshot(self.p, release)
        folder = export_bundle(self.p, release, self.root / "사본")
        copy = restore_bundle(folder, self.root / "새 작업")
        self.assertEqual(copy.id, self.p.id)
        self.assertEqual(snapshot(copy, release), values)
        self.assertEqual(versions(self.p), versions(copy))
        self.assertEqual(copy.marks(a), self.p.marks(a))
        self.assertEqual(copy.alignment(b, a), self.p.alignment(b, a))
        self.assertEqual(copy.mapping(m), self.p.mapping(m))
        self.assertEqual(copy.index(m).records(), self.p.index(m).records())
        self.assertEqual(LabelBook(copy).latest(), self.book.latest())
        self.assertEqual(plan(copy).assignment, preview.assignment)
        self.assertEqual(verify_project(copy)["frames"], 60)
        copy.path(a).unlink()
        self.assertTrue(self.p.path(a).exists())
        self.assertTrue((folder / "media" / self.p.path(a).name).exists())

    def test_frozen_history_and_pinned_exposures(self):
        a, b, c, d, _, r = self.scenario()
        old = plan(self.p)
        first = freeze(self.p, "v1", old)
        before = snapshot(self.p, first)
        self.book.save(a, replace(r.label, notes="정정"), "수정", annotation=r.id, expected=r.rev, reason="정정")
        self.p.update(c, name="교정된 이름")
        self.assertEqual(snapshot(self.p, first), before)
        self.assertNotIn(a, plan(self.p).inputs)
        nxt = plan(self.p, Policy(seed=664))
        self.assertEqual(nxt.assignment, old.assignment)
        second = freeze(self.p, "v2", nxt)
        self.assertEqual(snapshot(self.p, second)["previous"], digest(before))
        self.assertEqual(audit_version(self.p, first), [])
        # A newly discovered side recording creates a link across frozen exposures.
        self.p.update(d, session=self.p.asset(b)["session"])
        later = plan(self.p)
        self.assertTrue(later.issues)
        self.assertTrue(audit_version(self.p, first))
        with self.assertRaisesRegex(ValueError, "고정"):
            freeze(self.p, "v3", later)
        self.assertEqual(len(versions(self.p)), 2)

    def test_audit_checks_old_snapshots_and_detects_deletions(self):
        self.approved(self.original(0), "E")
        a, b, c = [freeze(self.p, name, plan(self.p)) for name in ("1", "2", "3")]
        self.assertEqual(verify_project(self.p)["versions"], 3)
        original = snapshot(self.p, a)
        with self.p.db(True) as db:
            db.execute("UPDATE releases SET snapshot=x'ff' WHERE id=?", (a,))
        with self.assertRaisesRegex(ValueError, "지문"):
            verify_project(self.p)
        with self.p.db(True) as db:
            db.execute("UPDATE releases SET snapshot=? WHERE id=?", (pack(original), a))
            db.execute("DELETE FROM releases WHERE id=?", (b,))
        with self.assertRaisesRegex(ValueError, "연결"):
            verify_project(self.p)
        with self.p.db(True) as db:
            db.execute("DELETE FROM releases WHERE id=?", (c,))
        with self.assertRaisesRegex(ValueError, "지문"):
            plan(self.p)
        with self.assertRaisesRegex(ValueError, "지문"):
            verify_project(self.p)

    def test_standalone_later_snapshot_continues_its_own_verified_chain(self):
        self.approved(self.original(0), "E")
        freeze(self.p, "하나", plan(self.p))
        b = freeze(self.p, "둘", plan(self.p))
        backup = export_bundle(self.p, b, self.root / "백업")
        p = restore_bundle(backup, self.root / "별도")
        self.assertEqual(verify_project(p)["versions"], 1)
        freeze(p, "셋", plan(p))
        self.assertEqual(verify_project(p)["versions"], 2)

    def test_cross_split_composite_is_blocked(self):
        a, _, c, _, _, _ = self.scenario()
        freeze(self.p, "기준", plan(self.p))
        motion = Motion("remove", {0: Box(11, 34, 18, 18), 8: Box(19, 34, 18, 18)}, {}, (c, 0))
        render(self.p, a, "교차 합성", Recipe(0, 9, motion=motion))
        self.assertTrue(plan(self.p).issues)

    def test_early_version_audits_all_later_exposures(self):
        from visualreflex.exchange import export_research
        a = self.original(0)
        self.approved(a, "열기")
        first = freeze(self.p, "초기", plan(self.p, Policy(group_sessions=False)))
        b = self.original(1)
        self.approved(b, "새 사건")
        later = freeze(self.p, "후속", plan(self.p))
        self.assertFalse(audit_version(self.p, first))
        self.p.update(b, session=self.p.asset(a)["session"])
        for version in [first, later]:
            self.assertTrue(audit_version(self.p, version))
            with self.assertRaisesRegex(ValueError, "고정"):
                export_research(self.p, version, self.root / "누수")
        self.assertFalse((self.root / "누수").exists())

    def test_first_contact_ranges_must_overlap_on_same_root(self):
        a = self.original(0)
        self.approved(a, "E17", contact=(6, 7))
        child = render(self.p, a, "반전", Recipe(0, 12, Look(mirror=True)))
        self.p.update(child, rights="allowed")
        second = self.approved(child, "E17", contact=(2, 3))
        self.assertFalse(plan(self.p, Policy(task="contact")).inputs)
        self.accept(self.book.save(child, replace(second.label, contact=(5, 7)), "교정",
                                   annotation=second.id, expected=second.rev, reason="첫 접촉 확인"))
        self.assertEqual(plan(self.p).inputs, {a, child})
        side = self.original(1)
        self.approved(side, "E17", contact=(2, 3))
        self.assertEqual(plan(self.p).inputs, {a, child, side})

    def test_first_contact_lost_between_sampled_frames(self):
        a = self.original(0)
        r = self.approved(a, "E17", contact=(3, 4))
        c = render(self.p, a, "두 장 간격", Recipe(0, 12, stride=2))
        self.p.update(c, rights="allowed")
        q = replace(r.label, stop=5, contact=(1, 3))
        self.accept(self.book.save(c, q, "별도 주석"))
        self.assertFalse(plan(self.p, Policy(task="contact")).inputs)

    def test_different_target_box_conflict_prevents_freeze(self):
        a = self.original(0)
        self.approved(a, "E1")
        self.approved(a, "E1", target="다른 표적", track={0: Observation(box=(13, 35, 17, 17))})
        with self.assertRaisesRegex(ValueError, "다른 박스"):
            freeze(self.p, "박스 충돌", plan(self.p))

    def test_visibility_first_seen_and_observed_point_across_targets(self):
        a = self.original(0)
        self.approved(a, "E1")
        self.approved(a, "E1", target="대상 2", first_seen=None, track={
            0: Observation("unknown"), 1: Observation(point=(19, 43))})
        self.assertFalse(plan(self.p).issues)
        self.approved(a, "E1", target="대상 3", first_seen=None, track={
            0: Observation(point=(21, 43)), 1: Observation("outside")})
        preview = plan(self.p)
        self.assertIn("관측점", " ".join(preview.warnings))
        self.assertIn("보임", " ".join(preview.issues))
        self.approved(a, "E1", target="대상 4", first_seen=4, track={
            5: Observation(box=(12, 35, 17, 17))})
        self.assertIn("첫 가시 장", " ".join(plan(self.p, Policy(task="box")).issues))

    def test_first_seen_can_differ_across_disjoint_intervals(self):
        a = self.original(0)
        self.approved(a, "E1", start=0, stop=4, contact=None)
        self.approved(a, "E1", target="대상 2", start=4, first_seen=6, track={})
        self.assertFalse(plan(self.p).issues)

    def test_stale_preview_rejected_and_research_holdouts(self):
        p = self.p
        a = self.original(0)
        self.assertTrue(plan(p).issues)
        self.approved(a, "E1")
        preview = plan(p)
        self.assertTrue(preview.warnings)
        p.update(a, rights="local")
        with self.assertRaises(ValueError):
            freeze(p, "타이밍", preview)
        self.assertFalse(plan(p).inputs)
        self.assertEqual(plan(p, Policy(local=True)).inputs, {a})
        p.update(a, rights="pending")
        self.assertFalse(plan(p, Policy(local=True)).inputs)
        p.update(a, rights="allowed")
        self.assertFalse(plan(p, Policy(simulations=False)).inputs)
        b = self.original(1)
        self.approved(b, "E1", safe=True)
        self.assertFalse(plan(p).inputs)
        self.assertIn("판정 충돌", " ".join(plan(p).excluded.values()))

    def test_raw_index_and_label_status_tampering(self):
        a = self.original(0)
        r = self.approved(a, "E1")
        preview = plan(self.p)
        samples = self.p.index(a).records()
        samples[0][3] ^= 8
        with self.p.db(True) as db:
            db.execute("UPDATE frame_index SET samples=? WHERE asset=?", (pack(samples), a))
        with self.assertRaisesRegex(ValueError, "지문"):
            freeze(self.p, "금지", preview)
        self.assertFalse(versions(self.p))
        with self.p.db(True) as db:
            db.execute("UPDATE revisions SET state='approved' WHERE annotation=? AND rev=1", (r.id,))
        with self.assertRaisesRegex(ValueError, "검수 순서"):
            verify_project(self.p)

    def test_reference_clock_change_requires_new_review(self):
        a, side = self.original(1), self.original(2)
        self.p.update(a, origin="recording")
        self.p.update(side, origin="recording", role="reference")
        self.p.align(a, side, [[0, 0], [8, 8]])
        r = self.approved(a, "E1", evidence="reference", reference=side)
        old = plan(self.p)
        self.p.align(a, side, [[0, 3], [8, 11]])
        self.assertTrue(self.book.get(r.id).stale)
        self.assertFalse(plan(self.p).inputs)
        with self.assertRaises(ValueError):
            freeze(self.p, "이전 근거", old)
        second = self.book.save(a, r.label, "교정", annotation=r.id, expected=r.rev, reason="시계 맞춤")
        self.accept(second)
        before = plan(self.p)
        self.p.save_mark(a, "구간 추가", 0, 5)
        with self.assertRaisesRegex(ValueError, "미리보기"):
            freeze(self.p, "구간 변경", before)
        self.assertTrue(freeze(self.p, "새 근거", plan(self.p)))

    def test_moving_parent_event_rejects_stale_child_retarget(self):
        a = self.original(1)
        r = self.approved(a, "E1", stop=5, contact=(3,4))
        child = render(self.p, a, "반전", Recipe(0, 5, Look(mirror=True)))
        derived = self.accept(self.book.latest(child)[0])
        for start, stop, contact in [(0, 5, (1,2)), (7, 11, (9,10))]:
            new = replace(r.label, start=start, stop=stop, contact=contact, first_seen=None, track={})
            r = self.accept(self.book.save(a, new, "수정", annotation=r.id, expected=r.rev, reason="구간 변경"))
            self.assertTrue(self.book.get(derived.id).stale)
            with self.assertRaises(ValueError):
                self.book.save(child, derived.label, "검수", annotation=derived.id, expected=derived.rev,
                               reason="상위 판본 확인")
        with self.assertRaisesRegex(ValueError, "남아 있지"):
            self.book.refresh(derived.id, derived.rev, "검수")
        self.assertEqual(verify_project(self.p)["stale"], 1)

    def test_no_relabeling_intervention_and_revision_is_required(self):
        a = self.original(0)
        src = self.approved(a, "E1", outcome="clear", risk="unknown", contact=None,
                            intervention="intervened", basis="실험 중 개입")
        with self.assertRaises(ValueError):
            self.book.transition(src.id, None, "withdrawn", "다른 작업", "명시적 None")
        m = render(self.p, a, "반전", Recipe(0, 12, Look(mirror=True)))
        child = self.book.latest(m)[0]
        with self.assertRaisesRegex(ValueError, "개입"):
            self.book.save(m, replace(child.label, intervention="none"), "검수자",
                           annotation=child.id, expected=child.rev, reason="개입 조건 변경")
        b = self.original(1)
        self.approved(b, "E1", safe=True)
        self.assertFalse(plan(self.p).inputs)

    def test_resize_edge_points_do_not_block_parent_approvals(self):
        a = self.original(1)
        child = render(self.p, a, "먼저", Recipe(0, 12, Look(size=(80,45))))
        self.approved(a, "E1", track={0: Observation(point=(0, 0)), 1: Observation(point=(159, 89))})
        sibling = render(self.p, a, "나중", Recipe(0, 12, Look(size=(80,45))))
        for asset in (child, sibling):
            r, = self.book.latest(asset)
            self.assertEqual(r.label.track[0].point, (0, 0))
            self.assertEqual(r.label.track[1].point, (79, 44))
            self.assertEqual(r.label.first_seen, 0)

    def test_fraction_equivalent_speed_keeps_proposed_risk(self):
        a = self.original(1)
        self.approved(a, "E1")
        for speed in ["1", "1.0", "2/2", "3/3", "1e0"]:
            child = render(self.p, a, speed, Recipe(0, 12, speed=speed))
            self.assertEqual(self.p.asset(child)["kind"], "view")
            self.assertEqual(self.book.latest(child)[0].label.risk, "danger")
        old = json.loads(self.p.asset(child)["recipe"])
        self.assertEqual(old["edit"]["speed"], "1e0")
        with self.p.db(True) as db:
            db.execute("UPDATE assets SET kind='retimed' WHERE id=?", (child,))
        self.assertEqual(verify_project(self.p)["assets"], 6)

    def test_historical_sync_cannot_refer_to_nonexistent_frames(self):
        a, ref = self.original(0), self.original(1)
        self.p.update(a, origin="recording")
        self.p.update(ref, role="reference", origin="recording")
        self.p.align(a, ref, [[0, 0]])
        r = self.approved(a, "다른 시점", evidence="reference", reference=ref)
        self.p.align(a, ref, [[1, 0]])
        self.accept(self.book.save(a, r.label, "작성", annotation=r.id, expected=r.rev, reason="기준 교정"))
        with self.p.db(True) as db:
            context = json.loads(db.execute("SELECT evidence_context FROM revisions WHERE rev=1").fetchone()[0])
            context["alignment"][a] = [[100, 200]]
            db.execute("UPDATE revisions SET evidence_context=? WHERE rev<=3", (dumps(context),))
        with self.assertRaisesRegex(ValueError, "동기화"):
            verify_project(self.p)

    def test_unregistered_media_are_reported_and_preserved(self):
        self.original(1)
        extra = self.p.root / "media" / "완료 전 중단.mov"
        extra.write_bytes("미완료".encode())
        self.assertEqual(verify_project(self.p)["unregistered_media"], [extra.name])
        self.assertTrue(extra.exists())

    def test_move_after_verification_aborts_audit_and_freeze(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "A")
        self.approved(b, "B")
        original = self.p.path(a)
        moved = self.root / "임시.mov"
        for phase, at in (("보관본 확인", 2), ("판본 고정", 1)):
            def move(step, i, total):
                if step == phase and i == at:
                    original.rename(moved)
            with self.assertRaisesRegex(ValueError, "사라졌습니다"):
                if at == 2:
                    verify_project(self.p, move)
                else:
                    freeze(self.p, "불완전", plan(self.p), move)
            self.assertFalse(versions(self.p))
            moved.rename(original)
        self.assertEqual(verify_project(self.p)["versions"], 0)

    def test_archive_reserved_paths_links_and_semantic_tampering(self):
        a, _, _, _, m, _ = self.scenario()
        release = freeze(self.p, "v1", plan(self.p))
        folder = export_bundle(self.p, release, self.root / "사본")
        target = self.root / "복원"
        manifest = folder / "manifest.json"
        original = manifest.read_bytes()
        manifest.write_bytes(original + b"!")
        with self.assertRaisesRegex(ValueError, "지문"):
            restore_bundle(folder, target)
        for name in ("suffix", "mapping", "leak", "parent", "mask", "fields", "clock"):
            with self.subTest(variant=name):
                value = json.loads(original)
                rows = value["tables"]
                if name == "suffix":
                    rows["assets"][0]["suffix"] = "/../../outside"
                if name == "mapping":
                    next(x for x in rows["frame_index"] if x["asset"] == m)["mapping"][0][0] += 1
                if name == "leak":
                    value["assignment"][m] = "train" if value["assignment"][a] != "train" else "test"
                if name == "parent":
                    rows["parents"].clear()
                if name == "mask":
                    next(x for x in rows["assets"] if x["id"] == m)["recipe"]["edit"]["look"]["mirror"] = False
                if name == "fields":
                    rows["assets"][0]["_extra"] = True
                if name == "clock":
                    value["capture"][a] = {"unverified": True}
                manifest.write_text(dumps(value), encoding="utf-8")
                (folder / "manifest.sha256").write_text(digest(value))
                with self.assertRaises(ValueError):
                    restore_bundle(folder, target)
                self.assertFalse(target.exists())
        manifest.write_bytes(original)
        (folder / "manifest.sha256").write_text(digest(json.loads(original)))
        path = folder / "media" / self.p.path(a).name
        path.unlink()
        path.symlink_to(self.p.path(a))
        with self.assertRaises(ValueError):
            restore_bundle(folder, target)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.root.glob(".vrstage-*")), [])

    def test_cancel_freeze_export_restore_and_retain_original(self):
        self.scenario()
        def cancel(what):
            def stop(phase, i, count):
                if phase == what:
                    raise Cancelled()
            return stop
        with self.assertRaises(Cancelled):
            freeze(self.p, "v1", plan(self.p), cancel("판본 고정"))
        self.assertFalse(versions(self.p))
        release = freeze(self.p, "v1", plan(self.p))
        path = self.root / "사본"
        with self.assertRaises(Cancelled):
            export_bundle(self.p, release, path, cancel("프로젝트에 복사"))
        self.assertFalse(path.exists())
        export_bundle(self.p, release, path)
        with self.assertRaises(FileExistsError):
            export_bundle(self.p, release, path)
        with self.assertRaisesRegex(ValueError, "바깥"):
            restore_bundle(path, path / "새 작업")
        to = self.root / "복원"
        with self.assertRaises(Cancelled):
            restore_bundle(path, to, cancel("전체 왕복 확인"))
        self.assertFalse(to.exists())
        self.assertEqual(list(self.root.glob(".vrstage-*")), [])
