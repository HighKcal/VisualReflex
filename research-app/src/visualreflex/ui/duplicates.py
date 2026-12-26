"""Side-by-side, human-reviewed duplicate suggestions."""
from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
import json

from PySide6.QtCore import QSize, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QDialog, QHBoxLayout, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QSizePolicy, QSlider, QSpinBox, QStyle,
    QStyledItemDelegate,
    QVBoxLayout, QWidget,
)

from ..duplicates import (
    compare_pair, find_duplicates, known_pairs, original_pair, preview, sample_pairs, save_decision,
)
from .controls import FrameView
from .jobs import error, run_job
from .guide import context_help
from .theme import ACCENT, DIM, LIGHT, button, label, pad, row, fit_window

_DECISIONS = {None: "미결", "together": "같은 묶음", "separate": "별개"}
_KINDS = {"file": "파일 일치", "frames": "연속 지문", "visual": "화면 유사", "manual": "직접 비교"}


def _caption(asset):
    parts = ["원본" if asset["kind"] == "original" else "파생"]
    if asset["role"] == "reference":
        parts.append("참조")
    if asset["archived"]:
        parts.append("보관")
    return " · ".join(parts)


def _shrink(w):
    w.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return w


def _line(*widgets, grow):
    line = row(*widgets)
    line.layout().setStretch(grow, 1)
    return line


class _PairRows(QStyledItemDelegate):
    """Keep both names visible even when the first one needs elision."""

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        selected = bool(option.state & QStyle.State_Selected)
        if selected:
            painter.fillRect(rect, QColor("#3b2a22"))
            painter.fillRect(rect.left(), rect.top(), 3, rect.height(), QColor(ACCENT))
        elif option.state & QStyle.State_MouseOver:
            painter.fillRect(rect, QColor("#25262b"))
        font = painter.font()
        for n, value in enumerate(index.data().split("\n")[:3]):
            font.setBold(n == 0)
            painter.setFont(font)
            color = (ACCENT if selected else DIM) if n == 0 else LIGHT
            painter.setPen(QColor(color))
            text = QFontMetrics(font).elidedText(value, Qt.ElideMiddle, rect.width() - 26)
            painter.drawText(rect.left() + 12, rect.top() + 20 + n * 21, text)
        painter.fillRect(rect.left(), rect.bottom(), rect.width(), 1, QColor("#303137"))
        painter.restore()


class _Pick(QDialog):
    def __init__(self, assets, current, parent):
        super().__init__(parent)
        self.setWindowTitle("영상 두 편 직접 선택")
        self.resize(580, 240)
        layout = pad(QVBoxLayout(self), 18, 10)
        layout.addWidget(label("보관·참조 영상도 선택할 수 있습니다. 이름이나 ID로 검색하세요.", "muted"))
        self.choices = []
        for i, side in enumerate("AB"):
            choice = QComboBox()
            choice.setAccessibleName(f"영상 {side}")
            choice.setEditable(True)
            choice.setInsertPolicy(QComboBox.NoInsert)
            choice.completer().setCompletionMode(QCompleter.PopupCompletion)
            choice.completer().setFilterMode(Qt.MatchContains)
            choice.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            for key, asset in assets.items():
                text = f"{asset['name']}   ·   {_caption(asset)}   ·   {key[:10]}"
                choice.addItem(text, key)
            choice.setCurrentIndex(choice.findData(current[i]) if current else i)
            layout.addWidget(row(label(side, "accent"), choice))
            self.choices.append(choice)
        self.explain = label("", "warning")
        layout.addWidget(self.explain)
        layout.addWidget(row(None, button("취소", self.reject), button("비교하기", self.accept, primary=True)))

    def accept(self):
        self.keys = [c.itemData(c.findText(c.currentText())) for c in self.choices]
        if not all(self.keys) or self.keys[0] == self.keys[1]:
            self.explain.setText("목록에서 서로 다른 영상 두 편을 선택하세요.")
            return
        super().accept()


