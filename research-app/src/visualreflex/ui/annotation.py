"""Local event annotation and review. UI frame numbers are one-based, both ends included."""
from __future__ import annotations

from dataclasses import astuple
from fractions import Fraction
import json

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QDialog, QFormLayout, QLineEdit,
    QMessageBox, QPlainTextEdit, QScrollArea, QSizePolicy, QSpinBox, QTabWidget,
    QVBoxLayout, QWidget,
)

from ..labels import Label, LabelBook, Revision, STATES
from ..media import EDIT_TAG
from ..project import Project
from ..timing import clock
from ..trace import Trace
from .annotation_history import CHOICES, History
from .annotation_track import TrackEditor
from .controls import Filmstrip, FrameView
from .jobs import FrameWorker, error, run_job
from .guide import context_help
from .theme import button, icon, label, pad, row, fit_window
from .trace import TraceDialog


def _combo():
    w = QComboBox()
    w.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    w.setMinimumContentsLength(4)
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return w


def _edit(hint):
    w = QLineEdit()
    w.setPlaceholderText(hint)
    return w


def _note(text):
    w = label(text, "muted")
    w.setWordWrap(True)
    return w


def _panel():
    page, contents = QScrollArea(), QWidget()
    page.setWidgetResizable(True)
    page.setWidget(contents)
    form = pad(QFormLayout(contents), 14, 9)
    form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.WrapLongRows)
    return page, form


def _source(project, info):
    root, seen = info, set()
    while root["kind"] != "original":
        source = next((p for p in project.parents(root["id"]) if p["role"] == "source"), None)
        if not source or root["id"] in seen:
            raise ValueError("원본 영상 계보가 끊겼거나 순환합니다.")
        seen.add(root["id"])
        root = project.asset(source["parent"])
    return root


_ORIGINS = {"unspecified": "출처 미지정", "simulation": "모의 자료", "recording": "실사 촬영"}


