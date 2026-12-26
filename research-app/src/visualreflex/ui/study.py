"""Independent reading of original media, separate from annotation editing."""
from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from html import escape

from PySide6.QtCore import QSignalBlocker, QStringListModel, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QCompleter, QDialog, QFormLayout, QGridLayout, QLineEdit, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QTabWidget, QTextBrowser,
    QVBoxLayout, QWidget,
)

from .. import fitness_time, study
from ..capture import REFERENCE, STATUS, validate_capture
from ..labels import OUTCOMES, RISKS
from ..media import check_files, file_identity
from ..project import Conflict, IntegrityError, Project
from ..study_log import BASE_DIRECTIONS, known_direction, validate_answer
from ..timing import Sync, clock
from .compare import _Position
from .controls import FrameView
from .guide import context_help
from .jobs import FrameWorker, error, run_job
from .theme import ACCENT, button, fit_window, icon, label, pad, row


_STATE = {"pending": "판독 대기", "single": "한 명 제출", "disputed": "불일치 · 조정 대기",
          "agreed": "두 판독 일치", "adjudicated": "조정 완료", "conflict": "판정 충돌 · 보류",
          "stale": "근거 변경 · 재검 필요"}
_EVIDENCE = {"video": "원본 영상", "multiview": "복수 시점", "measurement": "계측",
             "simulation": "모의 자료", "none": "근거 부족"}
_CHOICES = {
    "outcome": ("접촉", OUTCOMES),
    "risk": ("위험", RISKS),
    "passage": ("비접촉 통과", {"unknown": "판단 불가", "near": "근접", "far": "원거리"}),
    "anchor_kind": ("위험 기준", {"unknown": "판단 불가", "contact": "접촉", "boundary": "경계",
                                 "closest": "최접근", "intervention": "개입", "other": "기타"}),
}


def _interval(start, stop):
    return f"{start + 1}~{stop}장  ·  저장 [{start}, {stop})"