class _Side(QWidget):
    def __init__(self, side):
        super().__init__()
        layout = pad(QVBoxLayout(self), 0, 5)
        self.name = _shrink(label("", "section"))
        self.info = _shrink(label("", "muted"))
        layout.addWidget(_line(label(side, "accent"), self.name, grow=1))
        layout.addWidget(self.info)
        self.view = FrameView()
        self.view.setAccessibleName(f"영상 {side} 대조 화면")
        self.view.setMinimumSize(160, 100)
        layout.addWidget(self.view, 1)
        self.spin = QSpinBox()
        self.spin.setAccessibleName(f"영상 {side} 원본 프레임")
        self.spin.setKeyboardTracking(False)
        self.readout = _shrink(label("", "muted"))
        layout.addWidget(_line(label("프레임"), self.spin, self.readout, grow=2))
        self.rgb = None

    def set_asset(self, asset):
        self.asset = asset["id"]
        meta = json.loads(asset["meta"])
        self.sar = float(Fraction(meta["sar"]))
        self.aspect = self.sar * meta["width"] / meta["height"]
        self.name.setText(asset["name"])
        detail = (f"{_caption(asset)}  ·  {meta['width']}×{meta['height']}  ·  {asset['frames']:,}장"
                  f"  ·  {self.asset[:8]}")
        tip = (f"{asset['name']}\n{detail}  ·  스트림 {meta['stream']}\n"
               f"세션 {asset['session'] or '미기록'}\nSHA-256  {asset['sha256']}")
        self.info.setText(detail)
        self.name.setToolTip(tip)
        self.info.setToolTip(tip)
        with QSignalBlocker(self.spin):
            self.spin.setRange(1, asset["frames"])
        self.view.set_zoom(0)

    def show_image(self, rgb, text, flip=False):
        self.rgb = rgb
        self.readout.setText(text)
        self.readout.setToolTip(text)
        if rgb is not None:
            self.view.set_aspect(self.aspect * rgb.shape[0] / rgb.shape[1])
        self.view.set_frame(rgb[:, ::-1] if flip and rgb is not None else rgb)


