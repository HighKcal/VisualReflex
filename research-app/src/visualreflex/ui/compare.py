"""Compare two indexed recordings or inspect a derivative's actual source frames."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from math import ceil
from threading import Event

import cv2
from PySide6.QtCore import QElapsedTimer, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QSizePolicy,
    QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from ..media import Cancelled, Reader
from ..project import Project, inherited_time
from ..timing import Sync, clock
from .controls import FrameView
from .guide import context_help
from .theme import button, icon, label, fit_window


class _SourceMap:
    """An absent sample and several copies are both meaningful in the reverse direction."""

    def __init__(self, project, relation, child_count, source_count):
        self.start, self.stop = relation["start"], relation["stop"]
        self.rows = project.mapping(relation["child"])
        if not self.rows or len(self.rows) != child_count or not 0 <= self.start < self.stop <= source_count:
            raise ValueError("파생 영상의 원본 구간 또는 프레임 대응이 올바르지 않습니다.")
        self.copies = {}
        for n, (source, foreground) in enumerate(self.rows):
            if type(source) is not int or not self.start <= source < self.stop:
                raise ValueError(f"파생본 {n + 1}번째 장의 원본 순번이 잘못되었습니다.")
            if foreground is not None and (type(foreground) is not int or not 0 <= foreground < source_count):
                raise ValueError(f"파생본 {n + 1}번째 장의 물체 순번이 잘못되었습니다.")
            self.copies.setdefault(source, []).append(n)

    def match(self, left_is_child, n, copy):
        source = self.rows[n][0] if left_is_child else n
        candidates = self.copies.get(source, ())
        if not candidates:
            reason = "파생 과정에서 생략된 프레임" if self.start <= n < self.stop else "파생 구간 밖"
            return None, 0, reason
        child = n if left_is_child else candidates[copy]
        text = f"원본 {source + 1}번  ↔  파생본 {child + 1}번"
        if len(candidates) > 1:
            text += f"  ·  같은 원본에서 {len(candidates)}장 복제"
        foreground = self.rows[child][1]
        if foreground is not None and foreground != source:
            text += f"  ·  물체 원본 {foreground + 1}번"
        return (source if left_is_child else child), len(candidates), text


class _Frames:
    """Keep verification, readers and their cleanup on a single worker thread."""

    def __init__(self, project):
        self.project = project
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="compare")
        self.readers = {}
        self.stopped = Event()

    def _check(self, *_):
        if self.stopped.is_set():
            raise Cancelled()

    @staticmethod
    def _signature(path):
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        return stat.st_ino, stat.st_size, stat.st_mtime_ns

    def _drop(self, asset):
        if asset in self.readers:
            reader, _ = self.readers.pop(asset)
            reader.close()

    def load(self, requests):
        active = {asset for asset, _, _ in requests}
        for key in self.readers.keys() - active:
            self._drop(key)
        images = [None, None]
        errors = []
        for side, (asset, index, n) in enumerate(requests):
            self._check()
            if n is None:
                continue
            try:
                if asset in self.readers:
                    reader, signature = self.readers[asset]
                    if self._signature(reader.path) != signature:
                        self._drop(asset)
                if asset not in self.readers:
                    path = self.project.verify_file(asset, self._check)
                    reader = Reader(path, index, cache_bytes=48 * 2**20, interrupted=self.stopped.is_set)
                    self.readers[asset] = reader, self._signature(path)
                images[side] = self.readers[asset][0].frame(n)
            except Exception as exc:
                self._drop(asset)
                errors.append(f"{'AB'[side]} 영상 · {exc}")
        return images, "   ".join(errors)

    def close(self):
        if not self.stopped.is_set():
            self.stopped.set()
            try:
                self.executor.submit(self.load, ())
            except RuntimeError:  # QApplication destruction after Python joined the worker.
                self.load(())
            self.executor.shutdown(wait=False)


class _Position(QWidget):
    """One-based controls, with an explicit empty state when there is no match."""

    seek = Signal(int)

    def __init__(self, side):
        super().__init__()
        self.inherited = False
        self.time = label("", "number")
        self.time.setToolTip("첫 장부터 계산한 상대 표시 시각")
        self.pts = label("", "muted")
        self.pts.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.spin = QSpinBox()
        self.spin.setKeyboardTracking(False)
        self.spin.setAccessibleName(f"{side} 프레임 번호")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setAccessibleName(f"{side} 프레임 탐색")
        line = QHBoxLayout()
        line.setSpacing(10)
        line.addWidget(label(side, "accent"))
        line.addWidget(self.spin)
        line.addWidget(self.time)
        line.addWidget(self.pts, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(line)
        layout.addWidget(self.slider)
        self.spin.valueChanged.connect(lambda v: self.seek.emit(v - 1) if v else None)
        self.slider.valueChanged.connect(lambda v: self.seek.emit(v - 1) if v else None)

    def show_frame(self, timeline, n):
        count = len(timeline)
        with QSignalBlocker(self.spin), QSignalBlocker(self.slider):
            self.spin.setRange(0 if n is None else 1, count)
            self.spin.setSpecialValueText("—" if n is None else "")
            self.spin.setSuffix(f" / {count}")
            self.spin.setValue(n + 1 if n is not None else 0)
            self.slider.setRange(self.spin.minimum(), count)
            self.slider.setValue(self.spin.value())
        if n is None:
            self.time.setText("대응 없음")
            self.pts.clear()
        else:
            self.time.setText(clock(timeline.times[n]))
            self.pts.setText(timeline.stamp_text(n, inherited=self.inherited))
        self.pts.setToolTip(self.pts.text())


def _row(*items):
    row = QHBoxLayout()
    for item in items:
        if item is None:
            row.addStretch()
        else:
            row.addWidget(item)
    return row


class CompareDialog(QDialog):
    """Left-to-right display time calibration and direct parent correspondence."""

    def __init__(self, project: Project, asset: str, index: int, parent=None):
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle("영상 비교 · VisualReflex Studio")
        self.setObjectName("compareDialog")
        fit_window(self, 1180, 720)
        context_help(self, "VIDEO.md#비교와-편집", self._pause)
        self.setStyleSheet("""
            QDialog#compareDialog QSlider::groove:horizontal {
                height: 4px; background: #414349; border-radius: 2px;
            }
            QDialog#compareDialog QSlider::sub-page:horizontal { background: #ff9259; }
            QDialog#compareDialog QSlider::handle:horizontal {
                background: #fffefa; width: 12px; margin: -4px 0; border-radius: 6px;
            }
        """)
        self.project = project
        self.asset = asset
        self.a, self.b = index, None
        self.frames = _Frames(project)
        self.destroyed.connect(self.frames.close)
        self._future = self._pending = None
        self._images = [None, None]
        self._timer = QTimer(self, singleShot=True, timerType=Qt.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        self._poller = QTimer(self, interval=8, timerType=Qt.PreciseTimer)
        self._poller.timeout.connect(self._poll)
        self._loading = QTimer(self, singleShot=True, interval=120)
        self._loading.timeout.connect(self._show_loading)
        self._elapsed = QElapsedTimer()
        self._build_ui()
        self._keys = [
            QShortcut(QKeySequence(key), self, callback)
            for key, callback in (("Space", self.play.click), ("Left", self.back.click),
                                  ("Right", self.forward.click), ("Shift+Left", lambda: self._step_b(-1)),
                                  ("Shift+Right", lambda: self._step_b(1)))
        ]
        self._keys[0].setAutoRepeat(False)
        try:
            self.left = project.index(asset)
            self.left.timeline.check(index, index + 1)
            info = project.asset(asset)
            self.pos_a.inherited = inherited_time(info)
            self.name.setText(info["name"])
            self.name.setToolTip(self.name.text())
            assets = [item for item in project.assets() if item["id"] != asset]
            if not assets:
                raise ValueError("비교할 영상이 없습니다. 프로젝트에 다른 영상을 추가하세요.")
            source = next((p["parent"] for p in project.parents(asset) if p["role"] == "source"), None)
            for item in assets:
                self.choice.addItem(item["name"], item["id"])
            self.choice.setCurrentIndex(max(0, self.choice.findData(source)))
            self.choice.currentIndexChanged.connect(self._select_right)
            self._select_right()
        except Exception as exc:
            self._failed(str(exc))
            self.choice.setEnabled(False)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(12)
        title = label("영상 비교", "title")
        self.mode = QComboBox()
        self.mode.setAccessibleName("프레임 대응 방식")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.linked = QCheckBox("연동 탐색")
        self.linked.setToolTip("A 영상을 이동하면 B 영상의 대응 프레임을 표시합니다.")
        self.linked.setChecked(True)
        self.linked.toggled.connect(self._link_changed)
        self.view_mode = QComboBox()
        self.view_mode.setAccessibleName("비교 화면")
        self.view_mode.addItems(["나란히 보기", "차영상", "겹쳐 보기"])
        self.view_mode.currentIndexChanged.connect(self._render)
        self.opacity_label = label("", "muted")
        self.opacity_label.hide()
        self.opacity = QSlider(Qt.Horizontal)
        self.opacity.setRange(0, 100)
        self.opacity.setValue(50)
        self.opacity.setFixedWidth(96)
        self.opacity.setAccessibleName("B 영상 불투명도")
        self.opacity.valueChanged.connect(self._render)
        self.opacity.hide()
        self.zoom = QComboBox()
        self.zoom.setAccessibleName("공통 확대 배율")
        for text, factor in (("화면 맞춤", 0.), ("50%", .5), ("100%", 1.), ("200%", 2.), ("400%", 4.)):
            self.zoom.addItem(text, factor)
        self.zoom.currentIndexChanged.connect(lambda: self._zoom(self.zoom.currentData()))
        layout.addLayout(_row(title, None, self.mode, self.linked, None,
                              self.view_mode, self.opacity_label, self.opacity, self.zoom))

        self.name = label()
        self.name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.choice = QComboBox()
        self.choice.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.choice.setAccessibleName("비교할 영상")
        names = QHBoxLayout()
        names.setSpacing(20)
        for side, widget in (("A   기준", self.name), ("B   비교", self.choice)):
            header = _row(label(side, "accent"), widget)
            header.setStretch(1, 1)
            names.addLayout(header, 1)
        layout.addLayout(names)
        self.view_a, self.view_b = FrameView(), FrameView()
        for side, view in zip("AB", (self.view_a, self.view_b)):
            view.zoomChanged.connect(self._zoom)
            view.setMinimumHeight(150)
            view.setAccessibleName(f"{side} 영상 화면")
        images = _row(self.view_a, self.view_b)
        images.setSpacing(5)
        layout.addLayout(images, 1)
        self.pos_a, self.pos_b = _Position("A"), _Position("B")
        self.pos_a.seek.connect(self._seek_left)
        self.pos_b.seek.connect(self._seek_right)
        positions = _row(self.pos_a, self.pos_b)
        positions.setSpacing(20)
        layout.addLayout(positions)

        self.back = button("", lambda: self._seek_left(self.a - 1), graphic="prev", tip="A 이전 장  ·  ←")
        self.play = button("재생", self._toggle_play, primary=True, graphic="play",
                           tip="재생 / 일시 정지  ·  Space")
        self.play.setCheckable(True)
        self.play.setFixedWidth(104)
        self.forward = button("", lambda: self._seek_left(self.a + 1), graphic="next", tip="A 다음 장  ·  →")
        self.copy = QSpinBox()
        self.copy.setPrefix("복제 ")
        self.copy.setAccessibleName("같은 원본의 복제본 선택")
        self.copy.valueChanged.connect(self._copy_changed)
        self.copy.hide()
        self.relation = label()
        self.relation.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        controls = _row(self.back, self.play, self.forward, self.copy, self.relation)
        controls.setStretch(4, 1)
        layout.addLayout(controls)

        self.anchors = QComboBox()
        self.anchors.setAccessibleName("저장한 기준점과 시각 잔차")
        self.anchors.setMinimumContentsLength(25)
        self.anchors.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.anchors.activated.connect(self._visit_anchor)
        self.save = button("기준점 저장", self._save, graphic="plus")
        self.remove = button("선택 삭제", self._remove)
        self.reset = button("초기화", lambda: self._store([]))
        self.fit = label("", "muted")
        self.fit.setWordWrap(True)
        self.fit.setToolTip("잔차는 저장한 B 시각에서 연동식으로 계산한 시각을 뺀 값입니다. 센서 동기 오차와 다릅니다.")
        self.calibration = QWidget()
        calibration = _row(self.save, self.anchors, self.remove, self.reset, self.fit)
        calibration.setStretch(4, 1)
        calibration.setContentsMargins(0, 0, 0, 0)
        self.calibration.setLayout(calibration)
        layout.addWidget(self.calibration)
        self.notice = label("", "warning")
        self.notice.setWordWrap(True)
        self.hint = label("← →  A 한 장씩     Shift + ← →  B 한 장씩     Space  재생 / 일시 정지", "muted")
        footer = _row(self.notice, self.hint, button("닫기", self.reject))
        self.notice.hide()
        footer.setStretch(0, 1)
        footer.setStretch(1, 1)
        layout.addLayout(footer)

    def _message(self, text=""):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))
        self.hint.setVisible(not text)

    def _enable(self, ready):
        self._ready = ready
        for control in (*self._keys, self.mode, self.linked, self.view_mode, self.pos_a, self.pos_b,
                        self.back, self.play, self.forward, self.calibration):
            control.setEnabled(ready)

    def _failed(self, message):
        self._pause()
        self._pending = None
        self._loading.stop()
        self._enable(False)
        self.pos_a.hide()
        self.pos_b.hide()
        self._images = [None, None]
        for view in (self.view_a, self.view_b):
            view.set_frame(None)
        self.calibration.hide()
        self.copy.hide()
        self.relation.clear()
        self._message(message)

    def _select_right(self):
        self._pause()
        self._images = [None, None]
        self.view_a.set_frame(None)
        self.view_b.set_frame(None)
        self.other = self.choice.currentData()
        self.choice.setToolTip(self.choice.currentText())
        try:
            self.right = self.project.index(self.other)
            self.pos_b.inherited = inherited_time(self.project.asset(self.other))
            self.source = None
            for child, parent, left_is_child in (
                (self.asset, self.other, True), (self.other, self.asset, False)
            ):
                relation = next((row for row in self.project.parents(child)
                                 if row["parent"] == parent and row["role"] == "source"), None)
                if relation:
                    self.left_is_child = left_is_child
                    c, p = (self.left, self.right) if left_is_child else (self.right, self.left)
                    self.source = _SourceMap(self.project, relation, len(c.timeline), len(p.timeline))
                    break
            self.sar = [Fraction(i.meta["sar"]) for i in (self.left, self.right)]
            self.view_a.set_aspect(float(self.sar[0]))
            self.view_b.set_aspect(float(self.sar[1]))
            self.same_size = self.sar[0] == self.sar[1] and all(
                self.left.meta[k] == self.right.meta[k] for k in ("width", "height")
            )
            self.view_mode.model().item(1).setEnabled(self.same_size)
            if not self.same_size and self.view_mode.currentIndex() == 1:
                self.view_mode.setCurrentIndex(0)
            self.view_mode.setToolTip("" if self.same_size else "차영상에는 같은 크기와 픽셀 종횡비가 필요합니다.")
            with QSignalBlocker(self.mode):
                self.mode.clear()
                if self.source:
                    self.mode.addItem("원본 프레임 대응", "source")
                self.mode.addItem("표시 시간 맞춤", "time")
            self._enable(True)
            self.pos_a.show()
            self.pos_b.show()
            self.mode.setVisible(bool(self.source))
            self.linked.setText("연동 탐색" if self.source else "표시 시간 연동")
            self.pairs = self.project.alignment(self.asset, self.other)
            a, b = self.left.timeline, self.right.timeline
            if any(not 0 <= x < len(a) or not 0 <= y < len(b) for x, y in self.pairs):
                raise ValueError("저장된 기준점이 영상 범위를 벗어났습니다.")
            self.sync = Sync.fit((a.times[x], b.times[y]) for x, y in self.pairs)
            self._show_anchors()
            self._mode_changed()
        except Exception as exc:
            self._failed(str(exc))

    def _show_anchors(self):
        self.anchors.clear()
        self.remove.setEnabled(bool(self.pairs))
        self.reset.setEnabled(bool(self.pairs))
        self.anchors.setEnabled(bool(self.pairs))
        if not self.pairs:
            self.anchors.addItem("저장한 기준점 없음")
            self.fit.setText("두 영상의 시작을 맞췄습니다. B를 옮겨 공통 장면을 선택하세요.")
            return
        residuals = []
        for x, y in self.pairs:
            error = self.right.timeline.times[y] - self.sync(self.left.timeline.times[x])
            residuals.append(abs(error))
            self.anchors.addItem(f"A {x + 1} ↔ B {y + 1}   ·   잔차 {float(error * 1000):+.3f} ms")
        offset = f"시차 {float(self.sync.offset * 1000):+.3f} ms"
        extra = ("기준점 1개" if len(self.pairs) == 1 else
                 f"기울기 {float(self.sync.scale):.6f}   ·   최대 잔차 {float(max(residuals) * 1000):.3f} ms")
        self.fit.setText(f"{offset}   ·   {extra}")

    def _save(self):
        if self.b is not None:
            self._store(sorted([*self.pairs, [self.a, self.b]]))

    def _remove(self):
        n = self.anchors.currentIndex()
        if 0 <= n < len(self.pairs):
            self._store(self.pairs[:n] + self.pairs[n + 1:])

    def _store(self, pairs):
        self._pause()
        try:
            self.sync = self.project.align(self.asset, self.other, pairs)
        except Exception as exc:
            self._message(str(exc))
            return
        self.pairs = pairs
        self._show_anchors()
        if [self.a, self.b] in pairs:
            self.anchors.setCurrentIndex(pairs.index([self.a, self.b]))
        text = "기준점을 저장했습니다." if pairs else "저장한 기준점을 초기화했습니다."
        if self.linked.isChecked():
            self._position()
        else:
            text += " 연동을 켜면 적용됩니다."
        self._message(text)

    def _visit_anchor(self, n):
        if 0 <= n < len(self.pairs):
            self.a, b = self.pairs[n]
            self._seek_right(b)

    def _mode_changed(self):
        self.calibration.setVisible(self.mode.currentData() == "time")
        with QSignalBlocker(self.linked):
            self.linked.setChecked(True)
        self._link_changed()

    def _link_changed(self):
        self._pause()
        self._position()

    def _seek_left(self, index):
        self._pause()
        self.a = max(0, min(index, len(self.left.timeline) - 1))
        self._position()

    def _seek_right(self, index):
        self._pause()
        with QSignalBlocker(self.linked):
            self.linked.setChecked(False)
        self.b = max(0, min(index, len(self.right.timeline) - 1))
        self._position()

    def _step_b(self, step):
        self._seek_right(0 if self.b is None else self.b + step)

    def _copy_changed(self, value):
        self._pause()
        self._position(value - 1)

    def _position(self, copy=0):
        a, b = self.left.timeline, self.right.timeline
        self.copy.hide()
        self._message()
        if not self.linked.isChecked():
            text = "독립 탐색   ·   A와 B를 따로 움직일 수 있습니다."
        elif self.mode.currentData() == "source":
            self.b, count, text = self.source.match(self.left_is_child, self.a, copy)
            if count > 1 and not self.left_is_child:
                with QSignalBlocker(self.copy):
                    self.copy.setRange(1, count)
                    self.copy.setSuffix(f" / {count}")
                    self.copy.setValue(copy + 1)
                self.copy.show()
        else:
            target = self.sync(a.times[self.a])
            self.b = b.at(target)
            text = f"B 목표 시각  {clock(target)}"
            if self.b is None:
                text += "   ·   B 영상의 표시 범위 밖"
            else:
                text += f"   ·   해당 장 시작에서 {float((target - b.times[self.b]) * 1000):.3f} ms 경과"
        self._relation_text = text
        self.back.setEnabled(self.a > 0)
        self.forward.setEnabled(self.a + 1 < len(a))
        self.save.setEnabled(False)
        if self.b is None:
            self._images[1] = None
            self._render()
        self._pending = [(self.asset, self.left, self.a), (self.other, self.right, self.b)]
        if self._future is None:
            self._loading.start()
            self._submit()

    def _show_loading(self):
        # Never label old pixels with newly requested times during a slow seek.
        self._images = [None, None]
        self._render()
        self.relation.setText("프레임 확인 중…")

    def _submit(self):
        self._future = self.frames.executor.submit(self.frames.load, self._pending)
        self._pending = None
        self._poller.start()

    def _poll(self):
        if self._future is None or not self._future.done():
            return
        future, self._future = self._future, None
        if self._pending is not None:
            self._submit()
            return
        self._poller.stop()
        self._loading.stop()
        if not self._ready:
            return
        try:
            self._images, error = future.result()
            self.pos_a.show_frame(self.left.timeline, self.a)
            self.pos_b.show_frame(self.right.timeline, self.b)
            self.relation.setText(self._relation_text)
            self.relation.setToolTip(self._relation_text)
            self._render()
        except Exception as exc:
            self._failed(str(exc))
            return
        if error:
            self._pause()
            self._message(error)
            return
        self.save.setEnabled(self.b is not None)
        if self.play.isChecked():
            next_time = self.left.timeline.boundary(self.a + 1)
            delay = ceil((next_time - self._origin) * 1000) - self._elapsed.elapsed()
            self._timer.start(min(2**31 - 1, max(1, delay)))

    def _zoom(self, factor):
        if factor is None:
            return
        for view in (self.view_a, self.view_b):
            with QSignalBlocker(view):
                view.set_zoom(factor)
        with QSignalBlocker(self.zoom):
            option = self.zoom.findData(factor)
            if option < 0:
                if self.zoom.count() > 5:
                    self.zoom.removeItem(5)
                self.zoom.addItem(f"{factor * 100:.1f}%", factor)
                option = 5
            self.zoom.setCurrentIndex(option)

    def _render(self):
        mode = self.view_mode.currentIndex()
        self.view_b.setVisible(mode == 0)
        self.opacity.setVisible(mode == 2)
        self.opacity_label.setVisible(mode == 2)
        self.opacity_label.setText(f"B  {self.opacity.value()}%")
        a, b = self._images
        if mode == 0:
            self.view_b.set_frame(b)
            self.view_a.set_frame(a)
        elif a is None or b is None:
            self.view_a.set_frame(None)
        elif mode == 1:
            self.view_a.set_frame(cv2.absdiff(a, b) if self.same_size else None)
        else:
            alpha = self.opacity.value() / 100
            self.opacity.setToolTip(f"B 영상 {self.opacity.value()}%")
            if self.same_size:
                result = cv2.addWeighted(a, 1 - alpha, b, alpha, 0)
            else:
                # Display-only fit. No cropped or stretched pixels enter the project.
                h, w = a.shape[:2]
                ratio = b.shape[1] * self.sar[1] / (b.shape[0] * self.sar[0])
                bw, bh = max(1, min(w, round(h * ratio))), max(1, min(h, round(w / ratio)))
                x, y = (w - bw) // 2, (h - bh) // 2
                result = a.copy()
                patch = result[y:y + bh, x:x + bw]
                cv2.addWeighted(patch, 1 - alpha, cv2.resize(b, (bw, bh)), alpha, 0, dst=patch)
                self.opacity.setToolTip(self.opacity.toolTip() + " · B의 종횡비를 유지해 중앙에 맞춤")
            self.view_a.set_frame(result)

    def _pause(self):
        self._timer.stop()
        if self.play.isChecked():
            self.play.setChecked(False)
        if self.play.text() != "재생":
            self.play.setText("재생")
            self.play.setIcon(icon("play", "#2c170c"))

    def _toggle_play(self):
        if not self.play.isChecked():
            self._pause()
            return
        if self.a == len(self.left.timeline) - 1:
            self.a = 0
        self.play.setText("일시 정지")
        self.play.setIcon(icon("pause", "#2c170c"))
        self._origin = self.left.timeline.times[self.a]
        self._elapsed.start()
        self._position()

    def _advance(self):
        if self.a + 1 == len(self.left.timeline):
            self._pause()
        else:
            self.a += 1
            self._position()

    def done(self, result):
        self._pause()
        self._poller.stop()
        self._loading.stop()
        self._pending = self._future = None
        self._images = [None, None]
        self.view_a.set_frame(None)
        self.view_b.set_frame(None)
        self.frames.close()
        super().done(result)
