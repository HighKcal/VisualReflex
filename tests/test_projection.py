from dataclasses import replace
from fractions import Fraction
from math import hypot, sqrt
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from support import movie
from visualreflex.edit import Motion, Recipe
from visualreflex.motion import Box
from visualreflex.project import Project, dumps
from visualreflex.projection import SphereProjection
from visualreflex.render import render, reproduce
from visualreflex.timing import Timeline, Stamp
from visualreflex.ui.motion_editor import MotionEditor
from visualreflex.ui.projection import ProjectionDialog


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.model = SphereProjection(800, 740, 320, 200, .05, 0, 0, 4, .2, -.1, 1, .25)
        self.t = Timeline([Stamp(n, 1) for n in (0, 1, 4, 5)], Fraction(1, 100))

    def test_extrema_are_tangent_planes_off_axis(self):
        a = self.model
        self.assertAlmostEqual(a.box(0).w, 2 * 800 * .05 / sqrt(16 - .05**2))
        self.assertAlmostEqual(a.speed, sqrt(9 + .04 + .01) / .25)
        b = a.box(1)
        for x, focal, principal, edges in [
            (.2, 800, 320, (b.x, b.x+b.w)),
            (-.1, 740, 200, (b.y, b.y+b.h)),
        ]:
            for edge in edges:
                slope = (edge - principal) / focal
                self.assertAlmostEqual(abs(x - slope * a.z1) / hypot(1, slope), a.radius)
        self.assertNotAlmostEqual(b.center[0], a.fx * a.x1 / a.z1 + a.cx)
        self.assertEqual(a.track(self.t, 0, 4)[1], a.box(.2))
        self.assertEqual(a.track(self.t, 1, 4)[2], a.box(.75))

    def test_invalid_hypotheses_and_edited_key(self):
        a = self.model
        for field, value in [("fx", 0), ("z1", .05), ("x1", float("nan")),
                             ("radius", -2), ("seconds", 0)]:
            with self.assertRaises(ValueError):
                replace(a, **{field: value})
        with self.assertRaises(ValueError):
            a.track(self.t, 0, 1)
        values = a.track(self.t, 0, 4)
        mot = Motion("move", values, dict(values), projection=a)
        self.assertEqual(Motion.from_dict(json.loads(dumps(Recipe(0, 4, motion=mot).to_dict()))["motion"]), mot)
        mot.validate(self.t, 0, 4)
        mot.target[2] = a.box(0)
        with self.assertRaisesRegex(ValueError, "투영"):
            mot.validate(self.t, 0, 4)

    def test_gui_hypothesis_undo_render_and_replay(self):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            p = Project.create(Path(d) / "실험")
            f = Path(d) / "source.mov"
            movie(f, count=12)
            src = p.import_video(f)
            motion = Motion("move", {0: Box(11, 34, 18, 18), 11: Box(22, 34, 18, 18)}, {})
            dialog = MotionEditor(p, src, 0, 12, motion)
            self.addCleanup(dialog.close)
            dialog.show()
            app.processEvents()
            dialog.tabs.setCurrentIndex(1)
            state = []

            def set_input():
                prompt = app.activeModalWidget()
                if not isinstance(prompt, ProjectionDialog):
                    if prompt:
                        prompt.reject()
                    return
                prompt.fields["z1"].setValue(.02)
                state.append(prompt.apply.isEnabled())
                prompt.fields["z1"].setValue(1.25)
                prompt.fields["x1"].setValue(-.15)
                state.append(prompt.apply.isEnabled())
                prompt.accept()

            QTimer.singleShot(0, set_input)
            dialog.project_path.click()
            self.assertEqual(state, [False, True])
            self.assertEqual(len(dialog.target), 12)
            self.assertEqual(dialog.projection.x1, -.15)
            dialog._drawn(Box(44, 42, 10, 10))
            self.assertIsNone(dialog.projection)
            dialog._revert()
            self.assertEqual(dialog.projection.x1, -.15)
            dialog.accept()
            self.assertIsNotNone(dialog.motion)
            child = render(p, src, "투영", Recipe(0, 12, motion=dialog.motion))
            replay = reproduce(p, child)
            self.assertEqual(p.index(child).signatures, p.index(replay).signatures)
            self.assertEqual(json.loads(p.asset(child)["recipe"])["physical_truth"], "invalid")
