import json
import unittest

import numpy as np

from visualreflex.effects import Filter, Look, measurements


class EffectsTests(unittest.TestCase):
    def setUp(self):
        self.rgb = np.random.default_rng(4).integers(0, 256, (24, 48, 3), np.uint8)

    def test_identity_and_bounds(self):
        np.testing.assert_array_equal(Filter(Look(), 48, 24)(self.rgb, 0), self.rgb)
        for args in [
            dict(size=(0, 20)), dict(size=(16384, 16384)), dict(saturation=float("nan")),
            dict(cover=(0, 0, 50, 20)), dict(mirror="false"), dict(gamma=-1),
            dict(crop=(1, 2, 48, 22)), dict(seed=-1), dict(crop=(0., 1., 3., 3.)),
        ]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                Filter(Look(**args), 48, 24)

    def test_mirror_twice_point_and_box(self):
        op = Filter(Look(mirror=True), 640, 360).geometry
        self.assertEqual(op.pixel(100, 14), (539, 14))
        self.assertEqual(op.box(100, 30, 40, 70), (500, 30, 40, 70))
        self.assertEqual(op.pixel(*op.pixel(100, 14)), (100, 14))
        f = Filter(Look(mirror=True), 48, 24)
        np.testing.assert_array_equal(f(f(self.rgb, 0), 0), self.rgb)

    def test_crop_resize_clip_and_disappear(self):
        f = Filter(Look(crop=(8, 4, 24, 16), size=(12, 8), mirror=True), 48, 24)
        self.assertEqual(f(self.rgb, 4).shape, (8, 12, 3))
        self.assertEqual(f.geometry.box(4, 4, 12, 6), (8, 0, 4, 3))
        self.assertIsNone(f.geometry.box(40, 2, 5, 4))
        self.assertEqual(f.geometry.edge(8, 4), (12, 0))

    def test_seed_and_recipe_round_trip(self):
        params = dict(noise=12, seed=761, gamma=.9, blur=.7, brightness=5,
                      saturation=.75, hue=-45, cover=(5, 5, 8, 8), mirror=True)
        settings = Look(**params)
        other = Look.from_dict(json.loads(json.dumps(settings.to_dict())))
        f = Filter(settings, 48, 24)
        g = Filter(other, 48, 24)
        copy = self.rgb.copy()
        np.testing.assert_array_equal(f(self.rgb, 8), g(self.rgb, 8))
        self.assertFalse(np.array_equal(f(self.rgb, 0), f(self.rgb, 8)))
        fixed = Filter(Look(**params, fixed_noise=True), 48, 24)
        np.testing.assert_array_equal(fixed(self.rgb, 0), fixed(self.rgb, 9))
        self.assertTrue((Filter(Look(cover=(5, 5, 8, 8)), 48, 24)(self.rgb, 0)[5:13, 5:13] == 0).all())
        np.testing.assert_array_equal(copy, self.rgb)

    def test_saturation_and_histogram(self):
        f = Filter(Look(brightness=255), 48, 24)
        self.assertEqual(measurements(f(self.rgb, 0))["white"], 1.0)
        rgb = Filter(Look(saturation=0), 48, 24)(self.rgb, 0)
        np.testing.assert_array_equal(rgb[:, :, 0], rgb[:, :, 1])
        self.assertEqual(sum(measurements(rgb)["histogram"]), 48*24)
