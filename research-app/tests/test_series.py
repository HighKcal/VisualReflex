"""Shared screen-space presets, effect inheritance and batch preflight."""
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from support import movie
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.media import Cancelled, Index
from visualreflex.motion import Box
from visualreflex.project import Project
from visualreflex.projection import SphereProjection
from visualreflex.registration import PlateFit
from visualreflex.series import APPROACH, PRESETS, combinations, motion_quality, prepare_series, preset_path
from visualreflex.timing import Stamp, Timeline


class PresetTest(unittest.TestCase):
    def test_plate_rejections_follow_both_sample_clocks_once_per_output(self):
        index = Index({"width": 100, "height": 50}, Timeline(
            (Stamp(i, 1) for i in range(32)), Fraction(1, 30)), [], {})
        boxes = {i: Box(20, 10, 10, 10) for i in (0, 31)}
        fit = PlateFit(0, 8, ((0, 0),) * 32, (5,))
        m = Motion("move", boxes, boxes, ("plate", 0), tempo="1/2", alignment=fit)

        def quality(motion=m, **options):
            return motion_quality(index, Recipe(0, 32, motion=motion, **options))

        slow = quality(stride=2)
        self.assertEqual((slow["inpaint_frames"], slow["alignment_fallbacks"]), (0, {}))
        self.assertEqual(slow["object_alignment_fallbacks"], {"manual": 1})
        self.assertEqual(slow["alignment_fallback_frames"], 1)
        self.assertIn("object_alignment_fallback", slow["warnings"])
        self.assertNotIn("inpaint", slow["warnings"])
        self.assertTrue({4, 5, 6} <= set(slow["review_ordinals"]))
        # At 60 fps source 5 is displayed twice, donor 5 four times (10,11).
        held = quality(fps="60")
        self.assertEqual((held["alignment_fallbacks"], held["object_alignment_fallbacks"],
                          held["alignment_fallback_frames"]), ({"manual": 2}, {"manual": 4}, 6))
        restored = quality(replace(m, mode="restore", target={}))
        self.assertEqual((restored["alignment_fallbacks"], restored["object_alignment_fallbacks"],
                          restored["alignment_fallback_frames"]), ({"manual": 1}, {"manual": 1}, 1))
        # Native off-screen targets skip extraction. A later crop does not.
        for skip in (replace(m, mode="remove", target={}), replace(m, tempo="2"),
                     replace(m, target={i: Box(100, 10, 10, 10) for i in boxes})):
            q = quality(skip)
            self.assertEqual(q["object_alignment_fallbacks"], {})
            self.assertEqual(q["alignment_fallback_frames"], 1)
            self.assertIn("removal_alignment_fallback", q["warnings"])
        cropped = quality(stride=2, look=Look(crop=(0, 0, 20, 40)))
        self.assertEqual((cropped["outside_frames"], cropped["object_alignment_fallbacks"]),
                         (16, {"manual": 1}))
        plain = quality(replace(m, plate=None, alignment=None))
        self.assertEqual((plain["inpaint_frames"], plain["alignment_fallback_frames"]), (32, 0))

    def test_donor_cutoff_and_fixed_fps_on_26_frame_interval(self):
        index = Index({"width": 420, "height": 340}, Timeline(
            (Stamp(i, 1) for i in range(302)), Fraction(1, 30)), [], {})
        boxes = {i: Box(50, 50, 18, 14) for i in (275, 300)}

        def quality(*, tempo="1", **kwargs):
            motion = Motion("move", boxes, boxes, tempo=tempo)
            return motion_quality(index, Recipe(275, 301, motion=motion, **kwargs))

        slow = quality(tempo="1/2")
        self.assertEqual((slow["last_object_ordinal"], slow["object_repeated"], slow["object_frames"]),
                         (287, 13, 26))
        self.assertFalse(slow["path_complete"])
        fast = quality(tempo="2")
        self.assertEqual((fast["object_frames"], fast["background_only_frames"], fast["last_visible_output"]),
                         (13, 13, 12))
        self.assertIn("object_ends_early", fast["warnings"])
        self.assertTrue({12, 13} <= set(fast["review_ordinals"]))
        for speed, last, end in [("1/2", "5/3", "26/15"), ("2", "5/12", "13/30")]:
            q = quality(speed=speed)
            self.assertTrue(q["path_complete"])
            self.assertEqual((q["frames"], q["object_frames"], q["last_object_ordinal"]), (26, 26, 300))
            self.assertEqual((q["last_pts_s"], q["duration_s"]), (last, end))
        held = quality(speed="1/2", fps="30")
        self.assertEqual((held["frames"], held["source_repeated"], held["source_skipped"]), (52, 26, 0))
        skipped = quality(speed="2", fps="30")
        self.assertEqual((skipped["frames"], skipped["source_skipped"], skipped["object_skipped"]), (13, 13, 13))
        self.assertFalse(skipped["path_complete"])
        sparse = quality(stride=5)
        self.assertTrue(sparse["path_complete"])
        self.assertEqual(sparse["object_skipped"], 20)
        self.assertEqual(quality(fps="1")["fps_padding_s"], "2/15")
        self.assertIsNone(motion_quality(index, Recipe(275, 301)))

    def test_geometry_does_not_conflate_exit_occlusion_and_missing_donor(self):
        index = Index({"width": 100, "height": 50}, Timeline(
            (Stamp(i, 1) for i in range(5)), Fraction(1, 30)), [], {})
        target = {i: Box(x, 12, 20, 10) for i, x in enumerate([0, 5, 20, 30, 90])}
        observed = {i: Box(60, 12, 10, 10) for i in range(5)}
        # Crop starts at x=10. Under mirror+resize the cover hides x=[20,30),
        # touching the protection at x=[30,40). Together they cover target 2.
        look = Look(crop=(10, 0, 80, 50), size=(40, 25), mirror=True, cover=(30, 0, 5, 25))
        motion = Motion("move", observed, target, occluder=(30, 0, 10, 50), methods={1: "suggested"})
        q = motion_quality(index, Recipe(0, 5, look, motion=motion))
        self.assertEqual((q["object_frames"], q["box_visible_frames"], q["outside_frames"]), (5, 3, 1))
        self.assertEqual((q["fully_masked_frames"], q["partially_masked_frames"], q["clipped_frames"]), (1, 2, 2))
        self.assertEqual((q["max_axis_scale"], q["first_visible_output"], q["last_visible_output"]), (2, 0, 3))
        self.assertIn("check_tracking", q["warnings"])
        self.assertEqual(q["review_ordinals"], list(range(5)))

    def test_growth_uses_vfr_midpoint_and_unmodified_observations(self):
        times = (0, 2, 3, 4, 70, 100)
        timeline = Timeline((Stamp(n, 1) for n in times), Fraction(1, 1000))
        observed = {0: Box(10, 20, 10, 8), 5: Box(90, 65, 20, 16)}

        def path(key):
            return preset_path(key, observed, timeline, 0, 6, 200, 90)

        self.assertEqual(path("copy"), observed)
        self.assertEqual(path("shift_left")[0], Box(-20, 20, 10, 8))
        self.assertEqual(path("shift_right")[5], Box(120, 65, 20, 16))
        for key in APPROACH:
            track = path(key)
            self.assertEqual(set(track), {0, 4, 5})
            self.assertAlmostEqual(track[4].w, 10 * (1 + .7 * (.4 + .6 * .7)))
            self.assertAlmostEqual(track[5].h, 16)
            self.assertAlmostEqual(track[5].center[1], 45)
        self.assertEqual(path("front")[0].center[0], 100)
        self.assertLess(path("left")[0].center[0], 100)
        self.assertGreater(path("right")[0].center[0], 100)
        self.assertEqual(path("miss_left")[5].x + path("miss_left")[5].w, 0)
        self.assertEqual(path("miss_right")[5].x, 200)
        for i in range(100, 260):
            observed[0] = observed[5] = Box(10, 20, i / 10, 17)
            last = path("miss_left")[5]
            self.assertEqual(last.x + last.w, 0)
            self.assertEqual(path("miss_right")[5].x, 200)
        with self.assertRaises(ValueError):
            path("miss")
        with self.assertRaises(ValueError):
            preset_path("front", {5: observed[5]}, timeline, 0, 6, 200, 90)

    def test_combinations_are_exact_and_controls_are_single(self):
        self.assertEqual(combinations(["left", "restore", "remove"], "0.5, 1, 6/3"),
                         [("left", "1/2"), ("left", "1"), ("left", "2"), ("restore", "1"), ("remove", "1")])
        self.assertEqual(combinations(["remove"], ""), [("remove", "1")])
        for paths, text in [([], "1"), (["x"], "1"), (["copy", "copy"], "1")]:
            with self.assertRaises(ValueError):
                combinations(paths, text)
        for text in ("", "2,", "0", "-1", "1, 0/0", ".5, 1/2", "1,2,3,4,5,6,7", "65", "foo"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                combinations(["right"], text)


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.project = Project.create(self.root / "시험")
        self.source = self.video("입력")
        self.plate = self.video("빈 장면", blank=True)
        self.timeline = self.project.index(self.source).timeline
        self.keys = {i: Box(12 + i, 35, 17, 17) for i in range(2, 10)}
        self.motion = Motion("move", self.keys, {2: Box(70, 14, 17, 17), 9: Box(82, 23, 25, 25)},
                             plate=(self.plate, 3), methods={2: "manual", 9: "color"})
        self.base = Recipe(2, 10, motion=self.motion)

    def video(self, name, **options):
        path = self.root / f"{name}.mov"
        movie(path, 12, **options)
        return self.project.import_video(path)

    def prepare(self, paths, tempos="1", recipe=None, **options):
        return prepare_series(self.project, self.source, "원본" * 150, recipe or self.base,
                              paths, tempos, **options)

    def test_clip_speed_composes_exactly_and_controls_share_each_grid(self):
        base = replace(self.base, speed="3/2", motion=replace(self.motion, tempo="4"))
        entries = self.prepare(["current", "restore", "remove"], "1/2,2", base, tempo_scope="clip")
        self.assertEqual(len(entries), 6)
        for i, (name, recipe) in enumerate(entries):
            self.assertEqual(recipe.speed, ("3/4", "3")[i % 2])
            self.assertEqual(recipe.motion.tempo, "1")
            self.assertIn(f"전체 {recipe.speed}×", name)
            self.assertEqual(Recipe.from_dict(recipe.to_dict()), recipe)
            quality = motion_quality(self.project.index(self.source), recipe)
            self.assertEqual(quality["inpaint_frames"], 0)
            self.assertIs(quality["path_complete"], None if i >= 4 else True)
        self.assertEqual(base.motion.tempo, "4")
        for scope, tempo in [("typo", "1"), ("clip", "44"), ("clip", "1/2,0.5")]:
            with self.subTest(scope=scope, tempo=tempo), self.assertRaises(ValueError):
                self.prepare(["remove"], tempo, base, tempo_scope=scope)

    def test_clip_preflight_checks_visibility_on_each_final_grid(self):
        # Only the last source frame has a visible target. The fast fixed
        # grid skips it, even though the base and the slower grid use it.
        targets = {i: Box(85 if i == 9 else 160, 12, 17, 17) for i in self.keys}
        base = replace(self.base, motion=replace(self.motion, target=targets), fps="120")
        self.assertEqual(len(self.prepare(["current"], "1/2", base, tempo_scope="clip")), 1)
        with self.assertRaisesRegex(ValueError, "모든 출력 장"):
            self.prepare(["current"], "1/2,64", base, tempo_scope="clip")

    def test_combination_preserves_review_and_global_conditions(self):
        motion = replace(self.motion, shape="polygon", polygon=((0, 0), (1, 0), (1, 1), (0, 1)),
                         difference=20, occluder=(0, 70, 160, 20), feather=2.5, padding=3)
        recipe = Recipe(2, 10, Look(mirror=True, brightness=12, size=(80, 45)), "3/2", "50", 2, motion)
        paths = [key for _, key in PRESETS] + ["current", "restore", "remove"]
        rows = self.prepare(paths, "1/2,1,2", recipe, centre_y=25)
        names = [name for name, _ in rows]
        self.assertEqual(len(rows), 29)
        self.assertEqual(len(set(names)), 29)
        self.assertTrue(all(len(name) <= 300 for name in names))
        for (_, item), (key, speed) in zip(rows, combinations(paths, "1/2,1,2"), strict=True):
            m = item.motion
            self.assertEqual(replace(item, motion=motion), recipe)
            self.assertEqual(replace(m, mode="move", tempo="1", target=motion.target), motion)
            self.assertEqual(m.tempo, speed)
            self.assertEqual(m.mode, key if key in ("restore", "remove") else "move")
            if key in APPROACH:
                for box in m.target.values():
                    self.assertAlmostEqual(box.center[1], 22.5)
            elif key == "current":
                self.assertEqual(m.target, motion.target)
            elif key in ("restore", "remove"):
                self.assertFalse(m.target)
            else:
                self.assertEqual(m.target, preset_path(key, self.keys, self.timeline, 2, 10, 160, 90))
        later = self.prepare(["current"], recipe=recipe, reserved=names)
        self.assertNotIn(later[0][0], names)
        self.assertLessEqual(len(later[0][0]), 300)
        self.assertEqual(len(self.project.assets()), 2)
        self.assertIsNone(self.project.work(self.source, "batch"))

    def test_projection_never_relabelled_as_a_screen_path(self):
        model = SphereProjection(100, 100, 80, 45, .15, 0, 0, 3, .2, .1, 2, 1)
        motion = replace(self.motion, projection=model, target=model.track(self.timeline, 2, 10))
        recipe = replace(self.base, motion=motion)
        with self.assertRaisesRegex(ValueError, "2D"):
            self.prepare(["front", "current"], recipe=recipe)
        rows = self.prepare(["restore", "remove", "copy", "front"], recipe=recipe)
        for _, item in rows:
            self.assertIsNone(item.motion.projection)
            self.assertNotEqual(item.motion.target, motion.target)
        self.assertEqual(motion.projection, model)
        with self.assertRaisesRegex(ValueError, "투영"):
            self.prepare(["front"], recipe=replace(recipe, motion=replace(motion, target=self.keys)))

    def test_end_to_end_obstruction_and_y_adjustment(self):
        blocked = replace(self.motion, occluder=(45, 26, 70, 45))
        recipe = replace(self.base, motion=blocked)
        with self.assertRaisesRegex(ValueError, "모든 출력 장"):
            self.prepare(["restore", "front"], recipe=recipe)
        result = self.prepare(["front"], recipe=recipe, centre_y=10)
        self.assertIn("Y 10%", result[0][0])
        for box in result[0][1].motion.target.values():
            self.assertAlmostEqual(box.center[1], 9)
        with self.assertRaisesRegex(ValueError, "화면 밖"):
            self.prepare(["front"], recipe=replace(self.base, look=Look(crop=(0, 0, 30, 80))))
        # The protected right half becomes the left half after mirroring.
        # A final black cover on the right then hides the entire output.
        two_masks = replace(self.base, motion=replace(self.motion, occluder=(80, 0, 80, 90)),
                            look=Look(mirror=True, size=(80, 45), cover=(40, 0, 40, 45)))
        with self.assertRaisesRegex(ValueError, "검은 가림"):
            self.prepare(["front"], recipe=two_masks)
        visible = replace(two_masks, look=replace(two_masks.look, cover=(41, 0, 39, 45)))
        self.assertEqual(len(self.prepare(["front"], recipe=visible)), 1)
        for y in (-1, 101, float("nan")):
            with self.assertRaises(ValueError):
                self.prepare(["front"], centre_y=y)

    def test_retimed_occlusion_missing_or_changed_plate_and_bad_conditions(self):
        j, _, _ = replace(self.motion, tempo="2").indices(self.timeline, 2, 10, 4)
        observed = dict(self.keys)
        observed[j] = Box(58, 24, 16, 16)
        blocked = replace(self.motion, observed=observed, occluder=(65, 25, 5, 15))
        with self.assertRaisesRegex(ValueError, "5번째 장.*가려진"):
            self.prepare(["restore", "front"], "2", replace(self.base, motion=blocked))
        bad_sar = self.video("다른 화면", sar=Fraction(4, 3))
        for m in (None, replace(self.motion, plate=(bad_sar, 0)), replace(self.motion, plate=(self.plate, 20)),
                  replace(self.motion, observed={2: self.keys[2]}), replace(self.motion, padding=200),
                  replace(self.motion, shape="polygon", polygon=((0, 0), (1, 1), (2, 2)))):
            with self.assertRaises(ValueError):
                self.prepare(["front"], recipe=replace(self.base, motion=m))
        self.project.path(self.plate).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "지문"):
            self.prepare(["copy"])
        self.project.path(self.plate).unlink()
        with self.assertRaises(FileNotFoundError):
            self.prepare(["copy"])

    def test_cancel_even_after_checking_last_variant_writes_nothing(self):
        def cancel(phase, n, total):
            if phase.startswith("2/2") and n == total:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            self.prepare(["front", "remove"], progress=cancel)
        self.assertEqual(len(self.project.assets()), 2)
        self.assertIsNone(self.project.work(self.source, "batch"))
