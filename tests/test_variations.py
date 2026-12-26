"""One-factor and factorial generation from the same source interval."""
from dataclasses import replace
from fractions import Fraction
from math import ceil
from unittest.mock import patch

from test_releases import Workspace
from visualreflex import variations
from visualreflex.edit import Motion, Recipe
from visualreflex.effects import Look
from visualreflex.media import Cancelled
from visualreflex.motion import Box
from visualreflex.variations import prepare_variants, variants


class VariationTests(Workspace):
    def setUp(self):
        super().setUp()
        self.asset = self.original(0)
        self.index = self.p.index(self.asset)
        self.recipe = Recipe(1, 11, Look(crop=(8, 4, 120, 80), mirror=True))

    def choices(self, **fields):
        return variants(self.recipe, self.index, fields, baseline=True)

    def prepare(self, fields, **options):
        return prepare_variants(self.p, self.asset, "사건", self.recipe, fields, **options)

    def test_one_factor_with_exact_rates_and_distinct_baseline(self):
        controls = self.choices(speed="1, 0.5", brightness="-21.75, 0, 19", fps="30000/1001, 원래",
                                stride="1,3", size="원래, 120x80, 60 × 40")
        self.assertEqual(controls[0].recipe, self.recipe)
        self.assertEqual(len(controls), 7)
        self.assertEqual([c.recipe.look.brightness for c in controls[:3]], [0, -21.75, 19])
        self.assertTrue(all(c.recipe.look.mirror and c.recipe.look.crop == (8, 4, 120, 80) for c in controls))
        self.assertEqual((controls[3].width, controls[3].height, controls[3].rgb_bytes), (60, 40, 60*40*10*3))
        self.assertEqual(controls[4].recipe, replace(self.recipe, speed="1/2"))
        self.assertEqual(controls[5].schedule.fps, Fraction(30000, 1001))
        self.assertEqual([s.source for s in controls[6].schedule], [1, 4, 7, 10])
        self.assertEqual(len(set(c.description for c in controls)), len(controls))

    def test_one_factor_noise_seed_does_not_change_control_recipes(self):
        controls = self.choices(brightness="-18,18")
        fields = dict(noise="0,5,10", seed="11", brightness="-18,18")
        conditions = self.choices(**fields)
        self.assertEqual(conditions[:3], controls)
        self.assertEqual([(c.recipe.look.noise, c.recipe.look.seed) for c in conditions[3:]], [(5, 11), (10, 11)])
        self.assertTrue(all("시드 11" in c.description for c in conditions[3:]))
        queued = self.prepare(fields, baseline=True)
        self.assertEqual([r for _, r in queued], [c.recipe for c in conditions])
        # A base with active noise retains the existing independent seed sweep.
        self.recipe = replace(self.recipe, look=Look(noise=4, seed=2))
        self.assertEqual([(c.recipe.look.noise, c.recipe.look.seed) for c in self.choices(noise="5", seed="11")],
                         [(4, 2), (5, 2), (4, 11)])

    def test_factorial_preserves_look_and_skips_inactive_seed(self):
        fields = dict(noise="0,8", seed="17,18", fps="24,60", speed="1,3/2", size="50x60")
        entries = variants(self.recipe, self.index, fields, combine=True)
        self.assertEqual(entries, variants(self.recipe, self.index, dict(reversed(list(fields.items()))), combine=True))
        self.assertEqual(len(entries), 12)
        duration = self.index.timeline.times[11] - self.index.timeline.times[1]
        for c in entries:
            expected = ceil(duration * Fraction(c.recipe.fps) / Fraction(c.recipe.speed))
            self.assertEqual(len(c.schedule), expected)
            self.assertEqual(c.rgb_bytes, 50 * 60 * expected * 3)
            self.assertEqual("시드" in c.description, bool(c.recipe.look.noise))
        self.assertEqual({(c.recipe.look.noise, c.recipe.look.seed) for c in entries},
                         {(0, 17), (8, 17), (8, 18)})
        names = [c.description + " · 사건" for c in entries]
        queued = self.prepare(fields, combine=True, reserved=names)
        self.assertEqual(queued, [(name + " (2)", c.recipe) for name, c in zip(names, entries, strict=True)])
        self.assertEqual(len(self.p.assets()), 1)

    def test_invalid_or_too_many_entries_never_truncated(self):
        for fields in ({}, {"unrecognized": "1"}, {"gamma": "1.001"}, {"contrast": "5.01"},
                       {"brightness": "1,2,"}, {"noise": "nan"}, {"hue": "-181"},
                       {"seed": "1"}, {"noise": "0, 5", "seed": "1,2"}, {"size": "0×1"},
                       {"size": "8192x8192"}, {"size": "1x2, 1 × 2"}, {"speed": "0.5,1/2"},
                       {"speed": "0.001"}, {"speed": "+2/0"}, {"fps": "2001"},
                       {"fps": "원래, 1e3"}, {"stride": "11"}, {"stride": "1.1"},
                       {"blur": "2" * 513}, {"blur": "1, 0..2"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.choices(**fields)
        with self.assertRaises(ValueError):
            self.prepare({"seed": str(2**31), "noise": "1"}, combine=True)
        field = ",".join(map(str, range(1, 65)))
        self.assertEqual(len(self.prepare({"brightness": field})), 64)
        with self.assertRaisesRegex(ValueError, "64"):
            self.choices(brightness=field)
        with self.assertRaisesRegex(ValueError, "64"):
            self.prepare({"brightness": field, "blur": "0,1"}, combine=True)
        self.recipe = replace(self.recipe, look=Look(cover=(60, 10, 5, 2)))
        with self.assertRaisesRegex(ValueError, "화면"):
            self.choices(size="원래, 64x64")

    def test_new_timing_rechecks_visibility_and_isolates_outer_mutable_keys(self):
        plate = self.original(1, blank=True)
        motion = Motion("move", {1: Box(13, 35, 17, 17), 10: Box(22, 35, 17, 17)},
                        {1: Box(133, 22, 17, 17), 10: Box(30, 18, 17, 17)}, plate=(plate, 3))
        self.recipe = replace(self.recipe, motion=motion)
        with self.assertRaisesRegex(ValueError, "모든 출력 장"):
            self.prepare({"stride": "1,10"})
        with patch.object(variations, "check_motion_output", wraps=variations.check_motion_output) as check:
            entries = self.prepare({"brightness": "-5,5", "stride": "1,2", "size": "60×40,원래"}, combine=True)
        self.assertEqual((len(entries), check.call_count), (8, 4))
        entries[0][1].motion.observed.clear()
        self.assertEqual(len(motion.observed), 2)
        self.assertEqual(len(entries[1][1].motion.observed), 2)
        self.p.path(plate).unlink()
        with self.assertRaises(FileNotFoundError):
            self.prepare({"brightness": "1"})

    def test_cancel_and_changed_source_never_add_any_items(self):
        def cancel(phase, n, total):
            if phase == "화면·시간 조건 확인" and n == total:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            self.prepare({"speed": "1,2"}, progress=cancel)
        self.p.path(self.asset).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "지문"):
            self.prepare({"speed": "1,2"})
        self.assertIsNone(self.p.work(self.asset, "batch"))
        self.assertEqual(len(self.p.assets()), 1)

    def test_common_scale_fits_but_largest_signed_packet_delta_overflows(self):
        self.recipe = Recipe(0, 10, stride=5)
        # At scale 300,210,000 the longest delta is 5501 * denominator.
        for denominator in (410009, 999983):
            with self.assertRaisesRegex(ValueError, "프레임 길이"):
                self.prepare({"speed": f"1,10007/{denominator}"})
        self.assertEqual(len(self.prepare({"speed": "10007/390013"})), 1)
        # Using a fixed output rate changes the grid and can restore feasibility.
        entries = self.prepare({"speed": "10007/410009", "fps": "30"}, combine=True)
        self.assertEqual(len(entries), 1)

    def test_guard_and_target_equal_edge_remains_hidden_after_fractional_resize(self):
        motion = Motion("move", {0: Box(12, 35, 17, 17), 8: Box(20, 35, 17, 17)},
                        {0: Box(115, 20, 17, 17), 8: Box(115, 20, 17, 17)}, occluder=(61, 0, 71, 90))
        for mirror in (False, True):
            self.recipe = Recipe(0, 9, Look(mirror=mirror), motion=motion)
            for size in ("원래", "73x90", "80x90", "291x183"):
                with self.subTest(size=size, mirror=mirror), self.assertRaisesRegex(ValueError, "모든 출력 장"):
                    self.prepare({"size": size})
            self.recipe = replace(self.recipe, motion=replace(motion, occluder=(61, 0, 65, 90)))
            self.assertEqual(len(self.prepare({"size": "73x90"})), 1)