class _CaptureReadout(QPushButton):
    """Keep exact sensor values reachable without shrinking the video to fit them."""

    def __init__(self, source, pause):
        super().__init__()
        self.setAutoDefault(False)
        self.setProperty("flatTool", True)
        self.setStyleSheet("text-align:left; padding:2px 5px; min-height:16px; font-size:12px")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.source = source
        self.summary = self.value = self.details = ""
        self.clicked.connect(pause)
        self.clicked.connect(self._details)

    def show_record(self, capture, ordinal, *, stale=False):
        self.value = self.details = ""
        self.summary = ("근거 변경" if stale else "기록 없음") if ordinal is not None else ""
        if capture is not None and ordinal is not None:
            _, _, status, lower, upper, _ = capture["rows"][ordinal]
            self.summary = STATUS[status]
            if status == "measured":
                self.value = f"실측 [{lower}, {upper}) ns"
            self.details = (f'{self.source} · {ordinal + 1}장 (순번 {ordinal})\n시계 ID · {capture["clock_id"]}\n'
                            f'기준 · {REFERENCE[capture["reference"]]}\n{self.value or self.summary}')
        self.setEnabled(bool(self.details))
        tips = "<br>".join(escape(self.details).splitlines())
        self.setToolTip(f"<p>{tips}</p>" if tips else "")
        self.setAccessibleName(self.details or (f"촬영 시계 · {self.summary}" if self.summary else ""))
        self.setVisible(ordinal is not None)
        self._update_text()

    def show_pending(self):
        self.summary = "읽는 중"
        self.value = self.details = ""
        self.setToolTip("")
        self.setAccessibleName("촬영 시계 · 읽는 중")
        self.setEnabled(False)
        self._update_text()

    def _update_text(self):
        if self.value and self.fontMetrics().horizontalAdvance(self.value) + 12 <= self.width():
            self.setText(self.value)
        else:
            self.setText(f"촬영 시계 · {self.summary}" if self.summary else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_text()

    def _details(self):
        box = QMessageBox(QMessageBox.Information, "촬영 시계", "", QMessageBox.Ok, self)
        box.setTextFormat(Qt.PlainText)
        box.setText(self.details)
        box.exec()
        box.deleteLater()


def _fields(answer, protocol):
    values = {name: options[answer[k]] for k, (name, options) in _CHOICES.items()}
    first = answer["first_seen"]
    ns = answer["anchor_ns"]
    direction = answer["physical_direction"]
    values["실제 방향"] = f"“{direction}”" if direction else "미상"
    if direction and not known_direction(direction, protocol):
        values["실제 방향"] += " · 방향 집계 제외"
    values["첫 가시"] = "미상" if first is None else f"{first + 1}장  ·  순번 {first}"
    for k, name in (("contact", "첫 접촉"), ("anchor", "위험 기준 장")):
        values[name] = _interval(*answer[k]) if answer[k] else "미상"
    values["기준 시각"] = f"[{ns[0]}, {ns[1]}) ns" if ns else "미상"
    values["사유"] = answer["reason"]
    return values


def _section(title, fields):
    # Never interpret project text as markup, paths or links.
    body = "".join(f'<p><b>{escape(k)}</b>　{"<br>".join(escape(v).splitlines())}</p>'
                   for k, v in fields.items())
    return f'<h3 style="color:{ACCENT}">{escape(title)}</h3>{body}'


def _pair_summary(case):
    check = case.get("reference_time")
    if not check:
        return ""
    limit = check["max_pair_skew_ns"]
    fields = {"판정": fitness_time.PAIR_STATUS[check["status"]],
              "규약상 허용 시차": "미지정" if limit is None else f"{limit} ns",
              "공통 시계 측정": f'{check["measured_pairs"]}/{check["pairs"]}쌍'}
    if problem := check["clock_issue"]:
        fields["확인 필요"] = {"no_clock": "촬영 기록 누락", "clock_id": "시계 ID 불일치",
                             "exposure": "노출 기준 불일치"}[problem]
    if pair := check["worst_pair"]:
        fields["시차 상한 최대"] = f'{check["max_abs_delta_ns"]} ns · 주 {pair[0]+1}장 ↔ 참조 {pair[1]+1}장'
    if check["examples"]:
        fields["보류 예시"] = ", ".join(f'주 {p["primary"]+1}장 ↔ 참조 {p["reference"]+1}장' for p in check["examples"])
    for k, item in check["critical"].items():
        label = "접촉 후보" if k == "contact" else "위험 기준"
        match = {True: "범위 중첩", False: "시각 불일치", None: "미측정"}[item["overlap"]]
        a, b = item["reference"]
        fields[label] = f'참조 {a+1}~{b}장 · {match} · 보류 {item["flagged_pairs"]}쌍'
        if item["overlap"] is False:
            for clock, key in (("주", "primary_ns"), ("참조", "reference_ns"), ("별도 기준", "anchor_ns")):
                if span := item.get(key):
                    fields[f"{label} · {clock}"] = f"[{span[0]}, {span[1]}) ns"
    return _section("대응 장 촬영 시각", fields)


def _brief(case, queried):
    p, e = case["protocol"], case["evidence"]
    notice = ("<p>일반 관측도 위험·접촉·판단 불가를 그대로 기록하세요.</p>"
              if case["kind"] == "ordinary" else "")
    return (notice + _pair_summary(case) + _section(f'{p["name"]} · {p["version"]}', {
        "보호 대상": p["target"], "판정 범위": p["scope"], "위험 규칙": p["risk_rule"],
        "근접 규칙": p["near_rule"], "기준 시점": p["anchor_rule"], "좌표축": p["axes"],
        "방향 코드" if "direction_codes" in p else "기본 집계 표기": " · ".join(p.get("direction_codes", BASE_DIRECTIONS)),
    }) + _section(_EVIDENCE[e["kind"]], {
        "자료 ID": e["source"], "방법": e["method"], "불확실성": e["uncertainty"],
        "참조 영상 ID": e["reference"] or "없음", "자료 SHA-256": e["sha256"] or "없음",
        "시계 ID": case["clock_id"] or "없음", "원본 ID": case["asset"], "의뢰 ID": case["id"],
        "목록 조회": queried,
    }) + "<p>복수 시점은 저장된 표시 시간 대응으로 함께 재생합니다. 각 시점의 촬영 시계는 별도로 확인하세요. "
         "외부 자료는 ID와 지문을 대조해 별도로 확인하세요.</p>")


def _results(case):
    entries = case["readings"]
    text = _section(_STATE[case["status"]], {"검수 사유": " · ".join(case["reasons"]) or "—"})
    if len(entries) < 2:
        return text + "<p>두 판독을 마치기 전에는 답을 표시하지 않습니다.</p>"
    left, right = (_fields(r["answer"], case["protocol"]) for r in entries[:2])
    diff = {k: f"{left[k]} ↔ {right[k]}" for k in left if k != "사유" and left[k] != right[k]}
    if diff:
        text += _section("서로 다른 판단 · 1 ↔ 2", diff)
    if times := case.get("time_candidates"):
        fields = {"시계 · 노출 기준": f'{times["clock_id"]} · {times["reference"]}'}
        for k, label in (("contact", "접촉 후보"), ("anchor", "위험 기준")):
            if item := times.get(k):
                ns = item["constrained_ns"]
                span = f"[{ns[0]}, {ns[1]}) ns" if ns else "근거 사이에 겹치는 시각 없음"
                fields[label] = f'{_interval(*item["interval"])} · {span}'
        text += _section("검토용 촬영 시각 후보 · 평가 보류", fields)
    if case["decision"]:
        name = "판독 결과 · 보류" if case["status"] in ("conflict", "stale") else "최종 판정"
        if case.get("clock_order") or not case.get("reference_time", {}).get("usable", True):
            name = "최종 판정 보류 · 촬영 시각"
        text += _pair_summary(case) + _section(name, _fields(case["decision"], case["protocol"]))
    for n, entry in enumerate(entries, 1):
        role = "조정" if entry["adjudicate"] else f"판독 {n}"
        text += _section(f'{role} · {entry["actor"]}', _fields(entry["answer"], case["protocol"]))
    return text + ("<p>이름과 직접 판독 여부는 본인 진술입니다. 일치나 조정은 물리적 사실의 증명이나 주석 승인이 아닙니다. "
                   "평가에 쓸 때는 고정 판본의 연구 적격성에서 전체 입력과 보류 사유를 확인하세요.</p>")


class StudyDialog(QDialog):
    def __init__(self, project: Project, asset=None, parent=None):
        super().__init__(parent)
        self.project, self.asset = project, asset
        self.case = None
        self.token = 0
        self.timer = QTimer(self, singleShot=True, timerType=Qt.PreciseTimer)
        self.timer.timeout.connect(self._advance)
        self.worker = FrameWorker(self)
        self.worker.ready.connect(self._decoded)
        self.worker.failed.connect(self._failed)
        self.reference_worker = FrameWorker(self)
        self.reference_worker.ready.connect(self._reference_decoded)
        self.reference_worker.failed.connect(self._failed)
        self.setWindowTitle("독립 판독과 조정 · VisualReflex Studio")
        fit_window(self, 1190, 720)
        context_help(self, "READING.md", self._pause)
        self.catalog = QComboBox()
        self.catalog.setAccessibleName("원본 판독 의뢰")
        self.catalog.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.catalog.currentIndexChanged.connect(self._switch)
        self.reload = button("새로 고침", self._refresh)
        head = row(label("독립 판독", "title"), self.catalog, self.reload, label("도움말 F1", "muted"),
                   margin=(16, 10, 16, 10), name="header")
        head.layout().setStretch(1, 1)
        self.stage = self._stage()
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(335)
        self.tabs.setMaximumWidth(485)
        self.brief, self.results = QTextBrowser(), QTextBrowser()
        self.tabs.addTab(self.brief, "기준·근거")
        self.form = self._form()
        self.tabs.addTab(self.form, "판정")
        self.tabs.addTab(self.results, "검수 결과")
        self.tabs.currentChanged.connect(self._pause)
        body = row(self.stage, self.tabs, margin=(14, 10, 14, 10), spacing=14)
        body.layout().setStretch(0, 3)
        body.layout().setStretch(1, 2)
        self.note = label("", "warning")
        self.note.setWordWrap(True)
        self.submit = button("판독 제출", self._submit, primary=True)
        foot = row(self.note, self.submit, button("닫기", self.reject),
                   margin=(16, 10, 16, 10), name="console")
        foot.layout().setStretch(0, 1)
        layout = pad(QVBoxLayout(self), 0, 0)
        layout.addWidget(head)
        layout.addWidget(body, 1)
        layout.addWidget(foot)
        self.worker.start()
        self.reference_worker.start()
        self._load()

    def _stage(self):
        self.view = FrameView()
        self.reference_view = FrameView()
        self.view.setFocusPolicy(Qt.StrongFocus)
        self.reference_view.setFocusPolicy(Qt.StrongFocus)
        self.view.setAccessibleName("주 시점 원본 화면")
        self.reference_view.setAccessibleName("참조 시점 원본 화면")
        self.primary_title, self.reference_title = label("", "section"), label("", "section")
        for item in (self.primary_title, self.reference_title):
            item.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.primary_clock = _CaptureReadout("주 시점", self._pause)
        self.reference_clock = _CaptureReadout("참조 시점", self._pause)
        panels = QWidget()
        self.panels = pad(QGridLayout(panels), 0, 6)
        self.panels.setHorizontalSpacing(10)
        self.panels.setRowStretch(1, 1)
        self.panels.setColumnStretch(0, 1)
        for n, (left, right) in enumerate(((self.primary_title, self.reference_title), (self.view, self.reference_view),
                                           (self.primary_clock, self.reference_clock))):
            self.panels.addWidget(left, n, 0)
            self.panels.addWidget(right, n, 1)
        self.interval = label("", "section")
        self.progress = label("", "muted")
        self.position = _Position("장")
        self.position.seek.connect(self.seek)
        self.play = button("", self._toggle, graphic="play", tip="구간 재생 / 정지  Space")
        self.fit = button("", self._fit_views, graphic="focus", tip="화면 맞춤  F")
        nav = row(button("첫 장", lambda: self.seek(self.case["start"])), None,
                  button("", lambda: self.seek(self.cursor - 1), graphic="prev", tip="이전 장  ←"),
                  self.play, button("", lambda: self.seek(self.cursor + 1), graphic="next", tip="다음 장  →"),
                  None, button("끝 장", lambda: self.seek(self.case["stop"] - 1)), self.fit)
        stage = row(self.interval, panels, self.progress, self.position, nav, vertical=True)
        stage.layout().setStretch(1, 1)
        return stage

    def _fit_views(self):
        self.view.set_zoom(0)
        self.reference_view.set_zoom(0)

    def _show_reference(self, enabled):
        for item in (self.primary_title, self.reference_title, self.reference_view):
            item.setVisible(enabled)
        self.panels.setColumnStretch(1, int(enabled))

    def _form(self):
        page, widget = QScrollArea(), QWidget()
        page.setWidgetResizable(True)
        page.setWidget(widget)
        form = pad(QFormLayout(widget), 12, 8)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.choices = {}
        for k, (name, options) in _CHOICES.items():
            combo = self.choices[k] = QComboBox()
            for value, text in options.items():
                combo.addItem(text, value)
            combo.currentIndexChanged.connect(self._conditions)
            form.addRow(name, combo)
        self.direction = QLineEdit(placeholderText="미상이면 비우고 사유에 기록")
        self.codes = QStringListModel(self.direction)
        self.direction.setCompleter(QCompleter(self.codes, self.direction))
        form.addRow("실제 방향", self.direction)
        form.addRow(label("장 번호는 1부터 양끝 포함 · 미상이면 공란", "muted"))
        self.numbers = {}
        self.marks = []
        for k, name in (("first_seen", "첫 가시"), ("contact", "첫 접촉"),
                        ("anchor", "위험 기준 장"), ("anchor_ns", "위험 기준 시각")):
            inputs = self.numbers[k] = []
            units = ["장"] if k == "first_seen" else ["하한", "상한"] if k == "anchor_ns" else ["시작", "끝"]
            if k == "anchor_ns":
                form.addRow(label("위험 기준 시각 · 같은 시계의 [하한, 상한) ns", "muted"))
            for unit in units:
                field = QLineEdit(placeholderText=unit)
                field.setAccessibleName(f"{name} {unit}")
                inputs.append(field)
                if k == "anchor_ns":
                    form.addRow(f"{unit} (ns)", field)
                else:
                    mark = button("현재", lambda _, f=field: f.setText(str(self.cursor + 1)),
                                  tip=f"현재 장을 {name} {unit}에 입력")
                    self.marks.append((mark, field))
                    form.addRow(f"{name} {unit}", row(field, mark))
        self.reason = QPlainTextEdit()
        self.reason.setPlaceholderText("판단 근거, 판단 불가 또는 조정 사유 · 필수")
        self.reason.setFixedHeight(78)
        self.reason.setTabChangesFocus(True)
        self.actor = QLineEdit(placeholderText="이름 또는 가명 · 신원 인증 없음")
        self.confirm = QCheckBox("의뢰 구간 전체를 직접 판독했습니다.")
        self.confirm.toggled.connect(self._availability)
        form.addRow("사유", self.reason)
        form.addRow("판독자", self.actor)
        form.addRow(self.confirm)
        return page

    def _discard(self):
        self._pause()
        dirty = (self.actor.text() or self.reason.toPlainText() or self.direction.text() or self.confirm.isChecked()
                 or any(w.currentIndex() for w in self.choices.values())
                 or any(w.text() for fields in self.numbers.values() for w in fields))
        return not dirty or QMessageBox.question(
            self, "판독 중단", "제출하지 않은 판독 내용을 버리시겠어요?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _refresh(self):
        if self._discard():
            self._load()

    def _load(self):
        key = self.case["id"] if self.case else None
        with QSignalBlocker(self.catalog):
            self.catalog.clear()
            # Keep exact clock values in Python. QVariant cannot represent
            # arbitrary ns epochs or tolerances stored in a nested dict.
            self._cases = {}
            try:
                self.queried = datetime.now().astimezone().isoformat(timespec="seconds")
                items = study.cases(self.project, asset=self.asset, blind=True)
            except Exception as exc:
                self._open(None)
                self.note.setText("의뢰 조회 실패 · 새로 고침으로 다시 확인하세요.")
                error(self, exc)
                return
            for c in sorted(items, key=lambda v: v["status"] not in ("pending", "single")):
                kind = "일반 관측" if c["kind"] == "ordinary" else "사건"
                self._cases[c["id"]] = c
                self.catalog.addItem(f'{c["id"][:12]}   ·   {kind}   ·   {c["start"] + 1}~{c["stop"]}장'
                                     f'   ·   {_STATE[c["status"]]}', c["id"])
                if c["id"] == key:
                    self.catalog.setCurrentIndex(self.catalog.count() - 1)
        self._open(self._cases.get(self.catalog.currentData()))

    def _switch(self, index):
        if self._discard():
            self._open(self._cases.get(self.catalog.itemData(index)))
        elif self.case:
            with QSignalBlocker(self.catalog):
                self.catalog.setCurrentIndex(self.last)

    def _open(self, case):
        self.ready = self.playing = False
        self._pause()
        self.token += 1
        self.worker.request(self.token, None, None, 0)
        self.reference_worker.request(self.token, None, None, 0)
        self.last = self.catalog.currentIndex()
        self.case = case
        self.reference = self.capture = self.reference_capture = self.review = None
        self.stage.setEnabled(False)
        self.position.hide()
        self._clear_views()
        self._fit_views()
        self._show_reference(False)
        self.interval.clear()
        self.progress.clear()
        self.brief.clear()
        self.results.clear()
        self.tabs.setCurrentIndex(0)
        self.tabs.setTabEnabled(1, False)
        self.tabs.setTabEnabled(2, False)
        # setText also drops the undo histories before the next reader starts.
        self.actor.setText("")
        self.direction.setText("")
        # The completion model keeps its own prefix across independent readers.
        completer = self.direction.completer()
        completer.popup().hide()
        completer.setCompletionPrefix("")
        self.codes.setStringList(case["protocol"].get("direction_codes", []) if case else [])
        self.reason.setPlainText("")
        self.confirm.setChecked(False)
        self.confirm.setEnabled(True)
        for fields in self.numbers.values():
            for field in fields:
                field.setText("")
        for choice in self.choices.values():
            choice.setCurrentIndex(0)
        self.form.verticalScrollBar().setValue(0)
        if not case:
            self.note.setText("현재 의뢰가 없습니다. CLI로 원본 판독을 의뢰한 뒤 새로 고침을 누르세요.")
            return
        state = case["status"]
        self.brief.setHtml(_brief(case, self.queried))
        self.submit.setText("조정 제출" if state == "disputed" else "판독 제출")
        self.interval.setText("의뢰  " + _interval(case["start"], case["stop"]))
        self.note.setText("읽기 전용 프로젝트입니다." if self.project.read_only else {
            "pending": "판정 탭에서 사유와 판독자를 입력하고 전 구간 확인에 체크하세요.",
            "single": "첫 판독자의 답은 가려집니다. 다른 사람이 전 구간을 직접 판독하세요.",
            "disputed": "제3자가 두 판단을 대조하고 판정 탭에 조정 사유를 적으세요.",
        }.get(state, _STATE[state] + " · 읽기 전용"))
        try:
            if state not in ("pending", "single"):
                self.review = self._current(case, blind=False)
            self.index = self.project.index(case["asset"])
            self.index.timeline.check(case["start"], case["stop"])
            self.path = self.project.path(case["asset"])
            self.stamp = {self.path: file_identity(self.path)}
            self.view.set_aspect(float(Fraction(self.index.meta["sar"])))
            ref = case["evidence"]["reference"]
            if state != "stale":
                self.capture = self._capture(case["asset"], self.index)
                if (self.capture or {}).get("clock_id") != case["clock_id"]:
                    raise Conflict("촬영 시계가 바뀌었습니다.")
                if ref:
                    self._open_reference(ref)
                if ref or self.capture:
                    self._current(case, blind=True)
            self._show_reference(bool(ref))
        except Exception:
            self.note.setText("의뢰나 원본을 확인할 수 없습니다. 자료를 점검한 뒤 새로 고침을 누르세요.")
            return
        self.visited = set()
        self.stage.setEnabled(True)
        self.tabs.setTabEnabled(1, state in ("pending", "single", "disputed") and not self.project.read_only)
        self._conditions()
        self.seek(case["start"])
        self.view.setFocus()

    def _capture(self, asset, index):
        record = self.project.work(asset, "capture")
        if record is not None:
            validate_capture(self.project.asset(asset), index, record)
        return record

    def _open_reference(self, asset):
        index = self.project.index(asset)
        path = self.project.path(asset)
        left, right = self.index.timeline, index.timeline
        pairs = self.project.alignment(self.case["asset"], asset)
        if not pairs or any(not (0 <= x < len(left) and 0 <= y < len(right)) for x, y in pairs):
            raise ValueError("참조 시점의 표시 시간 대응을 확인하세요.")
        sync = Sync.fit((left.times[x], right.times[y]) for x, y in pairs)
        a, b = self.case["start"], self.case["stop"]
        if sync.displayed(left, right, a) is None or sync.displayed(left, right, b - 1) is None:
            raise ValueError("의뢰 구간 전체에 참조 시점의 대응 장이 필요합니다.")
        self.reference_capture = self._capture(asset, index)
        self.stamp[path] = file_identity(path)
        self.reference_view.set_aspect(float(Fraction(index.meta["sar"])))
        self.reference = index, path, sync

    def _current(self, case, *, blind):
        items = study.cases(self.project, asset=case["asset"], blind=blind)
        other = next((v for v in items if v["id"] == case["id"]), None)
        if not other or other["status"] != case["status"] or (blind and other != case):
            raise Conflict("의뢰 상태가 바뀌었습니다. 새로 고침 후 다시 판독하세요.")
        return other

    def _conditions(self):
        if not self.case:
            return
        hit = self.choices["outcome"].currentData() == "hit"
        clear = self.choices["outcome"].currentData() == "clear"
        danger = self.choices["risk"].currentData() == "danger"
        anchor = danger and self.choices["anchor_kind"].currentData() != "unknown"
        measured = self.case["evidence"]["kind"] in ("measurement", "multiview", "simulation")
        self.choices["passage"].setEnabled(clear and measured)
        self.choices["anchor_kind"].setEnabled(danger)
        self.direction.setEnabled(measured)
        clock = measured and self.capture is not None
        for key, enabled in (("contact", hit), ("anchor", anchor), ("anchor_ns", anchor and clock)):
            for field in self.numbers[key]:
                field.setEnabled(enabled)
        self._availability()

    def _availability(self):
        ready = self.ready and not self.playing
        self.submit.setEnabled(ready and self.tabs.isTabEnabled(1) and self.confirm.isChecked())
        for b, field in self.marks:
            b.setEnabled(ready and field.isEnabled() and self.case["start"] <= self.cursor < self.case["stop"])

    def _pause(self):
        self.timer.stop()
        self.playing = False
        self.play.setIcon(icon("play"))
        self._availability()

    def _toggle(self):
        if self.playing:
            self._pause()
        else:
            self.playing = True
            self.play.setIcon(icon("pause"))
            a, b = self.case["start"], self.case["stop"]
            self._request(self.cursor if a <= self.cursor < b - 1 else a)

    def _advance(self):
        if self.cursor + 1 >= self.case["stop"]:
            self._pause()
        else:
            self._request(self.cursor + 1)

    def seek(self, ordinal):
        self._pause()
        self._request(max(0, min(ordinal, len(self.index.timeline) - 1)))

    def _request(self, ordinal):
        self.cursor = ordinal
        self.token += 1
        self.ready = False
        self._availability()
        self.progress.setText(f"{ordinal + 1}장 읽는 중…")
        self.primary_clock.show_pending()
        self.reference_clock.show_pending()
        self.position.time.clear()
        self.position.pts.clear()
        self.position.pts.setToolTip("")
        self.reference_title.setToolTip("")
        self.primary_rgb = self.reference_rgb = self.reference_ordinal = None
        if self.reference:
            index, path, sync = self.reference
            self.reference_ordinal = sync.displayed(self.index.timeline, index.timeline, ordinal)
            if self.reference_ordinal is not None:
                self.reference_worker.request(self.token, path, index, self.reference_ordinal)
            else:
                self.reference_worker.request(self.token, None, None, 0)
        self.worker.request(self.token, self.path, self.index, ordinal)

    def _decoded(self, token, i, rgb):
        if token == self.token:
            self.primary_rgb = rgb
            self._show_pair(i)

    def _reference_decoded(self, token, _i, rgb):
        if token == self.token:
            self.reference_rgb = rgb
            self._show_pair(self.cursor)

    def _show_pair(self, i):
        j = self.reference_ordinal
        if self.primary_rgb is None or (j is not None and self.reference_rgb is None):
            return
        try:
            check_files(self.stamp)
        except (OSError, ValueError):
            self._failed(self.token, "")
            return
        self.ready = True
        self.view.set_frame(self.primary_rgb)
        self.reference_view.set_frame(self.reference_rgb)
        self.primary_title.setText(f"주 시점 · {i + 1}장")
        self.primary_clock.show_record(self.capture, i, stale=self.case["status"] == "stale")
        if j is None:
            reason = "대응 없음" if self.reference else "근거 변경"
            self.reference_title.setText("참조 · " + reason)
            self.reference_title.setToolTip("")
        else:
            elapsed = clock(self.reference[0].timeline.times[j])
            self.reference_title.setText(f"참조 시점 · {j + 1}장")
            self.reference_title.setToolTip(f"상대 표시 시각 {elapsed}")
        self.reference_clock.show_record(self.reference_capture, j)
        t = self.index.timeline
        self.position.show_frame(t, i)
        self.position.show()
        a, b = self.case["start"], self.case["stop"]
        inside = a <= i < b
        if inside:
            self.visited.add(i)
        self.progress.setText(f'{"의뢰 안" if inside else "의뢰 밖"}  ·  순번 {i}  ·  '
                              f'이 창에서 읽은 구간 {len(self.visited)} / {b-a}장')
        if self.review is not None:
            self.results.setHtml(_results(self.review))
            self.review = None
            self.tabs.setTabEnabled(2, True)
            self.tabs.setCurrentIndex(2)
        self._availability()
        if self.playing:
            self.timer.start(max(1, min(2_000_000_000, round((t.boundary(i + 1) - t.times[i]) * 1000))))

    def _failed(self, token, message):
        if token == self.token:
            self.token += 1
            self.worker.request(self.token, None, None, 0)
            self.reference_worker.request(self.token, None, None, 0)
            self.ready = False
            self._pause()
            self.stage.setEnabled(False)
            self.position.hide()
            self.confirm.setChecked(False)
            self._clear_views()
            self.review = None
            self.results.clear()
            self.tabs.setTabEnabled(2, False)
            self.progress.setText("원본 변경 또는 읽기 실패 · 원본 확인 후 새로 고침")

    def _clear_views(self):
        self.primary_rgb = self.reference_rgb = None
        self.view.set_frame(None)
        self.reference_view.set_frame(None)
        self.primary_title.clear()
        self.reference_title.clear()
        self.reference_title.setToolTip("")
        self.primary_clock.show_record(None, None)
        self.reference_clock.show_record(None, None)

    def keyPressEvent(self, event):
        if self.stage.isEnabled() and event.modifiers() == Qt.NoModifier:
            if event.key() in (Qt.Key_Left, Qt.Key_Right):
                self.seek(self.cursor + (1 if event.key() == Qt.Key_Right else -1))
                return
            if event.key() in (Qt.Key_Space, Qt.Key_F):
                (self.play if event.key() == Qt.Key_Space else self.fit).click()
                return
        super().keyPressEvent(event)

    def _answer(self):
        values = {k: w.currentData() if w.isEnabled() else "unknown" for k, w in self.choices.items()}
        values["physical_direction"] = self.direction.text().strip() if self.direction.isEnabled() else ""
        values["reason"] = self.reason.toPlainText().strip()
        if not values["reason"] or not self.actor.text().strip():
            raise ValueError("판독자와 사유를 모두 입력하세요.")
        for key, fields in self.numbers.items():
            values[key] = None
            raw = [w.text().strip() for w in fields]
            if not fields[0].isEnabled() or not any(raw):
                continue
            if not all(s.removeprefix("-").isdecimal() for s in raw):
                raise ValueError("장 번호와 ns는 정수로, 범위는 양쪽 모두 입력하세요.")
            numbers = [int(s) for s in raw]
            if key != "anchor_ns":
                numbers[0] -= 1  # 1-based inclusive end already equals the exclusive stop.
            values[key] = numbers[0] if key == "first_seen" else numbers
        validate_answer(values, self.case)
        return values

    def _timing_warning(self, answer):
        # Use only the current reader's input. The blind case has no critical spans.
        paired = self.case.get("reference_time")
        if paired and not paired["usable"]:
            return "촬영 시각 대조 보류 · 판독 기록만 보존됩니다."
        if paired:
            index, _, sync = self.reference
            spans = fitness_time.critical_spans(self.index.timeline, index.timeline, sync, self.capture,
                                               self.reference_capture, answer)
            if any(item["overlap"] is False for item in spans.values()):
                return "접촉·위험 기준이 대응 장의 촬영 시각과 맞지 않아 평가를 보류합니다."
        return ""

    def _submit(self):
        if not self.submit.isEnabled():
            return
        case, actor = self.case, self.actor.text().strip()
        adjust = case["status"] == "disputed"
        try:
            answer = self._answer()
        except ValueError as exc:
            self.tabs.setCurrentIndex(1)
            error(self, exc)
            return
        box = QMessageBox(QMessageBox.Question, self.submit.text(), "", QMessageBox.Yes | QMessageBox.No, self)
        box.setTextFormat(Qt.PlainText)
        summary = {"판독자": actor, **_fields(answer, case["protocol"])}
        if warning := self._timing_warning(answer):
            summary["주의"] = warning
        lines = [f"{k}  {v}" for k, v in summary.items()]
        if any(len(v) > 54 or "\n" in v for v in lines):
            box.setDetailedText("\n".join(lines))
            lines = [self.fontMetrics().elidedText(" ".join(v.splitlines()), Qt.ElideRight, 365) for v in lines]
        box.setText(f'{case["id"][:12]}  ·  ' + _interval(case["start"], case["stop"]) + "\n" +
                    "\n".join(lines) +
                    "\n\n제출한 판독은 수정할 수 없습니다. 제출할까요?")
        box.setDefaultButton(QMessageBox.No)
        accepted = box.exec() == QMessageBox.Yes
        box.deleteLater()
        if not accepted:
            return

        def save(progress):
            try:
                self._current(case, blind=True)
                check_files(self.stamp)
            except (OSError, ValueError):
                return Conflict("의뢰나 원본이 바뀌었습니다. 새로 고침 후 다시 판독하세요.")
            try:
                return study.record_reading(self.project, case["id"], actor, answer, adjudicate=adjust,
                                            progress=progress)
            except (OSError, IntegrityError):
                return Conflict("원본과 근거 자료를 점검한 뒤 새로 고침하세요.")
            except Conflict as exc:
                return exc

        result = run_job(self, "근거 확인과 판독 제출", save)
        if isinstance(result, Conflict):
            self.confirm.setChecked(False)
            self.confirm.setEnabled(False)
            self.note.setText("제출 보류 · 자료와 의뢰 상태를 새로 고침하세요.")
            error(self, result)
        elif result:
            self._load()
            if self.case and self.case["id"] == case["id"]:
                self.note.setText("제출 완료 · " + self.note.text())

    def done(self, result):
        if self._discard():
            self._pause()
            self.token += 1
            self.worker.stop()
            self.reference_worker.stop()
            super().done(result)
