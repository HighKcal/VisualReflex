"""Work queue and explicit multi-clip selection over the current dataset plan."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from html import escape
import sqlite3

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QGridLayout, QHeaderView, QLineEdit, QPlainTextEdit, QSizePolicy,
    QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView,
    QTextBrowser, QVBoxLayout, QWidget,
)

from ..dataset import Plan, SPLIT_NAMES, TASKS
from ..labels import EVIDENCE, METHODS, OUTCOMES, RISKS, STATES, Revision, identity
from ..project import Project
from .guide import context_help
from .theme import ACCENT, DIM, LIGHT, button, fit_window, label, pad, row


_ORIGINS = {"recording": "실사 원본", "simulation": "모의 원본", "unspecified": "출처 미지정"}
_KINDS = {**_ORIGINS, "view": "화면 편집", "retimed": "시간 편집", "composite": "합성·후손"}
_STATES = {"unworked": "미작업", **STATES, "stale": "재검수 필요"}
_ROLES = {"input": "입력용", "reference": "참조용"}
_RIGHTS = {"pending": "사용권 대기", "local": "로컬 전용", "allowed": "사용 허용"}
_COLUMNS = ("영상", "사건 ID", "물체 · 대상", "상태", "접촉", "위험", "과제", "분할")
_SECOND = Qt.UserRole + 1
_MINT = "#82d9c5"


def _kind(plan, a):
    if a in plan.composite:
        return "composite"
    kind = plan.assets[a]["kind"]
    return plan.origins[a] if kind == "original" else kind


def _state(r):
    if r is None:
        return "unworked"
    return "stale" if r.stale and r.state != "withdrawn" else r.state


@dataclass(frozen=True, slots=True)
class _Entry:
    asset: str
    revision: Revision | None
    state: str
    included: bool
    cause: str
    primary: tuple[str, ...]
    secondary: tuple[str, ...]
    search: str
    identifiers: str
    facets: frozenset[tuple[str, str]]

    @property
    def key(self):
        return self.asset, self.revision.id if self.revision else None


def _entries(plan: Plan):
    """One row per latest revision, or exactly one placeholder for an unworked asset."""
    revisions = defaultdict(list)
    for r in plan.revisions.values():
        revisions[r.asset].append(r)
    for a, info in plan.assets.items():
        kind = _kind(plan, a)
        split = plan.assignment.get(a, "")
        role = _ROLES[info["role"]]
        if info["archived"]:
            role += " · 보관"
        base = {("kind", kind), ("kind", "original" if info["kind"] == "original" else "derived"),
                ("role", info["role"]), ("role", info["rights"]), ("split", split),
                ("role", "archived" if info["archived"] else "active")}
        if a in plan.locked:
            base.add(("split", "locked"))
        fields = [info["name"], info["tags"], info["notes"], info["session"],
                  _KINDS[kind], role, _RIGHTS[info["rights"]]]
        base_ids = [a, info["sha256"], plan.graph.groups[a]]
        for r in revisions.get(a, (None,)):
            ids = base_ids
            v = r.label if r else None
            state = _state(r)
            included = bool(r and r.id in plan.included)
            cause = "" if included else plan.excluded.get(r.id if r else a, "제외 사유 미확인")
            facets = base | {("state", state), ("usage", "included" if included else "excluded")}
            if cause:
                facets.add(("usage", cause))
            details = []
            if r:
                facets.add(("method", "derived" if r.parent else "direct"))
                methods = {obs.method for obs in v.track.values()}
                facets.update(("method", method) for method in methods or {"empty"})
                for key in ("risk", "outcome"):
                    value = getattr(v, key)
                    facets.add((key, value))
                    if value != "unknown":
                        facets.add((key, "known"))
                details = [r.actor, r.reason, v.subject, v.target, v.event, v.basis, v.criterion,
                           v.contact_region, v.notes, *r.warnings]
                ids = [*base_ids, r.id, r.parent or "", v.reference or ""]
            primary = (info["name"], v.event if v else "—", v.subject if v else "—", _STATES[state],
                       OUTCOMES[v.outcome] if v else "—", RISKS[v.risk] if v else "—",
                       "포함" if included else "제외", SPLIT_NAMES.get(split, "미배정"))
            version = (f"v{r.rev} · " + (STATES[r.state] if state == "stale" else
                       "파생" if r.parent else "직접")) if r else ""
            secondary = (f"{_KINDS[kind]} · {role}", f"{v.start+1:,}–{v.stop:,}장" if v else "",
                         v.target if v else "", version)
            yield _Entry(a, r, state, included, cause, primary, secondary,
                         identity("\n".join((*fields, *details, cause))), identity("\n".join(ids)),
                         frozenset(facets))


class _Model(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def show_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(_COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return _COLUMNS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return
        item, col = self.rows[index.row()], index.column()
        if role == Qt.DisplayRole:
            return item.primary[col]
        if role == _SECOND and col < 4:
            return item.secondary[col]
        if role == Qt.TextAlignmentRole and col >= 4:
            return Qt.AlignCenter
        if role == Qt.ToolTipRole:
            text = [item.primary[col]]
            if col < 4:
                text.append(item.secondary[col])
            if col == 6:
                text.append(item.cause)
            if col == 7 and not item.included:
                text.append("묶음 배정만 유지하며 과제에는 포함되지 않습니다.")
            return "\n".join(filter(None, text))
        if role == Qt.ForegroundRole:
            if col == 3 and item.state in ("stale", "returned", "submitted"):
                return QColor(ACCENT)
            if col == 6:
                return QColor(_MINT if item.included else DIM)
            if (item.state in ("withdrawn", "unworked") and col) or item.primary[col] == "판단 불가":
                return QColor(DIM)


class _TwoLines(QStyledItemDelegate):
    """Use the native selection paint and elide each text line separately."""

    def paint(self, painter, option, index):
        opts = QStyleOptionViewItem(option)
        self.initStyleOption(opts, index)
        text, note = opts.text, index.data(_SECOND)
        opts.text = ""
        opts.widget.style().drawControl(QStyle.CE_ItemViewItem, opts, painter, opts.widget)
        painter.save()
        bounds = option.rect.adjusted(8, 0, -5, 0)
        top = bounds.adjusted(0, 2, 0, -21) if note else bounds
        selected = bool(opts.state & QStyle.State_Selected)
        shade = index.data(Qt.ForegroundRole) or QColor(LIGHT)
        painter.setPen(QColor("#ffbc98") if selected else shade)
        align = Qt.AlignLeft | Qt.AlignVCenter
        painter.drawText(top, align, opts.fontMetrics.elidedText(text, Qt.ElideRight, bounds.width()))
        if note:
            font = opts.font
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setPen(QColor("#e3c5b3" if selected else DIM))
            painter.drawText(bounds.adjusted(0, 22, 0, -2), align,
                             QFontMetrics(font).elidedText(note, Qt.ElideRight, bounds.width()))
        painter.restore()


def _input(hint):
    w = QLineEdit()
    w.setPlaceholderText(hint)
    w.setAccessibleName(hint)
    w.setClearButtonEnabled(True)
    return w


def _chart(title):
    main, detail = label("", "section"), label("", "muted")
    main.setAccessibleName(title)
    for w in (main, detail):
        w.setWordWrap(True)
        w.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return row(main, detail, vertical=True, margin=(12, 7, 12, 7), spacing=1, name="sheet")


def _metric(card, heading, caption):
    for i, text in enumerate((heading, caption)):
        field = card.layout().itemAt(i).widget()
        field.setText(text)
        field.setToolTip(text)


class OrganizeDialog(QDialog):
    """Show the exact list of affected assets, including unworked and archived ones."""
    def __init__(self, project, selection, parent):
        super().__init__(parent)
        self.project, self.selection = project, selection
        self.setWindowTitle("선택한 영상 일괄 정리")
        fit_window(self, 720, 540)
        context_help(self, "CATALOG.md#여러-영상-한-번에-정리하기")
        body = pad(QVBoxLayout(self), 14, 9)
        body.addWidget(label(f"영상 {len(selection):,}편 정리  ·  같은 영상의 주석은 한 번만 셉니다.", "title"))
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("변경 대상 영상과 현재 설정")
        self.preview.setMinimumHeight(66)
        self.preview.setPlainText("\n".join(
            f"{r['name']} ({r['id'][:8]})  ·  {_ORIGINS[r['origin']] if r['kind']=='original' else _KINDS[r['kind']]}  ·  "
            f"{_ROLES[r['role']]}  ·  {_RIGHTS[r['rights']]}  ·  {r['session'] or '세션 미지정'}"
            + ("  ·  보관함" if r["archived"] else "") + (f"  ·  {r['tags']}" if r["tags"] else "")
            for r in selection))
        body.addWidget(self.preview, 1)
        fields = pad(QGridLayout(), 0, 7)
        self.picks = {}
        for i, (key, name, choices) in enumerate((
                ("origin", "원본 출처", _ORIGINS), ("role", "용도", _ROLES),
                ("rights", "사용권", _RIGHTS), ("archived", "보관", {1: "보관함으로 이동", 0: "보관함에서 복원"}))):
            pick = self.picks[key] = QComboBox()
            pick.setAccessibleName(name)
            pick.addItem("변경 안 함")
            for value, text in choices.items():
                pick.addItem(text, value)
            if key == "origin" and any(r["kind"] != "original" for r in selection):
                pick.setEnabled(False)
                pick.setToolTip("원본만 선택해야 출처를 지정할 수 있습니다.")
            fields.addWidget(label(name), i // 2, i % 2 * 2)
            fields.addWidget(pick, i // 2, i % 2 * 2 + 1)
            pick.currentIndexChanged.connect(self._scope_changed if key != "archived" else self._changed)
        self.session = QLineEdit()
        self.session.setPlaceholderText("새 세션 이름")
        self.session.setEnabled(False)
        self.apply_session = QCheckBox("세션 지정")
        self.apply_session.toggled.connect(self.session.setEnabled)
        self.apply_session.toggled.connect(self._changed)
        fields.addWidget(self.apply_session, 2, 0)
        fields.addWidget(self.session, 2, 1, 1, 3)
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("쉼표로 구분합니다. 기존 태그는 유지합니다.")
        self.tags.setAccessibleName("추가할 태그")
        self.session.setAccessibleName("변경할 세션")
        fields.addWidget(label("태그 추가"), 3, 0)
        fields.addWidget(self.tags, 3, 1, 1, 3)
        body.addLayout(fields)
        self.notice = label("세션은 분할에 영향을 줍니다. 출처·용도 변경 시 연결된 라벨을 다시 검수해야 할 수 있습니다.", "warning")
        self.notice.setWordWrap(True)
        body.addWidget(self.notice)
        self.confirm = QCheckBox("선택한 영상별로 출처와 사용 범위를 확인했습니다.")
        self.confirm.toggled.connect(self._changed)
        self.save = button("선택 영상에 적용", self.accept, primary=True)
        body.addWidget(row(self.confirm, None, button("취소", self.reject), self.save))
        self.tags.textChanged.connect(self._changed)
        self.session.textChanged.connect(self._changed)
        self._changed()

    def _changes(self):
        changes = {k: w.currentData() for k, w in self.picks.items() if w.isEnabled() and w.currentIndex()}
        if self.apply_session.isChecked():
            changes["session"] = self.session.text().strip()
        return changes

    def _scope_changed(self, *_):
        self.confirm.setChecked(False)
        self._changed()

    def _changed(self, *_):
        changes = self._changes()
        confirm = bool({"origin", "role", "rights"} & changes.keys())
        self.confirm.setVisible(confirm)
        possible = bool(changes or self.tags.text().strip(" ,")) and changes.get("session") != ""
        self.save.setEnabled(possible and (not confirm or self.confirm.isChecked()))

    def accept(self):
        if not self.save.isEnabled():
            return
        try:
            self.project.organize(self.selection, add_tags=self.tags.text(), **self._changes())
        except (ValueError, sqlite3.Error) as exc:
            self.notice.setText(str(exc))
            return
        super().accept()


class CatalogPanel(QWidget):
    annotateRequested = Signal(str, object)
    inspectRequested = Signal(str)
    organizeRequested = Signal(object)

    def __init__(self, project: Project, parent=None):
        super().__init__(parent)
        self.project = project
        self.plan: Plan | None = None
        self.entries = []
        self.filters = {}
        self._thumbnail = None
        self.search = _input("영상·사건·물체·작업자·메모 검색")
        self.tags = _input("태그")
        self.session = _input("촬영 세션")
        for edit in (self.search, self.tags, self.session):
            edit.textChanged.connect(self._apply)
        self.reset = button("초기화", self.clear_filters, flat=True, graphic="clear", tip="검색 조건 지우기")
        filters = pad(QGridLayout(), 0, 6)
        filters.addWidget(self.search, 0, 0, 1, 2)
        filters.addWidget(self.tags, 1, 0)
        filters.addWidget(self.session, 1, 1)
        filters.addWidget(self._filter("state", "검수 상태", _STATES), 0, 2)
        filters.addWidget(self._filter("outcome", "접촉 여부", {"known": "접촉 판정 있음", **OUTCOMES,
                                       "unknown": "접촉 판단 불가"}), 0, 3)
        filters.addWidget(self._filter("risk", "위험 여부", {"known": "위험 판정 있음", **RISKS,
                                       "unknown": "위험 판단 불가"}), 0, 4)
        self.usage = self._filter("usage", "과제 포함 여부", {"included": "과제 포함", "excluded": "과제 제외"})
        filters.addWidget(self.usage, 0, 5, 1, 2)
        filters.addWidget(self._filter("kind", "자료 종류", {"original": "원본 전체",
                                     "derived": "파생본 전체", **_KINDS}), 1, 2)
        filters.addWidget(self._filter("method", "작성·관측", {"direct": "직접 작성", "derived": "파생 제안 기반",
                                      **METHODS, "empty": "장별 관측 없음"}), 1, 3)
        filters.addWidget(self._filter("role", "용도·보관", {**_ROLES, "archived": "보관함",
                                      "active": "보관함 제외", **_RIGHTS}), 1, 4)
        filters.addWidget(self._filter("split", "분할", {**SPLIT_NAMES, "locked": "이전 판본 고정"}), 1, 5)
        filters.addWidget(self.reset, 1, 6)
        for i, stretch in enumerate((7, 7, 6, 6, 6, 6)):
            filters.setColumnStretch(i, stretch)
        self.materials = _chart("검색 결과")
        self.progress = _chart("주석 작업")
        self.candidates = _chart("과제 입력 후보")
        summary = row(self.materials, self.progress, self.candidates, spacing=8)
        for i in range(3):
            summary.layout().setStretch(i, 1)

        self.table = QTableView()
        self.table.setAccessibleName("영상별 최신 주석과 미작업 영상")
        self.model = _Model(self.table)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(47)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.activated.connect(self._annotate)
        self.table.selectionModel().currentRowChanged.connect(self._details)
        self.table.selectionModel().selectionChanged.connect(self._selection)
        two_lines = _TwoLines(self.table)
        for col in range(4):
            self.table.setItemDelegateForColumn(col, two_lines)
        header = self.table.horizontalHeader()
        self._size_mode = None
        header.setMinimumSectionSize(55)
        header.setSectionsClickable(True)
        header.setSortIndicator(0, Qt.AscendingOrder)
        header.setSortIndicatorShown(True)
        header.sortIndicatorChanged.connect(self._apply)

        self.empty = label("", "muted")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        self.thumb = label()
        self.thumb.setFixedSize(84, 50)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.name = label("", "section")
        self.subtitle = label("", "muted")
        for w in (self.name, self.subtitle):
            w.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        header_line = row(self.thumb, row(self.name, self.subtitle, spacing=2, vertical=True), spacing=10)
        header_line.layout().setStretch(1, 1)
        self.details = QTextBrowser()
        self.details.setAccessibleName("선택한 영상의 주석과 계보")
        self.details.setPlaceholderText("영상 한 편을 고르거나 Ctrl·Shift를 누른 채 여러 편을 선택해 함께 정리하세요.")
        self.details.setOpenLinks(False)
        self.details.setStyleSheet("QTextBrowser { background:transparent; border:0; padding:0; }")
        self.annotate = button("주석 열기", self._annotate, primary=True, graphic="label")
        self.new = button("", self._new, graphic="plus", tip="선택한 영상에 새 주석 작성")
        self.inspect = button("영상 정보", self._inspect, graphic="info",
                              tip="Ctrl·Shift로 여러 영상을 선택해 한 번에 정리할 수 있습니다.")
        self.organize = button("선택 정리", lambda: self.organizeRequested.emit(self.selected_clips()),
                               graphic="edit", primary=True, name="organizeClips")
        aside = row(header_line, self.details, row(self.annotate, self.new, None, self.inspect, self.organize),
                    vertical=True, name="sheet", margin=12, spacing=9)
        aside.setFixedWidth(295)
        aside.layout().setStretch(1, 1)
        body = row(self.stack, aside, spacing=10)
        body.layout().setStretch(0, 1)
        layout = pad(QVBoxLayout(self), 12, 10)
        layout.addLayout(filters)
        layout.addWidget(summary)
        layout.addWidget(body, 1)
        self._apply()

    def resizeEvent(self, event):
        # Preserve user-adjusted column widths within each display range.
        mode = 0 if self.width() < 960 else 1 if self.width() < 1070 else 2
        if mode != self._size_mode:
            self._size_mode = mode
            head = self.table.horizontalHeader()
            head.setSectionResizeMode(0, QHeaderView.Stretch if mode else QHeaderView.Interactive)
            widths = (140, 95, 108, 100, 78, 78, 65, 65) if mode == 2 else (128, 80, 90, 88, 69, 69, 55, 55)
            for col, width in enumerate(widths):
                self.table.setColumnWidth(col, width)
        super().resizeEvent(event)

    def _filter(self, key, title, options):
        box = self.filters[key] = QComboBox()
        box.setAccessibleName(title)
        box.setToolTip(title)
        box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        box.addItem(title)
        for value, text in options.items():
            box.addItem(text, value)
        box.currentIndexChanged.connect(self._apply)
        return box

    def set_plan(self, plan: Plan):
        """Only the owner changes the plan. Local filters never change the inclusion policy."""
        self.plan = plan
        self.entries = list(_entries(plan))
        self._thumbnail = None
        previous = self.usage.currentData()
        with QSignalBlocker(self.usage):
            while self.usage.count() > 3:
                self.usage.removeItem(self.usage.count() - 1)
            for cause in sorted(set(plan.excluded.values())):
                self.usage.addItem("제외 · " + cause, cause)
            self.usage.setCurrentIndex(max(0, self.usage.findData(previous)))
        self._apply()

    def select_asset(self, asset):
        """Focus a visible clip without changing filters or opening its editor."""
        current = self._current()
        if current and current.asset == asset:
            return True
        for i, item in enumerate(self.model.rows):
            if item.asset == asset:
                self.table.setCurrentIndex(self.model.index(i, 0))
                return True
        return False

    def clear_filters(self):
        for w in (self.search, self.tags, self.session):
            with QSignalBlocker(w):
                w.clear()
        for box in self.filters.values():
            with QSignalBlocker(box):
                box.setCurrentIndex(0)
        self._apply()

    def _current(self):
        index = self.table.currentIndex()
        selection = self.table.selectionModel()
        # Ctrl-click or Ctrl+arrows can leave the keyboard cursor on an unselected row.
        if not selection.isSelected(index):
            index = next(iter(selection.selectedRows()), QModelIndex())
        if index.isValid() and index.row() < len(self.model.rows):
            return self.model.rows[index.row()]

    def _apply(self):
        previous = self._current()
        facets = {(key, box.currentData()) for key, box in self.filters.items() if box.currentIndex() > 0}
        for box in self.filters.values():
            box.setToolTip(f"{box.accessibleName()}   ·   {box.currentText()}" if box.currentIndex()
                           else box.accessibleName())
        text = identity(self.search.text()).split()
        tags = identity(self.tags.text()).split()
        session = identity(self.session.text())
        rows = []
        for item in self.entries:
            # Short numbers in a filename should not match random bytes of every SHA-256.
            if not facets <= item.facets or any(word not in item.search and
                    (len(word) < 8 or word not in item.identifiers) for word in text):
                continue
            info = self.plan.assets[item.asset]
            if session and session not in identity(info["session"]):
                continue
            if tags and any(word not in identity(info["tags"]) for word in tags):
                continue
            rows.append(item)
        header = self.table.horizontalHeader()
        column = header.sortIndicatorSection()

        def sort_key(item):
            rev = item.revision
            return (identity(item.primary[column]), identity(item.secondary[2]) if column == 2 else "",
                    identity(item.primary[0]),
                    rev.label.start if rev else -1, item.key)

        rows.sort(key=sort_key, reverse=header.sortIndicatorOrder() == Qt.DescendingOrder)
        with QSignalBlocker(self.table.selectionModel()):
            self.model.show_rows(rows)
            if rows:
                same = next((j for j, e in enumerate(rows) if previous and e.key == previous.key), None)
                if same is None:
                    same = next((j for j, e in enumerate(rows) if previous and e.asset == previous.asset), 0)
                self.table.setCurrentIndex(self.model.index(same, 0))
        self.stack.setCurrentWidget(self.table if rows else self.empty)
        self.empty.setText("조건에 맞는 항목이 없습니다.\n검색 조건을 초기화해 보세요." if self.entries
                           else "아직 영상이 없습니다.\n관찰실에서 영상을 가져오세요.")
        self._summary(rows)
        self._selection()

    def selected_clips(self):
        rows = sorted(i.row() for i in self.table.selectionModel().selectedRows())
        return list(dict.fromkeys(self.model.rows[i].asset for i in rows))

    def _selection(self):
        count = len(self.selected_clips())
        self.organize.setText(f"선택한 {count:,}편 일괄 정리")
        self.organize.setVisible(count > 1)
        self.inspect.setVisible(count < 2)
        self.annotate.setVisible(count < 2)
        self._details()

    def _summary(self, rows):
        assets = {e.asset for e in rows}
        events = {identity(e.revision.label.event) for e in rows if e.revision and e.state != "withdrawn"}
        sources = Counter(_kind(self.plan, a) for a in assets)
        derived = len(assets) - sum(sources[k] for k in _ORIGINS)
        work = Counter(e.state for e in rows)
        active = len(rows) - work["unworked"] - work["withdrawn"]
        inputs = [e.revision for e in rows if e.included]
        input_events = {identity(r.label.event) for r in inputs}
        contact = self.plan and self.plan.policy.task == "contact"
        values = OUTCOMES if contact else RISKS
        totals = Counter(r.label.outcome if contact else r.label.risk for r in inputs)
        distribution = "   ".join(f"{text} {totals[key]:,}" for key, text in values.items())
        _metric(self.materials, f"영상 {len(assets):,}편   ·   사건 ID {len(events):,}개",
                f"실사 {sources['recording']:,}   모의 {sources['simulation']:,}   "
                f"출처 미지정 {sources['unspecified']:,}   파생 {derived:,} (합성 {sources['composite']:,})")
        _metric(self.progress, f"승인 {work['approved']:,} / 활성 주석 {active:,}개",
                f"미작업 {work['unworked']:,}편   제안 {work['proposed']:,}   검수 대기 {work['submitted']:,}   "
                f"수정 요청 {work['returned']:,}   재검 {work['stale']:,}")
        _metric(self.candidates, f"과제 포함   {len({r.asset for r in inputs}):,}편   ·   "
                f"사건 ID {len(input_events):,}개   ·   주석 {len(inputs):,}개", "주석별   " + distribution)

    def _annotate(self):
        item = self._current()
        if item:
            self.annotateRequested.emit(*item.key)

    def _new(self):
        item = self._current()
        if item:
            self.annotateRequested.emit(item.asset, None)

    def _inspect(self):
        item = self._current()
        if item:
            self.inspectRequested.emit(item.asset)

    def _details(self):
        item = self._current()
        for control in (self.annotate, self.new, self.inspect):
            control.setEnabled(item is not None)
        self.new.setVisible(bool(item and item.revision and self.organize.isHidden()))
        self.annotate.setText("주석 열기" if item and item.revision else "새 주석")
        self.details.clear()
        if not item:
            self._thumbnail = None
            self.name.setText("선택 없음")
            self.name.setToolTip("")
            self.subtitle.clear()
            self.thumb.clear()
            return
        plan = self.plan
        a, r = item.asset, item.revision
        info = plan.assets[a]
        if a != self._thumbnail:
            self._thumbnail = a
            try:
                preview = self.project.thumbnail(a)
            except sqlite3.Error:
                preview = None
            pixmap = QPixmap()
            if preview and pixmap.loadFromData(preview, "JPEG"):
                self.thumb.setPixmap(pixmap.scaled(self.thumb.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                self.thumb.setText("미리보기 없음")
        self.name.setText(self.fontMetrics().elidedText(info["name"], Qt.ElideMiddle, 167))
        self.name.setToolTip(info["name"])
        self.subtitle.setText(f"{_KINDS[_kind(plan, a)]}  ·  {info['frames']:,}장")

        parts = []

        def line(title, body, color=LIGHT):
            text = escape(str(body)).replace("\n", "<br>")
            parts.append(f'<p style="margin:0 0 9px"><span style="color:{DIM};font-size:12px">'
                         f'{escape(title)}</span><br><span style="color:{color}">{text}</span></p>')

        line(TASKS[plan.policy.task], "과제 포함" if item.included else f"제외   ·   {item.cause}",
             _MINT if item.included else ACCENT)
        if plan.issues:
            line("판본 고정 보류", "분할·누수 탭에서 계획 오류를 확인하세요.", ACCENT)
        if r:
            v = r.label
            line(f"{_STATES[item.state]}   ·   v{r.rev}   ·   {r.actor}",
                 f"{v.event}   ·   {v.subject} → {v.target}\n{v.start+1:,}–{v.stop:,}장   ·   "
                 f"{OUTCOMES[v.outcome]}   ·   {RISKS[v.risk]}")
            if r.reason:
                line("최근 사유", r.reason)
            if r.stale:
                line("재검수", "원본 판본 또는 근거가 바뀌었습니다.", ACCENT)
        role = _ROLES[info["role"]] + ("   ·   보관함" if info["archived"] else "")
        line("용도와 사용권", f"{role}   ·   {_RIGHTS[info['rights']]}")
        line("촬영 세션   ·   태그", f"{info['session'] or '미지정'}   ·   {info['tags'] or '없음'}")
        group = plan.graph.groups[a]
        split = item.primary[7]
        if a in plan.locked:
            split += f"   ·   이전 고정 {SPLIT_NAMES.get(plan.locked[a], '미상')}"
        reasons = plan.graph.reasons(a)
        line(f"묶음 {group[:10]}   ·   {split}", reasons[0])
        if len(reasons) > 1:
            def readable(link):
                # The graph keeps stable IDs. Also show clip names for a human reviewer.
                return " ".join(f"{plan.assets[s]['name']} ({s[:8]})" if s in plan.assets else s
                                for s in link.split(" "))

            line("직접 연결", "\n".join(map(readable, reasons[1:])))
        if a in plan.composite:
            line("합성 계보", "실제 접촉·위험 확정 불가", ACCENT)
        if info["kind"] != "original":
            line("기준 원본의 출처", _ORIGINS[plan.origins[a]])
        if r:
            if r.parent:
                line("상위 주석", f"{r.parent}   ·   v{r.parent_rev}")
            if r.warnings:
                line("변환 경고", "\n".join(r.warnings), ACCENT)
            counts = Counter(obs.method for obs in v.track.values())
            methods = "   ·   ".join(f"{METHODS[k]} {n:,}" for k, n in counts.items())
            line("장별 관측", methods or "기록 없음")
            line(f"판단 근거   ·   {EVIDENCE[v.evidence]}", v.basis or "미기록")
            if v.reference:
                line("근거 영상", plan.assets[v.reference]["name"])
            if v.criterion:
                line("판정 규칙", v.criterion)
            if v.notes:
                line("주석 메모", v.notes)
            line("주석 ID", r.id)
        if info["notes"]:
            line("영상 메모", info["notes"])
        line("영상 ID", a)
        line("파일 SHA-256", info["sha256"])
        line("여러 영상 정리", "Ctrl·Shift로 행을 선택하거나 표에서 Ctrl+A로 검색 결과 전체를 선택하세요.")
        self.details.setHtml("".join(parts))