class DuplicateDialog(QDialog):
    """Search never changes decisions. Each write is committed on its own."""
    def __init__(self, project, parent=None):
        super().__init__(parent)
        self.setWindowTitle("중복 검수 · VisualReflex Studio")
        fit_window(self, 1200, 755)
        context_help(self, "DUPLICATES.md")
        self.project = project
        self.changed = False
        self.drafts = {}
        self.assets = {a["id"]: a for a in project.rows("""
            SELECT id,name,frames,sha256,kind,role,archived,session,meta FROM assets ORDER BY name,id
        """)}
        self.pairs = {p.key: p for p in known_pairs(project)}
        self.current = None
        self.searched = False
        outer = pad(QVBoxLayout(self), 18, 12)
        self.count = label("", "muted")
        self.pick = button("두 편 직접 선택", self._pick)
        self.find = button("유사 후보 찾기", self.scan, primary=True)
        self.pick.setEnabled(len(self.assets) > 1)
        self.find.setEnabled(len(self.assets) > 1)
        outer.addWidget(row(label("중복 검수", "title"), 8, self.count, None, self.pick, self.find))
        layout = pad(QHBoxLayout(), 0, 16)
        outer.addLayout(layout, 1)
        rail = pad(QVBoxLayout(), 0, 8)
        self.filter = QComboBox()
        self.filter.setAccessibleName("확인 결과별 보기")
        self.filter.addItem("모든 상태", "all")
        for key, title in _DECISIONS.items():
            self.filter.addItem(title, key)
        self.search = QLineEdit()
        self.search.setPlaceholderText("이름 · 세션 · 메모 검색")
        self.search.setClearButtonEnabled(True)
        rail.addWidget(self.filter)
        rail.addWidget(self.search)
        self.list = QListWidget()
        self.list.setMinimumWidth(226)
        self.list.setMaximumWidth(315)
        self.list.setAccessibleName("중복 검수 목록")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setUniformItemSizes(True)
        self.list.setItemDelegate(_PairRows(self.list))
        self.list.setMouseTracking(True)
        rail.addWidget(self.list, 1)
        layout.addLayout(rail, 1)
        self.empty = label("", "muted")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty, 3)
        self.panel = QWidget()
        layout.addWidget(self.panel, 3)
        detail = pad(QVBoxLayout(self.panel), 0, 8)
        self.head = label("", "accent")
        self.state = label("", "section")
        detail.addWidget(row(self.head, None, self.state))
        self.reason = label("", "muted")
        self.reason.setWordWrap(True)
        detail.addWidget(self.reason)
        self.sides = [_Side("A"), _Side("B")]
        sides = pad(QHBoxLayout(), 0, 10)
        for side in self.sides:
            sides.addWidget(side, 1)
            side.spin.valueChanged.connect(self._cached)
        detail.addLayout(sides, 1)
        self.sample = QSlider(Qt.Horizontal)
        self.sample.setAccessibleName("대조할 표본")
        self.sample_note = label("", "number")
        self.mirror = QCheckBox("B 좌우 반전")
        self.mirror.setToolTip("비교 화면의 B만 반전합니다. 영상에는 저장하지 않습니다.")
        self.mirror.toggled.connect(self._flip)
        self.actual = button("지정한 장 원본 보기", self._originals)
        detail.addWidget(row(self.sample_note, self.sample, self.mirror, self.actual))
        self.hint = label("", "muted")
        self.hint.setWordWrap(True)
        detail.addWidget(self.hint)
        self.decision = QComboBox()
        self.decision.setAccessibleName("두 영상 확인 결과")
        for key, title in _DECISIONS.items():
            self.decision.addItem(title, key)
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("촬영 세션, 시점, 겹치는 구간 등 판단 근거를 적으세요.")
        self.note.setAccessibleName("검수 메모")
        self.note.setFixedHeight(64)
        self.save = button("확인 결과 저장", self._save, primary=True)
        self.notice = _shrink(label("", "warning"))
        detail.addWidget(_line(label("확인 결과", "section"), self.decision, self.notice, self.save, grow=2))
        detail.addWidget(self.note)
        tip = _shrink(label("같은 묶음은 분할 시 함께 둡니다. 별개로 표시해도 공통 원본 등 다른 연결은 유지됩니다.", "muted"))
        tip.setToolTip(tip.text())
        outer.addWidget(_line(tip, button("닫기", self.accept), grow=0))
        self.list.currentItemChanged.connect(self._choose)
        self.sample.valueChanged.connect(self._sample)
        self.decision.currentIndexChanged.connect(self._editing)
        self.note.textChanged.connect(self._editing)
        self.filter.currentIndexChanged.connect(self._refresh)
        self.search.textChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self, *_args, selected=None):
        selected = selected or (self.current.key if self.current else None)
        needle = self.search.text().strip().casefold()
        status = self.filter.currentData()
        with QSignalBlocker(self.list):
            self.list.clear()
            active = 0
            for key, p in self.pairs.items():
                if status != "all" and p.decision != status:
                    continue
                a, b = self.assets[p.a], self.assets[p.b]
                fields = [a["name"], b["name"], a["session"], b["session"], p.note, *key]
                if needle and not any(needle in value.casefold() for value in fields):
                    continue
                kind = _KINDS[p.kind] if p.score is None else f"유사 {p.score:.1f}점"
                line = f"{kind}   ·   {_DECISIONS[p.decision]}"
                names = [v["name"].replace("\n", " ") for v in (a, b)]
                item = QListWidgetItem(f"{line}\n{names[0]}\n{names[1]}")
                item.setSizeHint(QSize(100, 76))
                item.setToolTip(f"{a['name']}\n{b['name']}\n{p.note}")
                item.setData(Qt.UserRole, key)
                if key == selected:
                    active = self.list.count()
                self.list.addItem(item)
            self.list.setCurrentRow(active if self.list.count() else -1)
        self.count.setText(f"영상 {len(self.assets):,}편  ·  {self.list.count():,} / {len(self.pairs):,}쌍"
                           + ("" if self.searched else "  ·  등록 지문과 저장 결과"))
        self._choose(self.list.currentItem())

    def _pick(self):
        dialog = _Pick(self.assets, (self.current.a, self.current.b) if self.current else None, self)
        if dialog.exec():
            self.open_pair(*dialog.keys)
        dialog.deleteLater()

    def open_pair(self, a, b):
        pair = run_job(self, "두 영상 대조", lambda update: compare_pair(self.project, a, b, update))
        if pair is not None:
            self.pairs[pair.key] = pair
            with QSignalBlocker(self.search), QSignalBlocker(self.filter):
                self.search.clear()
                self.filter.setCurrentIndex(0)
            self._refresh(selected=pair.key)

    def scan(self):
        results = run_job(self, "중복 후보 탐색", lambda update: find_duplicates(self.project, update))
        if results is not None:
            keep = {k: p for k, p in self.pairs.items() if k in self.drafts or p.kind == "manual"}
            self.pairs = {p.key: p for p in results}
            for k, pair in keep.items():
                self.pairs.setdefault(k, pair)
            self.searched = True
            self._refresh()

    def _choose(self, item, *_):
        self.empty.setVisible(item is None)
        self.panel.setVisible(item is not None)
        if item is None:
            self.current = None
            if len(self.assets) < 2:
                text = "영상 두 편 이상을 등록하면 비교할 수 있습니다."
            elif self.pairs:
                text = "검색 조건에 맞는 영상 쌍이 없습니다."
            elif self.searched:
                text = "기준을 통과한 후보가 없습니다.\n짧은 겹침이나 다른 시점은 두 편을 직접 골라 확인하세요."
            else:
                text = "등록 지문이 같은 파일이나 저장된 결과가 없습니다.\n유사 후보를 찾거나 두 편을 직접 선택하세요."
            self.empty.setText(text)
            return
        key = tuple(item.data(Qt.UserRole))
        pair = self.pairs[key]
        if self.current == pair:
            return
        self.current = pair
        for side, asset in zip(self.sides, (pair.a, pair.b)):
            side.set_asset(self.assets[asset])
        self.samples = sample_pairs(self.project, pair)
        self.state.setText("자동 묶음" if pair.locked else _DECISIONS[pair.decision])
        self.state.setToolTip(pair.updated or "")
        self._explain()
        decision, note, _ = self.drafts.get(key, (pair.decision, pair.note, pair.updated))
        with QSignalBlocker(self.decision), QSignalBlocker(self.note):
            self.decision.setCurrentIndex(self.decision.findData(decision))
            self.decision.setEnabled(not pair.locked)
            self.note.setPlainText(note)
        self._editing()
        with QSignalBlocker(self.mirror), QSignalBlocker(self.sample):
            self.mirror.setChecked(pair.mirrored)
            self.sample.setRange(0, len(self.samples) - 1)
            self.sample.setValue(len(self.samples) // 2)
        self._sample(self.sample.value())

    def _explain(self):
        p = self.current
        if p.locked:
            title = "등록 SHA-256 일치"
            text = "파일 지문이 같아 분할 시 항상 함께 둡니다. 스트림이 다르면 화면은 다를 수 있습니다."
        elif p.kind == "frames":
            (a, b), (x, y) = self.samples[0], self.samples[-1]
            title = f"연속 프레임 지문 일치   ·   {x - a + 1:,}장"
            text = (f"A {a+1:,}~{x+1:,}장과 B {b+1:,}~{y+1:,}장의 RGB 검사값이 같습니다. "
                    "표시 시각과 실제 사건은 따로 확인하세요.")
        elif p.kind == "visual":
            title = f"화면 유사도 {p.score:.1f}점   ·   순서가 맞는 표본 {len(self.samples)}쌍"
            text = (f"{'좌우 반전' if p.mirrored else '원래 방향'} 대조   ·   색 차이 RMS {p.rms:.1f} / 255"
                    f"   ·   시간 변화 유사도 {p.agreement:.2f}   ·   점수는 같은 사건일 확률을 뜻하지 않습니다.")
        else:
            title = "직접 비교"
            text = ("저장한 확인 기록입니다. 유사 후보 찾기로 화면을 다시 대조할 수 있습니다."
                    if p.updated and not self.searched else
                    "자동 일치 근거가 부족합니다. 촬영 시점이 다르거나 겹치는 구간이 짧으면 놓칠 수 있습니다.")
        self.head.setText(title)
        self.reason.setText(text)

    def _sample(self, n):
        if not self.current:
            return
        for side, i in zip(self.sides, self.samples[n]):
            with QSignalBlocker(side.spin):
                side.spin.setValue(i + 1)
        self.sample_note.setText(f"표본 {n+1} / {len(self.samples)}")
        self._cached()

    def _cached(self, *_):
        if not self.current:
            return
        for i, side in enumerate(self.sides):
            try:
                index, image = preview(self.project, side.asset, side.spin.value() - 1)
                side.show_image(image, f"저장 표본 {index+1:,}장", i == 1 and self.mirror.isChecked())
            except Exception as exc:
                side.show_image(None, str(exc))
        mode = "상대 위치" if self.current.kind in ("manual", "file") else "대응 위치"
        self.hint.setText(f"{mode} 근처의 저장 표본입니다. 지정한 장과 다를 수 있습니다. "
                          "정확한 픽셀은 원본 보기로 확인하세요.")

    def _flip(self, enabled):
        side = self.sides[1]
        side.show_image(side.rgb, side.readout.text(), enabled)

    def _originals(self):
        numbers = tuple(side.spin.value() - 1 for side in self.sides)
        pair = self.current
        result = run_job(self, "원본 확인", lambda update: original_pair(self.project, pair, numbers, update))
        if result is not None:
            for i, (side, rgb) in enumerate(zip(self.sides, result)):
                side.show_image(rgb, f"원본 {numbers[i]+1:,}장", i == 1 and self.mirror.isChecked())
            self.hint.setText("파일 지문과 지정한 두 장을 확인했습니다. 휠로 확대하고 드래그해 살펴보세요.")

    def _editing(self, *_):
        p = self.current
        if not p:
            return
        decision, text = self.decision.currentData(), self.note.toPlainText()
        self.note.setEnabled(decision is not None)
        dirty = decision != p.decision or (decision is not None and text != p.note)
        if dirty:
            stamp = self.drafts[p.key][2] if p.key in self.drafts else p.updated
            self.drafts[p.key] = (decision, text, stamp)
        else:
            self.drafts.pop(p.key, None)
        self.save.setEnabled(dirty)
        if dirty and decision is None:
            msg = "저장하면 이 쌍의 기록과 메모가 지워집니다."
        elif dirty:
            msg = "저장 전"
        else:
            msg = "저장됨" if p.updated else ""
        self.notice.setText(msg)
        self.notice.setToolTip(msg)

    def _save(self):
        p = self.current
        choice = self.decision.currentData()
        text = self.note.toPlainText() if choice is not None else ""
        try:
            saved = save_decision(self.project, *p.key, choice, text, expected_updated=self.drafts[p.key][2])
        except Exception as exc:
            error(self, exc)
            return
        self.changed = True
        self.drafts.pop(p.key, None)
        self.pairs[p.key] = replace(p, decision=saved.decision, note=saved.note, updated=saved.updated)
        self._refresh()

    def done(self, result):
        if self.drafts:
            reply = QMessageBox.question(
                self, "저장 전인 검수 결과", f"{len(self.drafts)}쌍의 저장 전 변경을 버리고 닫을까요?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if reply != QMessageBox.Yes:
                return
        super().done(result)
