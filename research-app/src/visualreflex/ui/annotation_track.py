"""Per-frame image observations. A suggestion is never an observation until reviewed."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import astuple
from math import isfinite

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFormLayout, QHeaderView,
    QLineEdit, QScrollArea, QTableView, QVBoxLayout, QWidget,
)

from .. import motion
from ..labels import METHODS, VISIBILITY, Observation
from .theme import button, label, pad, row


def _coordinates(values):
    return ", ".join(f"{x:.6g}" for x in values)


def describe(obs):
    if obs is None:
        return "미기록"
    fields = [VISIBILITY[obs.visibility], METHODS[obs.method]]
    if obs.point:
        fields.append("점 " + _coordinates(obs.point))
    if obs.box:
        fields.append("박스 " + _coordinates(obs.box))
    return "  ·  ".join(fields)


def _coordinate_method(old, point, box):
    # An observation stores one source for both geometries.
    if ((point, box) == (old.point, old.box)
            or (old.point is not None and point == old.point)
            or (old.box is not None and box == old.box)):
        return old.method
    return "manual"


def between(track, i, times):
    """Use adjacent recorded observations only. Never bridge a marked gap."""
    keys = sorted(track)
    j = bisect_left(keys, i)
    if not 0 < j < len(keys) or i == keys[j]:
        raise ValueError("아직 기록하지 않은 장을 두 관측 사이에서 선택하세요.")
    lo, hi = keys[j - 1], keys[j]
    a, b = track[lo], track[hi]
    if a.visibility != "visible" or b.visibility != "visible":
        raise ValueError("가림이나 이탈을 건너뛸 수 없습니다. 양쪽에 보이는 장을 기록하세요.")
    point = box = None
    if a.point and b.point:
        f = float((times[i] - times[lo]) / (times[hi] - times[lo]))
        point = tuple(x + (y - x) * f for x, y in zip(a.point, b.point, strict=True))
    if a.box and b.box:
        anchors = {lo: motion.Box(*a.box), hi: motion.Box(*b.box)}
        box = astuple(motion.interpolate(anchors, i, times))
    if not (point or box):
        raise ValueError("양쪽 관측에 공통으로 점 또는 박스가 필요합니다.")
    return Observation(point=point, box=box, method="linear")


class CoordinateDialog(QDialog):
    """Exact text round trip even for fractional coordinates near an image edge."""

    def __init__(self, number, obs, width, height, parent):
        super().__init__(parent)
        self.setWindowTitle(f"{number}장  ·  관측 입력")
        self.resize(452, 0)
        self.result_obs = None
        self.size_px = width, height
        self.original = obs
        self.source_selected = False
        self.visibility = QComboBox()
        self.method = QComboBox()
        for combo, items, value in ((self.visibility, VISIBILITY, obs.visibility),
                                    (self.method, METHODS, obs.method)):
            for key, text in items.items():
                combo.addItem(text, key)
            combo.setCurrentIndex(combo.findData(value))
        layout = pad(QVBoxLayout(self), 18, 10)
        form = pad(QFormLayout(), 0, 8)
        form.addRow("가시성", self.visibility)
        form.addRow("좌표 출처", self.method)
        self.inputs = []
        for title, axes, values in (("점", ("x", "y"), obs.point),
                                    ("박스", ("x", "y", "너비", "높이"), obs.box)):
            check = QCheckBox(title)
            check.setChecked(values is not None)
            fields = []
            for k, axis in enumerate(axes):
                edit = QLineEdit("" if values is None else str(values[k]))
                edit.setPlaceholderText(axis)
                edit.setAccessibleName(f"{title} {axis}")
                edit.setEnabled(check.isChecked())
                check.toggled.connect(edit.setEnabled)
                fields.append(edit)
            form.addRow(check, row(*fields))
            self.inputs.append((check, fields))
        layout.addLayout(form)
        layout.addWidget(label(f"{width} × {height} px   ·   점은 0부터 픽셀 중심, 박스는 왼쪽 위 경계와 크기", "muted"))
        hint = label("위치를 모르면 좌표 선택을 해제하세요. 출처는 한 장에 하나입니다. "
                     "기존 점이나 박스가 그대로 남으면 출처를 유지합니다.", "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.message = label("", "warning")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.commit = button("관측 반영", self.accept, primary=True)
        layout.addWidget(row(None, button("취소", self.reject), self.commit))
        self.method.activated.connect(self._choose_source)
        for check, fields in self.inputs:
            check.toggled.connect(self._sync_source)
            for edit in fields:
                edit.textChanged.connect(self._sync_source)

    def _choose_source(self):
        self.source_selected = True

    def _read_coordinates(self):
        return [tuple(float(e.text()) for e in fields) if check.isChecked() else None
                for check, fields in self.inputs]

    def _sync_source(self):
        if self.source_selected:
            return
        try:
            point, box = self._read_coordinates()
        except ValueError:
            return
        method = _coordinate_method(self.original, point, box)
        self.method.setCurrentIndex(self.method.findData(method))

    def accept(self):
        try:
            point, box = self._read_coordinates()
        except ValueError:
            self.message.setText("선택한 좌표를 숫자로 모두 입력하세요.")
            return
        vis = self.visibility.currentData()
        w, h = self.size_px
        if vis in ("visible", "partial") and not (point or box):
            self.message.setText("보이는 지점 또는 박스를 입력하세요.")
            return
        if vis not in ("visible", "partial") and (point or box):
            self.message.setText("보이지 않는 장은 점과 박스 선택을 해제하세요.")
            return
        if point and not (0 <= point[0] <= w - 1 and 0 <= point[1] <= h - 1):
            self.message.setText("점은 영상 안의 픽셀 중심 좌표여야 합니다.")
            return
        if box:
            x, y, bw, bh = box
            if not (0 <= x < x + bw <= w + 1e-8 and 0 <= y < y + bh <= h + 1e-8):
                self.message.setText("박스의 크기는 양수이고 네 변이 영상 안에 있어야 합니다.")
                return
        self.result_obs = Observation(vis, point, box, self.method.currentData())
        super().accept()


class _Rows(QAbstractTableModel):
    """Build only the ordered indices, including for dense imported tracks."""

    def __init__(self, parent):
        super().__init__(parent)
        self.frames = []
        self.track = {}

    def reset(self, track):
        self.beginResetModel()
        self.track = track
        self.frames = sorted(track)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.frames)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 4

    def headerData(self, i, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ("장", "가시성", "출처", "점 / 박스")[i]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return
        i = self.frames[index.row()]
        obs = self.track[i]
        if role == Qt.ToolTipRole:
            return describe(obs)
        xy = " / ".join(_coordinates(v) if v else "—" for v in (obs.point, obs.box))
        return (i + 1, VISIBILITY[obs.visibility], METHODS[obs.method], xy)[index.column()]


class TrackEditor(QScrollArea):
    changed = Signal()
    seekRequested = Signal(int)
    followRequested = Signal(str)

    def __init__(self, index):
        super().__init__()
        self.index = index
        self.track = {}
        self.undo_stack = []
        self.pending = None
        self.i = 0
        self.ready = False
        self.writable = False
        self.marks_visible = True
        self.start, self.stop = 0, len(index.timeline)
        self.summary = label("", "section")
        self.coords = label("", "muted")
        self.coords.setWordWrap(True)
        self.numeric = button("가시성·좌표", self.edit, graphic="edit")
        self.remove = button("관측 삭제", lambda: self.record(None))
        self.undo = button("실행 취소", self.revert)
        self.linear = button("사이 장 보간", self.interpolate,
                             tip="양쪽의 보이는 관측에서 이 장의 표시 시각으로 보간")
        self.template = button("모양 추적", lambda: self.followRequested.emit("template"),
                               tip="현재 박스로 바로 다음 장의 위치 제안")
        self.color = button("색 추적", lambda: self.followRequested.emit("color"),
                            tip="선명한 색의 물체를 바로 다음 장에서 찾기")
        self.note = label("", "warning")
        self.note.setWordWrap(True)
        self.jump = button("제안 보기", lambda: self.seekRequested.emit(self.pending[0]))
        self.adopt = button("이 장 채택", self.accept_proposal, primary=True)
        self.discard = button("버리기", self.discard_proposal)
        self.review = row(self.jump, self.discard, self.adopt)
        self.count = label("", "section")
        self.analyze = button("관측 변화…", tip="장별 위치·크기·변화율과 관측 CSV   Ctrl+G")
        self.model = _Rows(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        for j, width in enumerate((58, 82, 82)):
            self.table.setColumnWidth(j, width)
        self.table.clicked.connect(lambda ix: self.seekRequested.emit(self.model.frames[ix.row()]))
        self.table.activated.connect(lambda ix: self.seekRequested.emit(self.model.frames[ix.row()]))
        self.table.setMinimumHeight(115)
        content = QWidget()
        self.setWidgetResizable(True)
        self.setWidget(content)
        layout = pad(QVBoxLayout(content), 12, 8)
        layout.addWidget(self.summary)
        layout.addWidget(self.coords)
        layout.addWidget(row(self.numeric, self.remove, self.undo))
        layout.addSpacing(4)
        layout.addWidget(label("위치 제안   ·   한 장씩 확인 후 채택", "section"))
        layout.addWidget(row(self.linear, self.template, self.color))
        layout.addWidget(self.note)
        layout.addWidget(self.review)
        layout.addWidget(row(self.count, None, self.analyze))
        layout.addWidget(self.table, 1)

    def load(self, track):
        self.track = dict(track)
        self.pending = None
        self.undo_stack.clear()
        self.model.reset(self.track)

    def position(self, i, start, stop, ready, writable):
        self.i, self.start, self.stop, self.ready, self.writable = i, start, stop, ready, writable
        self._sync()

    def can_edit(self):
        return self.ready and self.writable and self.start <= self.i < self.stop and not self.pending

    def set_marks_visible(self, visible):
        if self.marks_visible != visible:
            self.marks_visible = visible
            self._sync()

    def _sync(self):
        obs = self.track.get(self.i)
        self.count.setText(f"관측 {len(self.track):,}장")
        self.analyze.setEnabled(bool(self.track and self.start < self.stop))
        self.summary.setText(f"{self.i + 1:,}장   ·   " + (
            f"{VISIBILITY[obs.visibility]}   ·   {METHODS[obs.method]}" if obs else "미기록"))
        if obs:
            self.coords.setText("   ·   ".join(
                f"{title} {_coordinates(values)}" for title, values in (("점", obs.point), ("박스", obs.box))
                if values) or "관측할 수 있는 위치 없음")
        elif self.pending:
            self.coords.setText("위치 제안을 화면에서 확인하세요." if self.marks_visible else "표시 숨김을 풀고 제안을 확인하세요.")
        else:
            self.coords.setText("영상에서 점을 클릭하거나 박스를 그리세요.")
        edit = self.can_edit()
        self.numeric.setEnabled(bool(edit))
        self.remove.setEnabled(bool(edit and obs))
        self.undo.setEnabled(bool(self.writable and self.undo_stack and not self.pending))
        self.linear.setEnabled(bool(edit and not obs))
        follow = bool(edit and obs and obs.visibility == "visible" and obs.box
                      and self.i + 1 < self.stop and self.i + 1 not in self.track)
        self.template.setEnabled(follow)
        self.color.setEnabled(follow)
        self.review.setVisible(bool(self.pending))
        if self.pending:
            i, suggestion, score = self.pending
            self.note.setText(f"{i+1}장  ·  {describe(suggestion)}  " +
                              (f"유사도 {score:.3f}  ·  확률 아님" if score is not None
                               else "뒤 장을 사용한 표시 시각 보간"))
            self.adopt.setEnabled(self.ready and self.marks_visible and self.i == i and self.start <= i < self.stop)
        elif not self.start <= self.i < self.stop:
            self.note.setText("관측 구간 밖입니다. I와 O로 구간을 바꿀 수 있습니다.")
        else:
            self.note.setText("보간은 앞뒤 관측이 필요합니다. 추적은 보이는 박스에서 다음 장을 찾습니다.")
        j = bisect_left(self.model.frames, self.i)
        if j < len(self.model.frames) and self.model.frames[j] == self.i:
            self.table.selectRow(j)
        else:
            self.table.clearSelection()

    def edit(self):
        if not self.can_edit():
            return
        obs = self.track.get(self.i, Observation())
        d = CoordinateDialog(self.i + 1, obs, self.index.meta["width"], self.index.meta["height"], self)
        if d.exec():
            self._record_edit(obs, d.result_obs)
        d.deleteLater()

    def draw(self, *, point=None, box=None):
        if self.can_edit():
            old = self.track.get(self.i, Observation())
            vis = "partial" if old.visibility == "partial" else "visible"
            point, box = point or old.point, box or old.box
            self._record_edit(old, Observation(vis, point, box, _coordinate_method(old, point, box)))

    def _record_edit(self, old, obs):
        self.record(obs)
        if (obs.method == old.method != "manual" and (obs.point, obs.box) != (old.point, old.box)
                and _coordinate_method(old, obs.point, obs.box) == old.method):
            self.note.setText(f"기존 좌표가 남아 이 장의 {METHODS[obs.method]} 출처를 유지했습니다. "
                              "출처를 정정하려면 가시성·좌표를 여세요.")

    def record(self, obs):
        if not self.can_edit() or obs == self.track.get(self.i):
            return
        self.undo_stack.append((self.i, self.track.get(self.i)))
        self._update(self.i, obs)

    def _update(self, i, obs):
        if obs is None:
            self.track.pop(i, None)
        else:
            self.track[i] = obs
        self.model.reset(self.track)
        self.changed.emit()

    def revert(self):
        if self.undo_stack and not self.pending and self.writable:
            i, obs = self.undo_stack.pop()
            self._update(i, obs)
            self.seekRequested.emit(i)

    def interpolate(self):
        try:
            obs = between(self.track, self.i, self.index.timeline.times)
            self.pending = self.i, obs, None
            self.changed.emit()
        except ValueError as exc:
            self.note.setText(str(exc))

    def follow(self, previous, current, box, method):
        try:
            tracker = motion.suggest_color if method == "color" else motion.suggest
            found, score = tracker(previous, current, motion.Box(*box))
            if not isfinite(score) or score <= 0:
                raise ValueError("위치를 찾지 못했습니다. 현재 장에서 직접 그려 주세요.")
            self.pending = self.i, Observation(box=astuple(found), method=method), score
            self.changed.emit()
        except ValueError as exc:
            self.note.setText(str(exc))

    def accept_proposal(self):
        if self.pending and self.i == self.pending[0] and self.adopt.isEnabled():
            _, result, _ = self.pending
            self.pending = None
            self.record(result)

    def discard_proposal(self):
        self.pending = None
        self.changed.emit()

    def overlays(self):
        obs = self.track.get(self.i)
        box = motion.Box(*obs.box) if obs and obs.box else None
        point = obs.point if obs else None
        target = None
        if self.pending and self.pending[0] == self.i:
            proposed = self.pending[1]
            target = motion.Box(*proposed.box) if proposed.box else None
            point = proposed.point
        trail = []
        for j in range(self.i, max(-1, self.i - 60), -1):
            prev = self.track.get(j)
            if not prev or not (prev.point or prev.box):
                break
            # FrameView expects trail vertices at pixel edges, point indices at centres.
            if prev.point:
                trail.append((prev.point[0] + .5, prev.point[1] + .5))
            else:
                trail.append(motion.Box(*prev.box).center)
        return box, target, trail, point
