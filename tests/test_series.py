"""Shared screen-space presets, effect inheritance and batch preflight."""
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from support import movie
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.project import Project
from visualreflex.projection import SphereProjection
from visualreflex.series import APPROACH, PRESETS, combinations, prepare_series, preset_path
from visualreflex.timing import Stamp, Timeline


class PresetTest(unittest.TestCase):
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
