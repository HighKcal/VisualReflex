from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from support import movie
from visualreflex.audit import verify_project
from visualreflex.edit import Motion, MotionRenderer, Recipe, register_plate
from visualreflex.media import Cancelled, quiet
from visualreflex.motion import Box, composite, object_mask
from visualreflex.project import Project
from visualreflex.registration import PlateFit, match_plate
from visualreflex.render import render, reproduce
from visualreflex.ui.inspector import _Record


def shift(image, dx, dy):
    return np.roll(image, (-dy, -dx), axis=(0, 1))


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.plate = np.random.default_rng(728).integers(0, 256, (90, 160, 3), dtype=np.uint8)
        self.box = Box(50, 35, 14, 12)
        self.rgb = shift(self.plate, 7, -4)
        self.rgb[35:47, 50:64] = (255, 234, 11)

    def test_motion_sign_exact_patch_and_missing_texture(self):
        step = match_plate(self.rgb, self.plate, self.box, radius=12)
        self.assertEqual(step, (7, -4))
        erased = composite(self.rgb, self.box, None, plate=self.plate, shape="rect", offsets=(step, step))
        np.testing.assert_array_equal(erased, shift(self.plate, 7, -4))
        for color in ((0, 0, 0), (250, 250, 250)):
            rgb = self.rgb.copy()
            rgb[31:51, 46:68] = color
            self.assertEqual(match_plate(rgb, self.plate, self.box, radius=12), step)
        self.assertEqual(match_plate(self.rgb, self.plate, self.box, radius=7), "boundary")
        self.assertEqual(match_plate(self.plate*0, self.plate, self.box, radius=12), "texture")
        self.assertEqual(match_plate(self.plate, self.plate*0, self.box, radius=12), "weak")
        periodic = np.tile(self.plate[:5, :5], (18, 32, 1))
        self.assertEqual(match_plate(periodic, periodic, self.box, radius=12), "ambiguous")
        unrelated = np.flip(self.plate, 0).copy()
        self.assertEqual(match_plate(unrelated, self.plate, self.box, radius=12), "weak")
        tinted = self.plate.copy()
        tinted[:, :, 2] = np.maximum(0, tinted[:, :, 2].astype(int) - 56)
        self.assertEqual(match_plate(self.rgb, tinted, self.box, radius=12), "weak")

    def test_single_false_peak_when_correct_period_is_outside_search(self):
        rng = np.random.default_rng(82)
        world = np.tile(rng.integers(0, 256, (83, 47, 3), np.uint8), (3, 8, 1))
        box = Box(125, 85, 18, 14)
        y, x = np.where(object_mask((192, 288), box, feather=0))
        world[y+12, x+39] = [255, 0, 0]
        current = world[12:204, 39:327].copy()
        current[y, x] = [255, 220, 0]
        # (-8, 12) is an excellent but wrong match inside ±32. Reject it
        # without copying pixels from the position beyond that radius.
        for radius in (32, 48, 64):
            self.assertEqual(match_plate(current, world[:192, :288], box, radius=radius), "ambiguous")

    def test_shoulders_of_one_peak_near_the_limit_are_not_repeated_texture(self):
        texture = np.random.default_rng(764).integers(0, 256, (192, 288, 3), np.uint8)
        smooth = cv2.GaussianBlur(texture, (0, 0), 5)
        blank = np.clip((smooth.astype(int)-128)*4+128, 0, 255).astype(np.uint8)
        for step in ((31, 0), (0, 31), (-31, 0), (0, -31)):
            self.assertEqual(match_plate(shift(blank, *step), blank, Box(125, 85, 18, 14)), step)

    def test_wide_and_shallow_repeats_do_not_offer_a_unique_location(self):
        for h, period in ((84, 47), (192, 89)):
            tile = np.random.default_rng(84).integers(0, 256, (83, period, 3), np.uint8)
            world = np.tile(tile, (4, 10, 1))
            plate = world[:h, :288].copy()
            box = Box(125, h//2-11, 18, 14)
            dx = period - 8
            current = world[12:h+12, dx:dx+288].copy()
            current[object_mask((h, 288), box, feather=0) > 0] = (250, 230, 10)
            for turn in range(4):
                with self.subTest(height=h, period=period, turn=turn):
                    self.assertEqual(match_plate(current, plate, box), "ambiguous")
                current, plate = (np.rot90(image).copy() for image in (current, plate))
                box = Box(box.y, plate.shape[0] - box.x - box.w, box.h, box.w)

    def test_edges_and_protected_reference_never_clamp_or_copy(self):
        near = Box(146, 30, 12, 12)
        self.assertEqual(match_plate(self.rgb, self.plate, near, radius=12), "outside")
        mask = np.zeros(self.rgb.shape[:2], dtype=np.uint8)
        mask[:34, :] = 1
        expected = match_plate(self.rgb, self.plate, self.box, protection=(0, 0, 160, 34), radius=12)
        self.assertEqual(expected, "protected")
        for box, protection in ((near, None), (self.box, mask)):
            with self.assertRaises(ValueError):
                composite(self.rgb, box, None, plate=self.plate, occluder=protection, offsets=((7, -4), None))
        fallback = composite(self.rgb, self.box, None, plate=self.plate, offsets=(None, None), occluder=mask)
        different = self.rgb.copy()
        different[:34] = 255 - different[:34]
        altered = composite(different, self.box, None, plate=self.plate, offsets=(None, None), occluder=mask)
        np.testing.assert_array_equal(fallback[34:], altered[34:])
        np.testing.assert_array_equal(fallback[:34], self.rgb[:34])
        np.testing.assert_array_equal(altered[:34], different[:34])

    def test_protection_or_thin_band_preserves_horizontal_veto_evidence(self):
        for protected in (False, True):
            for period in (61, 540):
                with self.subTest(protected=protected, period=period):
                    tile = np.random.default_rng(8126).integers(25, 220, (102, period, 3), np.uint8)
                    guard = (0, 76, 432, 26) if protected else None
                    if not protected:
                        tile[:24] = tile[40:] = 128
                    world = np.tile(tile, (1, 9 if period == 61 else 1, 1))
                    x = 54 if period == 61 else -7
                    world[43:59, 192+x:210+x] = (241, 23, 73)
                    plate = world[:, 8:440]
                    image = world[:, 8+x:440+x].copy()
                    image[43:59, 184:202] = (224, 230, 5)
                    box = Box(184, 43, 18, 16)
                    match = match_plate(image, plate, box, padding=0, protection=guard, radius=24)
                    self.assertEqual(match, "ambiguous" if period == 61 else (-7, 0))

    def test_diagonal_repeat_with_guard_and_out_of_range_motion(self):
        # Identical surroundings at (-7, 0) and (+54, +34). The true
        # sample is outside the radius and has a different hidden mark.
        y, x = np.indices((140, 512))
        tile = np.random.default_rng(291).integers(0, 256, (256, 61, 3), dtype=np.uint8)
        world = tile[(y - (x//61)*34) % 256, x % 61]
        world[77:93, 238:256] = (245, 25, 71)
        plate = world[:102, :432].copy()
        image = world[34:136, 54:486].copy()
        image[43:59, 184:202] = (232, 240, 10)
        guard = (0, 0, 432, 26)
        box = Box(184, 43, 18, 16)
        for _ in range(4):
            for value in (0, 230):
                gx, gy, w, h = guard
                plate[gy:gy+h, gx:gx+w] = value
                image[gy:gy+h, gx:gx+w] = 255-value
                self.assertEqual(match_plate(image, plate, box, padding=0, protection=guard, radius=24),
                                 "ambiguous")
            image, plate = (np.rot90(frame).copy() for frame in (image, plate))
            box = Box(box.y, plate.shape[0] - box.x - box.w, box.h, box.w)
            guard = gy, plate.shape[0] - gx - w, h, w

    def test_repeating_strip_outside_the_subject_is_insufficient_to_veto(self):
        rng = np.random.default_rng(187)
        plate = rng.integers(24, 233, (340, 420, 3), dtype=np.uint8)
        plate[:50] = np.tile(plate[:50, :83], (1, 6, 1))[:, :420]
        box = Box(192, 78, 18, 14)
        for offset in ((4, 0), (-4, 0)):
            current = shift(plate, *offset)
            current[78:92, 192:210] = (255, 220, 0)
            self.assertEqual(match_plate(current, plate, box, padding=0,
                                         protection=(0, 148, 420, 192)), offset)

    def test_indistinguishable_inputs_with_two_possible_hidden_crops(self):
        pattern = np.random.default_rng(539).integers(0, 256, (122, 103, 3), np.uint8)
        world = np.tile(pattern, (1, 6, 1))
        world[45:67, 284:300] = (239, 18, 205)
        plate = world[:102, 32:464]
        near, far = (world[6:108, 32+x:464+x].copy() for x in (-7, 96))
        self.assertFalse(np.array_equal(near, far))
        near[33:69, 148:284] = far[33:69, 148:284] = (255, 220, 0)
        np.testing.assert_array_equal(near, far)
        self.assertEqual(match_plate(near, plate, Box(148, 33, 136, 36), padding=0, radius=24), "ambiguous")

    def fixture(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        p = Project.create(root / "정렬.vrstudio")
        shifts = ((3, -1), (-1, 6), (8, 8), (1, -7), (-6, -5), (2, 3))
        views = []
        for i, step in enumerate(shifts):
            rgb = shift(self.plate, *step)
            rgb[38:43, 52:58] = (220, 200-i, 17)
            views.append(rgb)
        for name, frames in (("원본", views), ("배경", [self.plate])):
            with patch("support.sample", lambda i, *_: frames[i]):
                movie(root / (name+".mov"), count=len(frames))
        a = p.import_video(root / "원본.mov")
        b = p.import_video(root / "배경.mov")
        m = Motion("move", {0: self.box, 5: self.box}, {0: Box(88, 22, 20, 21), 5: Box(99, 35, 23, 20)},
                   plate=(b, 0), shape="rect", difference=30, tempo="2")
        return p, a, m, shifts, views

    def test_retimed_source_and_removal_use_independent_offsets(self):
        p, a, m, shifts, views = self.fixture()
        fit = register_plate(p, a, m, 0, 6, 12, quiet)
        self.assertEqual(fit.steps, shifts)
        m = replace(m, alignment=fit)
        with MotionRenderer(p, a, m, 0, 6) as reader:
            j, _, target = reader.prepared.indices(2)
            self.assertNotEqual(j, 2)
            first = shift(self.plate, *shifts[2])
            second = shift(self.plate, *shifts[j])
            expected = composite(first, self.box, target, foreground=views[j],
                                 source=self.box, shape="rect", plate=second, difference=30)
            # Use the donor plate only at the target. The rest of the scene
            # belongs to the display time, including the old subject location.
            expected[:, :80] = first[:, :80]
            np.testing.assert_array_equal(reader.frame(2), expected)
        recipe = Recipe(0, 6, motion=m, fps="60")
        spec = json.loads(json.dumps(recipe.to_dict()))
        self.assertEqual(spec["version"], 2)
        self.assertEqual(Recipe.from_dict(spec), recipe)
        with self.assertRaises(ValueError):
            Recipe.from_dict(dict(spec, version=1))
        with patch("visualreflex.edit.match_plate", side_effect=AssertionError("이미 정렬한 장입니다.")):
            child = render(p, a, "다른 배경 시점", recipe)
            other = reproduce(p, child)
            self.assertEqual(p.index(child).signatures, p.index(other).signatures)
            self.assertTrue(verify_project(p)["replayed"])
            row = _Record(p, child, 0, None)
            position = next(i for i, (src, _) in enumerate(p.mapping(child)) if src == 2)
            item = row.frame(position)
            self.assertEqual(item["plate_shift"], "X +8  Y +8")
            self.assertNotEqual(item["foreground_plate_shift"], item["plate_shift"])
            self.assertIsNone(row.frame(len(row.t)-1)["foreground_plate_shift"])

    def test_partial_plate_and_legacy_recipe_checks(self):
        p, a, m, shifts, _ = self.fixture()
        legacy = Recipe(0, 6, motion=m)
        self.assertNotIn("alignment", legacy.to_dict()["motion"])
        self.assertEqual(legacy.to_dict()["version"], 1)
        t = p.index(a).timeline
        partial = PlateFit(0, 12, ("protected", *shifts[1:]))
        m = replace(m, alignment=partial)
        with self.assertRaisesRegex(ValueError, "차분"):
            m.validate(t, 0, 6)
        m = replace(m, difference=None)
        m.validate(t, 0, 6)
        with self.assertRaises(ValueError):
            replace(m, plate=None).validate(t, 0, 6)
        with self.assertRaises(ValueError):
            m.validate(t, 1, 6)
        child = render(p, a, "일부 보간", Recipe(0, 6, motion=m))
        self.assertIn("보호 영역", _Record(p, child, 0, None).frame(0)["plate_shift"])
        for step in ("arbitrary", (True, 1), (0, 12), (3,), (0.5, 0), [1, 2]):
            with self.assertRaises(ValueError):
                PlateFit(0, 12, ((1, 1), step))
        with self.assertRaises(ValueError):
            PlateFit(0, 12, ("protected",))

    def test_manual_plate_veto_survives_replay_and_foreground_retiming(self):
        p, a, m, shifts, _ = self.fixture()
        fit = register_plate(p, a, m, 0, 6, 12, quiet)
        old = Recipe(0, 6, motion=replace(m, alignment=fit))
        self.assertNotIn("omitted", old.to_dict()["motion"]["alignment"])
        veto = fit.toggle(2)
        self.assertEqual(veto.step(2), "manual")
        self.assertIsNone(veto.at(2))
        self.assertEqual(veto.toggle(2), fit)
        self.assertEqual(veto.toggle(1).omitted, (1, 2))
        with self.assertRaisesRegex(ValueError, "차분"):
            replace(m, alignment=veto).validate(p.index(a).timeline, 0, 6)
        # With variable presentation intervals, 3003 * 5/2 ticks lands
        # inside source ordinal 2, whose presentation starts at tick 7503.
        recipe = Recipe(0, 6, motion=replace(m, difference=None, alignment=veto, tempo="5/2"))
        spec = json.loads(json.dumps(recipe.to_dict()))
        self.assertEqual(spec["version"], 3)
        self.assertEqual(Recipe.from_dict(spec), recipe)
        with self.assertRaises(ValueError):
            Recipe.from_dict(dict(spec, version=2))
        for invalid in [[2, 1], [-1], [1, 1], [False], [6], [1.0], {}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                PlateFit.from_dict(dict(spec["motion"]["alignment"], omitted=invalid))
        with self.assertRaisesRegex(ValueError, "보류"):
            PlateFit(0, 12, ("protected", *shifts[1:])).toggle(0)
        blocked = PlateFit(0, 12, ("protected", *shifts[1:]), (0,))
        self.assertEqual(blocked.rejected, 1)
        self.assertEqual(blocked.step(0), "protected")
        with self.assertRaisesRegex(ValueError, "보류"):
            blocked.toggle(0)
        with self.assertRaises(ValueError):
            PlateFit(0, 12, ("manual", *shifts[1:]))
        child = render(p, a, "배경 일부 제외", recipe)
        record = _Record(p, child, 0, None)
        self.assertIn("직접 제외", record.frame(2)["plate_shift"])
        self.assertEqual(record.frame(1)["foreground_ordinal"], 2)
        self.assertIn("직접 제외", record.frame(1)["foreground_plate_shift"])
        self.assertIn("분리용 정렬 보류", record.frame(1)["foreground_plate_shift"])
        self.assertNotIn("주변 보간", record.frame(1)["foreground_plate_shift"])
        self.assertIn("주변 보간", record.frame(2)["plate_shift"])
        with patch("visualreflex.edit.match_plate", side_effect=AssertionError("다시 맞추면 안 됩니다.")):
            other = reproduce(p, child)
            self.assertEqual(p.index(child).signatures, p.index(other).signatures)
            self.assertTrue(verify_project(p)["replayed"])

    def test_stop_before_publishing_fit(self):
        p, a, motion, _, _ = self.fixture()

        def cancel(_, current, total):
            if current == total:
                raise Cancelled()

        with self.assertRaises(Cancelled):
            register_plate(p, a, motion, 0, 6, 12, cancel)
        self.assertEqual(len(p.assets()), 2)
        self.assertIsNone(motion.alignment)
