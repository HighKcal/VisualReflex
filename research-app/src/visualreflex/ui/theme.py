"""Shared desktop palette, vector controls and compact layout helpers."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QDir, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

ACCENT = "#ff9259"
LIGHT = "#f6f4f0"
DIM = "#a9abb2"

# Paths are drawn on a 24-unit grid. Each shape fits integer scale or high DPI.
_LINES = {
    "prev": [[(5, 5), (5, 19)], [(18, 5), (9, 12), (18, 19), (18, 5)]],
    "next": [[(19, 5), (19, 19)], [(6, 5), (15, 12), (6, 19), (6, 5)]],
    "back": [[(12, 5), (5, 12), (12, 19)], [(20, 5), (13, 12), (20, 19)]],
    "forth": [[(4, 5), (11, 12), (4, 19)], [(12, 5), (19, 12), (12, 19)]],
    "plus": [[(12, 4), (12, 20)], [(4, 12), (20, 12)]],
    "folder": [[(2.5, 19), (2.5, 5), (9, 5), (11, 8), (21, 8), (21, 19), (2.5, 19)],
               [(3, 10), (20, 10)]],
    "loop": [[(4, 10), (4, 6), (19, 6)], [(16, 3), (19, 6), (16, 9)],
             [(20, 14), (20, 18), (5, 18)], [(8, 15), (5, 18), (8, 21)]],
    "mark": [[(5, 20), (5, 4), (14, 4), (14, 20), (9.5, 16), (5, 20)],
             [(16, 11), (22, 11)], [(19, 8), (19, 14)]],
    "focus": [[(4, 9), (4, 4), (9, 4)], [(15, 4), (20, 4), (20, 9)],
              [(4, 15), (4, 20), (9, 20)], [(15, 20), (20, 20), (20, 15)]],
    "clear": [[(6, 6), (18, 18)], [(18, 6), (6, 18)]],
    "edit": [[(4, 20), (5, 15), (16, 4), (20, 8), (9, 19), (4, 20)], [(14, 6), (18, 10)]],
    "compare": [[(3, 5), (9, 5), (9, 19), (3, 19), (3, 5)],
                [(15, 5), (21, 5), (21, 19), (15, 19), (15, 5)]],
    "time": [[(12, 6), (12, 12), (16, 14)]],
    "search": [[(15, 15), (21, 21)]],
    "info": [[(12, 11), (12, 17)], [(12, 7), (12, 7.4)]],
    "panel": [[(3, 5), (21, 5), (21, 19), (3, 19), (3, 5)], [(9, 5), (9, 19)]],
    "export": [[(4, 14), (4, 20), (20, 20), (20, 14)], [(12, 3), (12, 15)],
               [(7, 10), (12, 15), (17, 10)]],
    "label": [[(4, 4), (13, 4), (21, 12), (12, 21), (4, 13), (4, 4)]],
    "data": [[(2, 7), (12, 2), (22, 7), (12, 12), (2, 7)],
             [(2, 12), (12, 17), (22, 12)], [(2, 17), (12, 22), (22, 17)]],
}


def icon(name, color=LIGHT, size=18):
    px = QPixmap(size * 3, size * 3)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size * 3 / 24, size * 3 / 24)
    p.setPen(QPen(QColor(color), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                  Qt.PenJoinStyle.RoundJoin))
    for path in _LINES.get(name, []):
        p.drawPolyline(QPolygonF([QPointF(*xy) for xy in path]))
    if name in ("time", "info"):
        p.drawEllipse(QRectF(2.5, 2.5, 19, 19))
    if name == "search":
        p.drawEllipse(QRectF(3, 3, 13.5, 13.5))
    if name == "label":
        p.drawEllipse(QRectF(7.5, 7.5, 2.5, 2.5))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    if name == "play":
        p.drawPolygon(QPolygonF([QPointF(6, 3), QPointF(21, 12), QPointF(6, 21)]))
    elif name == "pause":
        for x in [5, 14]:
            p.drawRoundedRect(QRectF(x, 4, 5, 16), 1, 1)
    elif name == "brand":
        for coords in [[(0, 4), (5, 4), (10, 13), (15, 4), (20, 4), (11, 20), (9, 20)],
                       [(16, 20), (20, 13), (24, 20)], [(7, 4), (13, 4), (10, 9)]]:
            p.drawPolygon(QPolygonF([QPointF(*v) for v in coords]))
    p.end()
    px.setDevicePixelRatio(3)
    return QIcon(px)


def label(text="", role=""):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        w.setProperty("role", role)
    return w


def fit_window(window, width, height):
    """Keep the title bar and the bottom actions reachable on small desktops."""
    area = window.screen().availableGeometry()
    window.resize(min(width, area.width() - 16), min(height, area.height() - 48))


def button(text, func=None, *, graphic=None, tip="", primary=False, flat=False, name=""):
    b = QPushButton(text)
    b.setAutoDefault(False)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if name:
        b.setObjectName(name)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    if graphic:
        b.setIcon(icon(graphic, "#2c170c" if primary else LIGHT))
        b.setIconSize(QSize(17, 17))
    if primary:
        b.setProperty("primary", True)
    if flat:
        b.setProperty("flatTool", True)
    if not text:
        b.setFixedSize(32, 32)
        b.setProperty("square", True)
    if func is not None:
        b.clicked.connect(func)
    return b


def pad(layout, margin=0, spacing=6):
    layout.setContentsMargins(*(margin if isinstance(margin, tuple) else (margin,) * 4))
    layout.setSpacing(spacing)
    return layout


def row(*widgets, margin=0, spacing=6, vertical=False, name=""):
    w = QWidget()
    if name:
        w.setObjectName(name)
    layout = pad(QVBoxLayout(w) if vertical else QHBoxLayout(w), margin, spacing)
    for child in widgets:
        if child is None:
            layout.addStretch()
        elif isinstance(child, int):
            layout.addSpacing(child)
        else:
            layout.addWidget(child)
    return w


def apply_theme(app: QApplication):
    QDir.setSearchPaths("studio", [str(Path(__file__).parent / "icons")])
    app.setStyle("Fusion")
    app.setFont(QFont("Noto Sans CJK KR", 10))
    app.setWindowIcon(icon("brand", ACCENT, 48))
    palette = QPalette()
    for role, c in {
        "Light": "#61646C", "Midlight": "#494c55", "Mid": "#383a42",
        "Dark": "#292b31", "Shadow": "#0b0c0f",
        "Window": "#1a1b1e", "Base": "#141518", "AlternateBase": "#202125",
        "Button": "#282a2e", "ButtonText": LIGHT, "Text": LIGHT, "WindowText": LIGHT,
        "PlaceholderText": "#9c9da3", "Highlight": ACCENT, "HighlightedText": "#26170e",
        "Link": "#ffb48d", "ToolTipBase": "#313338", "ToolTipText": LIGHT,
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(c))
    for role in ("ButtonText", "WindowText", "Text"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor("#86878c"))
    app.setPalette(palette)
    app.setStyleSheet("""
        QMainWindow, QDialog { background: #1a1b1e; }
        QToolTip { color:#f6f4f0; background:#313338; border:1px solid #53555c; padding:5px; }
        QLabel { background:transparent; }
        QLabel[role="muted"] { color:#a9abb2; font-size:12px; }
        QLabel[role="title"] { color:#f6f4f0; font-size:16px; font-weight:600; }
        QLabel[role="hero"] { color:#f6f4f0; font-size:26px; font-weight:700; }
        QLabel[role="section"] { color:#f6f4f0; font-size:14px; font-weight:600; }
        QLabel[role="accent"] { color:#ff9259; font-weight:600; }
        QLabel[role="number"] { font-family:"JetBrains Mono"; color:#f6f4f0; }
        QLabel[role="warning"] { color:#ffb48d; }
        QPushButton, QToolButton { color:#eeefef; background:#282a2e; border:1px solid #494b52;
            padding:6px 11px; border-radius:6px; min-height:18px; }
        QPushButton[flatTool="true"] { background:transparent; border:1px solid transparent; }
        QPushButton[square="true"] { padding:0; min-height:30px; }
        QPushButton:hover, QToolButton:hover { background:#373940; }
        QPushButton:checked, QToolButton:checked { background:#442e23; color:#ffac7f; border-color:#805439; }
        QPushButton[primary="true"] { background:#ff9259; color:#2c170c; border-color:#ff9259; font-weight:600; }
        QPushButton[primary="true"]:hover { background:#ffa875; }
        QPushButton:disabled, QToolButton:disabled { color:#898a90; background:#202125; border-color:#333439; }
        QPushButton:focus, QToolButton:focus, QComboBox:focus, QAbstractSpinBox:focus, QLineEdit:focus,
        QTextEdit:focus, QPlainTextEdit:focus { border:1px solid #ffad7c; }
        QPushButton#play { min-height:40px; border:0; background:#f6f4f0; border-radius:20px; padding:0; }
        QPushButton#play:hover { background:#ffb48d; }
        QPushButton#play:disabled { background:#777980; }
        QPushButton#ordinal, QPushButton#elapsed { font-family:"JetBrains Mono"; padding:0 1px;
            text-align:left; font-size:18px; font-weight:600; background:transparent; border:0; }
        QPushButton#ordinal { color:#ff9259; }
        QPushButton#elapsed:hover, QPushButton#ordinal:hover { color:#ffb48d; }
        QLineEdit, QAbstractSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
            background:#141518; color:#f6f4f0; border:1px solid #404249; border-radius:5px;
            padding:5px 7px; min-height:18px; selection-color:#24170c; selection-background-color:#ff9259; }
        QComboBox QAbstractItemView, QMenu { background:#222328; color:#f6f4f0; padding:4px;
            border:1px solid #41434a; border-radius:5px; }
        QComboBox QAbstractItemView::item, QMenu::item { padding:6px 15px; }
        QMenu::item:selected { background:#414349; border-radius:4px; }
        QMenu::separator { height:1px; margin:5px; background:#41434a; }
        QCheckBox { spacing:7px; min-height:22px; }
        QCheckBox::indicator { width:14px; height:14px; border-radius:4px;
            border:1px solid #75777e; background:#131418; }
        QCheckBox::indicator:checked { background:#ff9259; border-color:#ffb48d; image:url(studio:check.svg); }
        QCheckBox::indicator:hover { border-color:#ffad7c; }
        QCheckBox::indicator:disabled { border-color:#54555c; }
        QCheckBox::indicator:disabled:checked { background:#93664e; }
        QAbstractSpinBox::up-button, QAbstractSpinBox::down-button { width:18px; background:#2f3036; }
        QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover { background:#484950; }
        QAbstractSpinBox::up-arrow { image:url(studio:up.svg); width:10px; height:6px; }
        QAbstractSpinBox::down-arrow { image:url(studio:down.svg); width:10px; height:6px; }
        QSlider::groove:horizontal { background:#3c3e46; height:4px; border-radius:2px; }
        QSlider::sub-page:horizontal { background:#ff9259; border-radius:2px; }
        QSlider::handle:horizontal { background:#f6f4f0; width:12px; margin:-4px 0; border-radius:6px; }
        QAbstractItemView { background:#16171a; alternate-background-color:#1d1e22;
            border:1px solid #333439; border-radius:5px; outline:none; selection-background-color:#543525;
            selection-color:#ffbc98; gridline-color:#333439; }
        QListWidget#rail, QListWidget#ranges { border:none; background:transparent; }
        QListWidget#rail::item, QListWidget#ranges::item { padding:7px; border-radius:6px; }
        QListWidget#rail::item:selected, QListWidget#ranges::item:selected { background:#3b2a22; color:#ffad80; }
        QHeaderView::section { background:#26282d; color:#c7c6c5; border:0;
            border-right:1px solid #383940; padding:6px; }
        QScrollArea { border:0; background:transparent; }
        QScrollBar:vertical { width:9px; background:transparent; }
        QScrollBar:horizontal { height:9px; background:transparent; }
        QScrollBar::handle { background:#494b52; border-radius:4px; min-width:24px; min-height:24px; }
        QScrollBar::add-line, QScrollBar::sub-line { height:0; width:0; }
        QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
        QTabWidget::pane, QGroupBox { border:1px solid #36373c; border-radius:7px; }
        QGroupBox { padding:13px 7px 7px; margin-top:9px; }
        QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 5px; color:#d8d8da; }
        QTabBar::tab { padding:9px 13px; background:transparent; color:#bbbcc2; border-bottom:2px solid transparent; }
        QTabBar::tab:selected { color:#ffb48d; border-color:#ff9259; }
        QProgressBar { border:none; background:#333439; border-radius:3px; text-align:center; }
        QProgressBar::chunk { background:#ff9259; border-radius:3px; }
        QFrame[frameShape="4"], QFrame[frameShape="5"] { color:#36373c; }
        QWidget#leftRail, QWidget#rightRail { background:#16171a; }
        QWidget#leftRail { border-right:1px solid #333439; }
        QWidget#rightRail { border-left:1px solid #333439; }
        QWidget#header { border-bottom:1px solid #333439; }
        QWidget#console { border-top:1px solid #333439; }
        QWidget#sheet { background:#202125; border:1px solid #37393f; border-radius:10px; }
    """)
