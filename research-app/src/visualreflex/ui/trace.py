"""Read-only chart linked to the observation table and the annotation viewer."""
from __future__ import annotations

from bisect import bisect_left
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QTableView, QVBoxLayout, QWidget,
)

from ..labels import METHODS, VISIBILITY
from ..timing import clock
from ..trace import Trace
from .jobs import run_job
from .guide import context_help
from .theme import ACCENT, DIM, LIGHT, button, fit_window, label, pad, row


def _channels(kind):
    names = ("X", "Y", "너비", "높이") if kind == "box" else ("X", "Y")
    return [f"{s}  px" for s in names] + [f"Δ{s}  px/s" for s in names]


def _numbers(trace, kind, i):
    m = trace.sample(i, kind)
    return m.values + m.rates


class _Table(QAbstractTableModel):
    def __init__(self, trace, parent):
        super().__init__(parent)
        self.trace = trace
        self.choose(trace.kinds[0])

    def choose(self, kind):
        self.beginResetModel()
        self.kind = kind
        self.columns = ["장", "표시 시각", "관측", *_channels(kind)]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.trace.stop - self.trace.start

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return
        if role == Qt.TextAlignmentRole:
            return Qt.AlignVCenter | (Qt.AlignLeft if index.column() == 2 else Qt.AlignRight)
        if role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return
        i, col = self.trace.start + index.row(), index.column()
        if col == 0:
            return str(i + 1)
        if col == 1:
            if role == Qt.ToolTipRole:
                return f"PTS {self.trace.t.stamps[i].pts} × {self.trace.t.base}초   {self.trace.t.issues.get(i, '')}"
            return ("≈ " if self.trace.uncertain(i) else "") + clock(self.trace.t.times[i])
        obs = self.trace.track.get(i)
        if col == 2:
            return f"{VISIBILITY[obs.visibility]} · {METHODS[obs.method]}" if obs else "미기록"
        values = _numbers(self.trace, self.kind, i)
        if col - 3 < len(values):
            v = values[col - 3]
            return f"{v:.3f}" if role == Qt.DisplayRole else str(v)
        return "—"


class _Plot(QWidget):
    picked = Signal(int)

    def __init__(self, trace):
        super().__init__()
        self.setAccessibleName("장별 관측 그래프 · 표시 시각을 누르면 해당 장을 선택합니다.")
        self.setMinimumHeight(103)
        self.setCursor(Qt.CrossCursor)
        self.trace = trace
        self.i = trace.start
        self.first = trace.t.times[trace.start]
        self.span = trace.t.times[trace.stop - 1] - self.first
        self.values = {}
        self.cache = None

    def select(self, kind, channel):
        self.values = {}
        for i in self.trace.track:
            values = _numbers(self.trace, kind, i)
            if channel < len(values):
                self.values[i] = values[channel]
        self.cache = None
        self.update()

    def _area(self):
        return QRectF(82, 15, max(1, self.width() - 108), self.height() - 43)

    def _x(self, i):
        r = self._area()
        f = float((self.trace.t.times[i] - self.first) / self.span) if self.span else .5
        return r.left() + f * r.width()

    def _build(self, rect):
        lines, points, partial = QPainterPath(), QPolygonF(), QPolygonF()
        low, high = min(self.values.values()), max(self.values.values())
        if low == high:
            low, high = low - .5, high + .5
        previous = None
        for i, v in self.values.items():
            point = QPointF(self._x(i), rect.bottom() - rect.height() * (v - low) / (high - low))
            if self.trace.track[i].visibility == "partial":
                partial.append(point)
                previous = None
                continue
            points.append(point)
            if previous == i - 1 and not (self.trace.uncertain(i) or self.trace.uncertain(i - 1)):
                lines.lineTo(point)
            else:
                lines.moveTo(point)
            previous = i
        return self.size(), low, high, lines, points, partial

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor("#141519"))
        r = self._area()
        p.setPen(QColor(DIM))
        base = QRectF(r.left(), r.bottom() + 4, r.width(), 20)
        p.drawText(base, Qt.AlignLeft, clock(self.first))
        p.drawText(base, Qt.AlignRight, clock(self.first + self.span))
        if self.values:
            if self.cache is None or self.cache[0] != self.size():
                self.cache = self._build(r)
            _, low, high, lines, points, partial = self.cache
            for portion in (0, .5, 1):
                y = r.bottom() - r.height() * portion
                p.setPen(QColor("#36383e"))
                p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
                p.setPen(QColor(DIM))
                p.drawText(QRectF(1, y-10, 71, 20), Qt.AlignRight | Qt.AlignVCenter,
                           f"{low + portion * (high - low):.5g}")
            p.setPen(QPen(QColor(ACCENT), 1.5))
            p.drawPath(lines)
            p.setPen(QPen(QColor(ACCENT), 4, Qt.SolidLine, Qt.RoundCap))
            p.drawPoints(points)
            p.setPen(QPen(QColor("#77dacb"), 6, Qt.SolidLine, Qt.RoundCap))
            p.drawPoints(partial)
        else:
            p.drawText(r, Qt.AlignCenter, "계산할 수 있는 관측이 없습니다.")
        x = self._x(self.i)
        p.setPen(QPen(QColor(LIGHT), 1, Qt.DashLine))
        p.drawLine(QPointF(x, r.top()-6), QPointF(x, r.bottom()+4))
        p.end()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        r = self._area()
        portion = min(1., max(0., (event.position().x() - r.left()) / r.width()))
        t, start, stop = self.trace.t.times, self.trace.start, self.trace.stop
        value = self.first + self.span * portion
        i = min(stop - 1, bisect_left(t, value, start, stop))
        if i > start and value - t[i-1] <= t[i] - value:
            i -= 1
        self.picked.emit(i)


