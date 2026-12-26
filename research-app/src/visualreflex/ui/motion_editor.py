"""Interactive review of observed and edited 2-D motion inside one clip."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import replace
from fractions import Fraction
from math import ceil, floor

import av
import cv2
import numpy as np
from PySide6.QtCore import QElapsedTimer, QPointF, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QComboBox, QDialog, QDoubleSpinBox,
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QScrollArea, QSizePolicy, QSlider, QSpinBox, QTabBar, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from visualreflex.edit import Motion, MotionRenderer, register_plate
from visualreflex.effects import Look
from visualreflex.labels import LabelBook
from visualreflex.media import Reader
from visualreflex.motion import Box, BoxTrack, interpolate, object_mask, plate_selection, suggest, suggest_color
from visualreflex.project import Project
from visualreflex.registration import REASONS
from visualreflex.series import PRESETS, preset_path, target_in_view
from visualreflex.timing import clock
from .controls import FrameView, overlay_image
from .jobs import run_job
from .guide import context_help
from .theme import ACCENT, button, icon, fit_window


_CYAN = "#63ece1"
_ERRORS = (ValueError, OSError, IndexError, av.FFmpegError, cv2.error)
_REFIT = "직접 제외한 장이 있습니다. 분리·복원에서 위치 맞추기를 다시 적용하거나 해제하세요."


def _button(text, function, *, toggle=False):
    b = button(text, function)
    b.setCheckable(toggle)
    return b


def _row(*items):
    row = QHBoxLayout()
    row.setSpacing(6)
    for item in items:
        if item is None:
            row.addStretch()
        else:
            row.addWidget(item)
    return row


def _combo(options, current):
    combo = QComboBox()
    for label, data in options:
        combo.addItem(label, data)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    return combo


def _spin(lo, hi, value, *, decimals=0, step=1):
    widget = QDoubleSpinBox() if decimals else QSpinBox()
    if decimals:
        widget.setDecimals(decimals)
    widget.setKeyboardTracking(False)
    widget.setRange(lo, hi)
    widget.setSingleStep(step)
    widget.setValue(value)
    return widget


def _note(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: #adb1bc;")
    return label


class _KeyRail(QSlider):
    """Absolute frame selection on a presentation-time scale, with two key rows."""

    def __init__(self, editor):
        super().__init__(Qt.Horizontal)
        self.editor = editor
        self._layer = self._stamp = None
        self.setRange(editor.start, editor.stop - 1)
        self.setFixedHeight(57)
        self.setAccessibleName("표시 시각과 원본·목표 키프레임")
        self.setCursor(Qt.PointingHandCursor)

    def _x(self, i):
        t = self.editor.timeline.times
        span = t[self.maximum()] - t[self.minimum()]
        u = float((t[i] - t[self.minimum()]) / span) if span else 0
        return 49 + u * (self.width() - 62)

    def invalidate(self):
        self._layer = self._stamp = None
        self.update()

    def _draw_pending(self, painter, i):
        painter.setPen(QPen(QColor("#ffffff"), 1.4))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(self._x(i), 16), 3, 3)

    def _layer_key(self):
        return self.size(), self.devicePixelRatioF(), self.minimum(), self.maximum()

    def append_pending(self, i):
        # Tracking adds proposals in order. Arbitrary edits use invalidate().
        if self._stamp != self._layer_key():
            self.invalidate()
            return
        with QPainter(self._layer) as p:
            p.setRenderHint(QPainter.Antialiasing)
            self._draw_pending(p, i)
        self.update()

    def _draw_keys(self):
        e = self.editor
        self._layer = overlay_image(self)
        with QPainter(self._layer) as p:
            p.setRenderHint(QPainter.Antialiasing)
            for y, color, keys in ((16, ACCENT, e.observed), (41, _CYAN, e.target)):
                p.setPen(QPen(QColor("#454951"), 2))
                p.drawLine(49, y, self.width() - 13, y)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(color))
                for i in keys:
                    if self.minimum() <= i <= self.maximum():
                        x = self._x(i)
                        p.drawPolygon(QPolygonF([QPointF(x - 4, y), QPointF(x, y - 5),
                                                 QPointF(x + 4, y), QPointF(x, y + 5)]))
            for i in e.pending:
                self._draw_pending(p, i)

    def paintEvent(self, event):
        stamp = self._layer_key()
        if stamp != self._stamp:
            self._draw_keys()
            self._stamp = stamp
        with QPainter(self) as p:
            p.drawImage(0, 0, self._layer)
            p.setRenderHint(QPainter.Antialiasing)
            # Keep the widget's native text rendering and current font.
            for y, name, color in ((16, "원본", ACCENT), (41, "목표", _CYAN)):
                p.setPen(QColor(color))
                p.drawText(3, y + 5, name)
            p.setPen(QPen(QColor("#ffffff"), 1.4))
            p.setBrush(Qt.NoBrush)
            x = self._x(self.value())
            p.drawLine(QPointF(x, 3), QPointF(x, 54))
            p.fillRect(round(x) - 3, 1, 7, 4, QColor("#ffffff"))

    def mousePressEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            u = min(1., max(0., (event.position().x() - 49) / max(1, self.width() - 62)))
            t = self.editor.timeline.times
            wanted = t[self.minimum()] + Fraction(u) * (t[self.maximum()] - t[self.minimum()])
            i = bisect_left(t, wanted, self.minimum(), self.maximum())
            if i > self.minimum() and wanted - t[i - 1] < t[i] - wanted:
                i -= 1
            self.setValue(i)

    def mouseMoveEvent(self, event):
        self.mousePressEvent(event)


class MotionEditor(QDialog):
    """Keep draft keys local. Only an accepted, validated Motion leaves this dialog."""

    def __init__(self, project: Project, asset: str, start: int, stop: int,
                 motion: Motion | None = None, parent=None):
        super().__init__(parent)
        index = project.index(asset)
        self.project, self.asset = project, asset
        self.timeline, self.start, self.stop = index.timeline, start, stop
        self.timeline.check(start, stop)
        self.width_px = index.meta["width"]
        self.height_px = index.meta["height"]
        self.sar = Fraction(index.meta["sar"])
        self.reader = Reader(project.path(asset), index)
        self._renderer = None
        self._plate_key = self._plate_rgb = None
        self.motion = None
        m = motion or Motion("move", {}, {})
        self.observed, self.target, self.methods = dict(m.observed), dict(m.target), dict(m.methods)
        self.projection = m.projection
        self.pending: dict[int, tuple[Box, float, str]] = {}
        self.polygon = list(m.polygon or ())
        self.occluder = m.occluder
        self._undo = []
        self.i = start
        self._preview = "original"
        self._elapsed = QElapsedTimer()
        self._play = QTimer(self, singleShot=True, timerType=Qt.PreciseTimer)
        self._play.timeout.connect(self._advance)
        self._track = QTimer(self)
        self._track.timeout.connect(self._track_step)
        self.setWindowTitle("물체 경로 편집 · VisualReflex Studio")
        self.setObjectName("motionEditor")
        fit_window(self, 1220, 776)
        context_help(self, lambda: "MOTION.md#조금-흔들린-빈-배경-맞추기" if self.tabs.currentIndex() == 2
                     else "MOTION.md", self._stop_play, self._stop_tracking)
        self.setSizeGripEnabled(True)
        self.setStyleSheet("""
            QDialog#motionEditor { background: #151619; }
            QFrame#motionPanel { background: #1b1c20; border-left: 1px solid #303238; }
            #motionEditor QTabBar::tab { background: #1b1c20; color: #b5bac4;
                padding: 10px 5px; border-bottom: 2px solid #383b41; }
            #motionEditor QTabBar::tab:selected { color: #fff; border-bottom-color: #ff9259; }
        """)
        body = QVBoxLayout(self)
        body.setContentsMargins(16, 12, 16, 12)
        heading = QLabel("물체 경로 편집")
        heading.setStyleSheet("font-size: 18px; font-weight: 650; color: #f8f8fa;")
        name = QLabel()
        name.setTextFormat(Qt.PlainText)
        name.setText(project.asset(asset)["name"])
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        name.setToolTip(name.text())
        tag = QLabel("2D 합성  ·  실제 접촉 미상")
        tag.setStyleSheet("color: #ffa77d")
        line = _row(heading, name, tag)
        line.setSpacing(18)
        line.setStretch(1, 1)
        body.addLayout(line)
        middle = QHBoxLayout()
        body.addLayout(middle, 1)
        middle.addLayout(self._viewer(), 1)
        middle.addWidget(self._panel(m))
        self.message = _note("")
        self.message.setTextFormat(Qt.PlainText)
        self.message.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.mode = _combo([("물체 이동", "move"), ("원위치 재합성", "restore"),
                            ("배경만 복원", "remove")], m.mode)
        self.mode.setAccessibleName("결과 방식")
        self.preview_result = _button("결과 확인", self._show_result)
        self.check_button = button("구간 점검", self._check_clip,
                                   tip="모든 장을 렌더링해 처음 실패한 프레임으로 이동합니다.")
        self.apply_button = button("설정 적용", self.accept, primary=True)
        footer = _row(self.message, QLabel("결과"), self.mode, self.preview_result,
                      self.check_button, _button("취소", self.reject), self.apply_button)
        footer.setStretch(0, 1)
        body.addLayout(footer)
        self._tab_changed(0)

    def _viewer(self):
        layout = QVBoxLayout()
        self.views = {}
        self.view_group = QButtonGroup(self)
        top = QHBoxLayout()
        top.setSpacing(4)
        for key, label in (("original", "원본"), ("restore", "원위치"),
                           ("remove", "제거만"), ("move", "이동")):
            toggle = _button(label, lambda checked=False, v=key: self._choose(v), toggle=True)
            self.views[key] = toggle
            self.view_group.addButton(toggle)
            top.addWidget(toggle)
        top.addStretch()
        self.overlay = _button("경로", self._refresh, toggle=True)
        self.overlay.setChecked(True)
        self.mask = _button("마스크", self._refresh, toggle=True)
        self.mask.setToolTip("원본에서는 윤곽과 보호 영역, 빈 배경에서는 지운 곳에 복사할 범위를 표시합니다.")
        top.addWidget(self.overlay)
        top.addWidget(self.mask)
        self.view = FrameView()
        self.view.set_aspect(float(self.sar))
        self.view.boxDrawn.connect(self._drawn)
        self.view.pointPicked.connect(self._add_point)
        self.view.setMinimumSize(285, 180)
        self.view.setToolTip("휠로 확대하고 가운데 버튼으로 화면을 이동합니다.")
        top.addWidget(button("", lambda: self.view.set_zoom(0), graphic="focus", tip="화면 맞춤"))
        layout.addLayout(top)
        layout.addWidget(self.view, 1)
        self.readout = _note("")
        layout.addWidget(self.readout)
        self.rail = _KeyRail(self)
        self.rail.valueChanged.connect(self._seek)
        layout.addWidget(self.rail)
        self.frame_no = _spin(self.start + 1, self.stop, self.i + 1)
        self.frame_no.setAccessibleName("원본 프레임 번호")
        self.frame_no.valueChanged.connect(lambda n: self._seek(n - 1))
        self.time_label = QLabel()
        self.time_label.setStyleSheet("font-family: monospace; color: #ffaf80;")
        self.play_button = button("", self._toggle_play, name="play", tip="재생 또는 정지 (Space)")
        self.play_button.setFixedSize(40, 40)
        self.play_button.setEnabled(self.stop - self.start > 1)
        self.play_button.setIcon(icon("play", "#16171a", 22))
        layout.addLayout(_row(self.frame_no, self.time_label, None,
                              button("", lambda: self._seek(self.start), graphic="back", tip="구간 처음"),
                              button("", lambda: self._seek(self.i - 1), graphic="prev", tip="한 장 전 (←)"),
                              self.play_button,
                              button("", lambda: self._seek(self.i + 1), graphic="next", tip="한 장 뒤 (→)"),
                              button("", lambda: self._seek(self.stop - 1), graphic="forth", tip="구간 끝")))
        return layout

    def _panel(self, m):
        panel = QFrame()
        panel.setObjectName("motionPanel")
        panel.setMinimumWidth(322)
        panel.setMaximumWidth(396)
        side = QVBoxLayout(panel)
        side.setContentsMargins(12, 0, 6, 8)
        self.tabs = QTabBar()
        for label in ("원본 관측", "목표 경로", "분리·복원"):
            self.tabs.addTab(label)
        self.tabs.setExpanding(True)
        self.tabs.currentChanged.connect(self._tab_changed)
        side.addWidget(self.tabs)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(312)
        content = QWidget()
        content.setStyleSheet("QWidget#motionContent { background:#1b1c20; }")
        content.setObjectName("motionContent")
        scroll.setWidget(content)
        side.addWidget(scroll, 1)
        stack = QVBoxLayout(content)
        stack.setContentsMargins(2, 7, 6, 0)
        stack.setSpacing(10)
        self.hint = _note("")
        stack.addWidget(self.hint)
        self.key_panel = QWidget()
        k = QVBoxLayout(self.key_panel)
        k.setContentsMargins(0, 0, 0, 0)
        self.fields = []
        numbers = QGridLayout()
        for n, label in enumerate(("X", "Y", "너비", "높이")):
            editor = _spin(-1e6 if n < 2 else .01, 1e6, 0 if n < 2 else 1, decimals=2)
            editor.setAccessibleName("키프레임 " + label)
            editor.valueChanged.connect(self._numeric_key)
            numbers.addWidget(QLabel(label), n // 2, n % 2 * 2)
            numbers.addWidget(editor, n // 2, n % 2 * 2 + 1)
            self.fields.append(editor)
        k.addLayout(numbers)
        self.put_button = _button("현재 키 추가", self._numeric_key)
        self.delete_button = _button("키 삭제", self._delete)
        self.undo_button = _button("실행 취소", self._revert)
        self.undo_button.setToolTip("마지막 키프레임 또는 경로 편집을 되돌립니다.")
        k.addLayout(_row(self.put_button, self.delete_button, self.undo_button))
        stack.addWidget(self.key_panel)

        self.tracking_tools = QWidget()
        track = QVBoxLayout(self.tracking_tools)
        track.setContentsMargins(0, 0, 0, 0)
        self.next_proposal = _button("다음 장 제안", self._one)
        self.tracker = _combo([("모양·크기 맞춤", "template"), ("선명한 색 중심 · 크기 유지", "color")], "template")
        self.tracker.setAccessibleName("추적 방법")
        self.tracker.setToolTip("색 중심은 박스 가운데의 채도가 높고 비슷한 색 물체가 드문 경우에 사용하세요.")
        track.addLayout(_row(QLabel("추적"), self.tracker))
        self.track_button = _button("끝까지 추적", self._start_tracking)
        self.threshold = _spin(.01, 1, .5, decimals=2, step=.05)
        self.threshold.setToolTip("이 점수 미만이면 구간 추적을 멈춥니다. 성공 확률은 아닙니다.")
        self.threshold.setAccessibleName("추적 중지 기준")
        track.addLayout(_row(self.next_proposal, self.track_button))
        track.addLayout(_row(QLabel("추적 중지 기준"), self.threshold, None))
        self.proposal_label = _note("")
        track.addWidget(self.proposal_label)
        self.use_one = _button("현재 반영", lambda: self._adopt(False))
        self.use_all = _button("모두 반영", lambda: self._adopt(True))
        self.discard = _button("제안 지우기", self._discard)
        track.addLayout(_row(self.use_one, self.use_all, self.discard))
        self.copy_boxes = _button("승인한 주석에서 박스 복사…", self._copy_boxes)
        self.copy_boxes.setToolTip("선택 구간의 모든 장에 ‘보임’ 박스가 있는 주석만 사용합니다. 원래 라벨은 그대로 둡니다.")
        track.addWidget(self.copy_boxes)
        stack.addWidget(self.tracking_tools)
        self.path_tools = QWidget()
        path = QVBoxLayout(self.path_tools)
        path.setContentsMargins(0, 0, 0, 0)
        self.preset = _combo(PRESETS, "copy")
        self.preset.setAccessibleName("목표 경로 예시")
        self.generate = _button("경로 만들기", self._generate)
        self.generate.setToolTip("현재 목표 키를 선택한 경로로 교체합니다. 실행 취소로 되돌릴 수 있습니다.")
        path.addLayout(_row(self.preset, self.generate))
        self.project_path = _button("가상 3D 경로 투영…", self._project_path)
        path.addWidget(self.project_path)
        self.tempo = QLineEdit(m.tempo)
        self.tempo.setAccessibleName("물체 배속")
        self.tempo.setMaximumWidth(108)
        self.tempo.editingFinished.connect(self._refresh)
        path.addLayout(_row(QLabel("물체 배속"), self.tempo, QLabel("배"), None))
        path.addWidget(_note("여기서는 배경 구간을 유지합니다. 빠르면 뒤에 배경만 남고 느리면 경로 끝이 잘릴 수 있습니다. "
                             "배경과 경로를 함께 바꾸려면 설정 적용 후 Ctrl+M에서 배속 범위를 선택하세요."))
        stack.addWidget(self.path_tools)
        self.key_list = QTableWidget(0, 3)
        self.key_list.setAccessibleName("키프레임 목록")
        self.key_list.setHorizontalHeaderLabels(["프레임", "중심 (px)", "출처"])
        self.key_list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.key_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.key_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.key_list.setShowGrid(False)
        self.key_list.verticalHeader().hide()
        header = self.key_list.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        self.key_list.setMinimumHeight(130)
        self.key_list.currentCellChanged.connect(self._jump_row)
        stack.addWidget(self.key_list, 1)
        self.mask_tools = self._mask_controls(m)
        stack.addWidget(self.mask_tools)
        return panel

    def _mask_controls(self, m):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        choices = [("주변 픽셀로 복원", None), ("이 영상의 빈 장면", self.asset)]
        choices.extend((row["name"], row["id"]) for row in self.project.assets(archived=True)
                       if row["id"] != self.asset and (not row["archived"]
                                                     or m.plate and row["id"] == m.plate[0]))
        self.plate_asset = _combo(choices, m.plate[0] if m.plate else None)
        self.plate_asset.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.plate_asset.setMinimumContentsLength(10)
        self.plate_asset.setAccessibleName("빈 배경 영상")
        self.plate_frame = _spin(1, 2**31 - 1, m.plate[1] + 1 if m.plate else 1)
        self.plate_frame.setAccessibleName("빈 배경 프레임 번호")
        self.plate_view = _button("배경 보기", lambda: self._choose("plate"), toggle=True)
        self.view_group.addButton(self.plate_view)
        self.views["plate"] = self.plate_view
        layout.addWidget(QLabel("빈 배경"))
        layout.addWidget(self.plate_asset)
        layout.addLayout(_row(QLabel("프레임"), self.plate_frame, self.plate_view))
        radius = m.alignment.radius if m.alignment else min(32, max(4, min(self.width_px, self.height_px)//4))
        self.align_radius = _spin(4, 64, radius)
        self.align_radius.setPrefix("±")
        self.align_radius.setSuffix(" px")
        self.align_radius.setAccessibleName("빈 배경 정렬 탐색 범위")
        self.align_plate = _button("위치 맞추기", self._align_plate)
        self.align_plate.setToolTip("장마다 물체 주변 무늬를 비교해 빈 배경의 작은 흔들림을 보정합니다.")
        self.reset_fit = _button("해제", self._clear_fit)
        self.reset_fit.setAccessibleName("빈 배경 위치 맞춤 해제")
        self.fit_note = _note("")
        layout.addLayout(_row(self.align_radius, self.align_plate, self.reset_fit))
        layout.addWidget(self.fit_note)
        self.veto_plate = _button("이 장 보간", self._toggle_plate)
        self.veto_plate.setToolTip("맞춘 배경에 다른 물체가 보이면 이 장의 복사를 끕니다. 다시 누르면 원래 이동값을 복원합니다.")
        self.next_gap = _button("다음 보간 장", self._next_gap)
        self.next_gap.setToolTip("직접 제외했거나 자동 정렬을 보류한 다음 장을 확인합니다.")
        layout.addLayout(_row(self.veto_plate, self.next_gap))
        self.difference = _spin(-1, 254, m.difference if m.difference is not None else -1)
        self.difference.setSpecialValueText("사용 안 함")
        self.difference.setToolTip("빈 배경과 RGB 차이가 이 값 이하인 부분을 새 공에서 제외합니다.")
        self.shape = _combo([("타원", "ellipse"), ("사각형", "rect"), ("다각형", "polygon")],
                            "rect" if m.shape == "rectangle" else m.shape)
        self._feather = m.feather
        self.feather = _spin(0, max(1000, m.feather), m.feather, decimals=4, step=.25)
        if self.feather.value() != m.feather:
            self.feather.setToolTip(f"초기 정밀도 유지 · {m.feather} px. 직접 수정하면 새 값으로 저장합니다.")
        self.feather.valueChanged.connect(self._edit_feather)
        self.padding = _spin(0, max(self.width_px, self.height_px), m.padding)
        self.feather.setSuffix(" px")
        self.padding.setSuffix(" px")
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for label, field in (("차분 기준", self.difference), ("모양", self.shape),
                             ("경계 너비", self.feather), ("제거 여백", self.padding)):
            form.addRow(label, field)
        layout.addLayout(form)
        self.vertices = QWidget()
        poly = QVBoxLayout(self.vertices)
        poly.setContentsMargins(0, 0, 0, 0)
        self.poly_text = _note("")
        poly.addWidget(self.poly_text)
        poly.addLayout(_row(_button("끝점 삭제", self._pop_point),
                             _button("모두 삭제", self._clear_points)))
        layout.addWidget(self.vertices)
        self.protect = _button("보호 영역 그리기", self._protect_mode, toggle=True)
        self.clear_protection = _button("해제", self._clear_protection)
        layout.addLayout(_row(self.protect, self.clear_protection))
        self.protected = _note("")
        layout.addWidget(self.protected)
        layout.addWidget(_note("주황은 원본 윤곽, 보라는 제거 여백, 파랑은 고정 보호 영역입니다. 움직이는 가림은 구간을 나눠 확인하세요."))
        layout.addStretch()
        self.plate_asset.currentIndexChanged.connect(self._plate_changed)
        self.plate_frame.valueChanged.connect(self._refresh)
        self.align_radius.valueChanged.connect(self._refresh)
        self.shape.currentIndexChanged.connect(self._shape_changed)
        for field in (self.feather, self.padding, self.difference):
            field.valueChanged.connect(self._refresh)
        if m.plate and (self.plate_asset.currentData() is None
                        or not 0 <= m.plate[1] < self.project.asset(m.plate[0])["frames"]):
            raise ValueError("저장된 빈 배경의 영상과 프레임 번호를 확인하세요.")
        self._plate_changed(initial=True)
        self._set_fit(m.alignment)
        return panel

    def _fit_settings(self):
        return self._plate(), self.align_radius.value(), self.occluder, self.padding.value()

    def _set_fit(self, fit, *, changed=False):
        if not changed:
            self._omitted = fit.omitted if fit else ()
        self.alignment = fit
        self.fit_signature = self._fit_settings()
        self.fit_boxes = self.observed.copy() if fit else None
        self.fit_skips = fit.rejected if fit else 0
        self.next_gap.setEnabled(bool(self.fit_skips))
        self.reset_fit.setEnabled(bool(fit or self._omitted and self._plate()))
        self.fit_note.setText("설정이 바뀌어 위치 맞춤을 해제했습니다." if changed else
                              "배경이 흔들렸다면 물체 주변의 무늬로 맞춰 보세요.")

    def _toggle_plate(self):
        self._stop_play()
        if not self.alignment or self._review_required():
            return
        if self.difference.value() >= 0:
            if QMessageBox.question(self, "배경 복사 제외",
                    "현재 장을 주변 보간으로 바꾸면 구간 전체의 차분 분리가 꺼집니다. 진행할까요?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            with QSignalBlocker(self.difference):
                self.difference.setValue(-1)
        self._set_fit(self.alignment.toggle(self.i))
        self._choose("remove")

    def _next_gap(self):
        fit = self.alignment
        if fit and self.fit_skips:
            for offset in range(1, len(fit.steps) + 1):
                i = self.start + (self.i - self.start + offset) % len(fit.steps)
                if fit.at(i) is None:
                    self._seek(i)
                    return

    def _clear_fit(self):
        self._stop_play()
        if self._omitted and QMessageBox.question(
                self, "배경 위치 맞춤 해제",
                f"직접 제외한 {len(self._omitted)}장의 기록도 지우고 고정 배경을 복사할까요?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self._set_fit(None)
        self._refresh()

    def _align_plate(self):
        self._stop_play()
        if self._review_required() or not self._plate():
            return
        clip = self._draft("remove", matching=True)
        project, asset, start, stop = self.project, self.asset, self.start, self.stop
        radius = self.align_radius.value()
        fit = run_job(self, "빈 배경 위치 맞추기", lambda progress: register_plate(
            project, asset, clip, start, stop, radius, progress))
        if not fit:
            return
        if self._omitted:
            fit = replace(fit, omitted=self._omitted)
        if fit.rejected > len(fit.omitted):
            failures = Counter(s for s in fit.steps if isinstance(s, str))
            counts = "  ·  ".join(f"{REASONS[k]} {n}장" for k, n in failures.items())
            if fit.omitted:
                counts += f"\n직접 제외 {len(fit.omitted)}장도 유지합니다. 자동 보류와 겹칠 수 있습니다."
            extra = " 차분 분리는 구간 전체에서 꺼집니다." if self.difference.value() >= 0 else ""
            box = QMessageBox(QMessageBox.Question, "일부 장의 빈 배경을 맞출 수 없습니다.",
                              f"원본 {len(fit.steps)}장 중 {fit.rejected}장은 정렬을 보류합니다.\n"
                              "복원에는 주변 픽셀을 쓰고 물체 분리에는 빈 배경을 쓰지 않습니다.\n"
                              f"{counts}\n\n장마다 복원 방식이 달라져 깜박일 수 있습니다.{extra}", parent=self)
            apply = box.addButton("보간과 함께 적용", QMessageBox.AcceptRole)
            box.setDefaultButton(box.addButton("취소", QMessageBox.RejectRole))
            box.exec()
            if box.clickedButton() != apply:
                return
            with QSignalBlocker(self.difference):
                self.difference.setValue(-1)
        self._set_fit(fit)
        self._choose("remove")
        self._tell("정렬을 적용했습니다. 제거만·원위치로 경계와 깜박임을 점검하세요.")

    def _plate_changed(self, *args, initial=False):
        asset = self.plate_asset.currentData()
        if not initial and not self.alignment:
            self.reset_fit.setEnabled(bool(asset and self._omitted))
        self.plate_frame.setEnabled(asset is not None)
        self.plate_view.setEnabled(asset is not None)
        for w in (self.align_radius, self.align_plate, self.fit_note):
            w.setEnabled(asset is not None)
        if asset is not None:
            with QSignalBlocker(self.plate_frame):
                self.plate_frame.setMaximum(self.project.asset(asset)["frames"])
                if not initial:
                    self.plate_frame.setValue(1)
        if not initial:
            if not asset and self._preview == "plate":
                self._choose("original")
            else:
                self._refresh()

    def _plate(self):
        a = self.plate_asset.currentData()
        return (a, self.plate_frame.value() - 1) if a else None

    def _background(self):
        plate = self._plate()
        if plate is None:
            return None
        if plate != self._plate_key:
            asset, frame = plate
            index = self.project.index(asset)
            meta = index.meta
            if (meta["width"], meta["height"], Fraction(meta["sar"])) != (
                    self.width_px, self.height_px, self.sar):
                raise ValueError("빈 배경과 원본의 표시 크기·픽셀 종횡비가 다릅니다.")
            with Reader(self.project.path(asset), index) as reader:
                self._plate_rgb = reader.frame(frame)
            self._plate_key = plate
        return self._plate_rgb

    def _seek(self, i):
        self._stop_play()
        self._set_position(max(self.start, min(i, self.stop - 1)))

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.NoModifier:
            if event.key() == Qt.Key_Space:
                self._toggle_play()
                return
            if event.key() in (Qt.Key_Left, Qt.Key_Right):
                self._seek(self.i + (1 if event.key() == Qt.Key_Right else -1))
                return
        super().keyPressEvent(event)

    def _set_position(self, i):
        if i != self.i:
            # _refresh restores the tool after cancelling a drag on the old image.
            self.view.set_mode("pan")
        self.i = i
        with QSignalBlocker(self.frame_no), QSignalBlocker(self.rail):
            self.frame_no.setValue(i + 1)
            self.rail.setValue(i)
        self._refresh()

    def _toggle_play(self):
        if self._elapsed.isValid():
            self._stop_play()
        elif not self._track.isActive() and self.stop - self.start > 1:
            if self.i == self.stop - 1:
                self._set_position(self.start)
            self.play_button.setIcon(icon("pause", "#16171a", 22))
            self._origin = self.timeline.times[self.i]
            self._elapsed.start()
            self._schedule()

    def _schedule(self):
        due = round(1000 * (self.timeline.boundary(self.i + 1) - self._origin))
        self._play.start(max(1, min(2**31 - 1, due - self._elapsed.elapsed())))

    def _advance(self):
        if self.i >= self.stop - 1:
            self._stop_play()
            return
        self._set_position(self.i + 1)
        if self._elapsed.isValid():
            self._schedule()

    def _stop_play(self):
        self._play.stop()
        if self._elapsed.isValid():
            self._elapsed.invalidate()
            self.play_button.setIcon(icon("play", "#16171a", 22))

    def _tab_changed(self, tab):
        self._stop_tracking()
        self.view.set_mode("pan")
        self.key_panel.setVisible(tab != 2)
        self.key_list.setVisible(tab != 2)
        self.tracking_tools.setVisible(tab == 0)
        self.path_tools.setVisible(tab == 1)
        self.mask_tools.setVisible(tab == 2)
        self.mask.setChecked(tab == 2)
        self.protect.setChecked(False)
        self.hint.setText((
            "공 둘레를 드래그하세요. 구간의 첫 장과 끝 장에 관측 키가 필요합니다.",
            "목표 박스를 그리거나 예시 경로를 만든 뒤 중간 키를 수정하세요.",
            "같은 구도의 빈 장면을 고르거나 주변 픽셀로 원래 물체를 지웁니다.",
        )[tab])
        self._rebuild()
        self._choose("original")

    def _choose(self, mode):
        self._stop_play()
        if self._preview != mode:
            self.overlay.setChecked(mode == "original")
            if mode == "plate":
                self.mask.setChecked(False)
            elif self._preview == "plate":
                self.mask.setChecked(self.tabs.currentIndex() == 2)
        self._preview = mode
        self.views[mode].setChecked(True)
        self._refresh()

    def _show_result(self):
        self.overlay.setChecked(False)
        self._choose(self.mode.currentData())

    def _check_clip(self):
        self._stop_play()
        if self._review_required():
            return
        try:
            m = self._draft(self.mode.currentData())
        except ValueError as exc:
            self._tell(str(exc), True)
            return
        start, stop, project, asset = self.start, self.stop, self.project, self.asset
        geometry = Look().resolve(self.width_px, self.height_px)

        def inspect(progress):
            i = start
            in_view = m.mode == "remove"
            try:
                with MotionRenderer(project, asset, m, start, stop) as renderer:
                    for i in range(start, stop):
                        progress("프레임 렌더링", i - start, stop - start)
                        renderer.frame(i)
                        if not in_view:
                            in_view = target_in_view(renderer, i, geometry)
            except _ERRORS as error:
                return i, str(error)
            if not in_view:
                return None, "공이 전 구간에서 보이지 않을 수 있습니다. 목표 경로와 보호 영역을 확인하세요."
            return None, ""

        checked = run_job(self, "물체 편집 구간 점검", inspect)
        if checked is None:
            self._tell("구간 점검을 마치지 못했습니다.", True)
        elif checked[0] is not None:
            i, reason = checked
            self._choose("original")
            self._seek(i)
            self._tell(f"{i + 1}번째 장 · {reason}", True)
        else:
            self._show_result()
            self._tell(checked[1] or f"{stop - start}장 렌더링 성공. 잔상과 경계를 눈으로 확인하세요.",
                       bool(checked[1]))

    def _box(self, keys):
        path = self._obs_track if keys is self.observed else self._target_track
        if path and path.order[0] <= self.i <= path.order[-1]:
            return path[self.i]
        return None

    def _keys(self):
        return self.target if self.tabs.currentIndex() == 1 else self.observed

    def _edit_feather(self, value):
        self._feather = value
        self.feather.setToolTip("")

    def _draft(self, mode, *, preview=False, matching=False):
        plate = self._plate()
        if plate and self._omitted and not self.alignment and not matching:
            raise ValueError(_REFIT)
        shape = self.shape.currentData()
        observed, target, methods = (self._preview_keys if preview else
                                     (dict(self.observed), dict(self.target), dict(self.methods)))
        return Motion(
            mode, observed, target, plate=plate,
            shape=shape, feather=self._feather, padding=self.padding.value(),
            difference=self.difference.value() if plate and self.difference.value() >= 0 else None,
            tempo=self.tempo.text().strip() if mode == "move" else "1",
            polygon=tuple(self.polygon) if shape == "polygon" else None,
            occluder=self.occluder, methods=methods, alignment=self.alignment,
            projection=self.projection if mode == "move" else None,
        )

    def _render(self, m):
        if not self._renderer or m != self._renderer.motion:
            if self._renderer:
                self._renderer.close()
                self._renderer = None
            self._renderer = MotionRenderer(self.project, self.asset, m, self.start, self.stop)
        return self._renderer.frame(self.i)

    def _tell(self, text, error=False):
        self.message.setText(text)
        self.message.setToolTip(text)
        self.message.setStyleSheet("color: #ffad8b;" if error else "color: #bec1c9;")

    def _refresh(self):
        if self.alignment and self.fit_signature != self._fit_settings():
            self._set_fit(None, changed=True)
        needs_fit = bool(self._plate() and self._omitted and not self.alignment)
        self.difference.setEnabled(bool(self._plate()) and not self.fit_skips and not needs_fit)
        step = self.alignment.step(self.i) if self.alignment else None
        self.veto_plate.setEnabled(isinstance(step, tuple) or step == "manual")
        self.veto_plate.setText("이 장 맞춤 복원" if step == "manual" else "이 장 보간")
        if needs_fit:
            self.fit_note.setText(_REFIT)
        elif self.alignment:
            status = (f"주변 보간 · {REASONS[step]}" if isinstance(step, str)
                      else f"배경에서 X {step[0]:+d}, Y {step[1]:+d} px")
            self.fit_note.setText(f"{self.i+1}장  ·  {status}\n"
                                  f"원본 맞춤 {len(self.alignment.steps)-self.fit_skips}장  ·  정렬 보류 {self.fit_skips}장")
        observed = self.pending[self.i][0] if self.i in self.pending else self._box(self.observed)
        target = self._box(self.target)
        on_path = self.tabs.currentIndex() == 1
        in_mask = self.tabs.currentIndex() == 2
        current = target if on_path else observed
        self._update_fields(current or observed)
        self.time_label.setText(clock(self.timeline.times[self.i]))
        self.vertices.setVisible(self.shape.currentData() == "polygon")
        self.poly_text.setText(f"원본 박스 안을 클릭해 둘레를 잇습니다. 점 {len(self.polygon)}개")
        self.protected.setText("보호 영역 없음" if self.occluder is None
                               else "보호 영역   X %d   Y %d   ·   %d × %d px" % self.occluder)
        self.clear_protection.setEnabled(self.occluder is not None)
        self.rail.update()
        mode = self._preview
        self.key_panel.setEnabled(mode == "original")
        self.tracking_tools.setEnabled(mode == "original")
        self.mask.setEnabled(mode in {"original", "plate"})
        self.overlay.setEnabled(mode != "plate")
        self._tell(f"편집 구간   {self.start + 1} – {self.stop}   ·   {self.stop - self.start}장")
        tool = "pan"
        if mode == "original":
            if not in_mask or self.protect.isChecked():
                tool = "box"
            elif self.shape.currentData() == "polygon":
                tool = "point"
        self.view.set_mode(tool)
        try:
            desc = ""
            if mode == "plate":
                rgb = self._background()
                desc = f"빈 배경  ·  {self.plate_frame.value()}번째 프레임"
                if needs_fit:
                    desc += "  ·  위치 맞춤을 다시 적용하세요."
                elif not observed:
                    desc += "  ·  관측 박스가 없는 장"
                elif self.alignment and self.alignment.at(self.i) is None:
                    desc += "  ·  주변 보간으로 복원하는 장입니다."
                elif self.mask.isChecked():
                    shift = self.alignment.at(self.i) if self.alignment else (0, 0)
                    area = plate_selection(rgb.shape[:2], observed, shape=self.shape.currentData(),
                                           polygon=self.polygon, padding=self.padding.value(),
                                           protection=self.occluder, shift=shift)
                    # Outline the actual sampled area without obscuring its contents.
                    edge = cv2.dilate(area, None, iterations=2) != area
                    rgb = rgb.copy()
                    rgb[edge] = (99, 236, 225)
                    desc += f"  ·  {self.i+1}장 복원에 쓸 {int(area.sum()):,} px"
                else:
                    desc += "  ·  마스크를 켜서 복사할 범위를 확인하세요."
            elif mode == "original":
                rgb = self.reader.frame(self.i)
                if self.mask.isChecked():
                    rgb = self._tint(rgb, observed)
                if self.i in self.pending:
                    desc = f"검수 대기  ·  제안 점수 {self.pending[self.i][1]:.2f}"
                elif current:
                    cx, cy = current.center
                    label = "직접 지정" if self.i in self._keys() else "시간 보간"
                    if not on_path and self.methods.get(self.i) in {"suggested", "suggested_color"}:
                        label = "추적 제안 반영"
                    elif not on_path and str(self.methods.get(self.i)).startswith("label:"):
                        label = "주석에서 복사"
                    desc = f"{label}   ·   중심 {cx:.2f}, {cy:.2f}   ·   {current.w:.2f} × {current.h:.2f} px"
                else:
                    desc = "이 프레임에 목표 박스를 그리세요." if on_path else "이 프레임에서 원본 물체를 지정하세요."
            else:
                m = self._draft(mode, preview=True)
                rgb = self._render(m)
                source, observed, target = self._renderer.prepared.indices(self.i)
                desc = f"배경 프레임 {self.i + 1}   ·   "
                desc += f"물체 프레임 {source + 1}" if source is not None else "물체 없음"
                if mode == "move" and source is None:
                    desc += "   ·   물체 시각이 구간을 지났습니다."
                desc += "   ·   키 수정은 원본에서"
            self.readout.setText(desc)
            self.view.set_frame(rgb)
            if self.overlay.isChecked() and mode != "plate":
                path = self._target_track if on_path or mode == "move" else self._obs_track
                if path not in self._trails:
                    self._trails[path] = tuple(path[i].center for i in path.order if self.start <= i < self.stop)
                self.view.set_overlay(observed, target, self._trails[path])
            else:
                self.view.set_overlay()
        except _ERRORS as error:
            self._stop_play()
            self.view.set_frame(None)
            self.readout.setText("미리보기를 만들 수 없습니다. 원본에서 설정을 확인하세요.")
            self._tell(str(error), True)

    def _tint(self, rgb, observed):
        rgb = rgb.copy()
        shape = self.shape.currentData()
        if observed:
            if shape != "polygon" or len(self.polygon) >= 3:
                alpha = object_mask(rgb.shape[:2], observed, shape=shape, polygon=self.polygon,
                                    feather=self._feather)
                inside = alpha > 0
                mix = alpha[inside, None] * .48
                rgb[inside] = rgb[inside] * (1 - mix) + np.array([255, 146, 89]) * mix
                if self.padding.value():
                    expanded = cv2.dilate(inside.astype(np.uint8), None, iterations=self.padding.value())
                    margin = (expanded != 0) & ~inside
                    rgb[margin] = rgb[margin] * .7 + np.array([176, 132, 252]) * .3
                    if expanded.all():
                        self._tell("제거 범위가 화면 전체입니다. 빈 배경을 쓰면 배경 움직임이 사라집니다.", True)
            if shape == "polygon" and self.polygon:
                pts = np.array([(round(observed.x + x * observed.w - .5),
                                 round(observed.y + y * observed.h - .5)) for x, y in self.polygon],
                               np.int32)
                cv2.polylines(rgb, [pts], len(pts) >= 3, (255, 220, 160), 1)
                for point in pts:
                    cv2.circle(rgb, tuple(point), 1, (255, 146, 89), -1)
        if self.occluder:
            x, y, w, h = self.occluder
            patch = rgb[y:y+h, x:x+w]
            patch[:] = patch * .55 + np.array([112, 173, 255]) * .45
        return rgb

    def _update_fields(self, box):
        keys = self._keys()
        if box:
            for field, value in zip(self.fields, (box.x, box.y, box.w, box.h)):
                with QSignalBlocker(field):
                    field.setValue(value)
        self.undo_button.setEnabled(bool(self._undo))
        self.put_button.setText("키 갱신" if self.i in keys else "현재 키 추가")
        self.delete_button.setEnabled(self.i in keys)
        self.use_one.setEnabled(self.i in self.pending)
        self.use_all.setEnabled(bool(self.pending))
        self.discard.setEnabled(bool(self.pending))
        self.proposal_label.setText(f"검수 대기 {len(self.pending)}장   ·   흰 원은 제안입니다.")
        with QSignalBlocker(self.key_list):
            if self.i in self._rows:
                self.key_list.selectRow(self._rows[self.i])
            else:
                self.key_list.setCurrentCell(-1, -1)

    def _rebuild(self):
        if self.alignment and self.fit_boxes != self.observed:
            self._set_fit(None, changed=True)
        # All edits, including undo, importing labels and adopting suggestions,
        # pass here. Keep playback lookups tied to precisely this key revision.
        self.rail.invalidate()
        self._obs_track = BoxTrack(self.observed, self.timeline.times) if self.observed else None
        self._target_track = BoxTrack(self.target, self.timeline.times) if self.target else None
        self._trails = {None: ()}
        self._preview_keys = dict(self.observed), dict(self.target), dict(self.methods)
        if self._renderer:
            self._renderer.close()
            self._renderer = None
        on_path = self.tabs.currentIndex() == 1
        self.project_path.setText("가상 3D 투영 가정 수정…" if self.projection else "가상 3D 경로 투영…")
        keys = self._keys()
        pending = {} if on_path else self.pending
        indices = sorted(i for i in keys.keys() | pending.keys() if self.start <= i < self.stop)
        self._rows = {i: row for row, i in enumerate(indices)}
        with QSignalBlocker(self.key_list):
            self.key_list.setRowCount(len(indices))
            for row, i in enumerate(indices):
                b = pending[i][0] if i in pending else keys[i]
                name = {"suggested": "모양 추적", "suggested_color": "색 추적"}
                kind = "목표" if on_path else name.get(self.methods.get(i), "수동")
                if not on_path and str(self.methods.get(i)).startswith("label:"):
                    kind = "주석 복사"
                if self.projection and on_path:
                    kind = "가상 투영"
                if i in pending:
                    kind = f"제안 {pending[i][1]:.2f}"
                for col, text in enumerate((str(i + 1), "%.1f, %.1f" % b.center, kind)):
                    cell = QTableWidgetItem(text)
                    cell.setData(Qt.UserRole, i)
                    if col == 2 and kind == "주석 복사":
                        cell.setToolTip(self.methods[i])
                    if col == 0:
                        cell.setForeground(QColor(_CYAN if on_path else ACCENT))
                    self.key_list.setItem(row, col, cell)

    def _jump_row(self, row, column, *args):
        if row >= 0 and (item := self.key_list.item(row, column)):
            self._seek(item.data(Qt.UserRole))

    def _save_state(self):
        self._undo.append((dict(self.observed), dict(self.target), dict(self.methods),
                           dict(self.pending), self.projection))
        del self._undo[:-16]

    def _revert(self):
        if self._undo:
            self.observed, self.target, self.methods, self.pending, self.projection = self._undo.pop()
            self._changed()

    def _changed(self):
        self._stop_tracking()
        self._rebuild()
        self._choose("original")

    def _drawn(self, box):
        if self.tabs.currentIndex() == 2:
            if self.protect.isChecked():
                x, y = max(0, floor(box.x)), max(0, floor(box.y))
                w = min(self.width_px, ceil(box.x + box.w)) - x
                h = min(self.height_px, ceil(box.y + box.h)) - y
                if w > 0 and h > 0:
                    self.occluder = (x, y, w, h)
                self.protect.setChecked(False)
                self._choose("original")
            return
        self._save_state()
        self._keys()[self.i] = box
        if self.tabs.currentIndex() == 0:
            self.methods[self.i] = "manual"
            # Old forward predictions depend on the edited anchor.
            self.pending = {k: p for k, p in self.pending.items() if k < self.i}
        else:
            self.projection = None
        self._changed()

    def _numeric_key(self, *args):
        self._drawn(Box(*(s.value() for s in self.fields)))

    def _delete(self):
        if self.i in self._keys():
            self._save_state()
            del self._keys()[self.i]
            if self.tabs.currentIndex() == 0:
                self.methods.pop(self.i, None)
                self.pending.clear()
            else:
                self.projection = None
            self._changed()

    def _shape_changed(self):
        self.protect.setChecked(False)
        self.mask.setChecked(True)
        self._choose("original")

    def _add_point(self, x, y):
        b = self._box(self.observed)
        if not b or not (b.x <= x + .5 < b.x + b.w and b.y <= y + .5 < b.y + b.h):
            self._tell("현재 관측 박스 안의 점을 선택하세요.", True)
            return
        point = ((x + .5 - b.x) / b.w, (y + .5 - b.y) / b.h)
        if point in self.polygon:
            self._tell("이미 지정한 점입니다.", True)
            return
        if len(self.polygon) >= 2 and not cv2.contourArea(np.float32([*self.polygon, point])):
            self._tell("면적이 생기도록 다른 점을 선택하세요.", True)
            return
        self.polygon.append(point)
        self._refresh()

    def _pop_point(self):
        if self.polygon:
            self.polygon.pop()
        self._choose("original")

    def _clear_points(self):
        self.polygon.clear()
        self._choose("original")

    def _protect_mode(self):
        self.mask.setChecked(True)
        self._choose("original")

    def _clear_protection(self):
        self.occluder = None
        self.protect.setChecked(False)
        self._choose("original")

    def _project_path(self):
        from .projection import ProjectionDialog
        self._stop_play()
        d = ProjectionDialog(self.width_px, self.height_px, float(self.sar), self.projection, self)
        try:
            if d.exec() and d.model:
                track = d.model.track(self.timeline, self.start, self.stop)
                self._save_state()
                self.projection, self.target = d.model, track
                self.mode.setCurrentIndex(self.mode.findData("move"))
                self._changed()
                self._tell("가정한 구의 투영입니다. 목표 키를 직접 고치면 2D 편집으로 바뀝니다.")
        except ValueError as exc:
            self._tell(str(exc), True)
        finally:
            d.deleteLater()

    def _generate(self):
        try:
            generated = preset_path(self.preset.currentData(), self.observed, self.timeline,
                                    self.start, self.stop, self.width_px, self.height_px)
        except ValueError as exc:
            self._tell(str(exc), True)
            return
        self._save_state()
        self.target = generated
        self.projection = None
        self.mode.setCurrentIndex(self.mode.findData("move"))
        self._changed()
        self._tell("목표 경로를 만들었습니다. 각 키를 선택해 위치와 크기를 조정하세요.")

    def _one(self):
        self._stop_play()
        self._propose(self.i, single=True)

    def _start_tracking(self):
        if self._track.isActive():
            self._stop_tracking()
            self._rebuild()
            self._refresh()
            return
        self._choose("original")
        self.pending = {k: p for k, p in self.pending.items() if k <= self.i}
        self._rebuild()
        self._cursor = self.i
        self.track_button.setText("추적 중지")
        self.next_proposal.setEnabled(False)
        self.threshold.setEnabled(False)
        self._track.start(0)

    def _stop_tracking(self):
        if self._track.isActive():
            self._track.stop()
            self.track_button.setText("끝까지 추적")
            self.next_proposal.setEnabled(True)
            self.threshold.setEnabled(True)

    def _track_step(self):
        if self._propose(self._cursor, single=False):
            self._cursor += 1
        else:
            self._stop_tracking()

    def _propose(self, i, single):
        j = i + 1
        if j >= self.stop:
            self._rebuild()
            self._refresh()
            self._tell("구간 끝 · 흰 원으로 표시된 제안을 검수하세요." if self.pending else "구간 끝입니다.")
            return False
        try:
            if j in self.observed:
                if single:
                    self._seek(j)
                    self._tell("다음 장에 이미 관측 키가 있습니다.")
                return True
            b = self.pending[i][0] if i in self.pending else (
                self._obs_track[i] if self._obs_track else interpolate(self.observed, i, self.timeline.times))
            if self.tracker.currentData() == "color":
                match, score = suggest_color(self.reader.frame(i), self.reader.frame(j), b)
            else:
                match, score = suggest(self.reader.frame(i), self.reader.frame(j), b,
                                       plate=self._background())
            if score < self.threshold.value():
                raise ValueError(f"{j+1}번째 장에서 추적 중지 · {score:.2f}점. 수동 관측 키를 지정하세요.")
            method = "suggested_color" if self.tracker.currentData() == "color" else "suggested"
            self.pending[j] = (match, score, method)
            if single:
                self._rebuild()
                self._set_position(j)
            else:
                self.rail.append_pending(j)
                self.proposal_label.setText(f"{j + 1}번째 장 추적 중   ·   {score:.2f}점")
            return True
        except _ERRORS as error:
            self._rebuild()
            self._refresh()
            self._tell(str(error), True)
            return False

    def _copy_boxes(self):
        self._stop_play()
        if self._review_required():
            return
        try:
            book = LabelBook(self.project)
            tracks = book.box_tracks(self.asset, self.start, self.stop)
            if not tracks:
                self._tell("현재 구간의 모든 장에 ‘보임’ 박스가 있는 승인 주석이 없습니다. "
                           "구간을 줄이거나 라벨에서 관측과 검수를 확인하세요.", True)
                return
            names = [f"{i}. {r.label.event[:14]} · {r.label.subject[:14]} · {r.label.target[:14]}  "
                     f"({r.id[:8]} r{r.rev})" for i, r in enumerate(tracks, 1)]
            choice, ok = QInputDialog.getItem(
                self, "승인한 박스 복사",
                f"{self.start+1}~{self.stop}장 박스로 원본 관측 키 전체를 교체합니다.\n"
                "목표 경로와 마스크는 유지합니다. 접촉·위험 판정은 복사하지 않습니다.",
                names, 0, False)
            if not ok:
                return
            rev = tracks[names.index(choice)]
            if book.get(rev.id) != rev:
                raise ValueError("선택한 주석이 바뀌었습니다. 최신 승인본을 다시 선택하세요.")
            boxes = {i: Box(*rev.label.track[i].box) for i in range(self.start, self.stop)}
            self._save_state()
            self.observed = boxes
            self.methods = dict.fromkeys(boxes, f"label:{rev.id}:r{rev.rev}")
            self._changed()
            self._tell(f"승인한 박스 {len(boxes):,}개를 복사했습니다. 마스크와 경로를 대조하세요.")
        except _ERRORS as error:
            self._tell(str(error), True)

    def _adopt(self, all_rows):
        self._save_state()
        for i in list(self.pending) if all_rows else [self.i]:
            if i in self.pending:
                self.observed[i], _, self.methods[i] = self.pending.pop(i)
        self._changed()

    def _discard(self):
        self._save_state()
        self.pending.clear()
        self._changed()

    def _review_required(self):
        if self._track.isActive() or self.pending:
            self._tell("원본 관측에서 제안을 검수해 반영하거나 지우세요.", True)
            return True
        return False

    def accept(self):
        if self._review_required():
            return
        try:
            candidate = self._draft(self.mode.currentData())
            candidate.validate(self.timeline, self.start, self.stop)
            self._render(candidate)
        except _ERRORS as error:
            self._tell(str(error), True)
            return
        self.motion = candidate
        super().accept()

    def done(self, result):
        self._stop_play()
        self._stop_tracking()
        self.reader.close()
        if self._renderer:
            self._renderer.close()
            self._renderer = None
        super().done(result)
