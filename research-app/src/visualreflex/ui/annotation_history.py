"""Read-only comparison of any saved revision with the current saved values."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHeaderView, QPlainTextEdit, QScrollArea, QTableView, QVBoxLayout,
    QWidget,
)

from ..labels import (
    APPROACHES, COVERAGE, DIRECTIONS, EVIDENCE, INTERVENTIONS, METHODS, MOVEMENT,
    OUTCOMES, RISKS, STATES, VISIBILITY,
)
from .theme import ACCENT, button, label, pad, row


CHOICES = {"outcome": ("실제 접촉", OUTCOMES), "risk": ("위험 판정", RISKS),
           "direction": ("화면 진입 쪽", DIRECTIONS), "movement": ("화면 속 이동", MOVEMENT),
           "approach": ("물체 운동", APPROACHES), "intervention": ("개입", INTERVENTIONS),
           "coverage": ("확인 범위", COVERAGE), "evidence": ("근거 종류", EVIDENCE)}
FIELDS = {
    "state": "검수 상태", "actor": "작업자", "reason": "변경 사유", "created": "기록 시각",
    "parent": "상위 기록", "warnings": "경고", "id": "주석 ID", "event": "사건 ID",
    "subject": "물체", "target": "보호 대상", "start": "시작 장", "stop": "끝 장",
    "first_seen": "첫 가시 장", **{k: v[0] for k, v in CHOICES.items()},
    "contact": "접촉 가능 장", "contact_region": "실측 접점", "reference": "근거 영상 ID",
    "basis": "판단 근거", "criterion": "위험 판정 규칙", "notes": "메모",
}


def _value(r, key):
    if type(key) is int:
        obs = r.label.track.get(key)
        if not obs:
            return "미기록"
        return (f"{VISIBILITY[obs.visibility]} · {METHODS[obs.method]}   "
                f"점 {obs.point or '—'}   박스 {obs.box or '—'}")
    if key == "state":
        return STATES[r.state]
    if key == "parent":
        return f"{r.parent}  v{r.parent_rev}" if r.parent else "없음"
    if key == "warnings":
        return "\n".join(r.warnings) or "없음"
    if key in ("actor", "reason", "created", "id"):
        return getattr(r, key) or "—"
    field = getattr(r.label, key)
    if key in CHOICES:
        return CHOICES[key][1][field]
    if field is None:
        return "미지정"
    if key in ("first_seen", "start"):
        return str(field + 1)
    if key == "contact":
        return f"{field[0]+1} – {field[1]}"
    return str(field) or "—"


class _Diff(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.keys = []
        self.versions = ()

    def compare(self, past, current):
        self.beginResetModel()
        self.versions = past, current
        self.keys = list(FIELDS) + sorted(past.label.track.keys() | current.label.track.keys())
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.keys)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def headerData(self, i, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            if not i:
                return "항목"
            if self.versions:
                return ("선택" if i == 1 else "현재") + f"  v{self.versions[i-1].rev}"

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole, Qt.ForegroundRole):
            return
        key = self.keys[index.row()]
        if role == Qt.ForegroundRole:
            if _value(self.versions[0], key) != _value(self.versions[1], key):
                return QColor(ACCENT)
            return
        if index.column() == 0:
            return f"{key+1:,}장 관측" if type(key) is int else FIELDS[key]
        return _value(self.versions[index.column() - 1], key)


class History(QScrollArea):
    action = Signal(str)
    seekRequested = Signal(int)

    def __init__(self):
        super().__init__()
        self.records = []
        self.current = label("", "section")
        self.current.setWordWrap(True)
        self.instructions = label("", "muted")
        self.instructions.setWordWrap(True)
        self.actions = {}
        self._reviewable = False
        for key, text in (("submitted", "검수 제출"), ("approved", "승인"), ("returned", "수정 요청"),
                          ("withdrawn", "철회"), ("refresh", "다시 제안받기")):
            self.actions[key] = button(text, lambda _=False, state=key: self.action.emit(state),
                                       primary=key in ("submitted", "approved"))
        self.versions = QComboBox()
        self.versions.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.versions.currentIndexChanged.connect(self.select)
        self.diff = _Diff(self)
        self.table = QTableView()
        self.table.setModel(self.diff)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setMinimumHeight(115)
        self.table.selectionModel().currentRowChanged.connect(self.details)
        self.table.doubleClicked.connect(self.navigate)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFixedHeight(84)
        content = QWidget()
        self.setWidgetResizable(True)
        self.setWidget(content)
        layout = pad(QVBoxLayout(content), 12, 8)
        layout.addWidget(self.current)
        layout.addWidget(self.instructions)
        layout.addWidget(row(*self.actions.values(), None))
        layout.addWidget(label("저장 이력    ·    주황색은 다른 값", "section"))
        layout.addWidget(self.versions)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.text)

    def load(self, records):
        self.records = records
        with QSignalBlocker(self.versions):
            self.versions.clear()
            for r in records:
                self.versions.addItem(f"v{r.rev}   {STATES[r.state]}   ·   {r.actor}   ·   {r.created}")
            j = max(0, len(records) - 2)
            self.versions.setCurrentIndex(j)
        self.select(j)
        self.versions.setEnabled(bool(records))
        self.table.setVisible(bool(records))

    def select(self, j):
        if not 0 <= j < len(self.records):
            self.text.setPlainText("저장하면 이곳에 작업자와 변경 내용이 남습니다.")
            return
        self.diff.compare(self.records[j], self.records[-1])
        self.table.setCurrentIndex(self.diff.index(2, 0))

    def details(self, ix, _):
        if ix.isValid():
            key = self.diff.keys[ix.row()]
            self.text.setPlainText("\n".join(f"v{r.rev}    {_value(r, key)}" for r in self.diff.versions))

    def navigate(self, ix):
        key = self.diff.keys[ix.row()]
        if type(key) is int:
            self.seekRequested.emit(key)

    def status(self, r, dirty, available):
        stale = r and r.stale
        state = r.state if r else ""
        active = bool(r and state != "withdrawn")
        self.current.setText(f"v{r.rev}   {STATES[state]}   ·   {r.actor}" if r else "아직 저장된 주석이 없습니다")
        if dirty:
            note = "변경 내용을 먼저 저장하세요. 아래 표는 저장된 판본끼리 비교합니다."
        elif stale:
            note = "원본 판본이나 근거가 바뀌었습니다. 다시 제안받거나 직접 수정해 검수를 진행하세요."
        elif state == "submitted":
            note = "다른 검수자를 권장합니다. 자체 검수나 수정 요청 시 사유를 남기세요."
        elif state == "withdrawn":
            note = "철회한 기록은 읽기 전용입니다. 새로 작성해 주세요."
        elif state == "approved":
            note = "저장한 판본의 검수가 끝났습니다. 수정본은 새로 제출하고 검수해야 합니다."
        elif state == "returned":
            note = "수정 요청 사유를 확인한 뒤 변경 내용과 사유를 새 판본으로 저장하세요."
        elif not r:
            note = "사건을 입력하고 초안을 저장하면 검수할 수 있습니다."
        else:
            note = "제출 전 근거와 가림, 접촉 범위를 확인하세요. 수정하면 작성 중으로 저장됩니다."
        self.instructions.setText(note)
        self._reviewable = bool(available and not dirty and not stale)
        visible = {"submitted": state in ("draft", "proposed"),
                   "approved": state == "submitted", "returned": state == "submitted",
                   "withdrawn": active, "refresh": active and bool(r.parent)}
        for key, b in self.actions.items():
            b.setVisible(visible[key])
            b.setEnabled(bool(available and not dirty and (not stale or key in ("withdrawn", "refresh"))))

    def frame_ready(self, ready):
        for key in ("submitted", "approved"):
            self.actions[key].setEnabled(ready and self._reviewable)
            self.actions[key].setToolTip("" if ready else "정지한 영상에서 장이 표시된 뒤 검수하세요.")
