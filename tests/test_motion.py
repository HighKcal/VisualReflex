import unittest
from dataclasses import FrozenInstanceError
from fractions import Fraction as F

import numpy as np

from visualreflex.motion import Box, composite, interpolate, object_mask, suggest


def ball(plate, x, y, radius):
    """Independent, integer-centred disk with a highlight and exact edge box."""
    rows, cols = np.ogrid[:plate.shape[0], :plate.shape[1]]
    rgb = plate.copy()
    rgb[(cols - x) ** 2 + (rows - y) ** 2 <= radius ** 2] = (237, 210, 16)
    rgb[y - radius // 2:y, x - radius // 2:x] = (255, 255, 190)
    return rgb, Box(x - radius, y - radius, 2 * radius + 1, 2 * radius + 1)


def grid(h=96, w=160):
    plate = np.full((h, w, 3), (35, 45, 98), np.uint8)
    plate[:, ::13] = (58, 63, 110)
    plate[::11] = (23, 58, 72)
    return plate


class GeometryTests(unittest.TestCase):
    def test_box_and_fractional_time(self):
        first, last = Box(0, 4, 10, 20), Box(300, -96, 110, 220)
        self.assertEqual(first.center, (5, 14))
        with self.assertRaises(FrozenInstanceError):
            first.w = 8
        base = F(2**55, 1)
        times = [base + F(x, 1000) for x in (100, 133, 183, 200)]
        keys = {3: last, 0: first}
        self.assertEqual(interpolate(keys, 1, times), Box(99, -29, 43, 86))
        self.assertEqual(interpolate(keys, 2, times), Box(249, -79, 93, 186))
        self.assertIs(interpolate(keys, 3, times), last)
        # A manually corrected key changes only adjacent segments.
        fixed = interpolate(keys, 1, times)
        keys[1] = fixed
        keys[2] = Box(142, 120, 20, 40)
        self.assertIs(interpolate(keys, 1, times), fixed)
        self.assertIs(interpolate({0: first}, 0, times), first)

    def test_bad_keys_and_no_extrapolation(self):
        for values in ((0, 0, 0, 1), (3, 4, 9, -1), (float("nan"), 1, 2, 3),
                       (0, 0, float("inf"), 1), (True, 2, 3, 4)):
            with self.assertRaises(ValueError):
                Box(*values)
        b = Box(2, 2, 5, 5)
        for keys, index in (({}, 1), ({0: b, 2: b}, -1), ({1: b, 2: b}, 0),
                            ({0: b, 1: b}, 2), ({2: b, 3: b}, 2), ({0: b, 2: b}, 1)):
            with self.assertRaises(ValueError):
                interpolate(keys, index, (F(0), F(0), F(2)))

    def test_contours_and_edges(self):
        size, box = (11, 13), Box(3, 2, 6, 6)
        rect = object_mask(size, box, shape="rectangle", feather=0)
        self.assertEqual(rect.dtype, np.float32)
        self.assertEqual(rect.sum(), 36)
        self.assertEqual(rect[2, 3], 1)
        self.assertEqual(rect[2, 9], 0)
        ellipse = object_mask(size, box, feather=0)
        self.assertEqual(ellipse[2, 3], 0)
        self.assertEqual(ellipse[4, 6], 1)
        soft = object_mask(size, box, shape="rect", feather=1)
        self.assertEqual(soft[2, 4], .5)
        self.assertEqual(soft[3, 4], 1)
        left = [(0, 0), (.5, 0), (.5, 1), (0, 1)]
        poly = object_mask(size, box, shape="polygon", polygon=left, feather=0)
        self.assertEqual(poly.sum(), 18)
        np.testing.assert_array_equal(poly, object_mask(
            size, box, shape="polygon", polygon=left[::-1], feather=0))
        self.assertFalse(object_mask(size, Box(-50, -20, 4, 5)).any())
        for vertices in (None, [], [(0, 0), (1, 0), (2, 1)], [(0, 0), (1, 0), (.5, 0)]):
            with self.assertRaises(ValueError):
                object_mask(size, box, shape="polygon", polygon=vertices)


class SuggestionTests(unittest.TestCase):
    def test_chained_translation_and_growth(self):
        background = grid()
        for plate in (None, background):
            previous, tracked = ball(background, 26, 50, 5)
            for i in range(1, 17):
                current, expected = ball(background, 26 + 6 * i, 50 - i, 5 + i // 2)
                tracked, score = suggest(previous, current, tracked, plate=plate)
                self.assertEqual(tracked, expected)
                self.assertTrue(.3 < score <= 1)
                previous = current

    def test_disappearance_uniform_image_and_lookalikes(self):
        blank = np.zeros((64, 128, 3), dtype=np.uint8)
        before, box = ball(blank, 64, 32, 5)
        after, _ = ball(blank, 31, 32, 5)
        both, _ = ball(after, 97, 32, 5)
        self.assertEqual(suggest(before, blank, box), (box, 0))
        self.assertEqual(suggest(blank, blank, box), (box, 0))
        self.assertLess(suggest(before, both, box)[1], .01)
        self.assertEqual(suggest(before, after, box, radius=6)[1], 0)
        self.assertEqual(suggest(before, after, Box(4, -2, 6, 6))[1], 0)
        self.assertEqual(suggest(before, after, Box(4, 4, 1, 1))[1], 0)
        with self.assertRaises(ValueError):
            suggest(before, blank, box, radius=0)

    def test_tiny_ball_on_textured_background(self):
        noise = np.random.default_rng(427).integers(0, 256, (96, 160, 3), dtype=np.uint8)
        image, box = ball(noise, 30, 39, 2)
        after, expected = ball(noise, 50, 44, 2)
        self.assertLess(suggest(image, noise, box)[1], .25)
        self.assertEqual(suggest(image, noise, box, plate=noise)[1], 0)
        self.assertEqual(suggest(image, after, box, plate=noise)[0], expected)


class CompositeTests(unittest.TestCase):
    def setUp(self):
        self.plate = grid()
        self.rgb, self.box = ball(self.plate, 27, 40, 9)
        self.target = Box(90, 30, 19, 19)

    def test_round_trip_and_removal_are_real_operations(self):
        self.rgb.setflags(write=False)
        self.plate.setflags(write=False)
        removed = composite(self.rgb, self.box, None, plate=self.plate)
        np.testing.assert_array_equal(removed, self.plate)
        restored = composite(self.rgb, self.box, self.box, plate=self.plate)
        self.assertFalse(np.shares_memory(restored, self.rgb))
        np.testing.assert_array_equal(restored, self.rgb)
        wrong = self.rgb.copy()
        wrong[40, 37] = (10, 20, 30)  # Outside the disk but inside the erase margin.
        self.assertFalse(np.array_equal(
            composite(wrong, self.box, self.box, plate=self.plate), wrong))

    def test_retimed_foreground_uses_current_erase_and_distinct_source(self):
        frame = self.plate.copy()
        frame[14:22, 55:63] = (30, 210, 72)
        source = Box(55, 14, 8, 8)
        frame.setflags(write=False)
        result = composite(self.rgb, self.box, self.target, plate=self.plate,
                           foreground=frame, source=source, shape="rect", feather=0)
        expected = self.plate.copy()
        expected[30:49, 90:109] = (30, 210, 72)
        np.testing.assert_array_equal(result, expected)
        # Moving a foreground onto its old extent must use pre-removal RGB.
        overlap = composite(self.rgb, self.box, Box(21, 31, 19, 19), plate=self.plate)
        np.testing.assert_array_equal(overlap[40, 30], self.rgb[40, 27])

    def test_trajectory_outside_does_not_squeeze_or_wrap(self):
        rgb = self.plate.copy()
        rgb[2:5, 3:11] = np.arange(8).reshape(1, 8, 1) * 27
        b = Box(3, 2, 8, 3)
        for x in (-9, -3, 157, 160, 300):
            result = composite(rgb, b, Box(x, 40, 8, 3), plate=self.plate,
                               shape="rect", feather=0)
            expected = self.plate.copy()
            for j in range(8):
                if 0 <= x + j < 160:
                    expected[40:43, x + j] = rgb[2:5, 3 + j]
            np.testing.assert_array_equal(result, expected)
        result = composite(rgb, b, Box(33.6, 42.6, 8, 3), plate=self.plate,
                           shape="rect", feather=0)
        np.testing.assert_array_equal(result[42], self.plate[42])
        np.testing.assert_array_equal(result[:, 33], self.plate[:, 33])

    def test_truncated_source_can_only_expose_observed_parts(self):
        rgb = self.plate.copy()
        rgb[:4, 10:18] = (40, 180, 50)
        source = Box(10, -4, 8, 8)
        result = composite(rgb, source, Box(30, -4, 8, 8), plate=self.plate,
                           shape="rect", feather=0)
        np.testing.assert_array_equal(result[:4, 30:38], rgb[:4, 10:18])
        with self.assertRaisesRegex(ValueError, "잘린"):
            composite(rgb, source, Box(30, 0, 8, 8), plate=self.plate)
        result = composite(rgb, source, self.target, plate=self.plate,
                           foreground=self.rgb, source=self.box, shape="rect")
        np.testing.assert_array_equal(result[39, 99], self.rgb[40, 27])

    def test_protect_occluding_structure(self):
        mask = np.zeros(self.rgb.shape[:2], dtype=bool)
        mask[:, 97:100] = True
        result = composite(self.rgb, self.box, self.target, plate=self.plate, occluder=mask)
        np.testing.assert_array_equal(result[mask], self.rgb[mask])
        self.assertFalse(np.array_equal(result[39, 102], self.plate[39, 102]))
        mask[40, 27] = True
        with self.assertRaisesRegex(ValueError, "가려진"):
            composite(self.rgb, self.box, self.target, plate=self.plate, occluder=mask)
        removed = composite(self.rgb, self.box, None, plate=self.plate,
                            occluder=mask.astype(np.uint8) * 255)
        np.testing.assert_array_equal(removed[mask], self.rgb[mask])
        np.testing.assert_array_equal(removed[~mask], self.plate[~mask])

    def test_protection_also_applies_to_a_retimed_donor(self):
        donor, source = ball(self.plate, 63, 43, 8)
        protected = np.zeros(self.rgb.shape[:2], np.uint8)
        protected[36:51, 61:65] = 255
        donor[protected != 0] = 0
        kwargs = dict(plate=self.plate, foreground=donor, source=source, occluder=protected)
        with self.assertRaisesRegex(ValueError, "가려진"):
            composite(self.rgb, self.box, self.target, **kwargs)
        # Reuse at the very same coordinates preserves the static occluder.
        same = composite(self.rgb, self.box, source, **kwargs)
        np.testing.assert_array_equal(same[protected != 0], self.rgb[protected != 0])
        # Destination hidden off screen needs no pixels from that donor.
        gone = composite(self.rgb, self.box, Box(180, 10, 12, 12), **kwargs)
        np.testing.assert_array_equal(gone, self.plate)

    def test_premultiplied_linear_light_and_difference(self):
        plate = np.zeros((16, 32, 3), np.uint8)
        plate[:, 16:, 1] = 255
        rgb = plate.copy()
        rgb[4:6, 4:6, 0] = 188  # Half-covered full red on black, in sRGB.
        result = composite(rgb, Box(4, 4, 2, 2), Box(20, 4, 2, 2), plate=plate, shape="rect")
        np.testing.assert_allclose(result[4, 20], (188, 187, 0), atol=1)
        b = Box(3, 3, 5, 5)
        result = composite(rgb, b, Box(19, 3, 5, 5), shape="rectangle", plate=plate,
                           feather=0, difference=8)
        np.testing.assert_array_equal(result[3, 19], plate[3, 19])
        np.testing.assert_array_equal(result[4, 20], rgb[4, 4])
        with self.assertRaisesRegex(ValueError, "구분"):
            composite(plate, b, b, plate=plate, difference=8)

    def test_residual_tail_and_polygon(self):
        rgb = self.plate.copy()
        rgb[10:14, 8:12] = 254
        rgb[10:14, 6:8] = 141  # Residual blur beyond the observed box.
        box = Box(8, 10, 4, 4)
        tight = composite(rgb, box, None, plate=self.plate, shape="rect", padding=0)
        self.assertEqual(tight[11, 6, 0], 141)
        clean = composite(rgb, box, None, plate=self.plate, shape="rect", padding=2)
        np.testing.assert_array_equal(clean, self.plate)
        mask = [(0, 0), (.5, 0), (.5, 1), (0, 1)]
        edited = composite(rgb, box, Box(30, 10, 4, 4), plate=self.plate,
                           shape="polygon", polygon=mask, feather=0)
        self.assertEqual(edited[11, 31, 0], 254)
        np.testing.assert_array_equal(edited[11, 32], self.plate[11, 32])

    def test_inpaint_locality_and_input_errors(self):
        plain = np.full_like(self.rgb, 44)
        ball_rgb, b = ball(plain, 38, 38, 9)
        clean = composite(ball_rgb, b, None)
        np.testing.assert_allclose(clean, plain, atol=5)
        np.testing.assert_array_equal(clean[:20], ball_rgb[:20])
        with self.assertRaisesRegex(ValueError, "주변"):
            composite(plain, Box(0, 0, 160, 96), None, shape="rect")
        for params in (dict(shape="other"), dict(padding=-1), dict(feather=float("inf")),
                       dict(plate=self.plate[:-1]), dict(occluder=self.rgb), dict(difference=10),
                       dict(foreground=self.rgb.astype(np.float32))):
            with self.assertRaises(ValueError):
                composite(self.rgb, self.box, self.target, **params)
        with self.assertRaises(ValueError):
            composite(self.rgb[..., 0], self.box, self.target)


if __name__ == "__main__":
    unittest.main()
