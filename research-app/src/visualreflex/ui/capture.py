"""Inspect external sensor evidence without replacing the presentation clock."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QFileDialog, QMessageBox, QSpinBox, QTableView,
    QVBoxLayout,
)

from ..capture import REFERENCE, STATUS, capture_source, read_capture, validate_capture, write_capture
from ..project import Project
from .jobs import error, run_job
from .guide import context_help
from .theme import button, label, pad, row, fit_window


class _Table(QAbstractTableModel):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.ordinals = dialog.ordinals
        self.stamps = dialog.index.timeline.stamps
        self.rows = None
        self.derived = not dialog.editable
        self.columns = [("원본 번호", 82), ("원시 PTS", 110), ("센서 기록", 100),
                        ("하한 (ns)", 180), ("상한 (ns)", 180), ("측정 근거 또는 사유", 190)]
        if self.derived:
            self.columns.insert(0, ("현재 번호", 82))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.ordinals)

    def columnCount(self, parent=QModelIndex()):
        return len(self.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section][0]

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.TextAlignmentRole and index.column() != len(self.columns) - 1:
            return Qt.AlignCenter
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        i = index.row()
        n = self.ordinals[i]
        cells = [n + 1, self.stamps[n].pts]
        if self.rows is None:
            cells.extend(["기록 없음", None, None, None])
        else:
            _, _, status, lower, upper, evidence = self.rows[n]
            cells.extend([STATUS[status], lower, upper, evidence])
        if self.derived:
            cells.insert(0, i + 1)
        value = cells[index.column()]
        return "—" if value is None else str(value)


def _note(role="muted"):
    text = label("", role)
    text.setWordWrap(True)
    text.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return text


class CaptureDialog(QDialog):
    def __init__(self, project: Project, asset: str, position: int, parent=None):
        super().__init__(parent)
        self.project = project
        self.info, self.index, self.ordinals, edits = capture_source(project, asset)
        self.source = self.info["id"]
        self.editable = self.source == asset
        if not 0 <= position < len(self.ordinals):
            raise ValueError("현재 장 번호가 영상 범위를 벗어났습니다.")
        self.saved = project.work(self.source, "capture")
        self.invalid = ""
        try:
            validate_capture(self.info, self.index, self.saved)
        except ValueError as exc:
            self.invalid = str(exc)
        self.pending = None
        self.setWindowTitle("촬영 시계와 불확실성 · VisualReflex Studio")
        fit_window(self, 1060, 670)
        context_help(self, "CAPTURE.md")
        layout = pad(QVBoxLayout(self), 18, 10)
        self.state = label("", "accent")
        layout.addWidget(row(label("촬영 시계와 불확실성", "title"), None, self.state))
        origin = _note("section")
        origin.setText(f"원본   {self.info['name']}     ·     스트림 #{self.index.meta['stream']}"
                       f"     ·     PTS 1틱 = {self.index.timeline.base}초")
        layout.addWidget(origin)
        self.notice = _note("warning")
        notice = "센서 시계의 측정 범위는 영상의 표시 시각·접촉 시각·경보 가용 시각과 구분하세요."
        if not self.editable:
            tags = " · ".join(sorted(edits)) or "화면 편집"
            notice = f"{tags}  ·  원본 참조 전용. 출력 장은 새 노출이 아닙니다. " + notice
            if "합성" in edits:
                notice += "\n기준 영상의 원본 장만 표시합니다. 합성 물체와 빈 배경의 시각은 포함하지 않습니다."
        self.notice.setText(notice)
        layout.addWidget(self.notice)
        self.summary = _note("section")
        self.digest = _note()
        layout.addWidget(self.summary)
        layout.addWidget(self.digest)

        self.number = QSpinBox()
        self.number.setAccessibleName("현재 영상 장 번호")
        self.number.setRange(1, len(self.ordinals))
        self.number.setSuffix(f" / {len(self.ordinals):,}")
        self.number.setValue(position + 1)
        self.number.setKeyboardTracking(False)
        self.table = QTableView()
        self.model = _Table(self)
        self.table.setModel(self.model)
        self.table.setAccessibleName("원본 장별 촬영 기록")
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        for j, (_, width) in enumerate(self.model.columns):
            self.table.setColumnWidth(j, width)
        self.number.valueChanged.connect(self._select)
        self.table.selectionModel().currentRowChanged.connect(self._follow)
        self.template = button("CSV 양식 저장", lambda: self._export(True), name="captureTemplate")
        self.load = button("CSV 미리보기", self._read, graphic="folder", name="captureRead")
        self.export = button("CSV 내보내기", lambda: self._export(False), name="captureExport")
        tools = row(label("장 번호"), self.number, None, self.template, self.load, self.export)
        layout.addWidget(tools)
        layout.addWidget(self.table, 1)
        self.guide = _note()
        layout.addWidget(self.guide)
        self.approve = QCheckBox("외부 센서의 시계·노출 기준·측정 구간과 원본 장 대응을 확인했습니다.")
        layout.addWidget(self.approve)
        self.clear = button("기록 연결 해제", self._clear, flat=True, name="captureClear")
        self.discard = button("미리보기 취소", self._discard)
        self.save = button("승인 후 연결", self._commit, primary=True, name="captureSave")
        self.approve.toggled.connect(self.save.setEnabled)
        layout.addWidget(row(self.clear, None, self.discard, self.save, button("닫기", self.reject)))
        for widget in (self.template, self.load, self.export, self.save, self.clear):
            widget.setVisible(self.editable)
        self._refresh()

    def _select(self, number):
        self.table.selectRow(number - 1)
        self.table.scrollTo(self.model.index(number - 1, 0), QTableView.PositionAtCenter)

    def _follow(self, current):
        if current.isValid():
            with QSignalBlocker(self.number):
                self.number.setValue(current.row() + 1)

    def _refresh(self):
        preview = self.pending is not None
        data = self.pending if preview else self.saved
        if self.invalid and not preview:
            data = None
        self.model.beginResetModel()
        self.model.rows = data["rows"] if data else None
        self.model.endResetModel()
        self._select(self.number.value())
        self.state.setText("미리보기 · 저장 전" if preview else "연결됨" if data else "기록 없음")
        digest = "원본 SHA-256    " + self.info["sha256"]
        if data:
            counts = Counter(r[2] for r in data["rows"])
            totals = "   ·   ".join(f"{v} {counts[k]:,}장" for k, v in STATUS.items())
            self.summary.setText(f"시계 {data['clock_id']}   ·   {REFERENCE[data['reference']]}"
                                 f"     |     원본 전체    {totals}")
            digest += "\n표 SHA-256       " + data["sha256"]
        else:
            self.summary.setText("외부 센서 기록이 없습니다. 촬영 시각을 PTS나 FPS로 계산하지 않습니다.")
        self.digest.setText(digest)
        if self.invalid and not preview:
            self.state.setText("기록 검증 실패")
            self.summary.setText(self.invalid)
        guide = "화면 번호는 1부터, CSV의 ordinal은 0부터입니다. 기록 누락은 영상에 있는 장의 센서 기록이 빠진 상태입니다."
        if self.editable and not preview:
            guide += ("\nCSV 열은 텍스트로 여세요. 시계 ID와 근거를 쓰고 상태는 measured(측정) · missing(누락) · unknown(미상) 중 고르세요."
                      "\n노출 기준은 exposure_start(시작) · exposure_midpoint(중간) · exposure_end(끝) · first_row_start(첫 행 시작) 중 하나입니다.")
        self.guide.setText(guide)
        self.approve.setChecked(False)
        self.approve.setVisible(preview)
        self.discard.setVisible(preview)
        self.save.setEnabled(False)
        self.save.setText("승인 후 교체" if self.saved is not None else "승인 후 연결")
        self.clear.setEnabled(self.saved is not None and not preview)
        self.export.setEnabled(data is not None)

    def _read(self):
        path, _ = QFileDialog.getOpenFileName(self, "외부 센서 기록 선택", "", "CSV (*.csv)")
        if path and self.editable:
            self.pending = run_job(self, "촬영 기록 검증", lambda progress:
                                   read_capture(Path(path), self.info, self.index, progress))
            self._refresh()

    def _export(self, template):
        data = None if template else self.pending or self.saved
        name = "capture-template.csv" if template else "capture.csv"
        path, _ = QFileDialog.getSaveFileName(self, "새 CSV 저장", name, "CSV (*.csv)")
        if path and self.editable:
            run_job(self, "촬영 기록 저장", lambda progress:
                    write_capture(Path(path), self.info, self.index, data, progress))

    def _discard(self):
        self.pending = None
        self._refresh()

    def _commit(self):
        if not self.editable or self.pending is None or not self.approve.isChecked():
            return
        candidate = self.pending

        def store(progress):
            self.project.verify_file(self.source, progress)
            validate_capture(self.info, self.index, candidate)
            progress("촬영 기록 연결", 1, 1)
            self._store(candidate)
            return True

        if run_job(self, "원본 지문과 촬영 기록 확인", store):
            self.saved, self.invalid = candidate, ""
            self._discard()

    def _store(self, value):
        if self.project.work(self.source, "capture") != self.saved:
            raise ValueError("다른 작업에서 촬영 기록이 변경됐습니다. 창을 다시 여세요.")
        self.project.save_work(self.source, "capture", value)

    def _clear(self):
        if not self.editable or self.saved is None or self.pending is not None:
            return
        answer = QMessageBox.question(
            self, "촬영 기록 연결 해제", "프로젝트에서 이 표를 제거할까요? 모든 파생본의 원본 참조도 사라집니다."
            "\n원본 영상과 외부 CSV는 그대로 유지됩니다.", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            try:
                self._store(None)
            except Exception as exc:
                error(self, exc)
                return
            self.saved, self.invalid = None, ""
            self._refresh()
