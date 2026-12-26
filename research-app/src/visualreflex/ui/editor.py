"""Non-destructive recipe preview and a persistent per-source render queue."""
from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
import json
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit, QScrollArea, QSpinBox,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..edit import PreparedRenderer, Recipe
from ..effects import COLOR_FIELDS, Filter, Look
from ..media import EDIT_TAG, Cancelled, Reader
from ..project import Project, dumps, title
from ..queuefile import decode_entries, read_queue, write_queue
from ..registration import REASONS
from ..render import render
from ..series import APPROACH, CONTROLS, NAMES, TEMPO_SCOPES, combinations, motion_quality, prepare_series
from ..timing import clock
from ..variations import LIMIT
from .controls import FrameView, OutputSlider
from .jobs import error, run_job
from .motion_editor import MotionEditor
from .guide import context_help
from .theme import button, label, pad, row, fit_window
from .variations import VariationsDialog


class EditVariant(NamedTuple):
    asset: str
    name: str
    recipe: Recipe
    ordinal: int


def spin(lo, hi, default, step=1, digits=0):
    w = QDoubleSpinBox() if digits else QSpinBox()
    if digits:
        w.setDecimals(digits)
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(default)
    w.setKeyboardTracking(False)
    return w


def note(text):
    w = label(text, "muted")
    w.setWordWrap(True)
    return w


