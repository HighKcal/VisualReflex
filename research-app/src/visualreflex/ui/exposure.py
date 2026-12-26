"""Check a working split against previous local deliveries from other projects."""
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QSignalBlocker
from PySide6.QtWidgets import QDialog, QFileDialog, QListWidget, QPlainTextEdit, QVBoxLayout

from ..exposure import inspect_references, read_reference
from .guide import context_help
from .jobs import error, run_job
from .theme import button, fit_window, label, pad, row


def watch_references(watcher, tables):
    wanted = {str(path) for table in tables for path in table.files}
    current = set(watcher.files())
    if current - wanted:
        watcher.removePaths(sorted(current - wanted))
    if wanted - current:
        watcher.addPaths(sorted(wanted - current))


class ReferenceDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.preview = owner.splits.current
        self.references = list(owner.references)
        self.watcher = QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(self.refresh)
        self.assignment = self.preview.assignment
        self.report = None
        self.setWindowTitle("기존 분할 대조 · VisualReflex Studio")
        fit_window(self, 890, 640)
        context_help(self, "SPLIT.md#다른-프로젝트의-기존-분할-대조")
        self.listing = QListWidget()
        self.listing.setAccessibleName("비교할 자료")
        self.listing.setMinimumHeight(52)
        self.add = button("자료 추가…", self.choose, graphic="plus")
        self.remove = button("선택 해제", self.drop)
        self.listing.currentRowChanged.connect(lambda i: self.remove.setEnabled(i >= 0))
        self.summary = label("", "section")
        self.summary.setWordWrap(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("출처와 과거 배정 대조 결과")
        self.apply = button("배정 맞추고 대조 유지", self.align, primary=True)
        self.keep = button("대조 유지", self.accept)
        note = label("분할 대조표(.vrref), dataset.json 또는 사건표 CSV·JSONL을 고릅니다. 대조는 이 데이터셋 창을 닫을 때까지 적용됩니다. "
                     "파일과 주석은 수정하지 않으며, 과거 배정이 충돌하면 고정할 수 없습니다.", "muted")
        note.setWordWrap(True)
        layout = pad(QVBoxLayout(self), 16, 10)
        layout.addWidget(row(label("기존 분할 대조", "title"), None, self.add, self.remove))
        layout.addWidget(note)
        layout.addWidget(self.listing, 1)
        layout.addWidget(self.summary)
        layout.addWidget(self.details, 3)
        layout.addWidget(row(button("취소", self.reject), None, self.keep, self.apply))
        self.refresh()

    def refresh(self):
        watch_references(self.watcher, self.references)
        with QSignalBlocker(self.listing):
            self.listing.clear()
            for item in self.references:
                count = f"노출 영상 {len(item.associations):,}편" if item.release else f"{item.labels:,}건"
                self.listing.addItem(f"{count}   ·   {item.sha256[:12]}   ·   {item.path}")
                self.listing.item(self.listing.count()-1).setToolTip(str(item.path))
            self.listing.setCurrentRow(len(self.references)-1)
        self.remove.setEnabled(bool(self.references))
        self.keep.setText("대조 유지" if self.references else "대조 해제")
        self.keep.setEnabled(bool(self.references or self.owner.references))
        self.apply.setEnabled(False)
        self.report = None
        if not self.references:
            self.summary.setText("대조 자료 없음")
            self.details.setPlainText(
                "CLI release footprint로 만든 .vrref에는 주석 없이 노출된 원본과 과거 배정도 들어갑니다.\n"
                "전체 연구용 폴더는 dataset.json을 고르면 사건표의 판본과 지문을 확인합니다.\n"
                "부분 사건표는 기록된 분할로만 비교합니다.\n\n"
                "같은 사건 ID, 영상·참조 파일, 주석, 현재와 이전 출처 묶음을 연결합니다. "
                "다른 프로젝트에서도 사건 ID의 의미가 같은지 확인하세요. "
                "영상 화소와 실제 사용 이력은 원래 프로젝트에서 별도로 확인합니다.")
            return
        try:
            self.report = inspect_references(self.owner.project, self.preview, self.references)
        except Exception as exc:
            self.keep.setEnabled(False)
            self.summary.setText("대조 실패")
            self.details.setPlainText(str(exc))
            return
        r = self.report
        if r.stale:
            self.keep.setEnabled(False)
            self.summary.setText("대조 자료 변경")
            self.details.setPlainText(r.stale)
            return
        self.summary.setText(r.summary)
        entries = []
        if r.conflicts:
            entries.extend(("충돌 기록을 먼저 검토하세요. 이미 노출한 분할은 옮길 수 없습니다.", *r.conflicts))
        elif r.changes:
            entries.append("배정 맞추기는 고정되지 않은 묶음 전체를 기존 분할로 옮깁니다. 판본 고정 전까지는 미리보기입니다.")
            self.apply.setEnabled(True)
        elif not r.matched:
            entries.append("현재 자료와 일치하는 연결을 찾지 못했습니다. 누락된 관계를 확인하세요.")
        else:
            entries.append("기록으로 확인한 배정이 일치합니다. 누락된 사건이나 별도 촬영은 직접 확인하세요.")
        if r.inactive_changes:
            entries.append("미사용 묶음의 배정 차이는 고정을 막지 않습니다. 해당 묶음을 입력에 포함할 때 다시 대조합니다.")
        self.details.setPlainText("\n\n".join((*entries, *r.details)))

    def choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "분할 대조표, dataset.json 또는 사건표 열기", "",
                                                "분할 대조 자료 (*.vrref dataset.json *.csv *.jsonl)")
        if paths:
            result = run_job(self, "기존 분할 읽기", lambda p: [read_reference(Path(path), p) for path in paths])
            if result:
                self.references = list({t.path: t for t in [*self.references, *result]}.values())
                self.refresh()

    def drop(self):
        if self.listing.currentRow() >= 0:
            self.references.pop(self.listing.currentRow())
            self.refresh()

    def align(self):
        try:
            self.assignment = self.report.align(self.preview)
            self.accept()
        except ValueError as exc:
            error(self, exc)
