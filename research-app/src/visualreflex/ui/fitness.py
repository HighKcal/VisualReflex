"""Explain fitness checks for the applied split or the selected frozen release."""
from dataclasses import replace
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QPlainTextEdit, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..dataset import SPLIT_NAMES, TASKS
from ..exposure import inspect_references
from ..fitness import QUESTIONS, fitness
from ..media import check_files
from ..project import Conflict
from ..releases import snapshot
from .guide import context_help
from .jobs import run_job
from .theme import button, fit_window, label, pad, row


QUESTION_NAMES = {
    "visual": "시각 관측 실험",
    "replay": "연속 입력 재생",
    "contact": "접촉 여부 평가",
    "risk": "위험 여부 평가",
    "early": "조기 경보 평가",
    "false_alarm": "오경보 평가",
    "physical_direction": "실공간 접근 방향 평가",
}


def show_fitness(owner, *, preview=None, version=None, references=(), catalog_stamp=None):
    project = owner.project

    def check_current():
        if project.catalog_stamp() != catalog_stamp:
            raise Conflict("자료가 변경되었습니다. ‘새로 고침’으로 미리보기를 갱신한 뒤 다시 검사하세요.")

    def read(progress):
        comparison = None
        if version:
            selected = snapshot(project, version)
            scope = f"고정 판본 · {selected['name']}"
        else:
            progress("현재 분할 확인", 0, 0)
            check_current()
            scope = "현재 분할 미리보기"
            selected = preview
            if references:
                comparison = inspect_references(project, preview, references)
                if comparison.blocked and comparison.summary not in preview.issues:
                    selected = replace(preview, issues=[*preview.issues, comparison.summary])
        report = fitness(project, selected, progress=progress,
                         cross_check=comparison.evidence(references) if comparison and not comparison.stale else None)
        report["reference_digests"] = (report["details"]["cross_check"] or {}).get("sha256", [])
        report.pop("details")
        if not version:
            check_current()
        if comparison and not comparison.stale:
            try:
                for table in references:
                    check_files(table.files)
            except (ValueError, OSError) as exc:
                raise Conflict("검사 중 기존 분할 대조 파일이 변경되었습니다. 다시 추가하세요.") from exc
        return scope, report, comparison.summary if comparison else ""

    result = run_job(owner, "연구 적격성 검사", read)
    if result:
        dialog = FitnessDialog(owner, *result)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.open()


def _readout(name, text=""):
    view = QPlainTextEdit()
    view.setAccessibleName(name)
    view.setReadOnly(True)
    view.setTabChangesFocus(True)
    view.setPlainText(text)
    return view


def _table(name, columns, size):
    view = QTableWidget(size, len(columns))
    view.setAccessibleName(name)
    view.setHorizontalHeaderLabels(columns)
    view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    view.setSelectionBehavior(QAbstractItemView.SelectRows)
    view.setSelectionMode(QAbstractItemView.SingleSelection)
    view.setAlternatingRowColors(True)
    view.setWordWrap(False)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(29)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    return view


def _finding(code, finding):
    examples = [SPLIT_NAMES.get(v, v) if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                for v in finding["examples"]]
    description = f"{finding['message']}  ({finding['count']:,}건)"
    lines = [description, f"항목 코드  {code}"]
    if examples:
        lines.extend(["예시", *examples])
    return "\n".join(lines)