class AnnotationDialog(QDialog):
    def __init__(self, project: Project, asset: str, start: int, stop: int, position: int,
                 parent=None, *, annotation: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("사건 주석과 검수 · VisualReflex Studio")
        self.setMinimumSize(752, 464)
        fit_window(self, 1240, 680)
        self.project, self.asset, self.book = project, asset, LabelBook(project)
        self.info = project.asset(asset)
        self.source = _source(project, self.info)
        self.detached = json.loads(self.source["meta"]).get("studio_tag") == EDIT_TAG
        self.synthetic = self.detached or self.info["kind"] == "composite" or (
            json.loads(self.info["recipe"] or "{}").get("physical_truth") == "invalid")
        self.index, self.path = project.index(asset), project.path(asset)
        self.timeline = self.index.timeline
        self.timeline.check(start, stop)
        self.timeline.check(position, position + 1)
        self.initial = Label("", "", "", start, stop)
        self.revision: Revision | None = None
        self.position, self.cursor = position, position
        self.rgb = self._follow = None
        self._loading = True
        self._token = 0
        self.playing = False
        self.worker = FrameWorker(self)
        self.worker.ready.connect(self._decoded)
        self.worker.failed.connect(self._failed)
        self.timer = QTimer(self, singleShot=True)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._advance)

        self.catalog = _combo()
        self.catalog.activated.connect(self._switch)
        self.new = button("새 주석", self._new, graphic="plus")
        self.state = label("", "accent")
        self.catalog_title = label("사건 목록", "muted")
        head = row(label("사건 주석", "title"), 12, self.catalog_title, self.catalog, self.new,
                   12, self.state, margin=(16, 10, 16, 10), name="header")
        head.layout().setStretch(3, 1)

        self.track = TrackEditor(self.index)
        self.track.changed.connect(self._changed)
        self.track.seekRequested.connect(self.seek)
        self.track.followRequested.connect(self._track_next)
        self.track.analyze.clicked.connect(self._trace)
        QShortcut(QKeySequence("Ctrl+G"), self, activated=self.track.analyze.click)
        self.history = History()
        self.history.action.connect(self.transition)
        self.history.seekRequested.connect(self.seek)
        self.choices = {}
        for key, (name, options) in CHOICES.items():
            combo = self.choices[key] = _combo()
            combo.setAccessibleName(name)
            for value, text in options.items():
                combo.addItem(text, value)
            combo.currentIndexChanged.connect(self._changed)
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(400)
        self.tabs.setMaximumWidth(480)
        self.events_page = self._events_page()
        self.decision_page = self._decision_page()
        self.tabs.addTab(self.events_page, "사건")
        self.tabs.addTab(self.decision_page, "판정·근거")
        self.tabs.addTab(self.track, "위치")
        self.tabs.addTab(self.history, "검수·이력")
        context_help(self, lambda: "ANNOTATION.md#" + ("첫-주석-만들기", "근거와-상태-변경",
                                                       "보간과-추적-제안", "근거와-상태-변경")[
            self.tabs.currentIndex()], self._pause)
        self.tabs.currentChanged.connect(self._tab_changed)
        body = row(self._stage(), self.tabs, margin=(14, 8, 14, 8), spacing=14)
        body.layout().setStretch(0, 2)
        body.layout().setStretch(1, 1)
        self.actor = _edit("이름 또는 가명")
        self.actor.setMaximumWidth(164)
        self.reason = _edit("수정·수정 요청·철회·자체 검수 시 필수")
        self.reset = button("편집 취소", self._undo_changes)
        self.save = button("초안 저장", self.save_draft, graphic="mark", primary=True, tip="작성 중으로 저장   Ctrl+S")
        self.close_btn = button("닫기", self.reject)
        self.feedback = label("", "warning")
        self.feedback.setWordWrap(True)
        foot = row(label("작업자", "muted"), self.actor, 4, label("사유", "muted"), self.reason,
                   12, self.reset, self.save, self.close_btn, margin=(16, 10, 16, 10), name="console")
        layout = pad(QVBoxLayout(self), 0, 0)
        layout.addWidget(head)
        layout.addWidget(body, 1)
        layout.addWidget(row(self.feedback, margin=(18, 0, 18, 7)))
        layout.addWidget(foot)
        QShortcut(QKeySequence.Save, self, activated=self.save.click)

        current = self.book.get(annotation) if annotation else None
        if current and current.asset != asset:
            raise ValueError("선택한 주석이 현재 영상에 속하지 않습니다.")
        self._load(current)
        self.worker.start()
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFocus()
        self.seek(position if not current or current.label.start <= position < current.label.stop
                  else current.label.start)

    def _number(self, optional=False):
        w = QSpinBox()
        w.setRange(0 if optional else 1, len(self.timeline))
        if optional:
            w.setSpecialValueText("미지정")
        w.setMinimumWidth(79)
        return w

    def _events_page(self):
        page, form = _panel()
        self.event_id = _combo()
        self.event_id.setEditable(True)
        # An ID can prefix another ID. Never commit an unchosen completion.
        self.event_id.setCompleter(None)
        self.event_id.setInsertPolicy(QComboBox.NoInsert)
        self.event_id.lineEdit().setPlaceholderText("기존 사건 선택 또는 새 ID 입력")
        self.event_id.editTextChanged.connect(self._changed)
        self.subject = _edit("예  공 B1")
        self.target = _edit("예  보호체 P1 · v1")
        self.a, self.b = self._number(), self._number()
        self.first_seen = self._number(optional=True)
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("보호 영역·장비 조건·가림·판정 단서 등")
        self.notes.setFixedHeight(70)
        form.addRow(label("사건과 대상", "section"))
        form.addRow("사건 ID", self.event_id)
        form.addRow("물체", self.subject)
        form.addRow("보호 대상", self.target)
        form.addRow(_note("같은 사건은 시점이 달라도 ID를 공유하세요. 다른 물체·보호 대상은 새 주석으로 기록합니다."))
        form.addRow("관측 구간", row(self.a, label("–"), self.b, label("장", "muted")))
        self.mark_seen = button("현재 장", lambda: self.first_seen.setValue(self.position + 1))
        form.addRow("첫 가시 장", row(self.first_seen, self.mark_seen,
                                   button("비우기", lambda: self.first_seen.setValue(0), flat=True)))
        for key in ("direction", "movement", "approach", "intervention"):
            form.addRow(CHOICES[key][0], self.choices[key])
        form.addRow("메모", self.notes)
        for w in (self.subject, self.target, self.notes):
            w.textChanged.connect(self._changed)
        for w in (self.a, self.b, self.first_seen):
            w.valueChanged.connect(self._changed)
        return page

    def _decision_page(self):
        page, form = _panel()
        form.addRow(label("판단과 증거", "section"))
        for key in ("outcome", "risk", "coverage", "evidence"):
            form.addRow(CHOICES[key][0], self.choices[key])
        self.reference = _combo()
        self.reference.addItem("다른 원본 선택", None)
        for value in self.project.assets(archived=True):
            if (value["kind"] != "original" or value["id"] == self.source["id"]
                    or json.loads(value["meta"]).get("studio_tag") == EDIT_TAG):
                continue
            role = "참조" if value["role"] == "reference" else "입력"
            text = f"{value['name']}  ·  {role}  ·  {_ORIGINS[value['origin']]}  ·  {value['id'][:8]}"
            self.reference.addItem(text, value["id"])
            self.reference.setItemData(self.reference.count() - 1, text, Qt.ToolTipRole)
        self.reference.currentIndexChanged.connect(self._changed)
        form.addRow("근거 영상", self.reference)
        self.basis = QPlainTextEdit()
        self.basis.setFixedHeight(68)
        self.basis.setPlaceholderText("판단한 근거 또는 판정할 수 없는 사유 · 검수 제출 시 필수")
        self.criterion = _edit("위험 또는 비위험으로 판정한 조건")
        form.addRow("판단 근거", self.basis)
        form.addRow("판정 규칙", self.criterion)
        form.addRow(label("첫 접촉   ·   확인된 값만 입력", "section"))
        self.contact = QCheckBox("시각 범위")
        self.lo, self.hi = self._number(), self._number()
        self.contact_lo = button("현재 → 시작", lambda: self.lo.setValue(self.position + 1))
        self.contact_hi = button("현재 → 끝", lambda: self.hi.setValue(self.position + 1))
        form.addRow(self.contact, row(self.lo, label("–"), self.hi, label("장", "muted")))
        form.addRow("", row(self.contact_lo, self.contact_hi))
        self.region = _edit("측정한 접촉 부위와 기준, 오차")
        form.addRow("실측 접점", self.region)
        form.addRow(_note("장 번호는 1부터 양끝 포함입니다. 표시 시각은 촬영 시계와 다를 수 있습니다."))
        for w in (self.basis, self.criterion, self.region):
            w.textChanged.connect(self._changed)
        self.contact.toggled.connect(self._changed)
        for w in (self.lo, self.hi):
            w.valueChanged.connect(self._changed)
        return page

    def _stage(self):
        self.view = FrameView()
        self.view.set_aspect(float(Fraction(self.index.meta["sar"])))
        self.view.boxDrawn.connect(lambda b: self.track.draw(box=astuple(b)))
        self.view.pointPicked.connect(lambda x, y: self.track.draw(point=(x, y)))
        self.view.setFocusPolicy(Qt.ClickFocus)
        self.mode_buttons = {}
        modes = QButtonGroup(self)
        for name, text in (("pan", "이동"), ("point", "점"), ("box", "박스")):
            b = self.mode_buttons[name] = button(text, lambda _=False, m=name: self._mode(m), flat=True)
            b.setCheckable(True)
            modes.addButton(b)
        self.mode_buttons["pan"].setChecked(True)
        self.pointer = label("", "muted")
        self.pointer.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.view.hovered.connect(lambda x, y: self.pointer.setText(f"x {x}   y {y}" if x >= 0 else ""))
        self.zoom = button("맞춤", lambda: self.view.set_zoom(0), graphic="focus", tip="화면에 맞춤  F")
        self.view.zoomChanged.connect(lambda z: self.zoom.setText(f"{z:.0%}" if z else "맞춤"))
        self.hide_marks = QCheckBox("표시 숨김")
        self.hide_marks.toggled.connect(self._overlay)
        tools = row(*self.mode_buttons.values(), self.zoom, self.hide_marks, self.pointer, spacing=4)
        tools.layout().setStretch(5, 1)
        self.pointer.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        origin = _ORIGINS[self.source["origin"]]
        if self.detached:
            origin = "편집 계보 누락   ·   실제 접촉과 위험 판정 불가"
        elif self.synthetic:
            origin = "합성 계보   ·   실제 접촉과 위험 판정 불가"
        elif self.info["kind"] != "original":
            origin += " 기반 편집본"
        self.name = label(self.info["name"], "section")
        self.name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.name.setToolTip(self.info["name"])
        caption = row(self.name, label(origin, "warning" if self.synthetic else "muted"))
        caption.layout().setStretch(0, 1)
        self.strip = Filmstrip()
        self.strip.set_source(self.timeline, self.index.thumbnails)
        self.strip.seekRequested.connect(self.seek)
        self.strip.rangeChanged.connect(self._range)
        self.ordinal = self._number()
        # Only the seek control may defer its value. Label fields must see
        # the last typed number even when Ctrl+S is pressed before focus moves.
        self.ordinal.setKeyboardTracking(False)
        self.ordinal.setAccessibleName("현재 장 번호")
        self.ordinal.valueChanged.connect(lambda n: self.seek(n - 1))
        self.elapsed = label("", "number")
        self.pts = label("", "muted")
        self.pts.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.prev = button("", lambda: self.seek(self.cursor - 1), graphic="prev", tip="이전 장  ←")
        self.play = button("", self._toggle, graphic="play", tip="구간 재생 / 정지  Space")
        self.next = button("", lambda: self.seek(self.cursor + 1), graphic="next", tip="다음 장  →")
        self.i_btn = button("I  시작", lambda: self._range(self.position, max(self.position + 1, self.b.value())))
        self.o_btn = button("O  끝", lambda: self._range(min(self.position, self.a.value() - 1), self.position + 1))
        self.detail = button("눈금 확대", graphic="search", flat=True, tip="시간 눈금 확대  Z")
        self.detail.setCheckable(True)
        self.detail.toggled.connect(self.strip.set_detail)
        self.total = label(f"/ {len(self.timeline):,}", "muted")
        self.ordinal.setToolTip(f"전체 {len(self.timeline):,}장 중 표시 번호")
        navigation = row(self.ordinal, self.total, None, self.prev, self.play, self.next, None,
                         self.i_btn, self.o_btn, self.detail, spacing=4)
        self.moment = label("", "accent")
        timing = row(self.elapsed, self.pts, self.moment)
        timing.layout().setStretch(1, 1)
        stage = row(caption, tools, self.view, timing, navigation, self.strip, vertical=True)
        stage.layout().setStretch(2, 1)
        return stage

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        compact = width < 940
        self.tabs.setMinimumWidth(372 if compact else 400)
        self.total.setVisible(width >= 880)
        self.i_btn.setText("I" if compact else "I  시작")
        self.o_btn.setText("O" if compact else "O  끝")
        self.i_btn.setToolTip("현재 장으로 관측 시작 설정  I")
        self.o_btn.setToolTip("현재 장으로 관측 끝 설정  O")
        self.detail.setText("" if compact else "눈금 확대")
        self.detail.setFixedWidth(34 if compact else 106)

    def _mode(self, mode):
        self._pause()
        if mode != "pan":
            self.tabs.setCurrentWidget(self.track)
            self.hide_marks.setChecked(False)
        self.view.set_mode(mode)
        self.view.setFocus()

    def _tab_changed(self):
        self._pause()
        if self.tabs.currentWidget() is not self.track:
            self.mode_buttons["pan"].setChecked(True)
            self.view.set_mode("pan")

    def keyPressEvent(self, event):
        if event.modifiers() == Qt.NoModifier:
            key = event.key()
            if key == Qt.Key_Left:
                self.seek(self.cursor - 1)
                return
            if key == Qt.Key_Right:
                self.seek(self.cursor + 1)
                return
            actions = {Qt.Key_Space: self.play, Qt.Key_F: self.zoom, Qt.Key_I: self.i_btn,
                       Qt.Key_O: self.o_btn, Qt.Key_Z: self.detail}
            if key in actions:
                actions[key].click()
                return
        super().keyPressEvent(event)

    def _range(self, start, stop):
        self._pause()
        if self._writable():
            with QSignalBlocker(self.a), QSignalBlocker(self.b):
                self.a.setValue(start + 1)
                self.b.setValue(stop)
            self._changed()
        else:
            self.strip.set_range(self.a.value() - 1, self.b.value())

    def seek(self, i):
        self._pause()
        self._request(max(0, min(len(self.timeline) - 1, i)))

    def _request(self, i, follow=None):
        self.cursor = i
        self._token += 1
        self._follow = follow
        self.rgb = None
        # Cancel any pointer gesture that started on the previously decoded image.
        self.view.set_mode("pan")
        self.view.set_mode(next((m for m, b in self.mode_buttons.items() if b.isChecked()), "pan"))
        self.pts.setText(f"{i+1:,}장 읽는 중…")
        self.view.setEnabled(False)
        self._availability()
        self.worker.request(self._token, self.path, self.index, i)

    def _decoded(self, token, i, rgb):
        if token != self._token:
            return
        self.position, self.rgb = i, rgb
        self.view.set_frame(rgb)
        self.view.setEnabled(True)
        self.strip.set_position(i)
        with QSignalBlocker(self.ordinal):
            self.ordinal.setValue(i + 1)
        t = self.timeline
        self.elapsed.setText(clock(t.times[i]))
        pts = t.stamps[i].pts
        self.pts.setText(f"표시 시각   ·   PTS {pts if pts is not None else '누락'} × {t.base}초"
                         + ("   ·   " + t.issues[i] + " / 재생 시각 추정" if i in t.issues else ""))
        self.pts.setToolTip(self.pts.text())
        self._availability()
        if self._follow:
            previous, box, method = self._follow
            self._follow = None
            if self.track.can_edit():
                self.track.follow(previous, rgb, box, method)
        if self.playing:
            self.timer.start(max(1, min(2_000_000_000, round((t.boundary(i + 1) - t.times[i]) * 1000))))

    def _failed(self, token, message):
        if token == self._token:
            self._pause()
            self._follow = None
            self.rgb = None
            self.view.set_frame(None)
            self.pts.setText("디코드 실패   ·   다른 장을 선택하세요.")
            self._availability()
            error(self, message)

    def _trace(self):
        self._pause()
        start, stop = self.a.value() - 1, self.b.value()
        if start >= stop:
            error(self, "관측 구간을 확인하세요.")
            return
        trace = Trace(self.index, self.info, self.track.track, start, stop)
        if not trace.kinds:
            error(self, "이 구간에서 보이는 물체의 점이나 박스를 먼저 기록하세요.")
            return
        dialog = TraceDialog(trace, self.position, self)
        if dialog.exec():
            self.seek(dialog.plot.i)
        dialog.deleteLater()

    def _track_next(self, method):
        if self.track.can_edit() and self.position + 1 < self.b.value():
            obs = self.track.track.get(self.position)
            if obs and obs.box and self.position + 1 not in self.track.track:
                self._request(self.position + 1, (self.rgb, obs.box, method))

    def _pause(self):
        self.timer.stop()
        if self.playing:
            self.playing = False
            self.play.setIcon(icon("play"))
            self._availability()

    def _toggle(self):
        if self.playing:
            self._pause()
            return
        a, b = self.a.value() - 1, self.b.value()
        if a < b:
            self.playing = True
            self.play.setIcon(icon("pause"))
            self._request(self.position if a <= self.position < b - 1 else a)

    def _advance(self):
        if self.position + 1 >= self.b.value():
            self._pause()
        else:
            self._request(self.position + 1)

    def _overlay(self):
        hidden = self.hide_marks.isChecked()
        self.track.set_marks_visible(not hidden)
        if hidden:
            self.mode_buttons["pan"].setChecked(True)
            self.view.set_mode("pan")
        if hidden or self.rgb is None:
            self.view.set_overlay()
        else:
            self.view.set_overlay(*self.track.overlays())

    def _writable(self):
        return self.revision is None or self.revision.state != "withdrawn"

    def _availability(self):
        edit = self._writable()
        ready = self.rgb is not None and not self.playing
        self.history.frame_ready(ready)
        a, b = self.a.value() - 1, self.b.value()
        self.play.setEnabled(self.playing or (ready and a < b))
        self.prev.setEnabled(self.cursor > 0)
        self.next.setEnabled(self.cursor < len(self.timeline) - 1)
        for w in (self.i_btn, self.o_btn, self.mark_seen):
            w.setEnabled(ready and edit)
        hit = self.choices["outcome"].currentData() == "hit"
        for w in (self.contact_lo, self.contact_hi):
            w.setEnabled(ready and edit and hit and self.contact.isChecked())
        self.track.position(self.position, a, b, ready, edit)
        for mode in ("point", "box"):
            self.mode_buttons[mode].setEnabled(bool(self.track.can_edit()))
        badges = []
        if self.position + 1 == self.first_seen.value():
            badges.append("첫 가시")
        if hit and self.contact.isChecked() and self.lo.value() <= self.position + 1 <= self.hi.value():
            badges.append("접촉 가능 장")
        if self.position in self.track.track:
            badges.append("관측 있음")
        if self.track.pending and self.track.pending[0] == self.position:
            badges.append("미채택 제안")
        self.moment.setText("   ·   ".join(badges))
        self._overlay()

    def _load(self, r):
        self._loading = True
        self._follow = None
        self.revision = r
        self.baseline = value = r.label if r else self.initial
        self.reason.clear()
        self.reason.setEnabled(self._writable())
        self.catalog.clear()
        self.catalog.addItem("새 주석   ·   아직 저장되지 않음", None)
        records = self.book.latest(self.asset)
        self.catalog_title.setText(f"이 영상의 주석   {len(records):,}")
        for rev in reversed(records):
            item = rev.label
            text = (f"{item.event}   ·   {item.subject}  →  {item.target}   ·   "
                    f"{item.start+1}–{item.stop}장   ·   {STATES[rev.state]}")
            self.catalog.addItem(text, rev.id)
            self.catalog.setItemData(self.catalog.count() - 1, text, Qt.ToolTipRole)
        self.catalog.setCurrentIndex(self.catalog.findData(r.id) if r else 0)
        self.event_id.clear()
        self.event_id.addItems(self.book.events())
        self.event_id.setCurrentIndex(-1)
        self.event_id.setEditText(value.event)
        self.subject.setText(value.subject)
        self.target.setText(value.target)
        self.a.setValue(value.start + 1)
        self.b.setValue(value.stop)
        self.first_seen.setValue(0 if value.first_seen is None else value.first_seen + 1)
        self.notes.setPlainText(value.notes)
        for key, combo in self.choices.items():
            combo.setCurrentIndex(combo.findData(getattr(value, key)))
        self.reference.setCurrentIndex(self.reference.findData(value.reference) if value.reference else 0)
        self.basis.setPlainText(value.basis)
        self.criterion.setText(value.criterion)
        self.contact.setChecked(bool(value.contact))
        lo, hi = value.contact or (value.start, value.stop)
        self.lo.setValue(lo + 1)
        self.hi.setValue(hi)
        self.region.setText(value.contact_region)
        self.track.load(value.track)
        self.history.load(self.book.history(r.id) if r else [])
        self.events_page.widget().setEnabled(self._writable())
        self.decision_page.widget().setEnabled(self._writable())
        if not self._writable():
            self.mode_buttons["pan"].setChecked(True)
            self.view.set_mode("pan")
        self._loading = False
        self._changed()

    def _label(self):
        choices = {k: combo.currentData() for k, combo in self.choices.items()}
        hit = choices["outcome"] == "hit"
        first = self.first_seen.value()
        return Label(
            event=self.event_id.currentText(), subject=self.subject.text(), target=self.target.text(),
            start=self.a.value() - 1, stop=self.b.value(), **choices,
            reference=self.reference.currentData() if choices["evidence"] == "reference" else None,
            first_seen=first - 1 if first else None,
            contact=(self.lo.value() - 1, self.hi.value()) if hit and self.contact.isChecked() else None,
            contact_region=self.region.text() if hit else "", basis=self.basis.toPlainText(),
            criterion=self.criterion.text(), notes=self.notes.toPlainText(), track=self.track.track,
        )

    def _dirty(self):
        return bool(self.track.pending or self._label() != self.baseline)

    def _changed(self):
        if self._loading:
            return
        v, r = self._label(), self.revision
        hit = v.outcome == "hit"
        self.contact.setEnabled(hit)
        self.region.setEnabled(hit)
        self.lo.setEnabled(hit and self.contact.isChecked())
        self.hi.setEnabled(hit and self.contact.isChecked())
        self.reference.setEnabled(v.evidence == "reference")
        self.choices["outcome"].setEnabled(not self.synthetic)
        self.choices["risk"].setEnabled(not self.synthetic)
        dirty = self._dirty()
        status = f"v{r.rev}   {STATES[r.state]}" if r else ("새 주석" if self.catalog.count() > 1 else "미작업")
        if dirty:
            status = (status + "   ·   " if r else "") + "저장 전"
        if r and r.stale:
            status += "   ·   재검 필요"
        self.state.setText(status)
        self.save.setEnabled(bool(self._writable() and not self.track.pending
                                  and (dirty or (r and r.stale))))
        self.reset.setEnabled(dirty)
        self.history.status(r, dirty, self._writable())
        if v.start < v.stop:
            self.strip.set_range(v.start, v.stop)
        self._availability()
        warnings = []
        if r and r.stale:
            warnings.append("상위 기록이나 증거가 바뀌었습니다. 원본을 확인하고 재검하세요.")
        if r and r.parent:
            warnings.append(f"상위 {r.parent[:8]} v{r.parent_rev}")
        if r:
            warnings.extend(r.warnings)
        if self.track.pending:
            self.hide_marks.setChecked(False)
            message = "위치 탭에서 미채택 제안을 확인해 채택하거나 버리세요."
        elif v.start >= v.stop:
            message = "관측 구간의 시작 장은 끝 장보다 클 수 없습니다."
        elif warnings:
            message = "   ·   ".join(warnings)
        elif not r:
            message = "사건 ID·물체·보호 대상과 작업자를 입력하고 초안을 저장하세요. 미작업은 비위험을 뜻하지 않습니다."
        elif not self._writable():
            message = "철회된 주석입니다. 검수·이력에서 과거값을 확인할 수 있습니다."
        elif r.state == "returned":
            message = "수정 요청   ·   " + r.reason
        else:
            message = "장 번호는 1부터 양끝 포함   ·   화면 위치와 실측 접점은 별도로 기록하세요."
        self.feedback.setToolTip(message)
        self.feedback.setText(self.fontMetrics().elidedText(message, Qt.ElideRight, max(700, self.width() - 50)))

    def _switch(self, index):
        key = self.catalog.itemData(index)
        old = self.revision.id if self.revision else None
        if key == old:
            return
        if not self._confirm():
            self.catalog.setCurrentIndex(self.catalog.findData(old) if old else 0)
            return
        self._open(key)

    def _new(self):
        if self._confirm():
            self._open(None)

    def _open(self, key):
        try:
            revision = self.book.get(key) if key else None
            self._load(revision)
            self.tabs.setCurrentIndex(0)
            if revision:
                self.seek(revision.label.start)
            else:
                self.event_id.setFocus()
        except Exception as exc:
            error(self, exc)

    def _undo_changes(self):
        self._pause()
        if self._dirty() and QMessageBox.question(
                self, "편집 취소", "저장하지 않은 변경과 위치 제안을 버리시겠어요?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self._load(self.revision)

    def save_draft(self):
        self._pause()
        if self.track.pending:
            self.tabs.setCurrentWidget(self.track)
            return False
        r = self.revision
        if not self._writable():
            return False
        if r and not r.stale and not self._dirty():
            return True
        try:
            result = self.book.save(self.asset, self._label(), self.actor.text(),
                                    annotation=r.id if r else None, expected=r.rev if r else 0,
                                    reason=self.reason.text())
            self._load(result)
            return True
        except Exception as exc:
            error(self, exc)
            return False

    def transition(self, state):
        self._pause()
        r = self.revision
        if not r or self._dirty() or not self._writable():
            return
        try:
            if state == "refresh":
                result = self.book.refresh(r.id, r.rev, self.actor.text())
            elif state in ("submitted", "approved"):
                if self.rgb is None:
                    return
                actor, reason = self.actor.text(), self.reason.text()
                result = run_job(self, "검수 근거 확인", lambda progress:
                                 self.book.transition(r.id, r.rev, state, actor, reason, progress=progress))
                if result is None:
                    return
            else:
                result = self.book.transition(r.id, r.rev, state, self.actor.text(), self.reason.text())
            self._load(result)
        except Exception as exc:
            error(self, exc)

    def _confirm(self):
        self._pause()
        if not self._dirty():
            return True
        ask = QMessageBox(self)
        ask.setWindowTitle("저장하지 않은 주석")
        ask.setText("미채택 위치 제안이 있습니다." if self.track.pending else "저장하지 않은 변경이 있습니다.")
        ask.setInformativeText("버리면 마지막 저장 후의 작업을 되살릴 수 없습니다.")
        save = None if self.track.pending else ask.addButton("초안 저장", QMessageBox.AcceptRole)
        discard = ask.addButton("변경 버리기", QMessageBox.DestructiveRole)
        keep = ask.addButton("돌아가기", QMessageBox.RejectRole)
        ask.setDefaultButton(keep)
        ask.exec()
        choice = ask.clickedButton()
        ask.deleteLater()
        if save and choice == save:
            return self.save_draft()
        return choice == discard

    def done(self, result):
        if self._confirm():
            self._token += 1
            self.worker.stop()
            super().done(result)