class SeriesDialog(QDialog):
    """Choose combinations without changing the working motion or its source."""

    def __init__(self, editor, name, recipe):
        super().__init__(editor)
        self.setWindowTitle("물체 조건 일괄 추가")
        fit_window(self, 620, 478)
        context_help(self, "SERIES.md")
        self.editor, self.name, self.recipe = editor, name, recipe
        self.items = []
        layout = pad(QVBoxLayout(self), 16, 10)
        layout.addWidget(label("경로와 배속", "title"))
        layout.addWidget(note(f"관측 키 {len(recipe.motion.observed)}개와 마스크·복원·화면 조건을 유지합니다. "
                              "2D 합성 경로에는 3D 가정과 실제 접촉 판정을 이어받지 않습니다."))
        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        self.paths = {}
        order = ("front", "left", "right", "copy", "miss_left", "miss_right", "current", "shift_left", "shift_right")
        for i, key in enumerate(order):
            check = self.paths[key] = QCheckBox(NAMES[key])
            check.setChecked(key in {"front", "left", "right"})
            grid.addWidget(check, i // 3, i % 3)
        current = self.paths["current"]
        current.setEnabled(recipe.motion.mode == "move" and recipe.motion.projection is None)
        current.setToolTip("현재 적용한 2D 목표 경로만 사용할 수 있습니다. 가상 3D 경로는 제외됩니다.")
        layout.addLayout(grid)
        self.centre_y = spin(0, 100, 50, 1, 1)
        self.centre_y.setSuffix(" %")
        self.centre_y.setAccessibleName("접근·빗나감 중심 Y")
        layout.addWidget(row(label("접근·빗나감 중심 Y"), self.centre_y,
                             label("원본 위쪽 0% · 아래쪽 100%", "muted"), None))
        self.scope = QComboBox()
        self.scope.setAccessibleName("배속 적용 범위")
        for key, text in TEMPO_SCOPES.items():
            self.scope.addItem(text, key)
        layout.addWidget(row(label("배속 적용 범위"), self.scope, None))
        self.tempos = QLineEdit("1/2, 1, 2")
        self.tempos.setAccessibleName("배속 목록")
        layout.addWidget(row(label("배속"), self.tempos, label("쉼표로 1~6개 구분", "muted")))
        self.timing_hint = note("")
        layout.addWidget(self.timing_hint)
        for text, key in CONTROLS:
            self.paths[key] = QCheckBox(text)
        self.controls_hint = label("", "muted")
        layout.addWidget(row(label("대조 조건", "section"), self.paths["restore"], self.paths["remove"],
                             self.controls_hint, None))
        layout.addStretch()
        self.summary = note("")
        self.confirm = button("검사 후 추가", self.accept, primary=True, name="addSeries")
        self.confirm.setDefault(True)
        footer = row(self.summary, button("취소", self.reject), self.confirm)
        footer.layout().setStretch(0, 1)
        layout.addWidget(footer)
        for key, check in self.paths.items():
            check.setObjectName("series_" + key)
            check.toggled.connect(self._update)
        self.tempos.textChanged.connect(self._update)
        self.scope.currentIndexChanged.connect(self._update)
        self._update()

    def _selected(self):
        return [key for key, check in self.paths.items() if check.isChecked()]

    def _update(self):
        paths = self._selected()
        scope = self.scope.currentData()
        together = scope == "clip"
        self.timing_hint.setText(
            f"현재 저장 배속 {self.recipe.speed}×에 입력값을 곱합니다. 경로를 빠짐없이 보려면 "
            "시간 탭에서 고정 FPS를 비우고 표본 간격을 1로 설정하세요." if together else
            "배경 구간을 유지합니다. 빠르면 끝에 배경만 남고 느리면 경로 앞부분만 보일 수 있습니다.")
        self.controls_hint.setText("배속별로 한 편씩" if together else "배속과 무관하게 한 편씩")
        self.centre_y.setEnabled(bool(APPROACH.intersection(paths)))
        self.tempos.setEnabled(together or any(k not in ("restore", "remove") for k in paths))
        try:
            count = len(combinations(paths, self.tempos.text(), tempo_scope=scope))
            if count > LIMIT:
                raise ValueError(f"한 번에 {LIMIT}편 이하로 나누세요.")
        except ValueError as exc:
            self.summary.setText(str(exc))
            self.confirm.setEnabled(False)
        else:
            self.summary.setText(f"총 {count}편 · 모든 조건을 확인한 뒤 목록에 추가합니다.")
            self.confirm.setEnabled(True)

    def accept(self):
        if not self.confirm.isEnabled():
            return
        self.centre_y.interpretText()
        paths, tempos, centre_y = self._selected(), self.tempos.text(), self.centre_y.value()
        scope = self.scope.currentData()
        project, asset, name, recipe = self.editor.project, self.editor.asset, self.name, self.recipe
        reserved = [name for name, _ in self.editor.queue]
        items = run_job(self, "물체 조건 확인", lambda progress: prepare_series(
            project, asset, name, recipe, paths, tempos, tempo_scope=scope, centre_y=centre_y,
            reserved=reserved, progress=progress))
        if items:
            self.items = items
            super().accept()


class Editor(QDialog):
    @classmethod
    def from_derivative(cls, project: Project, asset: str, ordinal: int, parent=None):
        from ..render import saved_edit
        source, name, recipe = saved_edit(project, asset)
        mapping = project.mapping(asset)
        if not mapping or not 0 <= ordinal < len(mapping):
            raise ValueError("편집본의 원본 대응표를 확인하세요.")
        position = mapping[ordinal][0]
        if not recipe.start <= position < recipe.stop:
            raise ValueError("표시 중인 장이 기록된 부모 구간을 벗어났습니다.")
        return cls(project, source, recipe.start, recipe.stop, position, parent,
                   variant=EditVariant(asset, name, recipe, ordinal))

    def __init__(self, project: Project, asset: str, start: int, stop: int, position: int, parent=None, *,
                 variant: EditVariant | None = None):
        super().__init__(parent)
        self.variant = variant
        self._work_key = "variant:" + variant.asset if variant else "batch"
        self.setWindowTitle(("조건 다시 편집  ·  " + variant.name) if variant else "영상 편집과 일괄 생성 · VisualReflex Studio")
        fit_window(self, 1240, 790)
        context_help(self, lambda: "MOTION.md" if self.tabs.currentIndex() == 3 else
                     "VIDEO.md#편집한-장면에서-조건을-바꾸는-법" if self.variant else "VIDEO.md#비교와-편집")
        self.project, self.asset, self.start, self.stop = project, asset, start, stop
        self.info = project.asset(asset)
        self.index = project.index(asset)
        self.synthetic = (self.info["kind"] == "composite"
                          or (self.info["kind"] == "original" and self.index.meta.get("studio_tag") == EDIT_TAG)
                          or json.loads(self.info["recipe"] or "{}").get("physical_truth") == "invalid")
        self.t = self.index.timeline
        self.t.check(start, stop)
        self.reader = Reader(project.path(asset), self.index)
        self._motion = self.motion_reader = None
        self.width_px, self.height_px = self.index.meta["width"], self.index.meta["height"]
        self._filling = False
        self._last_valid = None
        self.queue = []
        self.created = []
        self.refresh_timer = QTimer(self, singleShot=True, interval=80)
        self.refresh_timer.timeout.connect(self.preview)
        self.a, self.b = FrameView(), FrameView()
        for v in [self.a, self.b]:
            v.set_aspect(float(Fraction(self.index.meta["sar"])))
        self.readout = label("", "number")
        self.out_info = label("", "muted")
        self.readout.setWordWrap(True)
        self.out_info.setWordWrap(True)
        self.out_info.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.warning = label("", "warning")
        self.warning.setWordWrap(True)
        if variant:
            # Seed the exact held ordinal before applying a draft on a different grid.
            schedule = variant.recipe.plan(self.t)
            if variant.ordinal >= len(schedule) or schedule[variant.ordinal].source != position:
                raise ValueError("편집본의 원본 대응표와 생성 시간표가 일치하지 않습니다.")
            self.slider = OutputSlider(schedule, variant.ordinal)
        else:
            self.slider = OutputSlider(self.t.plan(start, stop), position - start)
        self.slider.setAccessibleName("출력 프레임 탐색")
        self.slider.valueChanged.connect(self.preview)
        self.original = QCheckBox("원본 나란히")
        self.original.setChecked(True)
        self.original.toggled.connect(self.a.setVisible)
        self.name = QLineEdit()
        # Qt counts UTF-16 units, while project.title checks 300 Unicode characters.
        self.name.setMaxLength(600)
        self.name.textChanged.connect(self._remember)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["생성 목록", "원본 구간", "출력", "물체"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setMinimumHeight(74)
        self.table.setMaximumHeight(140)
        self.table.cellDoubleClicked.connect(lambda i, _: self.load_entry(i))
        self.table.setToolTip("두 번 클릭 또는 Enter로 같은 구간의 조건 편집 · Delete로 선택 삭제")
        for key in (Qt.Key_Return, Qt.Key_Enter):
            QShortcut(QKeySequence(key), self.table, context=Qt.WidgetShortcut,
                      activated=lambda: self.load_entry(self.table.currentRow()))
        QShortcut(QKeySequence(Qt.Key_Delete), self.table, context=Qt.WidgetShortcut,
                  activated=self.delete_entry)
        self.batch = button("목록 생성", self.render_queue, primary=True, name="renderQueue")
        self.single = button("현재 조건 생성", self.render_current, primary=True, name="renderCurrent")
        self.add = button("목록에 추가", self.enqueue, graphic="plus", name="enqueue")
        self.tabs = QTabWidget()
        self._build_tabs()
        self.tabs.setMinimumWidth(330)
        self.tabs.setMaximumWidth(390)
        self.variants_btn = button("화면·시간 조건 조합…", self.open_variations, name="variations",
                                   tip="밝기·잡음·해상도·저장 시간 등의 조합 추가  Ctrl+J")
        layout = pad(QVBoxLayout(self), (16, 10, 16, 10), 8)
        self.show_list = QCheckBox("생성 목록 보기")
        self.show_list.setToolTip("생성 목록을 접어도 목록 저장과 일괄 생성을 사용할 수 있습니다.")
        self._auto_list = True
        self.show_list.clicked.connect(self._toggle_list)
        self.delete = button("선택 삭제", self.delete_entry, flat=True)
        self.show_list.toggled.connect(self.table.setVisible)
        self.show_list.toggled.connect(self.delete.setVisible)
        self.show_list.setChecked(True)
        layout.addWidget(row(label("조건 다시 편집" if variant else "편집 미리보기", "title"),
                             label(f"원본 {start+1} – {stop}번  ·  {stop-start:,}장", "muted"),
                             None, self.show_list, self.original, button("화면 맞춤", self.fit, flat=True)))
        queue_bar = row(button("목록 읽기", self.load_queue, flat=True, tip="생성 목록 읽기  Ctrl+O"),
                        button("목록 저장", self.save_queue, flat=True, tip="JSON 저장  Ctrl+Shift+S"),
                        self.delete, None, self.batch)
        views = row(self.a, self.b, spacing=3)
        views.setMinimumHeight(100)
        self.a.setToolTip("해당 시각의 원본")
        self.b.setToolTip("현재 조건의 실제 출력 RGB")
        timing = row(self.readout, self.out_info)
        timing.layout().setStretch(0, 1)
        panel = row(views, timing,
                    row(button("", lambda: self.move_by(-1), graphic="prev", tip="이전 출력 장", flat=True),
                        self.slider,
                        button("", lambda: self.move_by(1), graphic="next", tip="다음 출력 장", flat=True)),
                    self.warning, queue_bar, self.table, vertical=True, spacing=5)
        panel.layout().setStretch(0, 1)
        content = pad(QHBoxLayout(), spacing=14)
        content.addWidget(panel, 2)
        content.addWidget(row(self.tabs, self.variants_btn, vertical=True, spacing=6), 1)
        layout.addLayout(content, 1)
        self.save = button("초안 저장", self.save_draft, tip="현재 구간 초안과 생성 목록 저장  Ctrl+S")
        self.discard = button("저장 없이 닫기", lambda: self._finish(QDialog.Rejected))
        self.export_draft = button("초안만 내보내기", lambda: self.save_queue(draft_only=True))
        self.discard.hide()
        self.export_draft.hide()
        self.reset_btn = button("기록 조건 복원" if variant else "조건 초기화", self.reset, flat=True)
        layout.addWidget(row(
            label("영상 이름"), self.name, self.reset_btn,
            self.save, self.add, self.single, button("닫기", self.reject)))
        self.status = note("")
        status_bar = row(self.status, self.export_draft, self.discard)
        status_bar.layout().setStretch(0, 1)
        layout.addWidget(status_bar)
        self.format_note = note("선택 구간만 영상으로 만듭니다. MOV에 RGB8 무손실 PNG와 표시 시각을 저장합니다. "
                                "소리와 화면 주석은 제외합니다. 원본은 그대로 유지됩니다.")
        layout.addWidget(self.format_note)
        self.single.setToolTip(self.format_note.text())
        self.batch.setToolTip(self.format_note.text())
        QShortcut(QKeySequence.Save, self, activated=self.save_draft)
        QShortcut(QKeySequence.SaveAs, self, activated=self.save_queue)
        QShortcut(QKeySequence.Open, self, activated=self.load_queue)
        QShortcut(QKeySequence("Ctrl+M"), self, activated=self.open_series)
        QShortcut(QKeySequence("Ctrl+J"), self, activated=self.open_variations)
        self.reset()
        self._restore()
        self._saved_draft = self._last_valid
        self._saved_queue = self.queue.copy()
        self.rebuild()
        self.preview()
        if self.variant and self._has_draft and not self._queue_error:
            self.status.setText("이 편집본의 초안을 열었습니다. 처음 만들 때의 설정은 ‘기록 조건 복원’으로 불러오세요.")

    def _toggle_list(self):
        self._auto_list = False
        if self.show_list.isChecked() and self.table.currentRow() >= 0:
            self.table.scrollTo(self.table.currentIndex())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.height() < 615
        self.format_note.setVisible(not compact)
        self.table.setMaximumHeight(78 if compact else 140)
        if self._auto_list:
            self.show_list.setChecked(not compact)

    def _restore(self):
        self._key = f"{self.start}:{self.stop}"
        self._work = self.project.work(self.asset, self._work_key, {})
        if not isinstance(self._work, dict) or not isinstance(self._work.get("drafts", {}), dict):
            raise ValueError("저장된 편집 기록의 형식을 확인하세요.")
        self._has_draft = False
        self._queue_error = ""
        try:
            self.queue = decode_entries(self._work.get("items", []), self.index)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            self._queue_error = f"이전 생성 목록을 읽을 수 없습니다. {exc}"
        try:
            saved = self._work.get("drafts", {}).get(self._key)
            latest = self._work.get("draft")
            if latest and (latest["start"], latest["stop"]) == (self.start, self.stop):
                saved = self._work
            if saved:
                name = title(saved.get("title") or self.name.text())
                self.fill(Recipe.from_dict(saved["draft"]))
                self.name.setText(name)
                self._has_draft = True
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
            self.status.setText(f"이 구간의 초안을 열 수 없습니다. {exc}")
        if self._queue_error:
            self.status.setText(self._queue_error)

    def _tab(self, name):
        page = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, name)
        form = pad(QFormLayout(page), 14, 11)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        return form

    def _build_tabs(self):
        form = self._tab("색상·질감")
        self.values = {}
        for name, key, bounds in (*COLOR_FIELDS, ("난수 시드", "seed", (0, 2**31 - 1, 0))):
            field = spin(*bounds)
            field.setObjectName(key)
            field.setAccessibleName(name)
            self.values[key] = field
            form.addRow(name, field)
        self.fixed = QCheckBox("같은 잡음 무늬를 모든 장에 적용")
        form.addRow(self.fixed)
        form.addRow(note("자동 노출이나 실제 센서 잡음을 측정한 값이 아닙니다. 밝기와 잡음은 0~255 화소값 기준입니다."))
        form.addRow(button("밝기 3조건 추가   −35 / 0 / +35", self.series))
        geom = self._tab("화면")
        self.flip = QCheckBox("좌우 반전")
        self.flip.setObjectName("mirror")
        self.crop_check = QCheckBox("자르기")
        self.crop = self._region(geom, self.crop_check, self.width_px, self.height_px)
        geom.addRow(self.flip)
        self.resize_check = QCheckBox("출력 해상도 변경")
        geom.addRow(self.resize_check)
        self.output_size = [spin(1, 16384, n) for n in (self.width_px, self.height_px)]
        geom.addRow("폭 × 높이", row(self.output_size[0], label("×"), self.output_size[1]))
        geom.addRow(row(*[button(text, lambda checked=False, f=f: self.scale_size(f))
                          for text, f in [("원래 크기", 1), ("절반", .5), ("1/4", .25)]]))
        self.cover_check = QCheckBox("검은 사각형 가림")
        self.cover = self._region(geom, self.cover_check, max(1, self.width_px//4), max(1, self.height_px//4))
        geom.addRow(note("자르기는 표시 원본, 가림은 최종 출력 좌표를 씁니다. (0, 0)은 왼쪽 위 경계입니다."))
        time_tab = self._tab("시간")
        self.speed = QLineEdit("1")
        self.speed.setObjectName("speed")
        self.fps = QLineEdit()
        self.fps.setObjectName("fps")
        self.fps.setPlaceholderText("원래 표시 간격 보존")
        self.stride = spin(1, max(1, self.stop - self.start), 1)
        time_tab.addRow("저장 배속", self.speed)
        time_tab.addRow("표본 간격 (장)", self.stride)
        time_tab.addRow("고정 출력 FPS", self.fps)
        time_tab.addRow(note(
            "배속은 1.5 또는 3/2처럼 입력합니다. 2배속은 표시 시간을 절반으로 줄입니다. "
            "표본 간격 2는 한 장씩 건너뛰고 다음 표본까지 앞 장을 유지합니다.\n\n"
            "고정 FPS에는 30, 30000/1001 등 원하는 값을 입력하세요. 각 출력 시각에 이미 보이는 장을 고르므로 "
            "장수가 늘거나 줄 수 있습니다. 마지막 장은 한 주기를 채웁니다. 촬영 중 없던 노출을 만들지 않습니다."))
        obj = self._tab("물체")
        self.motion_note = label("물체 편집 없음", "section")
        self.motion_note.setWordWrap(True)
        self.motion_btn = button("물체 분리와 경로 편집", self.open_motion, primary=True, name="openMotion")
        self.series_btn = button("물체 조건 일괄 추가…", self.open_series, name="motionSeries",
                                 tip="검토한 관측으로 여러 경로·물체 배속 추가  Ctrl+M")
        obj.addRow(self.motion_note)
        obj.addRow(self.motion_btn)
        obj.addRow(self.series_btn)
        self.quality_btn = button("출력 경로 점검", self.check_path, name="checkPath")
        self.next_review = button("다음 확인 장", self.next_path_sample, name="nextPathSample")
        self.quality_note = note("")
        obj.addRow(row(self.quality_btn, self.next_review))
        obj.addRow(self.quality_note)
        obj.addRow(button("물체 편집 해제", lambda: self.set_motion(None)))
        obj.addRow(note(
            "원본에서 물체가 보이는 구간을 선택한 뒤 원래 위치와 새 경로를 지정하세요. "
            "빈 배경이나 주변 픽셀로 지운 자리와 합성 경계를 확인하세요.\n\n"
            "정면·좌우 접근과 빗나가는 모습은 화면상의 합성입니다. 실제 충돌 여부, 접점, 접촉 시각을 승계하지 않습니다."))
        for w in [*self.values.values(), *self.crop, *self.cover, *self.output_size, self.stride]:
            w.valueChanged.connect(self.changed)
        for w in (self.fixed, self.crop_check, self.resize_check, self.cover_check, self.flip):
            w.toggled.connect(self.changed)
        self.speed.textChanged.connect(self.changed)
        self.fps.textChanged.connect(self.changed)

    @staticmethod
    def _region(form, flag, w, h):
        a, b = spin(0, 65535, 0), spin(0, 65535, 0)
        c, d = spin(1, 65535, w), spin(1, 65535, h)
        form.addRow(flag)
        form.addRow("왼쪽 · 위", row(a, b))
        form.addRow("폭 · 높이", row(c, d))
        return [a, b, c, d]

    def changed(self):
        if self._filling:
            return
        self.review_ordinals = []
        self.next_review.setEnabled(False)
        self.quality_note.clear()
        self.quality_note.hide()
        self._remember()
        for check, fields in ((self.crop_check, self.crop), (self.resize_check, self.output_size),
                              (self.cover_check, self.cover)):
            for w in fields:
                w.setEnabled(check.isChecked())
        self.refresh_timer.start()

    def fit(self):
        self.a.set_zoom(0)
        self.b.set_zoom(0)

    def scale_size(self, factor):
        w, h = self.width_px, self.height_px
        if self.crop_check.isChecked():
            w, h = self.crop[2].value(), self.crop[3].value()
        self.resize_check.setChecked(True)
        for field, n in zip(self.output_size, (w, h)):
            field.setValue(max(1, round(n * factor)))

    def move_by(self, count):
        self.slider.setValue(self.slider.value() + count)

    def _recipe_plan(self, *, preview=False):
        def optional(flag, boxes):
            return tuple(w.value() for w in boxes) if flag.isChecked() else None
        look = Look(**{key: widget.value() for key, widget in self.values.items()},
                    fixed_noise=self.fixed.isChecked(), mirror=self.flip.isChecked(),
                    crop=optional(self.crop_check, self.crop), size=optional(self.resize_check, self.output_size),
                    cover=optional(self.cover_check, self.cover))
        look.resolve(self.width_px, self.height_px)
        recipe = Recipe(self.start, self.stop, look, self.speed.text().strip(),
                        self.fps.text().strip() or None, self.stride.value(),
                        self._motion if preview else self.motion)
        if preview and recipe.motion:
            # The dialog owns this motion revision. Keep validating the look,
            # FPS, speed and output size limit when the user moves the slider.
            reader = self.motion_reader
            if reader:
                if (reader.motion is recipe.motion and reader.t is self.t
                        and (reader.start, reader.stop) == (self.start, self.stop)):
                    return recipe, replace(recipe, motion=None).plan(self.t)
                reader.close()
                self.motion_reader = None
            schedule, positions = recipe.prepare(self.t)
            self.motion_reader = PreparedRenderer(self.project, self.asset, self.index, positions)
            return recipe, schedule
        return recipe, recipe.plan(self.t)

    def recipe(self):
        return self._recipe_plan()[0]

    def fill(self, recipe, *, defaults=False):
        # Validate every field before changing any of the current controls.
        if (recipe.start, recipe.stop) != (self.start, self.stop):
            raise ValueError("원본 구간이 다릅니다. 관찰실에서 같은 구간을 선택한 뒤 열어주세요.")
        # A long clip may require adjusting stride before the default is valid.
        if not defaults:
            recipe.plan(self.t)
            recipe.look.resolve(self.width_px, self.height_px)
        regions = ((recipe.look.crop, self.crop_check, self.crop),
                   (recipe.look.cover, self.cover_check, self.cover),
                   (recipe.look.size, self.resize_check, self.output_size))
        fields = [(widget, getattr(recipe.look, key)) for key, widget in self.values.items()]
        fields.append((self.stride, recipe.stride))
        for values, _, widgets in regions:
            if values:
                fields.extend(zip(widgets, values, strict=True))
        for w, value in fields:
            digits = w.decimals() if isinstance(w, QDoubleSpinBox) else 0
            if not w.minimum() <= value <= w.maximum() or round(value, digits) != value:
                name = w.accessibleName() or "입력"
                raise ValueError(f"{name} 값 {value}을 편집기에 정확히 표시할 수 없습니다. "
                                 "목록의 원래 조건은 유지됩니다.")
        speed, fps = str(recipe.speed), str(recipe.fps) if recipe.fps is not None else ""
        if len(speed) > self.speed.maxLength() or len(fps) > self.fps.maxLength():
            raise ValueError("배속 또는 출력 FPS가 입력 길이를 초과합니다.")
        self._filling = True
        try:
            for widget, value in fields:
                widget.setValue(value)
            for values, check, _ in regions:
                check.setChecked(bool(values))
            self.fixed.setChecked(recipe.look.fixed_noise)
            self.flip.setChecked(recipe.look.mirror)
            self.speed.setText(speed)
            self.fps.setText(fps)
            self.set_motion(recipe.motion)
        finally:
            self._filling = False
        self.changed()

    def reset(self):
        if self.variant:
            self.fill(self.variant.recipe)
            self.name.setText(self.variant.name[:290] + " · 변경")
        else:
            self.fill(Recipe(self.start, self.stop), defaults=True)
            self.name.setText(Path(self.info["name"]).stem[:210] + " · 편집")

    def open_motion(self):
        try:
            editor = MotionEditor(self.project, self.asset, self.start, self.stop, self.motion, self)
            if editor.exec():
                self.set_motion(editor.motion)
            editor.deleteLater()
        except Exception as exc:
            error(self, exc)

    @property
    def motion(self):
        # A returned recipe or queue entry must never mutate the preview's keys.
        return self._motion.snapshot() if self._motion else None

    @motion.setter
    def motion(self, value):
        self.set_motion(value)

    def set_motion(self, m):
        if self.motion_reader:
            self.motion_reader.close()
            self.motion_reader = None
        self._motion = m.snapshot() if m else None
        self.series_btn.setEnabled(m is not None)
        self.quality_btn.setEnabled(m is not None)
        if m:
            mode = {"move": "경로 합성", "restore": "원위치 재합성", "remove": "배경 복원"}[m.mode]
            if m.projection:
                mode = "가상 3D 투영"
            extra = "  ·  배경 맞춤" if m.alignment else ""
            self.motion_note.setText(f"{mode}  ·  관측 키 {len(m.observed)}개  ·  물체 {m.tempo}×{extra}")
        else:
            self.motion_note.setText("물체 편집 없음")
        self.changed()

    def check_path(self):
        """Inspect the final sampling grid and crop, including held and dropped inputs."""
        self._commit_spin()
        self.preview()
        if not self.single.isEnabled() or not self._motion:
            return
        index, recipe = self.index, self.recipe()
        q = run_job(self, "출력 경로 점검", lambda progress: motion_quality(index, recipe, progress=progress))
        if not q:
            return
        self.review_ordinals = q["review_ordinals"]
        self.next_review.setEnabled(True)
        lines = [f"출력 {q['frames']}장 · 저장 {recipe.speed}× · 끝 장 시작 {q['last_pts_s']}초",
                 f"원본 생략 {q['source_skipped']}장 · 반복 {q['source_repeated']}장"]
        if q["path_complete"] is not None:
            end = "경로 끝 도달" if q["path_complete"] else "경로 끝 미도달"
            lines += [f"{end} · 배경만 {q['background_only_frames']}장",
                      f"물체 생략 {q['object_skipped']}장 · 반복 {q['object_repeated']}장",
                      f"가림 밖에 박스가 남은 장 {q['box_visible_frames']}/{q['frames']}",
                      f"일부 잘림 {q['clipped_frames']}장 · 화면 밖 {q['outside_frames']}장",
                      f"일부 가림 {q['partially_masked_frames']}장 · 전체 가림 {q['fully_masked_frames']}장",
                      f"목표 크기 최대 {q['max_axis_scale']:.2f}배"]
        lines.append(f"주변 보간 {q['inpaint_frames']}장 · 정렬 보류 출력 {q['alignment_fallback_frames']}장")
        for role, key in (("복원 · 주변 보간", "alignment_fallbacks"),
                          ("물체 · 빈 배경 없이 분리", "object_alignment_fallbacks")):
            for reason, count in q[key].items():
                lines.append(f"{role} · {REASONS[reason]} {count}장")
        lines.append("시각과 박스 기준입니다. 다음 확인 장에서 추적 이탈, 잔상, 가림과 경계를 직접 살펴보세요.")
        self.quality_note.setText("\n".join(lines))
        self.quality_note.show()
        self.preview()

    def next_path_sample(self):
        if self.review_ordinals:
            j = self.slider.value()
            self.slider.setValue(next((n for n in self.review_ordinals if n > j), self.review_ordinals[0]))

    def preview(self):
        self.refresh_timer.stop()
        try:
            recipe, schedule = self._recipe_plan(preview=True)
            n = len(schedule)
            self.slider.resample(schedule)
            j = self.slider.value()
            s = schedule[j]
            rgb = self.reader.frame(s.source)
            self.a.set_frame(rgb)
            if recipe.motion:
                rgb = self.motion_reader.frame(s.source)
            op = Filter(recipe.look, self.width_px, self.height_px)
            output = op(rgb, j)
            self.b.set_frame(output)
            end = schedule[n-1].time + schedule[n-1].duration
            source = f"원본 {s.source+1}"
            if recipe.motion:
                donor = self.motion_reader.prepared.indices(s.source)[0]
                source += f" · 물체 {donor+1}" if donor is not None else " · 배경만"
            self.readout.setText(f"{source} → 출력 {j+1}/{n}   {clock(s.time)}")
            self.out_info.setText(f"{output.shape[1]} × {output.shape[0]}   ·   {float(end):.3f}초")
            caution = ("2D 합성 · 원본의 물리 충돌 정답은 무효입니다." if recipe.motion or self.synthetic else
                       "편집본의 가시성·방향·유효 구간을 다시 검수하세요.")
            if recipe.motion and self.review_ordinals:
                deltas = self.motion_reader.preview_deltas(s.source, j, op, output)
                if not deltas["removal_max_rgb_delta"]:
                    caution += "  제거 전후 RGB가 같습니다."
                if deltas["insertion_max_rgb_delta"] == 0:
                    caution += "  물체를 넣어도 RGB가 같습니다."
            if self.index.meta["warnings"]:
                caution += "  원본 시각·형식 주의 사항은 영상 정보에서 확인하세요."
            self.warning.setText(caution)
            self.single.setEnabled(True)
            self.add.setEnabled(True)
        except Exception as exc:
            self.b.set_frame(None)
            self.readout.setText("미리보기 보류")
            self.out_info.setText("")
            self.warning.setText(str(exc))
            self.single.setEnabled(False)
            self.add.setEnabled(False)

    def _current(self):
        return title(self.name.text()), self.recipe()

    def _remember(self):
        # Input can become invalid again before the preview timer ever fires.
        try:
            self._last_valid = self._current()
        except (TypeError, ValueError, OverflowError):
            self.status.setText("입력값을 확인하세요. 유효한 초안만 저장합니다.")
        else:
            if not self.discard.isVisible():
                if self.variant:
                    self.status.setText("직접 부모 영상에서 새로 생성합니다. 초안과 목록은 이 편집본에 따로 저장합니다.")
                else:
                    self.status.setText("닫을 때 구간별 초안을 저장합니다. 생성 목록은 이 영상의 모든 구간에서 공유합니다.")

    def _commit_spin(self):
        widget = self.focusWidget()
        if isinstance(widget, QAbstractSpinBox):
            widget.interpretText()

    def save_draft(self):
        self._commit_spin()
        try:
            self._last_valid = self._current()
        except (TypeError, ValueError, OverflowError) as exc:
            error(self, f"초안을 저장할 수 없습니다. {exc}")
            return
        if self._persist(explicit=True):
            self.status.setText(f"원본 {self.start+1} – {self.stop}번 초안과 생성 목록을 저장했습니다.")

    def _items(self):
        return [[name, recipe.to_dict()] for name, recipe in self.queue]

    def _persist(self, *, explicit=False, before_render=False):
        draft_changed = self._last_valid != self._saved_draft or (explicit and not self._has_draft)
        queue_changed = self.queue != self._saved_queue
        try:
            if not queue_changed and not draft_changed:
                if (before_render or explicit) and (
                        self.project.work(self.asset, self._work_key, {}) != json.loads(dumps(self._work))):
                    raise ValueError("다른 창에서 작업 기록을 변경했습니다. 최신 작업을 다시 여세요.")
                return True
            if self._queue_error and queue_changed:
                raise ValueError(self._queue_error)
            state = dict(self._work, source_sha256=self.info["sha256"])
            if queue_changed or "items" not in state:
                state["items"] = self._items()
            if draft_changed:
                # Keep the last edited draft at the old location for compatibility.
                drafts = dict(state.get("drafts", {}))
                prev = state.get("draft")
                if prev:
                    key = f"{prev['start']}:{prev['stop']}"
                    drafts[key] = {"title": state.get("title"), "draft": prev}
                drafts.pop(self._key, None)
                name, recipe = self._last_valid
                state.update(title=name, draft=recipe.to_dict(), drafts=drafts)
            self.project.save_work(self.asset, self._work_key, state, expected=self._work)
        except Exception as exc:
            self.discard.show()
            self.export_draft.show()
            self.status.setText("저장 실패 · Ctrl+S로 다시 시도하거나 초안과 목록을 별도로 내보내세요.")
            error(self, f"편집 작업 저장 실패. {exc}")
            return False
        self._work = state
        self._saved_queue = self.queue.copy()
        self._saved_draft = self._last_valid
        self._has_draft |= draft_changed
        self.discard.hide()
        self.export_draft.hide()
        return True

    def rebuild(self):
        self.table.setRowCount(len(self.queue))
        for row_index, (name, recipe) in enumerate(self.queue):
            frames = len(recipe.plan(self.t))
            motion = {"move": "이동", "remove": "제거", "restore": "원위치"}
            for c, text in enumerate((name, f"{recipe.start+1} – {recipe.stop}",
                                      f"{frames:,}장", motion[recipe.motion.mode] if recipe.motion else "없음")):
                item = QTableWidgetItem(text)
                item.setToolTip(name)
                self.table.setItem(row_index, c, item)
        self.batch.setEnabled(bool(self.queue))
        self.batch.setText(f"목록 생성 ({len(self.queue)})")

    def _queue_changed(self):
        self.rebuild()
        return self._persist()

    def enqueue(self):
        try:
            name, recipe = self._current()
            self.queue.append((name, recipe))
            self._queue_changed()
            self.table.selectRow(len(self.queue) - 1)
            self.table.scrollToBottom()
        except Exception as exc:
            error(self, exc)

    def series(self):
        try:
            name, recipe = self._current()
            self.queue.extend((f"{name[:285]} · 밝기 {b:+}", replace(recipe, look=replace(recipe.look, brightness=b)))
                              for b in (-35, 0, 35))
            self._queue_changed()
        except Exception as exc:
            error(self, exc)

    def open_series(self):
        self._add_conditions(SeriesDialog, "물체")

    def open_variations(self):
        self._add_conditions(VariationsDialog, "화면·시간")

    def _add_conditions(self, dialog_type, label):
        self._commit_spin()
        try:
            if dialog_type is SeriesDialog and not self._motion:
                raise ValueError("물체 분리와 경로 편집에서 원본 관측 키를 먼저 적용하세요.")
            if self._queue_error:
                raise ValueError(self._queue_error)
            if self._work.get("source_sha256", self.info["sha256"]) != self.info["sha256"]:
                raise ValueError("편집 기록과 현재 원본의 내용 지문이 다릅니다.")
            if dialog_type is VariationsDialog:
                self.preview()
                if not self.single.isEnabled():
                    raise ValueError(self.warning.text())
            dialog = dialog_type(self, *self._current())
            try:
                if not dialog.exec():
                    return
                items = dialog.items
            finally:
                dialog.deleteLater()
            original = self.queue
            self.queue = original + items
            if not self._persist():
                self.queue = original
                return
            self.rebuild()
            self._inspect_entry(len(original))
            self.status.setText(f"{label} 조건 {len(items)}개를 추가했습니다. Enter로 확인하고 목록 생성을 누르세요.")
        except Exception as exc:
            error(self, exc)

    def _inspect_entry(self, i):
        if 0 <= i < len(self.queue):
            if not self.show_list.isChecked():
                self.show_list.click()
            self.table.selectRow(i)
            self.table.setFocus()
            self.table.scrollToItem(self.table.item(i, 0))

    def load_entry(self, i):
        if not 0 <= i < len(self.queue):
            return
        name, recipe = self.queue[i]
        try:
            self.fill(recipe)
            self.name.setText(name)
        except (ValueError, TypeError, OverflowError) as exc:
            if self.refresh_timer.isActive():
                self.preview()
            self.warning.setText(str(exc))

    def delete_entry(self):
        i = self.table.currentRow()
        if 0 <= i < len(self.queue):
            self.queue.pop(i)
            self._queue_changed()

    def save_queue(self, *, draft_only=False):
        self._commit_spin()
        target = "draft.json" if draft_only else "edits.json"
        path, _ = QFileDialog.getSaveFileName(self, "편집 조건 저장", target, "JSON (*.json)")
        if not path:
            return
        try:
            entries = [] if draft_only else self.queue
            try:
                draft = self._last_valid if draft_only and self._last_valid else self._current()
            except (ValueError, TypeError, OverflowError):
                if not entries:
                    raise
                draft = None
            write_queue(Path(path), self.project, self.asset, self.index, entries, draft)
        except Exception as exc:
            error(self, exc)

    def load_queue(self):
        path, _ = QFileDialog.getOpenFileName(self, "같은 원본의 조건 읽기", "", "JSON (*.json)")
        if not path:
            return
        try:
            entries, changed = read_queue(Path(path), self.project, self.asset, self.index)
            first = len(self.queue)
            self.queue.extend(entries)
            saved = self._queue_changed()
            self._inspect_entry(first)
            if saved and changed:
                self.status.setText(f"편집 계보와 일치하는 이 프로젝트의 배경 {changed}개를 연결했습니다. 생성 전 확인하세요.")
        except Exception as exc:
            error(self, exc)

    def render_current(self):
        try:
            items = [self._current()]
        except Exception as exc:
            error(self, exc)
            return
        self._render(items, False)

    def render_queue(self):
        self._render(self.queue[:], True)

    def _render(self, items, queued):
        if not items:
            return
        self.refresh_timer.stop()
        if not self._persist(before_render=True):
            return
        failures, succeeded = [], []

        def generate(progress):
            for i, (name, recipe) in enumerate(items):
                def tick(phase, n, total):
                    progress(f"{i+1}/{len(items)}  ·  {name}  ·  {phase}", n, total)
                try:
                    key = render(self.project, self.asset, name, recipe, tick)
                    succeeded.append((i, key))
                except Cancelled:
                    raise
                except Exception as exc:
                    failures.append(f"{name}  ·  {exc}")

        run_job(self, "파생 영상 만들기", generate)
        self.created.extend(key for _, key in succeeded)
        if queued and succeeded:
            for i, _ in reversed(succeeded):
                self.queue.pop(i)
            if not self._queue_changed():
                return
        if failures:
            error(self, f"{len(succeeded)}개 완료, {len(failures)}개 실패\n\n" + "\n".join(failures))
        if len(succeeded) == len(items):
            self.accept()
        else:
            self.warning.setText(f"{len(succeeded)}개 저장 완료. 미완료 조건을 확인하세요.")

    def done(self, result):
        self._commit_spin()
        if self._persist():
            self._finish(result)

    def _finish(self, result):
        self.refresh_timer.stop()
        self.reader.close()
        if self.motion_reader:
            self.motion_reader.close()
        super().done(result)
