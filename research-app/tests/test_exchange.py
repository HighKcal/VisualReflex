"""The research delivery and draft import must not bypass the project lineage."""
from copy import deepcopy
from dataclasses import replace
from fractions import Fraction
import json
from unittest.mock import patch

import cv2

from test_releases import Workspace
from visualreflex.audit import verify_project
from visualreflex.coco import import_coco
from visualreflex.dataset import Policy, plan
from visualreflex.duplicates import save_decision
from visualreflex.edit import Recipe
from visualreflex.effects import Look
from visualreflex.exchange import (
    _frames, compare_releases, event_rows, export_research, import_events, read_events, verify_research, write_events,
)
from visualreflex.labels import LabelBook
from visualreflex.media import Cancelled
from visualreflex.project import Project, uid
from visualreflex.releases import audit_version, export_bundle, freeze, restore_bundle, review_export, snapshot
from visualreflex.render import render


class ExchangeTests(Workspace):
    def clone_videos(self, *assets):
        copy = Project.create(self.root / "두 번째 프로젝트")
        ids = []
        for a in assets:
            info = self.p.asset(a)
            other = copy.import_video(self.p.path(a))
            copy.update(other, origin=info["origin"], role=info["role"], rights=info["rights"])
            ids.append(other)
        return copy, ids

    def test_research_approved_only_pixel_frame_files_and_checks(self):
        a, b, c, d, m, r = self.scenario()
        version = freeze(self.p, "확인", plan(self.p))
        folder = self.root / "학습 자료"
        result = export_research(self.p, version, folder)
        self.assertEqual(result, dict(frames=40, labels=4, boxes=8))
        self.assertEqual(verify_research(self.p, version, folder), result)
        self.assertEqual(read_events(folder / "events.csv"), read_events(folder / "events.jsonl"))
        frames = [json.loads(line) for line in (folder / "frames.jsonl").read_text().splitlines()]
        self.assertEqual({f["asset"] for f in frames}, {a, c, d, m})
        self.assertEqual({f["source_root"] for f in frames}, {a, c, d})
        self.assertEqual({f["split"] for f in frames}, {"train", "val", "test"})
        self.assertTrue(all(f["source_ordinal"] == f["ordinal"] < 10 for f in frames))
        self.assertEqual({f["split"] for f in frames if f["asset"] in {a, m}}, {"train"})
        for x in frames:
            self.assertNotIn("outcome", x)
            self.assertNotIn("risk", x)
            self.assertNotIn("contact", x)
            self.assertNotIn(b, x["file_name"])
        self.assertNotIn(b, (folder / "dataset.json").read_text())
        self.assertNotIn("모의 접촉 지정", (folder / "frames.jsonl").read_text())
        raw = folder / frames[0]["file_name"]
        self.assertEqual(cv2.imread(str(raw)).shape, (90, 160, 3))
        another = self.root / "동일 판본"
        export_research(self.p, version, another)
        for path in folder.rglob("*"):
            if path.is_file():
                self.assertEqual(path.read_bytes(), (another / path.relative_to(folder)).read_bytes())
        with self.assertRaises(FileExistsError):
            export_research(self.p, version, another)
        self.p.update(a, rights="pending")
        with self.assertRaises(ValueError):
            export_research(self.p, version, self.root / "새 자료")
        self.assertEqual(verify_research(self.p, version, folder), result)
        self.p.update(a, rights="allowed")
        self.book.save(a, replace(r.label, notes="교정"), "다시", annotation=r.id,
                       expected=r.rev, reason="오류 확인")
        with self.assertRaises(ValueError):
            export_research(self.p, version, self.root / "새 자료")

    def test_csv_and_jsonl_draft_import_idempotent_and_no_resurrection(self):
        a, b = self.original(0), self.original(1)
        x = self.approved(a, "1", notes=" =HYPERLINK(1)\n,\t\"안녕\"", basis="'원래 작은따옴표")
        self.approved(b, "@사건", outcome="unknown", risk="unknown", contact=None, evidence="none",
                      notes="+모의", basis="자료 부족")
        version = freeze(self.p, "실험", plan(self.p))
        folder = self.root / "자료"
        export_research(self.p, version, folder)
        csv, js = folder / "events.csv", folder / "events.jsonl"
        self.assertEqual(read_events(csv), event_rows(snapshot(self.p, version)))
        self.assertEqual(read_events(csv), read_events(js))
        text = csv.read_text(encoding="utf-8-sig")
        for s in ["'@사건", "''원래 작은따옴표", "' =HYPERLINK(1)", "'+모의"]:
            self.assertIn(s, text)
        copy, (other, _) = self.clone_videos(a, b)
        self.assertEqual(import_events(copy, csv, "수입"), {"drafts": 2, "unchanged": 0})
        self.assertEqual(import_events(copy, js, "수입"), {"drafts": 0, "unchanged": 2})
        book = LabelBook(copy)
        draft = book.get(x.id)
        self.assertEqual(draft.asset, other)
        self.assertEqual(draft.label, x.label)
        self.assertEqual((draft.rev, draft.state), (1, "draft"))
        self.assertTrue(draft.warnings)
        self.assertFalse(plan(copy).inputs)
        self.assertEqual(verify_project(copy)["annotations"], 2)
        book.transition(draft.id, 1, "withdrawn", "수입", "잘못 지정")
        with self.assertRaisesRegex(ValueError, "철회"):
            import_events(copy, js, "수입")
        self.assertEqual(len(book.latest()), 2)

    def test_mixed_flat_import_conserves_group_even_after_separate_reexports(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "시점 A")
        self.approved(b, "동일 투척의 다른 이름")
        save_decision(self.p, a, b, "together", "함께 촬영")
        key = freeze(self.p, "연결", plan(self.p))
        output = self.root / "연구"
        export_research(self.p, key, output)
        rows = read_events(output / "events.csv")
        final, target = self.clone_videos(a, b)
        for i, asset in enumerate([a, b]):
            step = Project.create(self.root / f"중간{i}")
            x = step.import_video(self.p.path(asset))
            step.update(x, rights="allowed", origin="simulation")
            book = LabelBook(step)
            if i:
                import_coco(step, x, output / "annotations" / "instances_train.json", "박스")
            else:
                path = self.root / "첫째.csv"
                write_events(path, [r for r in rows if r["asset"] == asset])
                import_events(step, path, "가져오기")
            r, = book.latest()
            r = book.save(x, replace(r.label, basis="그림 점검"), "작성", annotation=r.id,
                          expected=r.rev, reason="시점별 검수")
            r = book.transition(r.id, r.rev, "submitted", "작성")
            book.transition(r.id, r.rev, "approved", "검수")
            key = freeze(step, "중간판", plan(step))
            backup = export_bundle(step, key, self.root / f"백업{i}")
            copy = restore_bundle(backup, self.root / f"복원{i}")
            path = self.root / f"반출{i}.jsonl"
            write_events(path, event_rows(snapshot(copy, key)))
            import_events(final, path, "최종")
        preview = plan(final, Policy(group_sessions=False))
        self.assertEqual(len(set(preview.graph.groups.values())), 1)
        self.assertIn("가져온 묶음", " ".join(preview.graph.reasons(target[0])))

    def test_partial_imports_across_expanding_versions_keep_earliest_group(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "하나")
        self.approved(b, "옆면")
        save_decision(self.p, a, b, "together")
        key = freeze(self.p, "첫 촬영", plan(self.p))
        before = next(r for r in event_rows(snapshot(self.p, key)) if r["asset"] == a)
        for i in (2, 3):
            c = self.original(i)
            self.approved(c, f"다른 각도 {i}")
            save_decision(self.p, b, c, "together")
            key = freeze(self.p, f"각도 {i}", plan(self.p))
        self.assertEqual(verify_project(self.p)["versions"], 3)
        backup = export_bundle(self.p, key, self.root / "후속 보관본")
        p = restore_bundle(backup, self.root / "후속")
        after = next(r for r in event_rows(snapshot(p, key)) if r["asset"] == b)
        self.assertNotEqual(before["group"], after["group"])
        self.assertIn(before["group"], after["source_groups"])
        combined, (left, right) = self.clone_videos(a, b)
        for n, r in enumerate((before, after)):
            path = self.root / f"분리{n}.csv"
            write_events(path, [r])
            import_events(combined, path, "검수")
        groups = plan(combined).graph.groups
        self.assertEqual(groups[left], groups[right])

    def test_single_imported_view_matches_local_historical_group_and_survives_restore(self):
        a, b, c = [self.original(i) for i in range(3)]
        for key in (a, b):
            self.approved(key, "같은 사건")
        old = freeze(self.p, "정면과 측면", plan(self.p))
        anchor = snapshot(self.p, old)["groups"][a]
        self.approved(c, "다른 이름의 옆면")
        save_decision(self.p, a, c, "together")
        newer = freeze(self.p, "한 시점 추가", plan(self.p))
        partial = self.root / "옆면.csv"
        row = next(item for item in event_rows(snapshot(self.p, newer)) if item["asset"] == c)
        self.assertIn(anchor, row["source_groups"])
        write_events(partial, [row])
        receiver, (x, y) = self.clone_videos(a, b)
        self.p, self.book = receiver, LabelBook(receiver)
        self.approved(x, "다른 실험 ID")
        self.approved(y, "다른 실험 ID")
        self.assertEqual(plan(receiver).graph.groups[x], anchor)
        freeze(receiver, "처음", plan(receiver, Policy(ratios=(0, 0, 1))))
        next_view = self.original(4)
        self.approved(next_view, "다른 실험 ID")
        second = freeze(receiver, "다른 확장", plan(receiver))
        self.assertNotEqual(snapshot(receiver, second)["groups"][x], anchor)
        side = self.original(2)
        import_events(receiver, partial, "결합")
        self.accept(self.book.latest(side)[0])
        before = receiver.rows("SELECT * FROM import_groups")
        preview = plan(receiver)
        self.assertEqual(set(preview.assignment.values()), {"test"})
        self.assertFalse(preview.issues)
        self.assertIn((x, anchor), preview.graph.resolved)
        self.assertEqual(before, receiver.rows("SELECT * FROM import_groups"))

        def cancel(phase, i, total):
            if phase == "판본 고정" and i == total:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            freeze(receiver, "취소", preview, cancel)
        self.assertEqual(before, receiver.rows("SELECT * FROM import_groups"))
        release = freeze(receiver, "합치기", preview)
        frozen = snapshot(receiver, release)
        self.assertIn(dict(asset=x, group_sha256=anchor), frozen["tables"]["import_groups"])
        bundle = export_bundle(receiver, release, self.root / "복원용")
        restored = restore_bundle(bundle, self.root / "복원")
        self.assertEqual(snapshot(restored, release), frozen)
        self.assertEqual(plan(restored).graph.groups, preview.graph.groups)
        self.assertFalse(review_export(restored, frozen)[1])

    def test_new_flat_evidence_revokes_previously_split_local_versions(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "송신 전면")
        freeze(self.p, "기존 한 편", plan(self.p))
        self.approved(b, "송신 측면")
        save_decision(self.p, a, b, "together")
        out = self.root / "송신"
        export_research(self.p, freeze(self.p, "두 시점", plan(self.p)), out)
        self.p, (x, y) = self.clone_videos(a, b)
        self.book = LabelBook(self.p)
        self.approved(x, "수신 전면")
        self.approved(y, "수신 측면")
        old = freeze(self.p, "이미 노출된 양쪽", plan(self.p, assignment={x: "train", y: "test"}))
        self.assertFalse(audit_version(self.p, old))
        import_coco(self.p, y, out / "annotations" / "instances_train.json", "재검토")
        self.assertTrue(audit_version(self.p, old))
        self.assertTrue(review_export(self.p, snapshot(self.p, old))[1])
        self.assertTrue(plan(self.p).issues)
        with self.assertRaises(ValueError):
            export_research(self.p, old, self.root / "누수")
        self.assertFalse((self.root / "누수").exists())

    def test_imported_derivative_needs_original_approval_and_tracks_withdrawal(self):
        from shutil import copytree
        a = self.original(0)
        b = render(self.p, a, "반사", Recipe(0, 12, Look(mirror=True)))
        self.p.update(b, rights="allowed")
        blank = Project(copytree(self.p.root, self.root / "빈 자료"))
        r = self.approved(a, "투척 1")
        child = self.accept(self.book.latest(b)[0])
        key = freeze(self.p, "두 장면", plan(self.p))
        rows = sorted(event_rows(snapshot(self.p, key)), key=lambda row: row["asset"] == a)
        self.assertEqual(rows[0]["parent"], r.id)
        self.assertEqual(rows[0]["parent_rev"], r.rev)
        partial = self.root / "누락.csv"
        write_events(partial, rows[:1])
        with self.assertRaisesRegex(ValueError, "상위"):
            import_events(blank, partial, "시험")
        self.assertEqual(blank.rows("SELECT * FROM import_groups"), [])
        path = self.root / "뒤부터.csv"
        write_events(path, rows)
        self.assertEqual(import_events(blank, path, "작성")["drafts"], 2)
        self.assertEqual(verify_project(blank)["stale"], 1)
        self.book = book = LabelBook(blank)
        draft = book.get(child.id)
        self.assertEqual((draft.parent, draft.parent_rev), (r.id, 1))
        with self.assertRaisesRegex(ValueError, "근거"):
            self.accept(draft)
        original = self.accept(book.get(r.id))
        self.assertEqual(len(book.latest(b)), 1)
        revised = book.save(b, draft.label, "다시 확인", annotation=draft.id, expected=draft.rev,
                            reason="원본과 대조")
        self.assertEqual(revised.parent_rev, original.rev)
        self.accept(revised)
        self.assertEqual(plan(blank).inputs, {a, b})
        new = freeze(blank, "재검수", plan(blank))
        book.transition(original.id, original.rev, "withdrawn", "검수", "잘못된 근거")
        self.assertTrue(book.get(child.id).stale)
        self.assertNotIn(child.id, plan(blank).included)
        self.assertEqual(verify_project(blank)["stale"], 1)
        with self.assertRaises(ValueError):
            export_research(blank, new, self.root / "사용 불가")

    def test_authorized_manual_csv_correction_is_always_a_draft(self):
        a = self.original(1)
        r = self.approved(a, "E1")
        value = snapshot(self.p, freeze(self.p, "판본", plan(self.p)))
        rows = event_rows(value)
        rows[0]["data"]["notes"] = "주석 도구에서 교정"
        file = self.root / "교정.csv"
        write_events(file, rows)
        with self.assertRaisesRegex(ValueError, "기존 ID"):
            import_events(self.p, file, "다른 사람")
        copy, _ = self.clone_videos(a)
        self.assertEqual(import_events(copy, file, "교정")["drafts"], 1)
        self.assertEqual(LabelBook(copy).get(r.id).label.notes, "주석 도구에서 교정")
        self.assertFalse(plan(copy).inputs)

    def test_original_lineage_even_when_all_output_pixels_are_identical(self):
        a, wrong = self.original(0), self.original(1)
        recipe = Recipe(0, 12, Look(cover=(0, 0, 160, 90)))
        hidden = render(self.p, a, "전체 가림", recipe)
        self.p.update(hidden, rights="allowed")
        self.approved(hidden, "E1", first_seen=None, track={})
        version = freeze(self.p, "동일한 사진", plan(self.p))
        file = self.root / "단독.jsonl"
        write_events(file, event_rows(snapshot(self.p, version)))
        copy, (other,) = self.clone_videos(wrong)
        x = render(copy, other, "다른 영상이 가림", recipe)
        self.assertEqual(self.p.asset(hidden)["sha256"], copy.asset(x)["sha256"])
        with self.assertRaisesRegex(ValueError, "계보"):
            import_events(copy, file, "외부")
        self.assertFalse(LabelBook(copy).latest())
        good = Project.create(self.root / "정상")
        orig = good.import_video(self.p.path(a))
        good.update(orig, origin="simulation")
        derived = render(good, orig, "이름도 ID도 다름", recipe)
        self.assertEqual(import_events(good, file, "외부")["drafts"], 1)
        self.assertEqual(LabelBook(good).latest()[0].asset, derived)

    def test_equivalent_spin_box_and_script_numeric_types_keep_lineage(self):
        a = self.original(0)
        via_ui = Look(brightness=12., contrast=1.08, gamma=1., hue=0., blur=0., noise=0., saturation=1.)
        via_script = Look(brightness=12, contrast=1.08)
        child = render(self.p, a, "화면", Recipe(0, 12, via_ui))
        self.p.update(child, rights="allowed")
        self.approved(child, "숫자")
        key = freeze(self.p, "표현", plan(self.p))
        folder = self.root / "연구"
        export_research(self.p, key, folder)
        copy, (b,) = self.clone_videos(a)
        other = render(copy, b, "코드", Recipe(0, 12, via_script))
        self.assertEqual(copy.asset(other)["recipe"], self.p.asset(child)["recipe"])
        result = import_events(copy, folder / "events.csv", "수입")
        self.assertEqual(result, {"drafts": 1, "unchanged": 0})

    def test_linked_reference_needs_matching_synchronization(self):
        a, ref = self.original(0), self.original(1)
        self.p.update(a, origin="recording")
        self.p.update(ref, role="reference", origin="recording")
        self.p.align(a, ref, [[0, 0], [8, 8]])
        r = self.approved(a, "기준점", evidence="reference", reference=ref)
        file = self.root / "동기화.csv"
        write_events(file, event_rows(snapshot(self.p, freeze(self.p, "N", plan(self.p)))))
        copy, (x, y) = self.clone_videos(a, ref)
        copy.align(x, y, [[0, 3], [8, 11]])
        with self.assertRaisesRegex(ValueError, "동기화"):
            import_events(copy, file, "검수")
        copy.align(x, y, [[0, 0], [8, 8]])
        self.assertEqual(import_events(copy, file, "검수")["drafts"], 1)
        self.assertEqual(LabelBook(copy).get(r.id).label.reference, y)

    def test_indirect_alignment_change_blocks_reuse_and_import(self):
        from shutil import copytree
        a, ref = self.original(0), self.original(1)
        self.p.update(a, origin="recording")
        self.p.update(ref, role="reference", origin="recording")
        edit = Recipe(0, 12, Look(brightness=2))
        mid = render(self.p, a, "중간", edit)
        child = render(self.p, mid, "두 번째", edit)
        for clip in (mid, child):
            self.p.update(clip, rights="allowed")
        self.p.align(mid, ref, [[0, 0], [8, 8]])
        copy = Project(copytree(self.p.root, self.root / "비교"))
        rev = self.approved(child, "다중 변형", evidence="reference", reference=ref)
        version = freeze(self.p, "기존 승인", plan(self.p))
        output = self.root / "원래 기준점"
        export_research(self.p, version, output)
        for p in (self.p, copy):
            p.align(mid, ref, [[0, 6], [1, 7]])
        self.assertTrue(self.book.get(rev.id).stale)
        self.assertNotIn(rev.id, plan(self.p).included)
        self.assertEqual(verify_project(self.p)["stale"], 1)
        with self.assertRaises(ValueError):
            export_research(self.p, version, self.root / "정렬 변경")
        with self.assertRaisesRegex(ValueError, "동기화"):
            import_events(copy, output / "events.csv", "검수")
        copy.align(mid, ref, [[0, 0], [8, 8]])
        self.assertEqual(import_events(copy, output / "events.csv", "검수")["drafts"], 1)

    def test_disjoint_and_overlapping_ranges_are_exported_once(self):
        a = self.original(1)
        self.approved(a, "동시1", start=1, first_seen=1, track={}, stop=9)
        self.approved(a, "동시2", start=2, first_seen=2, track={}, stop=9)
        self.approved(a, "새 구간", start=10, first_seen=10, track={}, stop=12, contact=(11, 12))
        version = freeze(self.p, "구간", plan(self.p, Policy(task="contact")))
        folder = self.root / "구간"
        self.assertEqual(export_research(self.p, version, folder), dict(frames=10, labels=3, boxes=0))
        self.assertEqual([json.loads(line)["ordinal"] for line in (folder / "frames.jsonl").read_text().splitlines()],
                         [1, 2, 3, 4, 5, 6, 7, 8, 10, 11])

    def test_version_comparison_matches_export_intervals_without_reading_live_media(self):
        a = self.original(1)
        r = self.approved(a, "투척", safe=True)
        self.approved(a, "다른 물체", safe=True, start=3, stop=8, first_seen=3, track={})
        old = freeze(self.p, "기준", plan(self.p))
        copy = freeze(self.p, "같은 자료", plan(self.p))
        self.assertEqual(compare_releases(self.p, old, copy)["changes"], [])
        self.assertEqual(export_research(self.p, old, self.root/"old")["frames"], 10)
        shifted = replace(r.label, start=2, stop=12, first_seen=2, track={2: r.label.track[1]})
        self.accept(self.book.save(a, shifted, "수정", annotation=r.id, expected=r.rev, reason="구간 정정"))
        after = freeze(self.p, "변경", plan(self.p))
        self.assertEqual(export_research(self.p, after, self.root/"new")["frames"], 10)
        self.p.update(a, rights="pending", name="후속 작업 중")
        self.p.path(a).unlink()
        result = compare_releases(self.p, old, after)
        change, = result["changes"]
        self.assertEqual(change["kind"], "changed")
        self.assertEqual(change["observations"], 3)
        self.assertEqual(set(change["fields"]), {"rev", "first_seen", "start", "stop", "track"})
        self.assertEqual(change["after"]["name"], "원본 1")
        self.assertEqual(result["frames"][change["after"]["split"]],
                         dict(before=10, after=10, added=2, removed=2))
        self.assertEqual(result["labels"], (2, 2))
        with self.assertRaises(ValueError):
            compare_releases(self.p, old, old)

    def test_version_membership_reasons_direction_and_cancellation(self):
        a, _, c, d, m, _ = self.scenario()
        old = freeze(self.p, "전체", plan(self.p))
        self.p.update(c, rights="pending")
        self.approved(a, "추가 관측", start=1, stop=12, first_seen=1, track={})
        after = freeze(self.p, "확정", plan(self.p, Policy(task="contact", derivatives=False)))
        changes = compare_releases(self.p, old, after)
        added, = [r for r in changes["changes"] if r["kind"] == "added"]
        self.assertEqual(added["after"]["data"]["event"], "추가 관측")
        removed = [r for r in changes["changes"] if r["kind"] == "removed"]
        self.assertEqual({r["before"]["asset"] for r in removed}, {c, d, m})
        self.assertTrue(all(r["reason"] == snapshot(self.p, after)["excluded"][r["id"]] for r in removed))
        self.assertEqual(changes["labels"], (4, 2))
        reverse = compare_releases(self.p, after, old)
        self.assertEqual({r["id"] for r in reverse["changes"] if r["kind"] == "added"},
                         {r["id"] for r in removed})
        for k, value in changes["frames"].items():
            self.assertEqual(value["added"], reverse["frames"][k]["removed"])
            self.assertEqual(value["removed"], reverse["frames"][k]["added"])

        def cancel(*args):
            raise Cancelled()

        with self.assertRaises(Cancelled):
            compare_releases(self.p, old, after, cancel)

    def test_late_failure_rolls_back_file_import(self):
        a, b = self.original(0), self.original(1)
        self.approved(a, "E1")
        self.approved(b, "E2")
        rows = event_rows(snapshot(self.p, freeze(self.p, "최초", plan(self.p))))
        copy, _ = self.clone_videos(a, b)
        for name in ("sha256", "timeline_sha256", "evidence_sha256", "stream", "origin", "start", "id"):
            with self.subTest(name=name):
                wrong = deepcopy(rows)
                if name == "start":
                    wrong[-1]["data"]["start"] = -1
                elif name == "id":
                    wrong[-1]["id"] = rows[0]["id"]
                else:
                    wrong[-1][name] = (7 if name == "stream" else "recording" if name == "origin" else "0"*64)
                file = self.root / (name + ".jsonl")
                write_events(file, wrong)
                with self.assertRaises(ValueError):
                    import_events(copy, file, "외부")
                self.assertFalse(LabelBook(copy).latest())

    def test_corruption_extra_foreign_files_and_cancellation(self):
        a = self.original(0)
        self.approved(a, "E1")
        version = freeze(self.p, "1", plan(self.p))
        folder = self.root / "새 연구 자료"

        def cancel_on(name):
            def tick(phase, i, total):
                if phase == name and i >= 2:
                    raise Cancelled()
            return tick

        for name in ("학습용 입력 PNG", "연구용 파일 대조", "COCO 주석 기록"):
            with self.assertRaises(Cancelled):
                export_research(self.p, version, folder, cancel_on(name))
            self.assertFalse(folder.exists())
            self.assertFalse(list(self.root.glob(".vrstage-*")))
        export_research(self.p, version, folder)
        bad = folder / "images/train/추가.png"
        bad.write_bytes(b"image")
        with self.assertRaisesRegex(ValueError, "추가"):
            verify_research(self.p, version, folder)
        bad.unlink()
        for path in [next(folder.rglob("*.png")), folder / "events.jsonl", folder / "frames.jsonl",
                     folder / "events.csv", folder / "annotations/instances_train.json"]:
            before = path.read_bytes()
            path.write_bytes(before + b"!")
            with self.assertRaises(ValueError):
                verify_research(self.p, version, folder)
            path.write_bytes(before)

    def test_bulk_import_reads_existing_annotations_once(self):
        from visualreflex import labels
        a = self.original(2)
        self.approved(a, "E1")
        row = event_rows(snapshot(self.p, freeze(self.p, "1", plan(self.p))))[0]
        data = [{**row, "id": uid(), "data": {**row["data"], "event": f"E-{n}"}} for n in range(300)]
        file = self.root / "많이.jsonl"
        write_events(file, data)
        copy, _ = self.clone_videos(a)
        with patch.object(labels, "_current", wraps=labels._current) as reads:
            self.assertEqual(import_events(copy, file, "입력")["drafts"], len(data))
            self.assertEqual(reads.call_count, 1)
        self.assertEqual(len(LabelBook(copy).latest()), 300)

    def test_recheck_selected_evidence_and_approval_until_publication(self):
        a, side = self.original(0), self.original(1)
        self.p.update(a, origin="recording")
        self.p.update(side, origin="recording", role="reference")
        self.p.align(a, side, [[0, 11]])
        self.approved(a, "늦은 장면", evidence="reference", reference=side)
        preview = plan(self.p)
        self.assertIn("표시 범위 밖", " ".join(preview.warnings))
        version = freeze(self.p, "기준", preview)
        target = self.root / "연구"

        def revoke(phase, n, total):
            if phase == "연구용 파일 대조" and n == total:
                self.p.update(side, rights="pending")

        with self.assertRaises(ValueError):
            export_research(self.p, version, target, revoke)
        self.assertFalse(target.exists())
        self.p.update(side, rights="allowed")
        self.p.path(side).write_bytes(b"no evidence")
        with self.assertRaisesRegex(ValueError, "근거의 지문"):
            export_research(self.p, version, target)
        self.assertFalse(target.exists())

    def test_rotation_pixel_aspect_and_estimated_leading_origin(self):
        a = self.original(3, sar=Fraction(2, 1), rotate=90)
        self.approved(a, "회전", track={})
        item = snapshot(self.p, freeze(self.p, "회전", plan(self.p)))
        rows = event_rows(item)
        frames = list(_frames(item, rows))
        self.assertTrue(all(f["sar"] == "1/2" and not f["estimated_time"] for f in frames))
        item["tables"]["frame_index"][0]["samples"][0][0] = None
        self.assertTrue(all(f["estimated_time"] for f in _frames(item, rows)))

    def test_incomplete_track_metadata_is_not_inferred_as_manual(self):
        a = self.original(0)
        self.approved(a, "가시성")
        rows = event_rows(snapshot(self.p, freeze(self.p, "검사", plan(self.p))))
        copy, _ = self.clone_videos(a)
        del rows[0]["data"]["track"]["0"]["method"]
        path = self.root / "관측.jsonl"
        write_events(path, rows)
        with self.assertRaisesRegex(ValueError, "관측 필드"):
            import_events(copy, path, "검수")
        self.assertFalse(LabelBook(copy).latest())
