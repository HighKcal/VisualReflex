"""Headless editor, the Studio queue format and failure recovery on synthetic VFR."""
from argparse import ArgumentParser
from fractions import Fraction
from hashlib import sha256
import json
from unittest.mock import patch

import av
import cv2
import numpy as np

from cli_support import CliCase
from support import sample
from visualreflex.audit import verify_project
from visualreflex.cli import edit
from visualreflex.cli.common import Context, Problem
from visualreflex.dataset import Policy, plan
from visualreflex.edit import Recipe
from visualreflex.fitness import fitness
from visualreflex.media import Cancelled, Reader
from visualreflex.project import dumps, pack
from visualreflex.queuefile import read_queue
from visualreflex.render import render, saved_edit


class EditTests(CliCase):
    def setUp(self):
        super().setUp()
        self.asset = self.original(0)
        self.index = self.p.index(self.asset)
        self.queue = self.root / "목록.json"
        self.image = self.root / "관측.png"

    def check_png(self, info, key):
        self.assertEqual(info["sha256"], sha256(self.image.read_bytes()).hexdigest())
        self.assertEqual(self.p.mapping(key)[info["ordinal"]], [info["source_ordinal"], info["object_ordinal"]])
        with Reader(self.p.path(key), self.p.index(key)) as reader:
            rgb = reader.frame(info["ordinal"])
            np.testing.assert_array_equal(rgb, cv2.imread(str(self.image))[:, :, ::-1])

    def test_variations_preview_real_output_and_idempotent_retry(self):
        mark = self.p.save_mark(self.asset, "공이 보이는 구간", 1, 11)
        plan = self.cli("edit", "plan", "원본 0", "--mark", mark[:8], "--combine", "--brightness=-17.5,20",
                        "--noise", "0,8", "--seed", "7,9", "--size", "80x45", "--speed", "1,2",
                        "--fps", "50", "--stride", "2", "--mirror", "--crop", "8,4,120,80",
                        "--cover", "20,30,5,5", "--fixed-noise", "--out", self.queue)["result"]
        self.assertEqual(plan["count"], 12)
        self.assertEqual(plan["rgb_bytes"], plan["frames"] * 80 * 45 * 3)
        entries, changed = read_queue(self.queue, self.p, self.asset, self.index)
        self.assertEqual((len(entries), changed, len(self.p.assets())), (12, 0, 1))
        self.assertIsNone(self.p.work(self.asset, "batch"))
        batch = [self.asset, "--queue", self.queue]
        png = self.cli("edit", "preview", *batch, "--item", "3", "--at", "2", "--out", self.image)["result"]
        self.assertEqual(png["recipe_sha256"], plan["items"][3]["recipe_sha256"])
        created = self.cli("edit", "render", *batch, "--apply")["result"]
        self.assertEqual((created["created"], created["failed"]), (12, []))
        self.assertEqual(plan["frames"], sum(r["frames"] for r in created["items"]))
        child = created["items"][3]["id"]
        self.check_png(png, child)
        self.p.update(child, name="이름 변경")
        retry = self.cli("edit", "render", *batch, "--apply")["result"]
        self.assertEqual((retry["created"], retry["skipped"]), (0, 12))
        self.assertEqual(retry["items"][3]["id"], child)
        self.assertEqual(len(self.p.assets()), 13)
        self.assertTrue(verify_project(self.p)["replayed"])

    def test_approved_boxes_remain_observations_through_reproduction_and_next_generation(self):
        rev = self.approved(self.asset, "모의")
        spec = dumps(dict(label=rev.id, revision=rev.rev))
        self.cli("edit", "plan", self.asset, "--stop", 3, "--motion", spec, status=2)
        self.cli("edit", "plan", self.asset, "--stop", 2, "--motion", dumps(dict(label=rev.id, revision=1)),
                 status=2)
        row = self.cli("edit", "render", self.asset, "--stop", 2, "--motion", "-", "--paths", "front",
                       "--tempos", "2", "--apply", stdin=spec)["result"]["items"][0]
        self.assertEqual(row["physical_truth"], "invalid")
        self.assertTrue(row["future_dependency"])
        key = row["id"]
        proposal, = self.book.latest(key)
        label = proposal.label
        self.assertEqual((proposal.state, label.risk, label.outcome, label.contact, label.track),
                         ("proposed", "unknown", "unknown", None, {}))
        shown = self.cli("edit", "show", key, "--out", self.queue)["result"]
        self.assertEqual(shown["source"], self.asset)
        self.assertEqual(shown["recipe_sha256"], row["recipe_sha256"])
        self.assertEqual(shown["record"]["edit"]["motion"]["methods"]["1"], f"label:{rev.id}:r{rev.rev}")
        self.assertEqual(self.cli("edit", "render", self.asset, "--queue", self.queue, "--apply")
                         ["result"]["skipped"], 1)
        replay = self.cli("edit", "reproduce", key, "--apply")["result"]
        self.assertNotEqual(replay["id"], key)
        self.assertEqual(self.p.index(replay["id"]).signatures, self.p.index(key).signatures)
        base = self.cli("edit", "plan", self.asset, "--base", key, "--one-factor", "--baseline",
                        "--noise", "5", "--brightness=-10,10")["result"]
        self.assertEqual(base["count"], 4)
        self.assertEqual(base["items"][0]["existing_id"], key)
        child = self.cli("edit", "render", key, "--noise", 7, "--apply")["result"]["items"][0]
        self.assertEqual(child["physical_truth"], "invalid")
        self.assertTrue(child["future_dependency"])
        self.assertTrue(verify_project(self.p)["replayed"])

    def test_tempos_paths_plate_and_mask_interoperate_with_studio_queue(self):
        plate = self.original(1, blank=True)
        spec = dict(observed={"0": [12, 35, 17, 17], "11": [23, 35, 17, 17]}, plate=[plate, 3],
                    difference=15, polygon=[[0, 0], [1, 0], [1, 1], [0, 1]], occluder=[10, 72, 24, 4])
        plan = self.cli("edit", "plan", self.asset, "--motion", dumps(spec), "--center-y", 30,
                        "--paths", "front,left,right,miss_left,miss_right,restore,remove", "--tempos", "1/2,2",
                        "--noise", "0,5", "--out", self.queue)["result"]
        self.assertEqual(plan["count"], 24)
        entries, _ = read_queue(self.queue, self.p, self.asset, self.index)
        self.assertEqual(entries[1][1].motion.target[0].center[1], 27)
        self.assertEqual(entries[9][1].motion.target[11].x, 160)
        self.assertEqual(entries[10][1].motion.mode, "restore")
        self.assertEqual(entries[11][1].motion.mode, "remove")
        args = (self.asset, "--queue", self.queue, "--item", "1")
        info = self.cli("edit", "preview", *args, "--at", 3, "--out", self.image)["result"]
        self.assertNotEqual(info["source_ordinal"], info["object_ordinal"])
        result = self.cli("edit", "render", *args, "--apply")["result"]
        self.assertEqual(result["created"], 1)
        key = result["items"][0]["id"]
        self.check_png(info, key)
        self.assertEqual({p["parent"] for p in self.p.parents(key)}, {self.asset, plate})

    def test_whole_clip_keeps_all_vfr_donors_on_native_grid_through_replay(self):
        spec = dumps({"observed": {"1": [13, 35, 17, 17], "10": [22, 35, 17, 17]}})
        base = (self.asset, "--start", 1, "--stop", 11, "--motion", spec, "--paths", "front,restore,remove")
        plan = self.cli("edit", "plan", *base, "--speed", "3/2", "--tempos", "1/2,2",
                        "--tempo-scope", "clip", "--out", self.queue)["result"]
        self.assertEqual((plan["count"], plan["frames"]), (6, 60))
        self.assertEqual([r["speed"] for r in plan["items"]], ["3/4", "3"] * 3)
        self.assertTrue(all(r["motion"]["tempo"] == "1" for r in plan["items"]))
        item = plan["items"][1]
        self.assertTrue(item["motion_quality"]["path_complete"])
        self.assertIsNone(plan["items"][-1]["motion_quality"]["path_complete"])
        args = (self.asset, "--queue", self.queue, "--item", 1)
        preview = self.cli("edit", "preview", *args, "--at", 9, "--out", self.image)["result"]
        self.assertEqual((preview["source_ordinal"], preview["object_ordinal"]), (10, 10))
        self.assertEqual(preview["object_pts"], self.index.timeline.stamps[10].pts)
        self.assertGreater(preview["insertion_max_rgb_delta"], 0)
        self.assertGreater(preview["removal_max_rgb_delta"], 0)
        output = self.cli("edit", "render", *args, "--apply")["result"]["items"][0]
        key = output["id"]
        self.assertEqual(output["physical_truth"], "invalid")
        self.assertEqual(self.p.mapping(key), [[i, i] for i in range(1, 11)])
        t = self.index.timeline
        after = self.p.index(key).timeline
        self.assertEqual(after.times, tuple((t.times[i] - t.times[1]) / 3 for i in range(1, 11)))
        self.assertEqual(after.end, (t.times[11] - t.times[1]) / 3)
        self.assertEqual(str(after.times[-1]), item["motion_quality"]["last_pts_s"])
        self.assertEqual(self.cli("edit", "show", key)["result"]["motion_quality"], item["motion_quality"])
        self.check_png(preview, key)
        replay = self.cli("edit", "reproduce", key, "--apply")["result"]
        self.assertEqual(self.p.mapping(replay["id"]), self.p.mapping(key))
        self.assertTrue(verify_project(self.p)["replayed"])

    def test_clip_speed_preserves_base_control_when_no_path_is_requested(self):
        spec = dumps({"observed": {"0": [12, 35, 17, 17], "11": [23, 35, 17, 17]}})
        bases = self.cli("edit", "render", self.asset, "--motion", spec, "--paths",
                         "remove,restore", "--apply")["result"]["items"]
        for mode, base in zip(("remove", "restore"), bases, strict=True):
            item = self.cli("edit", "plan", self.asset, "--base", base["id"], "--tempo-scope",
                            "clip", "--tempos", 2)["result"]["items"][0]
            self.assertEqual(item["motion"]["mode"], mode)
            self.assertEqual(item["motion_quality"]["object_frames"], 0 if mode == "remove" else 12)

    def test_ambiguous_tempo_requests_and_out_of_range_products_do_not_publish(self):
        spec = dumps({"observed": {"0": [12, 35, 17, 17], "11": [23, 35, 17, 17]}})
        base = (self.asset, "--motion", spec, "--paths", "remove")
        self.cli("edit", "plan", *base, "--out", self.queue)
        for args in ((*base, "--tempo-scope", "clip"), (*base, "--tempos", 2, "--tempo-scope", "object"),
                     (*base, "--tempos", 2, "--tempo-scope", "clip", "--speed", 40),
                     (self.asset, "--queue", self.queue, "--tempo-scope", "clip")):
            self.cli("edit", "render", *args, "--apply", status=2)
        self.assertEqual(len(self.p.assets()), 1)
        crossed = self.cli("edit", "plan", *base, "--tempos", "1/2,1", "--speed", "1,2",
                           "--tempo-scope", "clip")["result"]
        self.assertEqual([r["speed"] for r in crossed["items"]], ["1/2", "1", "2"])

    def test_preview_uncovered_box_can_be_pixel_identical_after_filtering(self):
        spec = dumps({"observed": {"0": [12, 35, 17, 17], "11": [23, 35, 17, 17]}})
        args = (self.asset, "--motion", spec, "--paths", "front", "--noise", "7", "--seed", "456",
                "--contrast", "0", "--tempos", "4")
        info = self.cli("edit", "preview", *args, "--out", self.image)["result"]
        self.assertTrue(info["target_box_has_uncovered_area"])
        self.assertEqual((info["removal_max_rgb_delta"], info["insertion_max_rgb_delta"]), (0, 0))
        tail = self.cli("edit", "preview", *args, "--at", 11, "--out", self.root / "end.png")["result"]
        self.assertIsNone(tail["object_pts"])
        self.assertIsNone(tail["insertion_max_rgb_delta"])

    def test_missed_plate_on_skipped_source_still_flags_the_retimed_cutout(self):
        blank = np.random.default_rng(482).integers(0, 256, (90, 160, 3), np.uint8)

        def frame(i, *_):
            rgb = blank.copy() if i != 5 else np.full_like(blank, 55)
            rgb[35:47, 50:64] = [255, 196, 15]
            return rgb

        with patch("support.sample", return_value=blank):
            plate = self.original(2)
        with patch("support.sample", side_effect=frame):
            source = self.original(3)
        spec = dict(observed={str(i): [50, 35, 14, 12] for i in (0, 11)},
                    target={str(i): [90, 35, 14, 12] for i in (0, 11)},
                    shape="rect", align=12, allow_inpaint=True, plate=[plate, 0], tempo="1/2")
        item = self.cli("edit", "plan", source, "--motion", dumps(spec), "--stride", 2,
                        "--out", self.queue)["result"]["items"][0]
        q = item["motion_quality"]
        self.assertEqual((q["alignment_fallbacks"], q["object_alignment_fallbacks"]), ({}, {"texture": 1}))
        info = self.cli("edit", "preview", source, "--queue", self.queue, "--at", 5, "--out", self.image)["result"]
        self.assertEqual((info["source_ordinal"], info["object_ordinal"]), (10, 5))
        self.assertEqual((info["removal_shift"], info["object_shift"]), ([0, 0], "texture"))
        self.assertGreater(info["insertion_max_rgb_delta"], 0)
        key = self.cli("edit", "render", source, "--queue", self.queue, "--apply")["result"]["items"][0]["id"]
        self.check_png(info, key)
        self.assertEqual(q, self.cli("edit", "show", key)["result"]["motion_quality"])
        self.p.update(key, rights="allowed")
        self.approved(key, "관측", stop=6, contact=None, outcome="unknown", risk="unknown")
        report = fitness(self.p, plan(self.p, Policy(composites=True, ratios=(1, 0, 0))))
        self.assertEqual(q, report["details"]["motion"][0]["quality"])
        self.assertIn("edit_object_alignment_fallback", report["findings"])
        self.assertNotIn("edit_inpaint", report["findings"])

    def test_registered_plate_omissions_and_assumed_projection(self):
        blank = np.random.default_rng(482).integers(0, 256, (90, 160, 3), np.uint8)
        clip = blank.copy()
        clip[37:43, 52:58] = [255, 196, 15]
        with patch("support.sample", return_value=blank):
            plate = self.original(2)
        with patch("support.sample", return_value=clip):
            source = self.original(3)
        projection = dict(fx=100, fy=100, cx=80, cy=45, radius=.15,
                          x0=0, y0=0, z0=3, x1=.2, y1=.1, z1=2, seconds=1)
        spec = dict(observed={"0": [50, 35, 14, 12], "4": [50, 35, 14, 12]}, align=12, omit=[2],
                    plate=[plate, 0], projection=projection, tempo="3/2")
        result = self.cli("edit", "render", source, "--stop", 5, "--motion", dumps(spec), "--apply")["result"]
        _, _, recipe = saved_edit(self.p, result["items"][0]["id"])
        self.assertEqual(recipe.version, 3)
        self.assertEqual(recipe.motion.alignment.step(2), "manual")
        self.assertEqual(recipe.motion.alignment.step(0), (0, 0))
        quality = self.cli("edit", "show", result["items"][0]["id"])["result"]["motion_quality"]
        self.assertEqual((quality["inpaint_frames"], quality["alignment_fallbacks"]), (1, {"manual": 1}))
        self.assertTrue({1, 2, 3} <= set(quality["review_ordinals"]))
        self.assertEqual(len(recipe.motion.target), 5)
        self.assertEqual(recipe.motion.tempo, "3/2")
        self.cli("edit", "plan", source, "--stop", 5, "--motion", dumps(dict(spec, difference=2)), status=2)

    def test_track_file_proof_and_changes_block_wrong_source(self):
        self.cli("frame", "track", self.asset, "--stop", 2, "--box", "12,35,17,17", "--method", "color",
                 "--out", self.queue)
        spec = json.loads(self.queue.read_text())
        plan = self.cli("edit", "plan", self.asset, "--stop", 2, "--motion", self.queue, "--paths", "copy",
                        "--details")["result"]
        self.assertEqual(plan["items"][0]["recipe"]["motion"]["methods"], {"0": "manual", "1": "suggested_color"})
        spec["source"]["timeline_sha256"] = "a"*64
        self.cli("edit", "render", self.asset, "--stop", 2, "--motion", dumps(spec), "--apply", status=2)
        self.assertEqual(len(self.p.assets()), 1)

    def test_cover_is_in_output_coordinates_and_every_resize_must_fit(self):
        args = ("edit", "preview", self.asset, "--cover", "250,140,25,24", "--out", self.image)
        self.cli(*args, "--size", "320x180,200x120", status=2)
        self.assertFalse(self.image.exists())
        self.cli(*args, "--size", "320x180")
        rgb = cv2.imread(str(self.image))
        self.assertEqual(rgb.shape, (180, 320, 3))
        self.assertFalse(rgb[140:164, 250:275].any())
        self.assertTrue(rgb[140:164, 249].any())

    def test_rejected_queue_and_damaged_duplicate_must_not_create_more_files(self):
        self.cli("edit", "plan", self.asset, "--brightness", 15, "--name", "커스텀", "--out", self.queue)
        other = self.original(1)
        self.cli("edit", "render", other, "--queue", self.queue, "--apply", status=5)
        args = ("edit", "render", self.asset, "--queue", self.queue, "--apply")
        row = self.cli(*args)["result"]["items"][0]
        self.assertEqual(row["name"], "커스텀")
        self.p.path(row["id"]).write_bytes(b"broken")
        err = self.cli(*args, status=5)["error"]
        self.assertEqual(err["details"]["failed"], [0])
        self.assertEqual(err["details"]["items"][0]["code"], "invalid_media")
        self.assertEqual(len(self.p.assets()), 3)

    def test_ancestor_time_estimates_survive_fixed_grid_and_plate_reuse(self):
        path = self.root / "missing-pts.h264"
        with av.open(str(path), "w", format="h264") as out:
            stream = out.add_stream("libx264", rate=30)
            stream.cctx.width, stream.cctx.height, stream.cctx.pix_fmt = 160, 90, "yuv420p"
            for i in range(6):
                frame = av.VideoFrame.from_ndarray(sample(i, blank=True), format="rgb24")
                frame.pts, frame.time_base = i, Fraction(1, 30)
                out.mux(stream.encode(frame))
            out.mux(stream.encode())
        original = self.p.import_video(path)
        self.assertTrue(self.p.index(original).timeline.issues)
        derived = render(self.p, original, "고정 격자", Recipe(0, 6, fps="30"))
        self.assertFalse(self.p.index(derived).timeline.issues)
        for key in (original, derived):
            shot = self.cli("edit", "preview", key, "--at", 3, "--out", self.root / f"{key}.png")["result"]
            self.assertTrue(shot["source_estimated"])
            self.assertTrue(shot["estimated_time"])
            self.assertTrue(self.cli("edit", "plan", key)["result"]["items"][0]["estimated_time"])
        spec = dict(observed={"0": [12, 35, 17, 17], "1": [13, 35, 17, 17]}, plate=[derived, 1])
        args = (self.asset, "--motion", dumps(spec), "--stop", 2)
        plan = self.cli("edit", "plan", *args)["result"]["items"][0]
        shot = self.cli("edit", "preview", *args, "--out", self.image)["result"]
        self.assertFalse(shot["source_estimated"])
        self.assertTrue(shot["plate_estimated"])
        child = self.cli("edit", "render", *args, "--apply")["result"]["items"][0]
        next_plan = self.cli("edit", "plan", child["id"])["result"]["items"][0]
        for row in (plan, shot, child, next_plan):
            self.assertTrue(row["estimated_time"])
            self.assertTrue(row["future_dependency"])
            self.assertEqual(row["physical_truth"], "invalid")
        self.assertTrue(verify_project(self.p)["replayed"])

    def test_preview_output_edges_are_clipped_and_mirrored_before_mask_visibility(self):
        source = self.original(2, sar=Fraction(4, 3))
        spec = dict(observed={"0": [12, 35, 17, 17], "11": [23, 35, 17, 17]},
                    target={"0": [100, 50, 17, 17], "11": [170, 50, 17, 17]})
        args = ("edit", "preview", source, "--motion", dumps(spec), "--crop", "16,10,128,80",
                "--mirror", "--size", "64x40", "--cover", "13,20,10,9")
        info = self.cli(*args, "--out", self.image)["result"]
        self.assertEqual((info["width"], info["height"], info["sar"]), (64, 40, "4/3"))
        self.assertEqual(info["target_box"], dict(x=100, y=50, w=17, h=17))
        self.assertEqual(info["output_target_box"], dict(x=13.5, y=20, w=8.5, h=8.5))
        self.assertEqual(info["output_removed_box"], dict(x=57.5, y=12.5, w=6.5, h=8.5))
        self.assertFalse(info["target_box_has_uncovered_area"])
        self.assertFalse(cv2.imread(str(self.image))[20:29, 13:23].any())
        last = self.cli(*args, "--at", 11, "--out", self.root / "last.png")["result"]
        self.assertIsNone(last["output_target_box"])
        self.assertFalse(last["target_box_has_uncovered_area"])

    def test_corrupt_mapping_rejected_as_input_plate_base_export_and_existing_result(self):
        key = render(self.p, self.asset, "편집본", Recipe(1, 10, stride=2))
        mapping = self.p.mapping(key)
        mapping[1][0] = 2  # Expected 3. The frame is in bounds but is not the scheduled one.
        with self.p.db(True) as db:
            db.execute("UPDATE frame_index SET mapping=? WHERE asset=?", (pack(mapping), key))
        spec = dict(observed={"0": [12, 35, 17, 17], "1": [13, 35, 17, 17]}, plate=[key, 0])
        for args in (("plan", key, "--out", self.queue), ("preview", key, "--out", self.image),
                     ("plan", self.asset, "--base", key), ("show", key, "--out", self.queue),
                     ("render", self.asset, "--stop", 2, "--motion", dumps(spec), "--apply"),
                     ("reproduce", key, "--apply")):
            with self.subTest(command=args):
                self.assertEqual(self.cli("edit", *args, status=5)["error"]["code"], "invalid_mapping")
        self.assertFalse(self.queue.exists())
        self.assertFalse(self.image.exists())
        args = ("edit", "render", self.asset, "--start", 1, "--stop", 10, "--apply", "--stride")
        failed = self.cli(*args, 2, status=5)["error"]["details"]
        self.assertEqual((failed["skipped"], failed["items"][0]["code"]), (0, "invalid_mapping"))
        self.assertEqual(len(self.p.assets()), 2)
        partial = self.cli(*args, "2,3", status=7)["error"]["details"]
        self.assertEqual((partial["failed"], partial["created"], partial["skipped"]), ([0], 1, 0))

    def test_invalid_or_invisible_batch_keeps_project_and_existing_files(self):
        spec = dumps({"observed": {"0": [12, 35, 17, 17], "11": [23, 35, 17, 17]}})
        self.cli("edit", "render", self.asset, "--motion", spec, "--paths", "restore,front",
                 "--cover", "50,20,60,50", "--apply", status=2)
        self.cli("edit", "plan", self.asset, "--motion", spec, "--paths", "copy,remove",
                 "--brightness", ",".join(map(str, range(33))), "--out", self.queue, status=2)
        self.assertFalse(self.queue.exists())
        self.cli("edit", "plan", self.asset, "--brightness", 1, "--out", self.queue)
        before = self.queue.read_bytes()
        self.cli("edit", "render", self.asset, "--queue", self.queue, "--speed", 2, "--apply", status=2)
        self.cli("edit", "preview", self.asset, "--at", 12, "--out", self.image, status=2)
        self.assertFalse(self.image.exists())
        self.assertEqual(before, self.queue.read_bytes())
        self.assertEqual(len(self.p.assets()), 1)

    def test_interruption_and_partial_failure_during_publication_resume_only_missing_jobs(self):
        commands = {}

        def add(name, help_text, handler, **kwargs):
            commands[name] = ArgumentParser()
            return commands[name]

        edit.register(add)
        for variant, error, code, done, pending in ((1, Cancelled(), 130, 1, [1, 2]), (2, OSError("저장 오류"), 7, 2, [])):
            with self.subTest(code=code):
                source = self.original(variant)
                ctx = Context(self.p.root)
                ctx.project = self.p
                args = commands["edit render"].parse_args([source, "--brightness=-10,0,10"])

                def stop(phase, n, total):
                    if phase == "2/3 · 등록 확인":
                        raise error

                with patch.object(ctx, "progress", stop), self.assertRaises(Problem) as caught:
                    edit.generate(ctx, args)
                fault = caught.exception
                self.assertEqual((fault.exit, fault.details["created"], fault.details["pending"]), (code, done, pending))
                self.assertEqual(fault.details["failed"], [1] if code == 7 else [])
                self.assertEqual(list((self.p.root / ".work").iterdir()), [])
                self.assertEqual(len(list((self.p.root / "media").iterdir())), len(self.p.assets()))
                resumed = edit.generate(ctx, args)
                self.assertEqual((resumed["created"], resumed["skipped"]), (3-done, done))
