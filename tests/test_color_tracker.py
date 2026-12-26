import unittest

import cv2
import numpy as np

from visualreflex.motion import Box, suggest_color


class ColorTrackerTests(unittest.TestCase):
    @staticmethod
    def frame(*objects):
        a = np.full((100, 140, 3), 82, np.uint8)
        for x, y, color in objects:
            cv2.circle(a, (x, y), 6, color, -1)
        return a

    def test_red_wrap_keeps_user_size(self):
        prior = self.frame((55, 44, (240, 0, 12)))
        current = self.frame((27, 48, (240, 15, 0)))
        found, score = suggest_color(prior, current, Box(47, 37, 17, 14))
        self.assertEqual(found.center, (27.5, 48.5))
        self.assertEqual((found.w, found.h), (17, 14))
        self.assertGreater(score, .9)

    def test_ambiguous_gray_missing_or_region_crossing_edge(self):
        y = (240, 230, 30)
        prior = self.frame((50, 50, y))
        for after in [self.frame(), self.frame((1, 50, y)), self.frame((40, 50, y), (65, 50, y)),
                      self.frame((55, 48, (30, 180, 10)))]:
            _, score = suggest_color(prior, after, Box(42, 42, 17, 17))
            self.assertLess(score, .5)
        _, score = suggest_color(self.frame(), prior, Box(42, 42, 17, 17))
        self.assertEqual(score, 0.)
        with self.assertRaises(ValueError):
            suggest_color(prior, prior, Box(40, 40, 10, 10), radius=0)
