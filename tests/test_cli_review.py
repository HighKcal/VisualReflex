"""Review PNGs, frame identity and explicit gaps, through the actual headless CLI."""
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from cli_support import CliCase
from support import sample
from visualreflex.cli.common import Context, Problem
from visualreflex.cli.main import catalogue
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.labels import Label, Observation
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.project import Project, pack
from visualreflex.render import render


class ReviewTests(CliCase):
    def packet(self, folder, *args, status=0, stdin=None):
        out = self.root / folder
        before = self.p.db_path.read_bytes()
        reply = self.cli("review", *args, "--out", out, status=status, stdin=stdin)
        self.assertEqual(before, self.p.db_path.read_bytes())
        result = reply["result"] if not status else reply["error"]["details"]
        raw = (out / "manifest.json").read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), result["manifest_sha256"])
        data = json.loads(raw)
        self.assertEqual((data["usage"], data["format"]), ("review_only", "visualreflex.review/1"))
        self.assertEqual(data["project"], self.p.id)
        self.assertEqual(len(list(out.iterdir())), 1 + len(data["sheets"]))
        for name, sheet in zip(result["sheets"], data["sheets"], strict=True):
            path = out / sheet["file"]
            self.assertEqual(Path(name), path)
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), sheet["sha256"])
            self.assertIsNotNone(cv2.imread(name))
        check = self.cli("review", "verify", out, "--sha256", result["manifest_sha256"])["result"]
        self.assertTrue(check["valid"] and check["pinned"])
        self.assertEqual(check["sheets"], len(result["sheets"]))
        self.assertEqual(check["missing_frames"], result["missing_frames"])
        self.assertEqual(check["missing_events"], result.get("missing_events", []))
        self.assertEqual(before, self.p.db_path.read_bytes())
        return result, data, [t for s in data["sheets"] for t in s["tiles"]]

    def test_verify_detects_changed_pixels_records_and_moved_selection(self):
        asset = self.original(0)
        key = self.p.save_mark(asset, "왼쪽", 2, 10)
        result, data, _ = self.packet("보관", "sheet", asset, "--mark", key, "--step", "3")
        doc = Path(result["manifest"])
        backup = doc.read_bytes()
        png = Path(result["sheets"][0])
        original = png.read_bytes()
        self.assertFalse(self.cli("review", "verify", doc)["result"]["pinned"])
        self.cli("review", "verify", doc, "--sha256", "f" * 64, status=5)
        png.write_bytes(b"changed")
        self.cli("review", "verify", doc, status=5)
        data["sheets"][0]["sha256"] = sha256(png.read_bytes()).hexdigest()
        doc.write_text(json.dumps(data))
        self.cli("review", "verify", doc, status=5)
        png.write_bytes(original)
        for body in ("null", "[1]", "{", '{"format": "wrong"}'):
            doc.write_text(body)
            self.cli("review", "verify", doc, status=5)
        doc.write_bytes(backup)
        self.p.save_mark(asset, "왼쪽", 2, 9, mark=key)
        self.cli("review", "verify", doc, status=5)

    def test_verify_reports_stale_annotation_even_with_matching_png_and_digest(self):
        asset = self.original(0)
        data = Label("event", "공", "면", 0, 3, basis="근거")
        r = self.book.save(asset, data, "작업")
        result, _, _ = self.packet("검수", "queue", "--label", r.id, "--samples", 1)
        self.book.save(asset, replace(data, basis="변경"), "작업", annotation=r.id, expected=r.rev, reason="재확인")
        self.cli("review", "verify", result["manifest"], "--sha256", result["manifest_sha256"], status=5)

    def test_focus_uses_one_grid_and_exact_point_and_box_geometry(self):
        asset = self.original(0)
        rev = self.approved(asset, "E17", track={0: Observation(point=(20, 43), box=(12, 35, 17, 17)),
                                                1: Observation("partial", box=(13, 35, 17, 17), method="color"),
                                                2: Observation("occluded")})
        result, data, rows = self.packet("확대", "sheet", asset, "--label", rev.id,
                                         "--focus", "--start", 0, "--stop", 7)
        self.assertEqual(len(result["sheets"]), 2)
        self.assertEqual([t["ordinal"] for t in rows], list(range(7)))
        self.assertEqual([t["frame_number"] for t in rows], list(range(1, 8)))
        self.assertEqual([t["rgb_sha256"] for t in rows], [sha256(sample(n)).hexdigest() for n in range(7)])
        self.assertEqual(data["videos"][asset]["source_sha256"], self.p.asset(asset)["sha256"])
        self.assertEqual(data["lineage"][asset]["rights"], "allowed")
        panel = data["groups"][0]["panels"][0]
        self.assertEqual((panel["label"]["rev"], panel["label"]["basis"]), (rev.rev, rev.label.basis))
        self.assertEqual(rows[1]["observation"]["visibility"], "partial")
        self.assertEqual(rows[1]["observation"]["method"], "color")
        self.assertEqual(rows[2]["observation"]["visibility"], "occluded")
        self.assertEqual((rows[3]["observation"], rows[3]["observation_status"]), (None, "unrecorded"))
        self.assertEqual(rows[0]["image_rect"], rows[-1]["image_rect"])
        u, v, w, h = panel["crop"]
        self.assertLess(w, 160)
        self.assertLess(h, 90)
        x, y, dx, dy = rows[0]["image_rect"]
        rgb = cv2.imread(result["sheets"][0])[:, :, ::-1]
        cx, cy = int(x + (20.5-u) * dx/w), int(y + (43.5-v) * dy/h)
        np.testing.assert_array_equal(rgb[cy, cx], [255, 181, 82])
        # Pixel edges at (12, 35) and (29, 52), distinct from the centre convention for points.
        for edge in (12, 29):
            bx = int(x + (edge-u) * dx/w)
            np.testing.assert_array_equal(rgb[cy, bx], [106, 255, 220])

    def test_vfr_display_time_rotation_sar_and_explicit_crop(self):
        asset = self.original(0, rotate=90, mirror=True, start=900, sar=Fraction(4, 3))
        _, data, rows = self.packet("시간", "sheet", asset, "--times", "0,0.034,7503/90000,1/10",
                                    "--crop", "0,0,60,60")
        self.assertEqual([r["ordinal"] for r in rows], [0, 1, 2, 2])
        self.assertEqual([r["pts"] for r in rows], [900, 3903, 8403, 8403])
        self.assertEqual(Fraction(rows[2]["elapsed"]), Fraction(7503, 90000))
        self.assertEqual(rows[-1]["requested_time_s"], "1/10")
        self.assertEqual(data["videos"][asset]["sar"], "3/4")
        _, _, width, height = rows[0]["image_rect"]
        self.assertAlmostEqual(width / height, .75, delta=.003)

    def test_mark_label_bounds_and_ambiguous_name(self):
        a = self.original(0)
        r = self.approved(a, "계단")
        m = self.p.save_mark(a, "출발", 6, 12)
        _, data, rows = self.packet("표식", "sheet", "원본 0", "--mark", "출발", "--label", r.id,
                                    "--step", 2)
        self.assertEqual(data["groups"][0]["selection"]["mark"], m)
        self.assertEqual([t["ordinal"] for t in rows], [6, 8, 10])
        self.assertEqual(rows[-1]["observation_status"], "outside_label")
        self.p.save_mark(a, "출발", 0, 4)
        self.cli("review", "sheet", a, "--mark", "출발", "--out", self.root / "중복", status=4)
        self.assertFalse((self.root / "중복").exists())

    def test_edits_skip_hold_and_reverse_actual_copy(self):
        a = self.original(0)
        b = render(self.p, a, "두 배 표본", Recipe(2, 9, fps="60", stride=2))
        result, _, tiles = self.packet("정방향", "compare", a, b, "--frames", "1,2,3,4,9", "--copy", 1)
        other = tiles[1::2]
        self.assertEqual([t.get("match", {}).get("missing") for t in other],
                         ["outside_edit", None, "omitted", None, "outside_edit"])
        self.assertEqual(result["missing_frames"], 3)
        self.assertIsNone(other[0]["ordinal"])
        self.assertNotIn("image_rect", other[0])
        self.assertEqual(other[1]["ordinal"], 1)
        self.assertGreater(other[1]["match"]["copy_count"], 1)
        _, _, reverse = self.packet("역방향", "compare", b, a, "--at", 1)
        self.assertEqual(reverse[1]["match"]["copy_index"], 1)
        self.assertEqual(reverse[1]["ordinal"], 2)
        self.assertEqual(reverse[1]["rgb_sha256"], reverse[0]["rgb_sha256"])
        _, _, missing = self.packet("없는 복제", "compare", a, b, "--at", 2, "--copy", 999)
        self.assertEqual(missing[1]["match"]["missing"], "copy_unavailable")

    def test_compare_several_children_in_user_order_and_validate_together(self):
        a = self.original(0)
        b = render(self.p, a, "첫 편", Recipe(0, 6))
        c = render(self.p, a, "둘째 편", Recipe(1, 7))
        result, data, tiles = self.packet("함께", "compare", a, c, "첫 편", "--frames", "0,1,3,5")
        self.assertEqual([r["id"] for r in result["items"]], [c, b])
        self.assertEqual([r["first_sheet"] for r in result["items"]], [0, 2])
        self.assertEqual([g["panels"][1]["asset"] for g in data["groups"]], [c, b])
        self.assertEqual([t["ordinal"] for t in tiles[1::2]], [None, 0, 2, 4, 0, 1, 3, 5])
        self.assertEqual(result["missing_frames"], 1)
        for invalid in [(b, "첫 편"), (b, c, "--other-label", "한쪽만"), (b,) * 21]:
            self.cli("review", "compare", a, *invalid, "--out", self.root / "없음", status=2)
        self.assertFalse((self.root / "없음").exists())

    def test_replay_mixed_sizes_and_reverse_links_in_either_order(self):
        a = self.original(0)
        b = render(self.p, a, "기준", Recipe(0, 6))
        c = render(self.p, a, "축소", Recipe(1, 7, Look(size=(80, 46))))
        d = render(self.p, b, "반전", Recipe(0, 6, Look(mirror=True)))
        for i, ids in enumerate(((a, b, c), (a, c, b), (b, d, a), (b, a, d))):
            with self.subTest(ids=ids):
                _, data, _ = self.packet(f"비교{i}", "compare", *ids, "--at", 2)
                for group in data["groups"]:
                    panel = group["panels"][1]
                    video = data["videos"][panel["asset"]]
                    self.assertEqual(panel["crop"], [0, 0, video["width"], video["height"]])
        _, data, _ = self.packet("공통 영역", "compare", a, b, c, "--at", 2, "--other-crop", "5,4,45,30")
        self.assertTrue(all(g["panels"][1]["crop"] == [5, 4, 45, 30] for g in data["groups"]))

    def test_invalid_edit_ledger_and_one_way_anchor_are_rejected(self):
        a = self.original(0)
        b = render(self.p, a, "직계", Recipe(1, 10, stride=2))
        mapping = self.p.mapping(b)
        mapping[1][0] = 2  # Within bounds, but not emitted by the stored recipe.
        self.p.align(a, b, [[1, 0]])
        with self.p.db(True) as db:
            db.execute("UPDATE frame_index SET mapping=? WHERE asset=?", (pack(mapping), b))
            db.execute("DELETE FROM alignments WHERE left_asset=?", (b,))
        for mode in ("source", "sync"):
            out = self.root / mode
            self.cli("review", "compare", a, b, "--mode", mode, "--at", 1, "--out", out, status=5)
            self.assertFalse(out.exists())
        for args in (("sheet", b), ("compare", b, a, "--mode", "elapsed")):
            self.cli("review", *args, "--at", 1, "--out", out, status=5)
            self.assertFalse(out.exists())

    def test_composite_preserves_background_rights_and_object_timing(self):
        a, plate = self.original(0), self.original(1, blank=True)
        self.p.update(plate, rights="pending")
        m = Motion("move", {0: Box(12, 35, 17, 17), 11: Box(23, 35, 17, 17)},
                   {0: Box(50, 10, 17, 17), 11: Box(70, 30, 30, 30)}, (plate, 3), tempo="2")
        moved = render(self.p, a, "이동", Recipe(0, 12, motion=m))
        _, info, tiles = self.packet("합성", "compare", moved, a, "--frames", "5,7")
        self.assertEqual(info["videos"][moved]["physical_truth"], "invalid")
        self.assertEqual(info["lineage"][plate]["rights"], "pending")
        self.assertEqual(tiles[0]["object_parent_ordinal"], self.p.mapping(moved)[5][1])
        self.assertNotEqual(tiles[0]["object_parent_ordinal"], tiles[1]["ordinal"])
        self.assertIsNone(tiles[2]["object_parent_ordinal"])

    def test_anchors_both_directions_and_elapsed_never_clamp(self):
        a, b = self.original(0), self.original(1)
        self.cli("review", "compare", a, b, "--mode", "sync", "--out", self.root / "미정", status=2)
        self.p.align(a, b, [[4, 0]])
        _, info, tiles = self.packet("두 시점", "compare", a, b, "--mode", "sync", "--frames", "0,4")
        self.assertEqual(tiles[1]["match"]["missing"], "outside_time")
        self.assertEqual(tiles[3]["ordinal"], 0)
        self.assertEqual(info["groups"][0]["comparison"]["pairs"], [[4, 0]])
        _, _, reverse = self.packet("반대", "compare", b, a, "--mode", "sync", "--frames", "0,11")
        self.assertEqual(reverse[1]["ordinal"], 4)
        self.assertIsNone(reverse[3]["ordinal"])
        _, _, same_time = self.packet("정렬 없음", "compare", a, b, "--mode", "elapsed", "--times", "1/100")
        self.assertEqual(same_time[1]["match"]["elapsed_in_frame_s"], "1/100")

    def test_queue_orders_event_groups_and_reports_unmatched_filtered_and_next_page(self):
        a, b, c, d, m, _ = self.scenario()
        events = self.root / "미탐.txt"
        events.write_text("\ufeffE19\n\nE17\nE1700\nE18\ne17\n", encoding="utf-8")
        result, data, _ = self.packet("검토", "queue", "--events", events, "--limit", 2, "--samples", 2, status=7)
        self.assertEqual((result["total"], result["next_offset"]), (5, 2))
        self.assertEqual([r["asset"] for r in result["items"]], [d, a])
        self.assertEqual([r["file"] for r in result["items"]], [s["file"] for s in data["sheets"]])
        self.assertEqual(data["queue"]["missing_events"], ["E1700"])
        filtered, _, _ = self.packet("보류", "queue", "--filter", "unknown", "--events", "-",
                                     stdin='["E18", "E19"]')
        self.assertEqual(filtered["filtered_events"], ["E18"])
        self.assertEqual([r["asset"] for r in filtered["items"]], [d])
        tail, _, _ = self.packet("이후", "queue", "--event", "E17", "--event", "E18", "--offset", 1)
        self.assertEqual([r["asset"] for r in tail["items"]], [b, m, c])
        self.assertIsNone(tail["next_offset"])
        self.cli("review", "queue", "--event", "E1700", "--out", self.root / "없음", status=3)
        self.assertFalse((self.root / "없음").exists())

    def test_pending_withdrawn_and_stale_are_separate(self):
        a = self.original(0)
        parent = self.approved(a, "A")
        b = render(self.p, a, "전체", Recipe(0, 12))
        child = self.accept(self.book.latest(b)[0])
        self.book.save(a, replace(parent.label, notes="수정"), "작성", annotation=parent.id,
                       expected=parent.rev, reason="주석 정정")
        draft = self.book.save(a, Label("B", "공", "벽", 2, 7), "작성")
        withdrawn = self.book.save(a, Label("C", "공", "벽", 3, 9), "작성")
        self.book.transition(withdrawn.id, 1, "withdrawn", "작성", reason="오류")
        pending, _, _ = self.packet("미검수", "queue")
        self.assertCountEqual([r["label"] for r in pending["items"]], [parent.id, child.id, draft.id])
        stale, data, _ = self.packet("재검수", "queue", "--filter", "stale")
        self.assertEqual([r["label"] for r in stale["items"]], [child.id])
        self.assertIs(data["groups"][0]["panels"][0]["label"]["stale"], True)
        listed, _, _ = self.packet("선택", "queue", "--label", draft.id, "--label", parent.id)
        self.assertEqual([r["label"] for r in listed["items"]], [draft.id, parent.id])

    def test_sparse_queue_preserves_recorded_landmarks_and_empty_queue(self):
        a = self.original(0)
        r = self.approved(a, "반사", contact=(4, 6), first_seen=1, track={})
        empty, _, _ = self.packet("미승인 없음", "queue")
        self.assertEqual((empty["total"], empty["sheets"]), (0, []))
        _, _, tiles = self.packet("후보", "queue", "--label", r.id, "--samples", 5)
        self.assertEqual([t["ordinal"] for t in tiles], [0, 1, 4, 5, 9])
        _, _, single = self.packet("한 장", "queue", "--event", "반사", "--samples", 1)
        self.assertEqual(single[0]["ordinal"], 4)

    def test_invalid_inputs_integrity_failure_and_no_overwrite(self):
        a, b = self.original(0), self.original(1)
        r = self.approved(b, "다른 영상")
        out = self.root / "시트"
        for options in [("--frames", "1,12"), ("--times", "0,1/0"), ("--at", 1, "--stop", 3),
                        ("--step", 0), ("--crop", "0,0,161,1"), ("--focus",), ("--label", r.id)]:
            with self.subTest(options=options):
                self.cli("review", "sheet", a, *options, "--out", out, status=2)
                self.assertFalse(out.exists())
        self.cli("review", "compare", a, b, "--out", out, status=2)
        self.cli("review", "queue", "--limit", 21, "--out", out, status=2)
        self.cli("review", "sheet", a, "--out", self.p.root / "결과", status=4)
        research = self.root / "연구용"
        research.mkdir()
        (research / "dataset.json").write_text("{}")
        self.cli("review", "sheet", a, "--out", research / "시트", status=4)
        self.p.path(a).write_bytes(b"broken")
        self.cli("review", "sheet", a, "--out", out, status=5)
        self.assertFalse(out.exists())
        self.assertFalse(list(self.root.glob(".vrstage-*")))
        out.mkdir()
        self.cli("review", "sheet", b, "--out", out, status=4)
        self.assertEqual(list(out.iterdir()), [])

    def test_cancel_and_concurrent_change_before_publish(self):
        a = self.original(0)
        out = self.root / "중단"
        args = catalogue().parse_args(["review", "sheet", a, "--stop", "2", "--out", str(out)])
        ctx = Context(self.p.root)
        ctx.project = Project(self.p.root, read_only=True)

        def progress(phase, *_):
            if phase == "검토 자료 대조":
                if cancel:
                    raise Cancelled()
                self.p.update(a, rights="pending")

        ctx.progress = progress
        # Keep a CLI-only QGuiApplication out of the process running the GUI widget tests.
        with patch("visualreflex.cli.review_sheet.draw", return_value=b"staged"):
            for cancel, error in [(True, Cancelled), (False, Problem)]:
                with self.assertRaises(error):
                    args._fn(ctx, args)
                self.assertFalse(out.exists())
                self.assertFalse(list(self.root.glob(".vrstage-*")))
