"""Manual, explicitly hypothetical camera-space trajectory builder."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog, QDoubleSpinBox, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget,
)

from ..projection import SphereProjection
from .guide import context_help
from .theme import ACCENT, button, label, pad, row, fit_window


class _Preview(QWidget):
    def __init__(self, width, height, sar):
        super().__init__()
        self.w, self.h, self.sar = width, height, sar
        self.model = None
        self.setMinimumSize(250, 120)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0c0d10"))
        p.setRenderHint(QPainter.Antialiasing)
        k = min((self.width() - 12) / (self.w * self.sar), (self.height() - 12) / self.h)
        sx, sy = self.sar * k, k
        left, top = (self.width() - self.w * sx) / 2, (self.height() - self.h * sy) / 2
        bounds = QRectF(left, top, self.w * sx, self.h * sy)
        p.setPen(QPen(QColor("#565963"), 1))
        p.drawRect(bounds)
        p.setClipRect(bounds)
        if self.model:
            centre = QPointF(left + self.model.cx * sx, top + self.model.cy * sy)
            p.setPen(QPen(QColor("#61646d"), 1, Qt.DashLine))
            p.drawLine(QPointF(bounds.left(), centre.y()), QPointF(bounds.right(), centre.y()))
            p.drawLine(QPointF(centre.x(), bounds.top()), QPointF(centre.x(), bounds.bottom()))
            for j in range(10):
                b = self.model.box(j / 9)
                r = QRectF(left + b.x * sx, top + b.y * sy, b.w * sx, b.h * sy)
                p.setPen(QPen(QColor(ACCENT if j == 9 else "#80d1dc"), 2 if j in (0, 9) else 1))
                p.drawRect(r)
                if j:
                    p.drawLine(last, r.center())
                last = r.center()
        p.end()


class ProjectionDialog(QDialog):
    def __init__(self, width, height, sar, model=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("가상 카메라와 구의 등속 운동")
        fit_window(self, 836, 504)
        context_help(self, "VIDEO.md#가상-카메라로-경로-만들기")
        self.model = None
        self.fields = {}
        layout = pad(QVBoxLayout(self), 20, 12)
        layout.addWidget(label("가정한 3차원 경로를 화면에 투영", "title"))
        info = label("원점은 카메라입니다. X는 오른쪽, Y는 아래쪽, Z는 렌즈 앞쪽을 향합니다. "
                     "예시값은 영상에서 측정한 값이 아닙니다.", "muted")
        info.setWordWrap(True)
        layout.addWidget(info)
        middle = pad(QHBoxLayout(), 0, 18)
        grid = pad(QGridLayout(), 0, 8)
        fallback = SphereProjection(width, width * sar, width / 2, height / 2,
                                    .05, 0, 0, 3, 0, 0, .7, 1)
        for i, (title, key1, key2) in enumerate([
            ("초점거리 (px)", "fx", "fy"), ("주점 (px)", "cx", "cy"),
            ("X (m)", "x0", "x1"), ("Y (m)", "y0", "y1"), ("Z (m)", "z0", "z1"),
            ("반지름 (m) · 시간 (s)", "radius", "seconds"),
        ]):
            if i in (0, 2):
                for col, text in enumerate(("가로", "세로") if i == 0 else ("시작", "끝"), 1):
                    grid.addWidget(label(text, "muted"), i if i == 0 else i + 1, col)
            r = i + (1 if i < 2 else 2)
            grid.addWidget(label(title), r, 0)
            for j, key in enumerate((key1, key2), 1):
                spin = QDoubleSpinBox()
                spin.setDecimals(5)
                spin.setRange(.00001 if key in ("fx", "fy", "radius", "seconds", "z0", "z1") else -1e6, 1e6)
                spin.setSingleStep(1 if i < 2 else .01)
                spin.setValue(getattr(model or fallback, key))
                spin.setMinimumWidth(110)
                spin.setAccessibleName(key)
                self.fields[key] = spin
                spin.valueChanged.connect(self._update)
                grid.addWidget(spin, r, j)
        middle.addLayout(grid)
        self.preview = _Preview(width, height, sar)
        self.report = label("", "warning")
        self.report.setWordWrap(True)
        right = pad(QVBoxLayout(), 0, 7)
        right.addWidget(label("투영 박스  ·  청록에서 주황으로", "muted"))
        right.addWidget(self.preview, 1)
        right.addWidget(self.report)
        middle.addLayout(right, 1)
        layout.addLayout(middle, 1)
        note = label("주점은 왼쪽 위 경계 (0, 0) 기준입니다. 가상 시간은 선택한 첫 장부터 마지막 장까지의 "
                     "표시 시각에 비례합니다. 핀홀 가정으로 투영한 박스에 원본 무늬를 붙입니다. "
                     "중력·왜곡·회전·접촉 반응은 계산하지 않으며 실제 충돌 판정에는 사용할 수 없습니다.", "muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.apply = button("투영 경로 만들기", self.accept, primary=True)
        layout.addWidget(row(None, button("취소", self.reject), self.apply))
        self._update()

    def _update(self):
        try:
            model = SphereProjection(**{k: w.value() for k, w in self.fields.items()})
            samples = [model.box(i / 9) for i in range(10)]
            self.report.setText(f"가정 속력 {model.speed:.3f} m/s    ·    폭 {samples[0].w:.1f} → {samples[-1].w:.1f} px")
            self.model = model
        except ValueError as exc:
            self.model = None
            self.report.setText(str(exc))
        self.preview.model = self.model
        self.preview.update()
        self.apply.setEnabled(self.model is not None)