class FitnessDialog(QDialog):
    def __init__(self, owner, scope, report, comparison):
        super().__init__(owner)
        self.report = report
        self.setWindowTitle("연구 적격성 · VisualReflex Studio")
        fit_window(self, 900, 685)
        context_help(self, "FITNESS.md")
        layout = pad(QVBoxLayout(self), 16, 10)
        self.close_button = button("닫기", self.close)
        layout.addWidget(row(label("연구 적격성", "title"), None, self.close_button))
        full_scope = f"{scope}  ·  {TASKS[report['task']]}"
        self.scope = label(self.fontMetrics().elidedText(full_scope, Qt.ElideMiddle, 470), "muted")
        self.scope.setAccessibleName(full_scope)
        self.scope.setToolTip(full_scope)
        layout.addWidget(self.scope)

        catalog = report["catalog"]
        self.catalog_status = label(
            "원장·분할 검사 조건 충족" if catalog["eligible"] else
            f"원장·분할 검사 보류 · 사유 {len(catalog['issues']):,}건",
            "section" if catalog["eligible"] else "warning",
        )
        layout.addWidget(self.catalog_status)
        limit = label("조건 충족은 등록된 근거의 검사 결과입니다. 표본의 대표성, 통계적 충분성과 성능은 별도로 검증합니다.", "muted")
        limit.setWordWrap(True)
        layout.addWidget(limit)

        self.tabs = QTabWidget()
        self._questions()
        self.tabs.addTab(self._counts(), "분할별 근거")
        findings = "\n\n".join(_finding(k, v) for k, v in report["findings"].items())
        self.findings = _readout("전체 확인 사항과 예시", findings or "추가 확인 사항이 없습니다.")
        self.tabs.addTab(self.findings, "확인 사항")
        self.catalog = _readout("원장 검사 근거, 제외 사유와 한계", self._catalog(scope, comparison))
        self.tabs.addTab(self.catalog, "원장과 한계")
        layout.addWidget(self.tabs, 1)
        self.questions.setFocus()

    def _questions(self):
        tab = QWidget()
        contents = pad(QHBoxLayout(tab), 8, 8)
        self.questions = _table("연구 질문별 검사 상태", ("연구 질문", "상태"), len(QUESTIONS))
        self.questions.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        first_blocked = None
        for i, key in enumerate(QUESTIONS):
            result = self.report["questions"][key]
            status = "조건 충족" if result["meets_checks"] else "보류"
            if first_blocked is None and not result["meets_checks"]:
                first_blocked = i
            for j, value in enumerate((QUESTION_NAMES[key], status)):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.questions.setItem(i, j, item)
        self.question_details = _readout("선택한 연구 질문의 보류 사유")
        self.questions.currentCellChanged.connect(self._question_selected)
        self.questions.setCurrentCell(first_blocked or 0, 0)
        contents.addWidget(self.questions, 2)
        contents.addWidget(self.question_details, 3)
        self.tabs.addTab(tab, "연구 질문")

    def _question_selected(self, row_index, *_):
        if row_index < 0:
            self.question_details.clear()
            return
        key = QUESTIONS[row_index]
        result = self.report["questions"][key]
        details = [_finding(k, self.report["findings"][k]) for k in result["blocked_by"]]
        if "catalog" in result["blocked_by"]:
            details.insert(0, "선별·분할·현재 출력 자격의 자세한 사유는 ‘원장과 한계’에 있습니다.")
        self.question_details.setPlainText("\n\n".join([
            QUESTION_NAMES[key], *(details or ["이 질문의 기본 검사에서 보류 사유가 없습니다."]),
        ]))

    def _counts(self):
        report = self.report
        splits = report["active_splits"]
        rows = []
        for key, title in (
            ("assets", "입력 영상 (편)"), ("groups", "출처 묶음"), ("events", "사건 ID"),
            ("frames", "입력 프레임 (장)"), ("labels", "승인 주석"),
            ("recordings", "실사 원본 (편)"), ("simulations", "모의 원본 (편)"),
            ("views", "편집 영상 (편)"),
        ):
            rows.append((title, *(report["counts"][s].get(key, 0) for s in splits)))
            if key == "groups":
                rows.append(("현재 연결·세션 반영 묶음",
                             *(report["relationships"]["independent_groups"][s] for s in splits)))
        for group, key, title in (
            ("confirmed_events", "hit", "독립 판독 접촉 사건"),
            ("confirmed_events", "clear", "독립 판독 비접촉 사건"),
            ("confirmed_events", "danger", "독립 판독 위험 사건"),
            ("confirmed_events", "safe", "독립 판독 비위험 사건"),
            ("confirmed_events", "physical_direction", "독립 판독 실공간 방향 사건"),
            ("ordinary", "timed_windows", "시간을 측정한 일반 관측 구간"),
            ("clock", "measured", "실측 촬영 시각 (장)"),
        ):
            rows.append((title, *(report["profiles"][s].get(group, {}).get(key, 0) for s in splits)))
        self.counts = _table("분할별 연구 입력과 근거 집계", ("항목", *(SPLIT_NAMES[s] for s in splits)), len(rows))
        self.counts.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                item = QTableWidgetItem(f"{value:,}" if j else value)
                if j:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.counts.setItem(i, j, item)
        return self.counts

    def _catalog(self, scope, comparison):
        report = self.report
        catalog = report["catalog"]
        excluded = [f"{reason}  {count:,}건" for reason, count in catalog["excluded"].items()]
        selection = [scope]
        if report["version"]:
            selection.append(f"판본 ID  {report['version']}")
            if report["reference_digests"]:
                selection.append(f"판본에 남은 외부 대조표 지문 {len(report['reference_digests'])}개 · 원본 표 재검사 전")
        fingerprints = [f"선택 지문  {report['stamp']}"]
        if report["live_study_head"]:
            fingerprints.append(f"현재 조사 원장 지문  {report['live_study_head']}")
        sections = [selection, fingerprints]
        if comparison and comparison not in catalog["issues"]:
            sections.append([comparison])
        if catalog["issues"]:
            sections.append(["원장·분할 보류 사유", *catalog["issues"]])
        if catalog["warnings"]:
            sections.append(["원장·분할 경고", *catalog["warnings"]])
        if excluded:
            sections.append(["제외 기록", *excluded])
        sections.extend([
            ["검사 한계", *report["limits"]],
            ["기본 검사를 실행했습니다. 분할별 하한, 기준 전후 시간, 배경 분리 조건과 세부 보고서는 "
             "터미널에서 설정할 수 있습니다.", "./scripts/vr dataset fitness --help"],
        ])
        return "\n\n".join("\n".join(lines) for lines in sections)
