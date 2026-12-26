"""Class and sample coverage. No assignment or release editing in this view."""
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHeaderView, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ..dataset import SPLIT_NAMES, TASKS
from ..distribution import METRICS, distribution
from ..releases import snapshot
from ..split import SPLITS
from .guide import context_help
from .jobs import error, run_job
from .theme import ACCENT, button, fit_window, label, pad, row

UNITS = {"group": "묶음", "event": "사건", "label": "주석", "video": "편", "frame": "장", "box": "박스"}


def show_distribution(owner, *, preview=None, version=None):
    project = owner.project

    def read(progress):
        if version:
            value = snapshot(project, version)
            return value["name"], distribution(value, progress)
        title = "고정 보류" if preview.issues else "현재 미리보기"
        return title, distribution(preview, progress)

    result = run_job(owner, "분할 구성표", read)
    if result:
        dialog = DistributionDialog(owner, *result)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()


class DistributionDialog(QDialog):
    def __init__(self, owner, name, report):
        super().__init__(owner)
        self.report = report
        self.setWindowTitle("분할 구성표 · VisualReflex Studio")
        fit_window(self, 880, 820)
        context_help(self, "DATASETS.md#분할-구성표-읽기")
        self.save = button("구성표 CSV", self._save, graphic="export")
        layout = pad(QVBoxLayout(self), 16, 10)
        layout.addWidget(row(label("분할 구성표", "title"), label(TASKS[report.policy.task], "muted"),
                             None, self.save, button("닫기", self.close)))
        title = "고정 당시  ·  " + name if report.version else name
        self.scope = label(self.fontMetrics().elidedText(title, Qt.ElideMiddle, 420) + "    ·    " + report.stamp[:16])
        self.scope.setToolTip(title + "\n" + report.stamp)
        layout.addWidget(self.scope)
        self.table = QTableWidget(len(METRICS), 6)
        self.table.setAccessibleName("분할별 표본 수와 승인 판정")
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setHorizontalHeaderLabels(["항목", "단위", *(SPLIT_NAMES[s] for s in SPLITS), "합계"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(27)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        for j in (0, 1):
            header.setSectionResizeMode(j, QHeaderView.ResizeToContents)
        for i, (key, text, kind) in enumerate(METRICS):
            values = (text, UNITS[kind], *(f"{n:,}" for n in report.values(key)))
            for j, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(f"{text}  ·  {value}")
                if j >= 2:
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if key in ("groups", "events", "frames"):
                    cell.setForeground(QColor(ACCENT))
                self.table.setItem(i, j, cell)
        layout.addWidget(self.table, 1)
        if report.blocked:
            note = "판본 고정 보류 중입니다. 분할 탭의 문제를 확인하세요."
        elif report.version:
            note = "고정 시점의 구성입니다. 현재 사용 가능 여부는 고정 판본 탭에서 확인하세요."
        else:
            note = "현재 적용한 조건과 배정의 집계입니다. 고정 전에는 입력이 바뀔 수 있습니다."
        self.message = label(note, "warning")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        help_text = label("한 사건의 여러 영상·물체·대상에 각각 주석이 있을 수 있습니다. "
                          "한 사건에 서로 다른 판정이 있으면 해당 사건 행에 각각 포함합니다. "
                          "판단 불가와 박스 미기록은 비위험의 근거가 되지 않습니다.", "muted")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

    def _save(self):
        path, _ = QFileDialog.getSaveFileName(self, "구성표 저장", "분할 구성표.csv", "CSV (*.csv)")
        if path:
            out = Path(path)
            if out.suffix.lower() != ".csv":
                out = out.with_name(out.name + ".csv")
            try:
                self.report.save(out)
            except OSError as exc:
                error(self, "구성표를 저장하지 못했습니다. 새 경로를 확인하세요. " + str(exc))
                return
            self.save.setText("CSV 저장됨")
            self.save.setToolTip(str(out))
