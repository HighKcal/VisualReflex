"""Preview and enqueue multiple image and timing conditions for one interval."""
from fractions import Fraction

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLineEdit, QListWidget,
    QScrollArea, QVBoxLayout, QWidget,
)

from ..effects import Filter
from ..timing import clock
from ..variations import FIELDS, LIMIT, display, prepare_variants, variants
from .controls import FrameView, OutputSlider
from .guide import context_help
from .jobs import run_job
from .theme import button, fit_window, label, pad, row


class VariationsDialog(QDialog):
    def __init__(self, editor, name, recipe):
        super().__init__(editor)
        self.setWindowTitle("화면·시간 조건 조합")
        fit_window(self, 1050, 754)
        context_help(self, "SERIES.md#화면과-시간-조건-조합")
        self.editor, self.name, self.recipe = editor, name, recipe
        self.items, self.choices = [], []
        self.timer = QTimer(self, singleShot=True, interval=160)
        self.timer.timeout.connect(self.refresh)
        self.mode = QComboBox()
        self.mode.setAccessibleName("조합 방식")
        self.mode.addItem("한 항목씩 변경", False)
        self.mode.addItem("모든 조합", True)
        self.baseline = QCheckBox("현재 조건도 포함")
        self.baseline.setChecked(True)
        self.clear = button("입력 지우기", self.reset, flat=True)
        self.fields = {}
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(312)
        scroll.setMaximumWidth(360)
        inputs = QWidget()
        form = pad(QFormLayout(inputs), 10, 8)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for key, title in FIELDS.items():
            default = getattr(recipe, key, getattr(recipe.look, key, None))
            field = self.fields[key] = QLineEdit()
            field.setAccessibleName(title)
            # Let the parser report a long paste instead of accepting a truncated list.
            field.setMaxLength(1024)
            field.setPlaceholderText(f"현재 {display(default)}")
            if key == "fps":
                field.setToolTip("예  원래, 15, 30000/1001")
            elif key == "size":
                field.setToolTip("예  원래, 640×360, 320×180")
            form.addRow(title, field)
            field.textChanged.connect(self.changed)
        scroll.setWidget(inputs)
        self.mode.currentIndexChanged.connect(self.changed)
        self.baseline.toggled.connect(self.changed)
        self.viewer = FrameView()
        self.viewer.set_aspect(float(Fraction(editor.index.meta["sar"])))
        self.viewer.setMinimumSize(200, 96)
        self.slider = OutputSlider(*editor.slider.anchor)
        self.slider.setAccessibleName("조건별 출력 장")
        self.slider.setTracking(False)
        self.slider.valueChanged.connect(self.show_sample)
        self.frame = label("", "number")
        self.frame.setWordWrap(True)
        self.listing = QListWidget()
        self.listing.setAccessibleName("결과 미리보기 목록")
        self.listing.setWordWrap(True)
        self.listing.setTextElideMode(Qt.ElideNone)
        self.listing.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.listing.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.listing.setStyleSheet("QListWidget::item { padding:3px 6px; }")
        self.listing.setMinimumHeight(60)
        self.listing.currentRowChanged.connect(self.pick)
        self.summary = label("", "section")
        self.summary.setWordWrap(True)
        self.warning = label("", "warning")
        self.warning.setWordWrap(True)
        self.confirm = button("검사 후 추가", self.accept, primary=True)
        self.confirm.setDefault(True)
        head = row(label("화면·시간 조건 조합", "title"), None, self.mode, self.baseline, self.clear)
        help_text = label(f"쉼표로 값을 나눕니다. 빈칸은 현재 설정을 유지합니다. 해상도와 FPS는 ‘원래’도 가능합니다. "
                          f"한 번에 최대 {LIMIT}편입니다.", "muted")
        help_text.setWordWrap(True)
        right = pad(QVBoxLayout(), 0, 6)
        right.addWidget(self.viewer, 3)
        right.addWidget(self.slider)
        right.addWidget(self.frame)
        right.addWidget(self.listing, 2)
        right.addWidget(self.summary)
        middle = pad(QHBoxLayout(), 0, 12)
        middle.addWidget(scroll)
        middle.addLayout(right, 1)
        content = pad(QVBoxLayout(self), 14, 8)
        content.addWidget(head)
        content.addWidget(help_text)
        content.addLayout(middle, 1)
        foot = row(self.warning, button("취소", self.reject), self.confirm)
        foot.layout().setStretch(0, 1)
        content.addWidget(foot)
        self.fields["brightness"].setText("-35, 0, 35")
        self.refresh()
        self.fields["brightness"].selectAll()
        self.fields["brightness"].setFocus()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Wrapped labels may become taller on a smaller display.
        QTimer.singleShot(0, self, self._reveal_selection)

    def _reveal_selection(self):
        if item := self.listing.currentItem():
            self.listing.scrollToItem(item)

    def reset(self):
        for field in self.fields.values():
            field.clear()
        self.refresh()

    def changed(self):
        self.confirm.setEnabled(False)
        self.timer.start()

    def values(self):
        return {k: w.text() for k, w in self.fields.items()}

    def refresh(self):
        self.timer.stop()
        self.choices = []
        with QSignalBlocker(self.listing):
            self.listing.clear()
            try:
                self.choices = variants(self.recipe, self.editor.index, self.values(),
                                        combine=self.mode.currentData(), baseline=self.baseline.isChecked())
            except ValueError as exc:
                self.summary.setText("")
                self.warning.setText(str(exc))
                self.frame.setText("조건을 확인하세요.")
                self.viewer.set_frame(None)
                self.slider.setEnabled(False)
                self.confirm.setEnabled(False)
                return
            for i, item in enumerate(self.choices):
                text = f"{i+1:02}   {item.description}    ·    {len(item.schedule):,}장"
                self.listing.addItem(text)
                self.listing.item(i).setToolTip(text)
        count = sum(len(c.schedule) for c in self.choices)
        size = sum(c.rgb_bytes for c in self.choices) / 2**20
        self.summary.setText(f"{len(self.choices)}편   ·   {count:,}장   ·   압축 전 RGB {size:,.1f} MiB")
        self.slider.setEnabled(True)
        self.listing.setCurrentRow(0)

    def pick(self, i):
        if not 0 <= i < len(self.choices):
            return
        self.slider.resample(self.choices[i].schedule)
        self.show_sample()

    def show_sample(self):
        i, j = self.listing.currentRow(), self.slider.value()
        if not 0 <= i < len(self.choices):
            return
        item = self.choices[i]
        editor = self.editor
        try:
            sample = item.schedule[j]
            source = editor.motion_reader if self.recipe.motion else editor.reader
            rgb = source.frame(sample.source)
            output = Filter(item.recipe.look, editor.width_px, editor.height_px)(rgb, j)
            self.viewer.set_frame(output)
            self.frame.setText(f"조건 {i+1:02}  ·  원본 {sample.source+1} → 출력 {j+1}/{len(item.schedule)}  ·  "
                               f"{clock(sample.time)}  ·  {item.width}×{item.height}")
            self.warning.setText("물체 합성의 실제 충돌 정답은 무효입니다." if self.recipe.motion or editor.synthetic
                                 else "출력 후 가시성과 판정 근거를 다시 검수하세요.")
            self.confirm.setEnabled(not self.timer.isActive())
        except Exception as exc:
            self.warning.setText(str(exc))
            self.viewer.set_frame(None)
            self.frame.setText("미리보기 보류")
            self.confirm.setEnabled(False)

    def accept(self):
        if not self.confirm.isEnabled():
            return
        values, combine, baseline = self.values(), self.mode.currentData(), self.baseline.isChecked()
        editor = self.editor
        reserved = [name for name, _ in editor.queue]
        items = run_job(self, "화면·시간 조건 확인", lambda p: prepare_variants(
            editor.project, editor.asset, self.name, self.recipe, values, combine=combine,
            baseline=baseline, reserved=reserved, progress=p))
        if items:
            self.items = items
            super().accept()
