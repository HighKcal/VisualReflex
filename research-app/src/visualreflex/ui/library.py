"""Project entry point and clip lists. All paths are local."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QSettings, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFormLayout, QLineEdit, QListWidget,
    QListWidgetItem, QPlainTextEdit, QSpinBox, QStyle, QStyledItemDelegate,
    QVBoxLayout, QWidget,
)

from .theme import ACCENT, LIGHT, DIM, button, icon, label, pad, row

USER = Qt.ItemDataRole.UserRole


def remember(project):
    settings = QSettings()
    files = settings.value("recent", [], type=list)
    path = str(project.root)
    recent = [path, *(f for f in files if f != path)][:10]
    titles = settings.value("recent_titles", {}) or {}
    settings.setValue("recent", recent)
    titles[path] = project.name
    settings.setValue("recent_titles", {key: titles[key] for key in recent if key in titles})


def last_selection(project, asset=None):
    settings = QSettings()
    # Private restores share the project ID. Remember each workspace separately.
    key = "selection/" + project.id + "/" + sha256(os.fsencode(project.root)).hexdigest()
    if asset:
        settings.setValue(key, asset)
    return settings.value(key)


class Welcome(QWidget):
    new = Signal()
    demo = Signal()
    load = Signal()
    recent = Signal(str)
    restore = Signal()
    guide = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.outer = pad(QVBoxLayout(self), 16)
        self.outer.addStretch(2)
        brand = label()
        brand.setPixmap(icon("brand", ACCENT, 52).pixmap(52, 52))
        self.outer.addWidget(row(None, brand, label("VisualReflex Studio", "hero"), None, spacing=12))
        self.outer.addSpacing(18)
        sub = label("촬영 영상을 한 장씩 살펴보고, 연구용 데이터셋을 만드세요.", "muted")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.outer.addWidget(sub)
        self.outer.addSpacing(25)
        self.new_button = button("새 프로젝트", self.new.emit, graphic="plus", primary=True, name="newProject")
        self.open_button = button("프로젝트 열기", self.load.emit, graphic="folder", name="openProject")
        for b in (self.new_button, self.open_button):
            b.setFixedSize(172, 42)
        self.outer.addWidget(row(None, self.new_button, self.open_button, None, spacing=12))
        self.outer.addSpacing(28)
        self.panel = QWidget()
        self.panel.setObjectName("sheet")
        self.panel.setFixedWidth(560)
        self.links = pad(QVBoxLayout(self.panel), 16, 5)
        self.outer.addWidget(self.panel, 0, Qt.AlignmentFlag.AlignHCenter)
        self.demo_button = button("모의 예제 만들기", self.demo.emit, graphic="play", flat=True,
                                  name="makeDemo", tip="가상 공과 표적 장면으로 편집·검수·분할 연습")
        self.restore_button = button("로컬 보관본에서 복원", self.restore.emit, graphic="data", flat=True)
        self.guide_button = button("사용법  F1", self.guide.emit, graphic="info", flat=True)
        self.outer.addWidget(row(None, self.demo_button, 12, self.restore_button, 12, self.guide_button, None))
        self.outer.addStretch(3)
        self.refresh()

    def refresh(self):
        while self.links.count():
            self.links.takeAt(0).widget().deleteLater()
        settings = QSettings()
        paths = settings.value("recent", [], type=list)
        titles = settings.value("recent_titles", {}) or {}
        self.panel.setVisible(bool(paths))
        self.links.addWidget(label("최근 프로젝트", "section"))
        for path in paths[:5]:
            p = Path(path)
            title = titles.get(path, p.stem)
            text = f"{title}    ·    {p.parent.name}/{p.name}" if title != p.stem else f"{title}    ·    {p.parent.name}"
            b = button(self.fontMetrics().elidedText(text, Qt.ElideMiddle, 470).replace("&", "&&"),
                       lambda checked=False, s=path: self.recent.emit(s),
                       graphic="folder", flat=True, tip=path)
            b.setStyleSheet("text-align:left")
            self.links.addWidget(b)


class CardDelegate(QStyledItemDelegate):
    """A thumbnail with two lines underneath, including on narrow side rails."""

    def sizeHint(self, option, index):
        width = self.parent().viewport().width()
        return QSize(width, max(56, int((width - 24) * 9/16)) + 55)

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = option.rect.adjusted(12, 7, -12, -48)
        pixmap = index.data(Qt.ItemDataRole.DecorationRole)
        painter.setBrush(QColor("#0a0a0b"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 5, 5)
        if pixmap is not None and not pixmap.isNull():
            size = pixmap.size().scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
            area = rect.__class__(rect)
            area.setSize(size)
            area.moveCenter(rect.center())
            painter.drawPixmap(area, pixmap)
        if selected or hovered:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(ACCENT if selected else DIM), 2 if selected else 1))
            painter.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), 6, 6)
        painter.setPen(QColor(ACCENT if selected else LIGHT))
        font = QFont("Noto Sans CJK KR", 9)
        font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Medium)
        painter.setFont(font)
        text = QFontMetrics(font).elidedText(index.data(), Qt.TextElideMode.ElideMiddle, rect.width())
        painter.drawText(rect.left(), rect.bottom() + 18, text)
        painter.setFont(QFont("JetBrains Mono", 8))
        painter.setPen(QColor(DIM))
        painter.drawText(rect.left(), rect.bottom() + 35, index.data(USER + 1) or "")
        painter.restore()


class Reel(QListWidget):
    def __init__(self, name):
        super().__init__()
        self.setObjectName(name)
        self.setItemDelegate(CardDelegate(self))
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setSpacing(0)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)

    @staticmethod
    def card(key, title, subtitle, jpg=None, tip=None):
        item = QListWidgetItem(title)
        item.setData(USER, key)
        item.setData(USER + 1, subtitle)
        item.setToolTip(tip or title)
        if jpg:
            pixmap = QPixmap()
            if not isinstance(jpg, bytes) or not pixmap.loadFromData(jpg, "JPEG"):
                raise ValueError("영상 미리보기 파일이 손상되었습니다. 프로젝트 무결성을 확인하세요.")
            item.setData(Qt.ItemDataRole.DecorationRole, pixmap)
        return item

    def add_card(self, key, title, subtitle, jpg=None, tip=None):
        item = self.card(key, title, subtitle, jpg, tip)
        self.addItem(item)
        return item

    def select_key(self, key):
        for i in range(self.count()):
            item = self.item(i)
            if item.data(USER) == key:
                self.setCurrentItem(item)
                self.scrollToItem(item)
                return
        self.clearSelection()
        self.setCurrentRow(-1)


class MarkDialog(QDialog):
    def __init__(self, start, stop, length, name="", note="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("관심 구간")
        self.setMinimumWidth(390)
        self.name = QLineEdit(name)
        self.name.setPlaceholderText("구간 이름")
        self.name.setMaxLength(300)
        self.a, self.b = QSpinBox(), QSpinBox()
        for spin, value in ((self.a, start + 1), (self.b, stop)):
            spin.setRange(1, length)
            spin.setValue(value)
        self.note = QPlainTextEdit(note)
        self.note.setPlaceholderText("관찰 내용이나 다시 확인할 점")
        self.note.setFixedHeight(86)
        self.name.selectAll()
        self.submit = button("저장", self.accept, primary=True, name="saveMark")
        self.submit.setDefault(True)
        self.name.textChanged.connect(self.check)
        self.a.valueChanged.connect(self.check)
        self.b.valueChanged.connect(self.check)
        self.check()
        layout = pad(QFormLayout(self), 20, 12)
        layout.addRow("이름", self.name)
        layout.addRow("프레임", row(self.a, label("–"), self.b, label("양 끝 포함", "muted")))
        layout.addRow("메모", self.note)
        layout.addRow(row(None, button("취소", self.reject, flat=True), self.submit))

    def check(self):
        self.submit.setEnabled(bool(self.name.text().strip()) and self.a.value() <= self.b.value())
