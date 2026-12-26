"""Regression tests for repeated motion queries and Qt overlays."""
from dataclasses import replace
from fractions import Fraction
import json
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from support import movie, sample
from visualreflex import motion
from visualreflex.audit import verify_project
from visualreflex.edit import Motion, MotionRenderer, Recipe
from visualreflex.media import EDIT_TAG
from visualreflex.motion import Box, BoxTrack, interpolate
from visualreflex.project import Project, pack
from visualreflex.render import render, reproduce
from visualreflex.timing import Stamp, Timeline
from visualreflex.ui.controls import FrameView
from visualreflex.ui.editor import Editor
from visualreflex.ui.motion_editor import MotionEditor


def ball(i):
    return Box(12 + i, 35, 17, 17)


class PreparedTests(unittest.TestCase):
    def test_dense_sparse_reversed_frame_and_repeated_queries(self):
        t = Timeline((Stamp(4500 + i * i + 1500 * i, 1501 + i * 2) for i in range(101)),
                     Fraction(1, 90000))
        dense = {i: ball(i) for i in reversed(range(len(t)))}
        sparse = {i: Box(11.1 + i/3, 20.25 - i/5, 7 + i/31, 3 + i/3)
                  for i in (100, 3, 0, 79, 18)}
        indices = list(range(2, 100))
        random.Random(729).shuffle(indices)
        indices += [99, 7, 7, 3, 2]
        for mode in ("move", "restore", "remove"):
            for tempo in ("1", "1/2", "2", "7/5", "64"):
                for keys, target in ((dense, sparse), (sparse, dense), (sparse, sparse)):
                    m = Motion(mode, keys, target, tempo=tempo)
                    prepared = m.prepare(t, 2, 100)
                    self.assertEqual([m.indices(t, 2, 100, i) for i in indices],
                                     [prepared.indices(i) for i in indices])

    def test_changed_caller_keys_and_times_are_not_live_views(self):
        keys = {0: ball(0), 2: ball(2)}
        times = [Fraction(i) for i in range(3)]
        snapshot = BoxTrack(keys, times)
        keys[2] = ball(4)
        self.assertEqual(interpolate(keys, 1, times), ball(2))
        times[1] = times[2]
        self.assertEqual(snapshot[1], ball(1))
        with self.assertRaisesRegex(ValueError, "증가"):
            _ = BoxTrack(keys, times)[1]
        keys[2] = None
        for lookup in (lambda: interpolate(keys, 0, times), lambda: BoxTrack(keys, times)):
            with self.assertRaisesRegex(ValueError, "표시 시각"):
                lookup()

    def test_cache_cannot_bypass_type_range_or_unused_key_checks(self):
        t = Timeline((Stamp(i, 1) for i in range(5)), Fraction(1, 30))
        m = Motion("move", {0: ball(0), 4: ball(4)}, {0: ball(2), 4: ball(3)})
        job = m.prepare(t, 1, 4)
        good = job.indices(1)
        for bad in (True, 1.0, 0, 4):
            with self.assertRaises(ValueError):
                job.indices(bad)
            self.assertEqual(job.indices(1), good)
        for bad in ({0: ball(0), True: ball(2), 4: ball(4)}, {**m.observed, 6: ball(6)},
                    {**m.observed, 3: None}, {}, {2: ball(2), 4: ball(4)}):
            for which in ("observed", "target"):
                with self.assertRaises(ValueError):
                    replace(m, **{which: bad}).prepare(t, 1, 4)


class JobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.project = Project.create(root / "project")
        movie(root / "source.mov", count=24, start=4500)
        self.asset = self.project.import_video(root / "source.mov")
        self.m = Motion("move", {i: ball(i) for i in range(24)},
                        {0: Box(80, 8, 17, 17), 23: Box(89, 17, 22, 22)},
                        tempo="1/2", methods={0: "manual"})

    def test_render_both_audits_reuse_queries_and_reject_wrong_mapping(self):
        recipe = Recipe(0, 24, motion=self.m, fps="120")
        t = self.project.index(self.asset).timeline
        plan = list(recipe.plan(t))
        expected = [[s.source, self.m.indices(t, 0, 24, s.source)[0]] for s in plan]
        distinct = list(dict.fromkeys(s.source for s in plan))
        self.assertLess(len(distinct), len(plan))
        original = Motion._indices
        calls = []

        def counted(m, t, start, stop, i, *args):
            calls.append(i)
            return original(m, t, start, stop, i, *args)

        def once(function):
            calls.clear()
            with patch.object(Motion, "_indices", counted), patch.object(
                    motion, "_ordered", wraps=motion._ordered) as ordered:
                result = function()
            self.assertEqual(calls, distinct)
            self.assertEqual(ordered.call_count, 2)
            return result

        child = once(lambda: render(self.project, self.asset, "합성", recipe))
        self.assertEqual(self.project.mapping(child), expected)
        self.assertEqual(self.project.index(child).meta["studio_tag"], EDIT_TAG)
        once(lambda: verify_project(self.project, pixels=False))
        once(lambda: verify_project(self.project))
        expected[-1][1] = 0
        with self.project.db(True) as db:
            db.execute("UPDATE frame_index SET mapping=? WHERE asset=?", (pack(expected), child))
        for pixels in (False, True):
            with self.assertRaisesRegex(ValueError, "출처·표시 시각"):
                verify_project(self.project, pixels=pixels)

    def test_callback_cannot_change_recipe_of_running_render(self):
        recipe = Recipe(0, 24, motion=self.m)
        before = recipe.to_dict()

        def change_keys(phase, n, total):
            if phase == "파생 영상 생성" and n == 2:
                self.m.observed.clear()
                self.m.target.clear()
                self.m.methods.clear()

        child = render(self.project, self.asset, "변경 전", recipe, change_keys)
        self.assertFalse(self.m.observed)
        self.assertEqual(Recipe.from_dict(json.loads(self.project.asset(child)["recipe"])["edit"]).to_dict(),
                         before)
        self.assertEqual(self.project.mapping(reproduce(self.project, child)), self.project.mapping(child))
        with self.assertRaisesRegex(ValueError, "원본 박스"):
            render(self.project, self.asset, "변경 후", recipe)

    def test_renderer_owns_its_track_until_a_new_job_starts(self):
        with MotionRenderer(self.project, self.asset, self.m, 0, 24) as rd:
            expected = rd.frame(11)
            self.m.observed.clear()
            rd.frame(3)
            self.assertTrue((expected == rd.frame(11)).all())
        with self.assertRaises(ValueError):
            MotionRenderer(self.project, self.asset, self.m, 0, 24)

    def test_main_preview_owns_keys_and_rechecks_edits_and_saved_recipes(self):
        d = Editor(self.project, self.asset, 0, 24, 0)
        self.addCleanup(d.reject)
        d.set_motion(self.m)
        d.preview()
        reader = d.motion_reader
        self.assertIsNotNone(reader)
        d.recipe().motion.observed.clear()
        d.motion.target.clear()
        self.m.observed.clear()
        with patch.object(motion, "_ordered", wraps=motion._ordered) as ordered:
            for i in (22, 7, 8, 3, 22, 0):
                d.slider.setValue(i)
                self.assertTrue(d.single.isEnabled(), d.warning.text())
                self.assertIs(d.motion_reader, reader)
            self.assertEqual(ordered.call_count, 0)
            self.assertEqual(d.recipe().motion.observed[0], ball(0))
            self.assertEqual(ordered.call_count, 2)
        d.fps.setText("0")
        d.preview()
        self.assertFalse(d.single.isEnabled())
        self.assertIn("FPS", d.warning.text())
        d.fps.setText("120")
        d.preview()
        self.assertTrue(d.single.isEnabled(), d.warning.text())
        self.assertIs(d.motion_reader, reader)
        self.assertGreater(d.slider.maximum(), 23)
        d.set_motion(self.m)
        d.preview()
        self.assertFalse(d.add.isEnabled())
        self.assertIsNone(d.motion_reader)
        self.assertIn("원본 박스", d.warning.text())
        with self.assertRaisesRegex(ValueError, "원본 박스"):
            d.recipe()
        d.set_motion(None)
        d.preview()
        self.assertTrue(d.single.isEnabled())
        self.assertIsNone(d.motion_reader)

    def test_key_edit_undo_proposal_and_preview_refresh(self):
        m = replace(self.m, observed={0: ball(0), 23: ball(23)})
        d = MotionEditor(self.project, self.asset, 0, 24, m)
        self.addCleanup(d.reject)
        d._choose("move")
        prior = d._renderer
        d._set_position(4)
        self.assertIs(d._renderer, prior)
        d._choose("original")
        d._drawn(ball(7))
        self.assertIsNone(d._renderer)
        self.assertEqual(d.view._box, ball(7))
        d._choose("move")
        self.assertEqual(d._renderer.prepared.observed[4], ball(7))
        d._revert()
        self.assertNotEqual(d.view._box, ball(7))
        self.assertEqual(d.observed, m.observed)
        rail = d.rail
        rail.resize(740, 57)
        with patch.object(rail, "_draw_keys", wraps=rail._draw_keys) as draw:
            rail.grab()
            d._set_position(0)
            rail.grab()
            self.assertEqual(draw.call_count, 1)
            with patch("visualreflex.ui.motion_editor.suggest", return_value=(ball(1), 1.0)):
                self.assertTrue(d._propose(0, single=False))
            incremental = rail.grab().toImage()
            self.assertEqual(draw.call_count, 1)
            rail.invalidate()
            self.assertEqual(incremental, rail.grab().toImage())
            d._adopt(True)
            self.assertEqual(d._obs_track[1], ball(1))
            self.assertFalse(d.pending)
            self.assertNotEqual(incremental, rail.grab().toImage())
            rail.resize(700, 57)
            rail.grab()
            self.assertEqual(draw.call_count, 4)
            with patch.object(rail, "devicePixelRatioF", return_value=rail.devicePixelRatioF() + .5):
                rail.grab()
            self.assertEqual(draw.call_count, 5)

    def test_static_trail_tracks_transform_and_mutable_inputs(self):
        view = FrameView()
        self.addCleanup(view.close)
        view.resize(300, 180)
        view.set_frame(sample(0))
        trail = tuple((i, 40 + i % 5) for i in range(140))
        view.set_overlay(trail=trail)
        view.grab()
        cached = view._trail_image
        view.set_frame(sample(1))
        view.set_overlay(ball(1), trail=trail)
        view.grab()
        self.assertIs(view._trail_image, cached)
        for operation in (lambda: view.set_zoom(2), lambda: view.set_aspect(1.5),
                          lambda: view.resize(310, 200), lambda: view.set_overlay(trail=trail[::-1])):
            operation()
            view.grab()
            self.assertIsNot(view._trail_image, cached)
            cached = view._trail_image
        with patch.object(view, "devicePixelRatioF", return_value=view.devicePixelRatioF() + .5):
            view.grab()
            self.assertIsNot(view._trail_image, cached)
        live = list(trail)
        view.set_overlay(trail=live)
        live[0] = (25, 40)
        view.set_overlay(trail=live)
        self.assertEqual(view._trail[0].x(), 25)
        self.assertIsNone(view._trail_image)