class TraceDialog(QDialog):
    def __init__(self, trace: Trace, position: int, parent):
        super().__init__(parent)
        self.setWindowTitle("관측 변화 · VisualReflex Studio")
        fit_window(self, 1130, 665)
        context_help(self, "ANNOTATION.md#장별-위치와-크기-변화-보기")
        self.trace = trace
        self.plot = _Plot(trace)
        self.kind, self.channel = QComboBox(), QComboBox()
        self.kind.setAccessibleName("위치 기준")
        self.channel.setAccessibleName("그래프 항목")
        for k in trace.kinds:
            self.kind.addItem("박스 중심" if k == "box" else "관측점", k)
        self.reading = label("", "accent")
        self.count = label("", "muted")
        self.table = QTableView()
        self.table.setAccessibleName("장별 좌표·크기·표시 시간당 변화")
        self.model = _Table(trace, self.table)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(104)
        self.table.selectionModel().currentRowChanged.connect(self._read)
        self.table.activated.connect(self.accept)
        self.table.horizontalHeader().sectionClicked.connect(self._column)
        self.export = button("관측 CSV", self._export, graphic="export")
        self.go = button("이 장으로 이동", self.accept, primary=True)
        note = label("표시 시간 1초당 픽셀 변화입니다. 실제 속력이나 충돌 판정에는 쓸 수 없습니다. "
                     "민트색은 일부 가림, ≈는 추정 시각입니다. 변화율은 연속해서 보이고 시각이 확실한 두 장에서만 계산합니다.", "muted")
        note.setWordWrap(True)
        self.notice = label("현재 작업의 관측만 사용합니다. 미채택 제안은 제외합니다.", "muted")
        self.notice.setWordWrap(True)
        layout = pad(QVBoxLayout(self), 14, 8)
        layout.addWidget(row(label("관측 변화", "title"), self.kind, self.channel, None, self.reading))
        layout.addWidget(self.plot, 4)
        layout.addWidget(row(self.count, None, label("오른쪽 +X  ·  아래 +Y   /   가로축은 표시 시각", "muted")))
        layout.addWidget(self.table, 5)
        layout.addWidget(note)
        layout.addWidget(row(self.notice, None, self.export, button("닫기", self.reject), self.go))
        self.kind.currentIndexChanged.connect(self._mode)
        self.channel.currentIndexChanged.connect(self._draw)
        self.plot.picked.connect(self.pick)
        self.plot.i = max(trace.start, min(position, trace.stop-1))
        self._mode()

    def _mode(self):
        k = self.kind.currentData()
        self.model.choose(k)
        for j, width in enumerate([57, 127, 142] + [92] * len(_channels(k))):
            self.table.setColumnWidth(j, width)
        with QSignalBlocker(self.channel):
            self.channel.clear()
            self.channel.addItems(_channels(k))
        self._draw()
        self.pick(self.plot.i)

    def _column(self, column):
        if column >= 3:
            self.channel.setCurrentIndex(column - 3)

    def _draw(self):
        self.plot.select(self.kind.currentData(), self.channel.currentIndex())
        self.count.setText(f"값 있음   {len(self.plot.values):,} / {self.model.rowCount():,}장")
        self._read()

    def _read(self):
        current = self.table.currentIndex()
        if current.isValid():
            self.plot.i = self.trace.start + current.row()
        i = self.plot.i
        v = self.plot.values.get(i)
        reading = "—" if v is None else f"{v:.3f}"
        self.reading.setText(f"{i+1:,}장   ·   {clock(self.trace.t.times[i])}   ·   {reading}")
        self.plot.update()

    def pick(self, i):
        self.table.selectRow(i - self.trace.start)
        self._read()

    def _export(self):
        kind = self.kind.currentData()
        path, _ = QFileDialog.getSaveFileName(self, "로컬 관측값 저장 · 검수·학습용 판본과 별도",
                                              f"observation-{kind}.csv", "CSV (*.csv)")
        if path and run_job(self, "관측값 저장", lambda progress: self.trace.save(Path(path), kind, progress)):
            self.notice.setText("현재 작업의 관측값을 저장했습니다. 승인된 판본은 B에서 내보내세요.")
