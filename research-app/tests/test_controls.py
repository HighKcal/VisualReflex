"""Qt input and paint regression tests. No window system or media files needed."""
from fractions import Fraction
import os
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QWidget

from visualreflex.media import jpeg
from visualreflex.motion import Box
from visualreflex.timing import Stamp, Timeline
from visualreflex.ui.controls import Filmstrip, FrameView


def click(widget, x, y):
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(x, y))


def drag(widget, start, finish):
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(*start))
    QTest.mouseMove(widget, QPoint(*finish))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(*finish))


def wheel(widget, x, y, delta=120):
    pos = QPointF(x, y)
    ev = QWheelEvent(pos, widget.mapToGlobal(pos), QPoint(), QPoint(0, delta),
                     Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    QApplication.sendEvent(widget, ev)


def pixel(image, x, y):
    scale = image.devicePixelRatio()
    return image.pixelColor((QPointF(x, y) * scale).toPoint())


class ControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.host = QWidget()
        self.host.resize(1200, 500)
        self.addCleanup(self.host.close)

    def view(self, w=640, h=360):
        view = FrameView(self.host)
        view.resize(w, h)
        view.set_frame(np.zeros((90, 160, 3), np.uint8))
        self.host.show()
        self.app.processEvents()
        self.points, self.boxes, self.hovers, self.zooms = [], [], [], []
        view.pointPicked.connect(lambda x, y: self.points.append((x, y)))
        view.boxDrawn.connect(self.boxes.append)
        view.hovered.connect(lambda x, y: self.hovers.append((x, y)))
        view.zoomChanged.connect(self.zooms.append)
        return view

    def strip(self, width=640):
        strip = Filmstrip(self.host)
        strip.resize(width, 80)
        self.host.show()
        self.app.processEvents()
        self.seeks, self.ranges = [], []
        strip.seekRequested.connect(self.seeks.append)
        strip.rangeChanged.connect(lambda a, b: self.ranges.append((a, b)))
        # The last duration is 50 ms. The normal bar spans x=20...620,
        # so one pixel is one millisecond, independent of the held frames.
        t = Timeline([Stamp(i, 50) for i in (100, 150, 350, 650)], Fraction(1, 1000))
        strip.set_source(t, {})
        return strip

    def test_fit_sar_letterbox_resize_and_original_scale(self):
        view = self.view()
        view.set_aspect(2)
        view.set_mode("point")
        click(view, 43, 94)
        self.assertEqual(self.hovers[-1], (10, 2))
        click(view, 43, 270)
        self.assertEqual(self.hovers[-1], (-1, -1))
        view.set_zoom(1)
        click(view, 162, 136)
        view.set_zoom(0)
        view.resize(320, 200)
        click(view, 319, 144)
        self.assertEqual(self.points, [(10., 2.), (1., 1.), (159., 89.)])
        self.assertEqual(self.zooms, [1., 0.])

    def test_reverse_box_edges_clip_and_cancel(self):
        view = self.view()
        view.set_mode("box")
        drag(view, (91, 63), (22, 13))
        drag(view, (320, 180), (700, 440))
        click(view, 44, 55)
        drag(view, (42, 56), (42, 100))
        QTest.mousePress(view, Qt.LeftButton, pos=QPoint(10, 15))
        view.set_mode("pan")
        QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(100, 150))
        self.assertEqual(self.boxes, [Box(5.5, 3.25, 17.25, 12.5), Box(80, 45, 80, 45)])

    def test_zoom_around_pointer_and_clamped_pan(self):
        view = self.view()
        wheel(view, 121, 89)
        self.assertEqual(self.zooms, [5.])
        self.assertEqual(self.hovers[-1], (30, 22))
        drag(view, (520, 310), (20, 15))
        view.set_mode("point")
        click(view, 639, 359)
        view.set_frame(np.ones((90, 160, 3), np.uint8))
        click(view, 10, 10)
        view.set_zoom(0)
        click(view, 10, 10)
        self.assertEqual(self.points, [(159., 89.), (34., 20.), (2., 2.)])

    def test_rgb_stride_nearest_neighbour_and_overlay(self):
        view = self.view(160, 120)
        rgb = np.zeros((6, 8, 3), np.uint8)
        rgb[:, 3:] = (218, 16, 7)
        before = rgb.copy()
        view.set_frame(rgb[:, ::-1])
        view.set_zoom(20)
        image = view.grab().toImage()
        self.assertEqual(pixel(image, 99, 55).getRgb(), (218, 16, 7, 255))
        self.assertEqual(pixel(image, 100, 55).getRgb(), (0, 0, 0, 255))
        view.set_overlay(Box(1, 1, 2, 2), Box(4, 2, 3, 3), [(2, 2), (5, 3)], (6, 1))
        marked = view.grab().toImage()
        self.assertGreater(pixel(marked, 20, 30).green(), 100)
        self.assertGreater(pixel(marked, 135, 30).green(), 150)
        self.assertEqual(pixel(marked, 130, 30).green(), 0)
        np.testing.assert_array_equal(before, rgb)

    def test_fractional_scale_samples_the_painted_pixel(self):
        view = self.view(200, 150)
        rgb = np.zeros((73, 110, 3), np.uint8)
        rgb[:, :, 0] = np.arange(110)
        rgb[:, :, 1] = np.arange(73)[:, None]
        view.set_frame(rgb)
        view.set_mode("point")
        view.set_zoom(1.25)
        image = view.grab().toImage()
        for x, y in ((34, 34), (36, 50), (122, 66)):
            click(view, x, y)
            self.assertEqual(self.points[-1], pixel(image, x, y).getRgb()[:2])

    def test_empty_image_and_invalid_inputs(self):
        view = self.view()
        view.set_frame(None)
        view.set_mode("point")
        click(view, 100, 80)
        wheel(view, 100, 80)
        self.assertEqual(self.points + self.zooms, [])
        for bad in (np.empty((1, 1, 3)), np.empty((0, 4, 3), np.uint8),
                    np.empty((1, 3), np.uint8)):
            with self.assertRaises(ValueError):
                view.set_frame(bad)
        for setter, value in ((view.set_aspect, 0), (view.set_aspect, float("nan")),
                              (view.set_zoom, -1), (view.set_mode, "rotate")):
            with self.assertRaises(ValueError):
                setter(value)

    def test_vfr_seek_and_drag_no_duplicate_release(self):
        strip = self.strip()
        strip.set_position(3)
        strip.set_range(1, 3)
        self.assertEqual(self.seeks + self.ranges, [])
        for x in (20, 69, 70, 269, 270, 570, 620):
            click(strip, x, 12)
        self.assertEqual(self.seeks, [0, 0, 1, 1, 2, 3, 3])
        drag(strip, (121, 50), (710, 35))
        self.assertEqual(self.seeks[-2:], [1, 3])
        self.assertEqual(self.ranges, [])

    def test_vfr_handles_nearest_boundary_and_nonempty_range(self):
        strip = self.strip()
        strip.set_range(1, 3)
        click(strip, 62, 40)
        self.assertEqual(self.ranges, [])
        drag(strip, (578, 40), (292, 40))
        drag(strip, (62, 40), (410, 40))
        drag(strip, (62, 40), (12, 40))
        drag(strip, (278, 40), (628, 40))
        self.assertEqual(self.ranges, [(1, 2), (0, 2), (0, 4)])
        self.assertEqual(self.seeks, [])
        for interval in ((0, 0), (1, 5), (0., 3)):
            with self.assertRaises(ValueError):
                strip.set_range(*interval)

    def test_detail_click_drag_overview_and_zoom(self):
        strip = self.strip(1021)
        strip.set_source(Timeline([Stamp(i, 1) for i in range(20)], Fraction(1, 10)), {})
        strip.set_position(10)
        strip.set_detail(True)
        strip.seekRequested.connect(strip.set_position)
        self.assertEqual(self.seeks + self.ranges, [])
        # The detail ruler spans 0.6...1.4 s and the overview spans 0...2 s.
        drag(strip, (78, 9), (878, 9))
        self.assertEqual(self.seeks, [6, 13])
        click(strip, 478, 9)
        wheel(strip, 478, 9)
        click(strip, 78, 9)
        minus = next(b for b in strip.findChildren(QToolButton) if b.text() == "−")
        QTest.mouseClick(minus, Qt.LeftButton)
        click(strip, 78, 9)
        click(strip, 878, 69)
        self.assertEqual(self.seeks, [6, 13, 10, 8, 4, 19])
        self.assertEqual(self.ranges, [])

    def test_thumbnail_centres_sample_time_not_frame_numbers(self):
        strip = self.strip(420)
        t = Timeline([Stamp(i, 1) for i in (0, 1, 9)], Fraction(1))
        colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
        shots = {i: jpeg(np.full((8, 12, 3), c, np.uint8)) for i, c in enumerate(colors)}
        strip.set_source(t, shots)
        image = strip.grab().toImage()
        # Time samples at 1, 3, 5, 7, 9 s. The middle frame holds for 8 s.
        for j, channel in enumerate((1, 1, 1, 1, 2)):
            rgb = pixel(image, 58 + j * 76, 60).getRgb()[:3]
            self.assertEqual(int(np.argmax(rgb)), channel)

    def test_narrow_single_frame_clear_during_drag(self):
        strip = self.strip(150)
        strip.set_source(Timeline([Stamp(None)], Fraction(1, 90000)), {})
        for detail in (False, True):
            strip.set_detail(detail)
            self.assertFalse(strip.grab().isNull())
            click(strip, 42, 10)
        QTest.mousePress(strip, Qt.LeftButton, pos=QPoint(30, 12))
        strip.set_source(None, {})
        QTest.mouseRelease(strip, Qt.LeftButton, pos=QPoint(98, 15))
        click(strip, 45, 20)
        self.assertEqual(self.seeks, [0, 0, 0])
        self.assertEqual(self.ranges, [])
