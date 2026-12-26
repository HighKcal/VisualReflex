"""Image and time controls. Widget coordinates never enter project data."""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import ceil, floor, isfinite, log10

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QSizePolicy, QSlider, QToolButton, QWidget

from visualreflex.motion import Box
from visualreflex.timing import Schedule, Timeline, clock


_ACCENT = QColor("#ff9259")
_PAPER = QColor("#fffefa")
_DIM = QColor("#acafb6")
_PANEL = QColor("#1a1b1e")


def overlay_image(widget: QWidget) -> QImage:
    """A transparent layer at the widget's physical resolution."""
    dpr = widget.devicePixelRatioF()
    image = QImage(ceil(widget.width() * dpr), ceil(widget.height() * dpr),
                   QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    return image


class OutputSlider(QSlider):
    """Preserve the user's last exact sample across changes of the time grid."""

    def __init__(self, schedule: Schedule, ordinal: int):
        super().__init__(Qt.Horizontal)
        self.schedule = schedule
        self.setRange(0, len(schedule) - 1)
        self.setValue(ordinal)
        self.pin()
        self.valueChanged.connect(self.pin)

    def pin(self):
        self.anchor = self.schedule, self.value()

    def resample(self, schedule: Schedule):
        if schedule == self.schedule:
            return
        origin, ordinal = self.anchor
        if origin != schedule:
            ordinal = schedule.nearest_output(origin[ordinal].source)
        with QSignalBlocker(self):
            self.schedule = schedule
            self.setRange(0, len(schedule) - 1)
            self.setValue(ordinal)


class FrameView(QWidget):
    """Display RGB pixels. Boxes and trails use edge coordinates, points use centres."""

    zoomChanged = Signal(float)  # 0 for fit, otherwise scale in logical pixels
    boxDrawn = Signal(object)
    pointPicked = Signal(float, float)
    hovered = Signal(int, int)  # (-1, -1) when leaving the image

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setAccessibleName("영상 화면")
        self._image = QImage()
        self._rgb = None
        self._sar = 1.0
        self._zoom = 0.0
        self._offset = QPointF()
        self._mode = "pan"
        self._pan = self._anchor = self._corner = None
        self._trail_source = None
        self.set_overlay()

    def set_frame(self, rgb: np.ndarray | None):
        """Keep contiguous decoder buffers alive for Qt without copying per repaint."""
        image = QImage()
        if rgb is not None:
            if (not isinstance(rgb, np.ndarray) or rgb.dtype != np.uint8 or rgb.ndim != 3
                    or rgb.shape[2] != 3 or 0 in rgb.shape):
                raise ValueError("비어 있지 않은 RGB uint8 배열(H, W, 3)이 필요합니다.")
            rgb = np.ascontiguousarray(rgb)
            h, w, _ = rgb.shape
            image = QImage(rgb.data, w, h, w * 3, QImage.Format_RGB888)
        resized = image.size() != self._image.size()
        self._image, self._rgb = image, rgb
        if resized:
            self._offset = QPointF()
            self._cancel_drag()
        if rgb is None:
            self.set_overlay()
        self.update()

    def set_aspect(self, sar: float):
        if not isfinite(sar) or sar <= 0:
            raise ValueError("픽셀 종횡비는 양수여야 합니다.")
        if sar != self._sar:
            self._sar = float(sar)
            self._offset = QPointF()
            self._cancel_drag()
            self.update()

    def set_zoom(self, factor: float):
        if not isfinite(factor) or factor < 0:
            raise ValueError("배율은 화면 맞춤(0) 또는 양수여야 합니다.")
        self._zoom_to(float(factor), QRectF(self.rect()).center())

    def set_mode(self, mode: str):
        if mode not in ("pan", "box", "point"):
            raise ValueError("영상 도구는 pan, box, point 중 하나여야 합니다.")
        if mode != self._mode:
            self._mode = mode
            self._cancel_drag()
            self.update()

    def set_overlay(self, box: Box | None = None, target: Box | None = None,
                    trail: Sequence[tuple[float, float]] = (),
                    point: tuple[float, float] | None = None):
        self._box, self._target, self._point = box, target, point
        # Only reuse immutable points. Other callers may edit lists in place.
        if self._trail_source is None or trail is not self._trail_source:
            self._trail = QPolygonF([QPointF(x, y) for x, y in trail])
            immutable = type(trail) is tuple and all(type(pt) is tuple for pt in trail)
            self._trail_source = trail if immutable else None
            self._trail_image = self._trail_transform = None
        self.update()

    def _draw_trail(self, painter, transform, outline, cyan):
        def draw(p):
            path = transform.map(self._trail)
            p.setPen(outline)
            p.drawPolyline(path)
            p.setPen(QPen(cyan, 1.5))
            p.drawPolyline(path)

        # A one-off annotation path costs less to draw directly than to rasterize
        # into a second full-window buffer.
        if self._trail_source is None or self._trail.size() < 128:
            draw(painter)
            return
        stamp = self.size(), self.devicePixelRatioF(), transform
        if self._trail_transform != stamp:
            self._trail_image = overlay_image(self)
            with QPainter(self._trail_image) as layer:
                layer.setRenderHint(QPainter.Antialiasing)
                draw(layer)
            self._trail_transform = stamp
        painter.drawImage(0, 0, self._trail_image)

    def _transform(self) -> QTransform:
        if self._image.isNull():
            return QTransform()
        w, h = self._image.width() * self._sar, self._image.height()
        k = self._zoom or min(max(1, self.width()) / w, max(1, self.height()) / h)
        x, y = (self.width() - w * k) / 2, (self.height() - h * k) / 2
        return QTransform(k * self._sar, 0, 0, k, x + self._offset.x(), y + self._offset.y())

    def _clamp_pan(self):
        r = self._transform().mapRect(QRectF(self._image.rect()))
        x = max(0., (r.width() - self.width()) / 2)
        y = max(0., (r.height() - self.height()) / 2)
        self._offset = QPointF(max(-x, min(self._offset.x(), x)),
                               max(-y, min(self._offset.y(), y)))
        if self._pan is not None:
            self.setCursor(Qt.ClosedHandCursor)
        elif self._mode != "pan":
            self.setCursor(Qt.CrossCursor)
        else:
            self.setCursor(Qt.OpenHandCursor if x or y else Qt.ArrowCursor)

    def _cancel_drag(self):
        self._anchor = self._corner = self._pan = None
        self._clamp_pan()

    def _zoom_to(self, factor, pivot):
        if factor == self._zoom:
            return
        source = self._transform().inverted()[0].map(pivot)
        self._zoom = factor
        self._offset += pivot - self._transform().map(source)
        self._cancel_drag()
        self.update()
        self.zoomChanged.emit(factor)

    def resizeEvent(self, event):
        self._clamp_pan()

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta or self._image.isNull():
            event.ignore()
            return
        k = self._transform().m22()
        factor = k * 1.25 ** max(-8., min(8., delta / 120))
        self._zoom_to(max(1 / 128, min(max(64, k), factor)), event.position())
        self._hover(event.position())
        event.accept()

    def _hover(self, position):
        # Pick at the device pixel centre. Qt's nearest-neighbour rasterizer
        # resolves exact half-pixel ties toward the lower source index.
        dpr = self.devicePixelRatioF()
        device = QPointF((position * dpr).toPoint()) + QPointF(.499999, .499999)
        p = self._transform().inverted()[0].map(device / dpr)
        x, y = floor(p.x()), floor(p.y())
        if self._image.valid(x, y):
            self.hovered.emit(x, y)
            return x, y
        self.hovered.emit(-1, -1)
        return None

    def leaveEvent(self, event):
        self.hovered.emit(-1, -1)

    def mousePressEvent(self, event):
        if self._image.isNull() or event.button() not in (Qt.LeftButton, Qt.MiddleButton):
            return
        pos = event.position()
        if self._mode == "pan" or event.button() == Qt.MiddleButton:
            self._pan = pos
            self._clamp_pan()
        elif self._mode == "point":
            pixel = self._hover(pos)
            if pixel is not None:
                self.pointPicked.emit(*pixel)
        else:
            start = self._transform().inverted()[0].map(pos)
            if QRectF(self._image.rect()).contains(start):
                self._anchor = self._corner = start

    def _drag_to(self, pos):
        if self._pan is not None:
            self._offset += pos - self._pan
            self._pan = pos
            self._clamp_pan()
        elif self._anchor is not None:
            p = self._transform().inverted()[0].map(pos)
            self._corner = QPointF(max(0., min(self._image.width(), p.x())),
                                   max(0., min(self._image.height(), p.y())))
        else:
            return
        self.update()

    def mouseMoveEvent(self, event):
        self._drag_to(event.position())
        self._hover(event.position())

    def mouseReleaseEvent(self, event):
        if event.button() not in (Qt.LeftButton, Qt.MiddleButton):
            return
        self._drag_to(event.position())
        rect = None if self._anchor is None else QRectF(self._anchor, self._corner).normalized()
        self._cancel_drag()
        if rect is not None and not rect.isEmpty():
            self.boxDrawn.emit(Box(*rect.getRect()))

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#0b0b0d"))
            if self._image.isNull():
                return
            tr = self._transform()
            bounds = tr.mapRect(QRectF(self._image.rect()))
            p.setRenderHint(QPainter.SmoothPixmapTransform, self._zoom < 1)
            p.drawImage(bounds, self._image)
            p.setClipRect(bounds)
            p.setRenderHint(QPainter.Antialiasing)
            cyan = QColor("#63ece1")
            outline = QPen(QColor(0, 0, 0, 160), 3.5)
            if self._trail.size() > 1:
                self._draw_trail(p, tr, outline, cyan)
            for box, color, style in ((self._box, _ACCENT, Qt.SolidLine),
                                      (self._target, cyan, Qt.DashLine)):
                if box is not None:
                    r = tr.mapRect(QRectF(box.x, box.y, box.w, box.h))
                    p.setPen(QPen(outline.color(), 4, style))
                    p.drawRect(r)
                    p.setPen(QPen(color, 2, style))
                    p.drawRect(r)
            if self._point is not None:
                pt = tr.map(QPointF(*self._point) + QPointF(.5, .5))
                for pen in (outline, QPen(_PAPER, 1.5)):
                    p.setPen(pen)
                    p.drawEllipse(pt, 5, 5)
                    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                        p.drawLine(pt + QPointF(dx, dy) * 5, pt + QPointF(dx, dy) * 10)
            if self._anchor is not None:
                r = tr.mapRect(QRectF(self._anchor, self._corner).normalized())
                p.setPen(outline)
                p.drawRect(r)
                p.setPen(QPen(_PAPER, 1.5, Qt.DashLine))
                p.drawRect(r)


@dataclass(frozen=True, slots=True)
class _Ruler:
    bar: QRectF
    start: Fraction
    stop: Fraction
    overview: bool = False

    def x(self, time: Fraction) -> float:
        return self.bar.left() + float((time - self.start) / (self.stop - self.start)) * self.bar.width()

    def delta(self, pixels: float) -> Fraction:
        return (self.stop - self.start) * Fraction(pixels) / int(self.bar.width())

    def time(self, x: float) -> Fraction:
        return self.start + self.delta(x - self.bar.left())


class Filmstrip(QWidget):
    """Overview and detail share one presentation clock and half-open frame range."""

    seekRequested = Signal(int)
    rangeChanged = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("표시 시간 눈금")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMouseTracking(True)
        self._timeline = None
        self._detail = False
        self._drag = None
        self._minus, self._plus = QToolButton(self), QToolButton(self)
        for button, text, name in ((self._minus, "−", "시간 눈금 범위 넓히기"),
                                   (self._plus, "+", "시간 눈금 범위 좁히기")):
            button.setText(text)
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.setStyleSheet("""
                QToolButton { color: #dfdfe2; background: #282a2e; border: none;
                              border-radius: 5px; padding: 0; font-size: 16px; }
                QToolButton:hover, QToolButton:focus { background: #414348; }
                QToolButton:disabled { color: #74767c; }
            """)
        self._minus.clicked.connect(lambda: self._magnify(False))
        self._plus.clicked.connect(lambda: self._magnify(True))
        self.set_detail(False)

    def set_source(self, timeline: Timeline | None, thumbnails: dict[int, bytes]):
        self._timeline = timeline
        self._thumbs = dict(thumbnails) if timeline else {}
        self._index = self._start = 0
        self._stop = len(timeline) if timeline else 0
        self._keys = sorted(i for i in self._thumbs if 0 <= i < self._stop)
        self._strip = QImage()
        self._left = Fraction()
        self._span = min(timeline.end, Fraction(4, 5)) if timeline else Fraction()
        self._drag = None
        self._layout_tools()
        self.update()

    def set_position(self, index: int):
        t = self._timeline
        if t is None:
            return
        if type(index) is not int or not 0 <= index < len(t):
            raise ValueError("영상 범위를 벗어난 프레임 번호입니다.")
        self._index = index
        if self._detail:
            outside = not self._left <= t.times[index] < self._left + self._span
            if (self._drag is None and outside) or (self._drag and self._drag.overview):
                self._center()
        self.update()

    def set_range(self, start: int, stop: int):
        if self._timeline is None:
            return
        if type(start) is not int or type(stop) is not int:
            raise ValueError("구간의 경계는 정수 프레임 번호여야 합니다.")
        self._timeline.check(start, stop)
        self._start, self._stop = start, stop
        self.update()

    def set_detail(self, active: bool):
        self._drag = None
        self._detail = active
        self.setFixedHeight(102 if active else 80)
        if active and self._timeline:
            self._center()
        self._layout_tools()
        self.update()

    def _center(self):
        t = self._timeline
        now = t.times[self._index]
        self._left = max(Fraction(), min(t.end - self._span, now - self._span / 2))

    def _spans(self):
        t = self._timeline
        # Preserve short clips and high frame rates while bounding the amount
        # of work for the frame-by-frame ruler.
        return min(t.end, t.step, Fraction(1, 40)), min(t.end, Fraction(16, 5))

    def _layout_tools(self):
        visible = self._detail and self._timeline is not None
        self._minus.setVisible(visible)
        self._plus.setVisible(visible)
        if visible:
            low, high = self._spans()
            self._minus.setEnabled(self._span < high)
            self._plus.setEnabled(self._span > low)
            self._minus.setGeometry(self.width() - (119 if self.width() >= 360 else 55), 9, 25, 28)
            self._plus.setGeometry(self.width() - 27, 9, 25, 28)

    def _magnify(self, closer):
        if self._drag is None and self._timeline and self._detail:
            low, high = self._spans()
            self._span = max(low, min(high, self._span / 2 if closer else self._span * 2))
            self._center()
            self._layout_tools()
            self.update()

    def resizeEvent(self, event):
        self._layout_tools()

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if self._detail and self._timeline and delta:
            self._magnify(delta > 0)
            event.accept()
        else:
            event.ignore()

    def _rulers(self):
        end = self._timeline.end
        if not self._detail:
            return (_Ruler(QRectF(20, 31, max(1, self.width() - 40), 44), Fraction(), end),)
        x = 78 if self.width() >= 500 else 20
        w = max(1, self.width() - x - (143 if self.width() >= 360 else 76))
        return (_Ruler(QRectF(x, 29, w, 22), self._left, self._left + self._span),
                _Ruler(QRectF(x, 85, w, 11), Fraction(), end, overview=True))

    def _handles(self, ruler):
        for name, i in (("I", self._start), ("O", self._stop)):
            time = self._timeline.boundary(i)
            if ruler.start <= time <= ruler.stop:
                x = ruler.x(time)
                flag = QRectF(x - 17 if name == "I" else x, ruler.bar.top() - 2, 17,
                              min(19., ruler.bar.height() + 4))
                yield name, x, flag

    def _hit(self, pos):
        if self._timeline is None:
            return None, None
        for ruler in self._rulers():
            bar = ruler.bar
            if not bar.top() - 28 <= pos.y() <= bar.bottom() + 4:
                continue
            for name, x, flag in self._handles(ruler):
                if flag.contains(pos):
                    return ruler, name
            if pos.y() >= bar.top() - 2:
                distances = [(abs(x - pos.x()), name) for name, x, _ in self._handles(ruler)]
                dist, name = min(distances, default=(100, None))
                if dist <= 4:
                    return ruler, name
            if bar.left() - 5 <= pos.x() <= bar.right() + 5:
                return ruler, None
        return None, None

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self._drag, self._edge = self._hit(event.position())
        if self._drag is None:
            return
        self._last_seek = None
        self._press_x = event.position().x()
        if self._edge:
            i = self._start if self._edge == "I" else self._stop
            self._press_time = self._timeline.boundary(i)
        else:
            self._drag_to(self._press_x)

    def mouseMoveEvent(self, event):
        if self._drag:
            self._drag_to(event.position().x())
        else:
            ruler, edge = self._hit(event.position())
            cursor = Qt.PointingHandCursor if ruler else Qt.ArrowCursor
            self.setCursor(Qt.SizeHorCursor if edge else cursor)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag:
            self._drag_to(event.position().x())
            self._drag = None
            if self._detail and self._timeline:
                self.set_position(self._index)

    def _drag_to(self, x):
        # Keep the mapping fixed throughout a drag, including during seek callbacks.
        r, t = self._drag, self._timeline
        if self._edge:
            time = self._press_time + r.delta(x - self._press_x)
            time = min(r.stop, max(r.start, time))
            i = bisect_left(t.times, time)
            if i and time - t.times[i - 1] < t.boundary(i) - time:
                i -= 1
            a, b = self._start, self._stop
            if self._edge == "I":
                a = min(i, b - 1)
            else:
                b = max(a + 1, i)
            if (a, b) != (self._start, self._stop):
                self.set_range(a, b)
                self.rangeChanged.emit(a, b)
        else:
            time = max(r.start, r.time(x))
            i = bisect_left(t.times, r.stop) - 1 if time >= r.stop else t.at(time)
            if i != self._last_seek:
                self._last_seek = i
                self.seekRequested.emit(i)

    def _thumbnails(self, bar):
        """Rebuild only for a new source or width. Use display time, including holds."""
        if self._strip.size() == bar.size().toSize():
            return self._strip
        self._strip = QImage(bar.size().toSize(), QImage.Format_RGB32)
        self._strip.fill(QColor("#282a2e"))
        if not self._keys:
            return self._strip
        count = max(1, round(bar.width() / 76))
        t = self._timeline
        cache = {}
        with QPainter(self._strip) as p:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.setOpacity(.77)
            for j in range(count):
                time = t.end * (2 * j + 1) / (2 * count)
                i = t.at(time)
                if i not in self._thumbs:
                    k = bisect_left(self._keys, i)
                    i = min(self._keys[max(0, k - 1):k + 1], key=lambda n: abs(t.times[n] - time))
                if i not in cache:
                    cache[i] = QImage.fromData(self._thumbs[i], "JPEG")
                shot = cache[i]
                if shot.isNull():
                    continue
                x = round(j * bar.width() / count)
                w = round((j + 1) * bar.width() / count) - x - 1
                k = max(w / shot.width(), bar.height() / shot.height())
                src = QRectF(0, 0, w / k, bar.height() / k)
                src.moveCenter(QRectF(shot.rect()).center())
                p.drawImage(QRectF(x, 0, w, bar.height()), shot, src)
        return self._strip

    def _ticks(self, p, r, detail):
        span = r.stop - r.start
        # Pick a readable interval without assuming a maximum video length.
        minimum = span * 88 / r.bar.width()
        unit = Fraction(10) ** floor(log10(minimum))
        step = next(unit * k for k in (1, 2, 5, 10) if unit * k >= minimum)
        subdivisions = 1 if r.overview else 10
        small = step / subdivisions
        top = r.bar.top()
        major, minor = [], []
        last = -1
        p.setPen(_DIM)
        for n in range(ceil(r.start / small), floor(r.stop / small) + 1):
            x = round(r.x(n * small))
            if n % subdivisions:
                minor.append(QLineF(x, top - 4, x, top - (9 if n % 5 == 0 else 7)))
                continue
            major.append(QLineF(x, top - 4, x, top - 12))
            if detail or step < 1:
                precision = max(3, -floor(log10(step)))
                label = f"{float(n * small):.{precision}f}"
            else:
                label = clock(n * small)[:-4]
                if label.startswith("00:"):
                    label = label[3:]
            width = p.fontMetrics().horizontalAdvance(label) + 2
            left = min(r.bar.right() - width, max(r.bar.left(), x - width / 2))
            if left > last and width <= r.bar.width():
                p.drawText(QRectF(left, top - 29, width, 15), Qt.AlignCenter, label)
                last = left + width + 6
        if last < 0:
            label = f"{float(r.start):.3f}"
            if p.fontMetrics().horizontalAdvance(label) <= r.bar.width():
                p.drawText(QRectF(r.bar.left(), top - 29, r.bar.width(), 15),
                           Qt.AlignVCenter | Qt.AlignLeft, label)
        p.drawLines(major)
        p.setPen(QColor("#494c52"))
        p.drawLines(minor)

    def _samples(self, p, r):
        t = self._timeline
        i = t.at(r.start)
        while i < len(t) and t.times[i] < r.stop:
            start, stop = t.times[i], t.boundary(i + 1)
            x, end = r.x(max(start, r.start)), r.x(min(stop, r.stop))
            cell = QRectF(x, r.bar.top(), end - x, r.bar.height())
            if i == self._index:
                p.fillRect(cell, _ACCENT)
            if cell.width() >= 2:
                p.setPen(QColor(255, 255, 255, 76))
                p.drawLine(cell.topLeft(), cell.bottomLeft())
            if cell.width() >= 32 and start >= r.start and stop <= r.stop:
                text = f"{i + 1:04d}"
                if p.fontMetrics().horizontalAdvance(text) + 10 < cell.width():
                    p.setPen(_PANEL if i == self._index else _PAPER)
                    p.drawText(cell, Qt.AlignCenter, text)
            i += 1

    def _paint_ruler(self, p, r):
        detail = self._detail and not r.overview
        self._ticks(p, r, detail)
        t, bar = self._timeline, r.bar
        if self._detail:
            p.fillRect(bar, QColor("#2a2c31"))
        else:
            p.drawImage(bar.topLeft(), self._thumbnails(bar))
        left = max(t.boundary(self._start), r.start)
        right = min(t.boundary(self._stop), r.stop)
        if left < right:
            band = QRectF(r.x(left), bar.top(), r.x(right) - r.x(left), bar.height())
            p.fillRect(band, QColor(255, 146, 89, 60))
            if not self._detail:
                p.fillRect(band.adjusted(0, 0, 0, 2 - band.height()), _ACCENT)
                p.fillRect(band.adjusted(0, band.height() - 2, 0, 0), _ACCENT)
        if detail:
            self._samples(p, r)
        if r.overview:
            a, b = r.x(self._left), r.x(self._left + self._span)
            window = QRectF(a, bar.top() - 3, max(2., b - a), bar.height() + 6)
            p.fillRect(window, QColor(255, 255, 255, 23))
            p.setPen(QColor("#cacbd0"))
            p.drawRoundedRect(window, 3, 3)

        for name, x, flag in self._handles(r):
            p.fillRect(QRectF(x - 1, bar.top() - 2, 3, bar.height() + 4), _ACCENT)
            p.fillRect(flag, _ACCENT)
            p.setPen(QColor("#331c12"))
            p.drawText(flag, Qt.AlignCenter, name)

        time = t.times[self._index]
        if r.start <= time < r.stop:
            x, y = round(r.x(time)), bar.top()
            p.fillRect(QRectF(x - 1, y - 1, 2, bar.height() + 5), _PAPER)
            p.setBrush(_PAPER)
            p.setPen(Qt.NoPen)
            w = 4 if r.overview else 6
            p.drawPolygon(QPolygonF([QPointF(x + dx, y + dy) for dx, dy in
                                     ((-w, -12), (w, -12), (w, -5), (0, 0), (-w, -5))]))
            p.setBrush(Qt.NoBrush)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), _PANEL)
            if self._timeline is None:
                return
            font = QFont("JetBrains Mono")
            font.setPixelSize(11)
            p.setFont(font)
            for ruler in self._rulers():
                self._paint_ruler(p, ruler)
            if not self._detail:
                return
            font = QFont("Noto Sans CJK KR")
            font.setPixelSize(12)
            p.setFont(font)
            if self.width() >= 500:
                p.setPen(_ACCENT)
                p.drawText(9, 29, "확대")
                p.setPen(_DIM)
                p.drawText(9, 88, "전체")
            if self.width() >= 360:
                p.setPen(_PAPER)
                p.drawText(QRectF(self.width() - 94, 9, 67, 28), Qt.AlignCenter,
                           f"{float(self._span):.4g}초")
                p.setPen(_DIM)
                end = float(self._timeline.end)
                duration = f"{end * 1000:.4g} ms" if end < 1 else f"{end:,.1f}초"
                p.drawText(QRectF(self.width() - 119, 68, 117, 28), Qt.AlignCenter, duration)
