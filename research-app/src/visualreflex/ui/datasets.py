"""Dataset workbench integrated with the same viewer, labels and project."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import re

from PySide6.QtCore import Qt, QFileSystemWatcher, QSignalBlocker
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QSpinBox, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from ..audit import verify_project
from ..dataset import Policy, TASKS, SPLIT_NAMES, plan
from ..exchange import export_research, import_events, verify_research
from ..exposure import inspect_references
from ..labels import LabelBook
from ..project import Project
from ..releases import (
    export_bundle, freeze, restore_bundle, review_export, snapshot, versions,
)
from ..split import SPLITS
from .jobs import error, run_job
from .guide import context_help
from .distribution import show_distribution
from .exposure import ReferenceDialog, watch_references
from .fitness import show_fitness
from .theme import button, label, pad, row, fit_window

USER = Qt.ItemDataRole.UserRole


def _note(text="", style="muted"):
    info = label(text, style)
    info.setWordWrap(True)
    info.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return info


def _spin(value, high=100):
    w = QSpinBox()
    w.setRange(0, high)
    w.setValue(value)
    w.setKeyboardTracking(False)
    w.setMinimumWidth(66)
    return w


def _read_only():
    w = QPlainTextEdit()
    w.setReadOnly(True)
    w.setMinimumHeight(60)
    return w


def _readable(text, assets):
    def title(match):
        key = match.group()
        return f"{assets[key]['name']} ({key[:8]})" if key in assets else key
    return re.sub(r"\b[0-9a-f]{32}\b", title, text)


def _target(parent, title, example):
    path, _ = QFileDialog.getSaveFileName(parent, title + " · 만들 폴더 이름", example)
    return Path(path) if path else None


def project_target(parent, title, name):
    target = _target(parent, title, name + ".vrstudio")
    if target and target.suffix != ".vrstudio":
        target = target.with_name(target.name + ".vrstudio")
    return target


def restore_dialog(parent):
    from .. import backup
    folder = QFileDialog.getExistingDirectory(parent, "신뢰하는 로컬 판본 보관본 또는 전체 백업 폴더")
    if not folder:
        return None
    target = project_target(parent, "복원할 새 프로젝트", f"{Path(folder).stem}-복원")
    if target:
        if (Path(folder) / backup.DB).exists():
            def load(tick):
                backup.restore(Path(folder), target, tick)
                return Project(target)
            return run_job(parent, "전체 백업 검증과 프로젝트 복원", load)
        return run_job(parent, "보관본 검증과 프로젝트 복원", lambda tick: restore_bundle(folder, target, tick))
    return None


class SplitPanel(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.task = QComboBox()
        for k, text in TASKS.items():
            self.task.addItem(text, k)
        self.seed = QLineEdit("42")
        self.seed.setAccessibleName("분할 시드")
        self.seed.setToolTip("분할에 쓰는 정수입니다. 음수도 사용할 수 있습니다.")
        self.seed.setFixedWidth(114)
        self.ratios = [_spin(n, 10000) for n in (70, 15, 15)]
        self.toggles = {}
        for key, text, default in [
            ("group_sessions", "같은 세션 묶기", True), ("simulations", "모의 자료 포함", True),
            ("derivatives", "파생본 포함", True), ("composites", "합성본 포함", False),
            ("local", "로컬 전용 자료 포함", False),
        ]:
            self.toggles[key] = QCheckBox(text)
            self.toggles[key].setChecked(default)
        self.summary = label("", "section")
        self.warning = QPlainTextEdit()
        self.warning.setReadOnly(True)
        self.warning.setAccessibleName("분할 경고와 보류 사유")
        self.warning.setStyleSheet("color:#ffb48d; background:transparent; border:none; padding:0;")
        self.warning.setMinimumHeight(48)
        self.warning.setMaximumHeight(68)
        self.groups = QTableWidget(0, 5)
        self.groups.setHorizontalHeaderLabels(["묶음", "분할", "입력 / 전체", "고정", "포함 영상"])
        header = self.groups.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        self.groups.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.groups.setSelectionMode(QAbstractItemView.SingleSelection)
        self.groups.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.groups.setWordWrap(False)
        self.groups.verticalHeader().hide()
        self.groups.setAlternatingRowColors(True)
        self.groups.currentCellChanged.connect(self._selected)
        self.details = _read_only()
        self.details.setAccessibleName("같은 묶음이 된 근거")
        self.choice = QComboBox()
        for key, text in SPLIT_NAMES.items():
            self.choice.addItem(text, key)
        self.move = button("묶음 전체 이동", self._move)
        self.counts = _note()
        self.reset = button("자동 재배정", owner.recalculate)
        self.recalc = button("조건 적용", owner.recalculate, primary=True, name="applyPolicy")
        self.freeze = button("판본 고정", owner.save_version, primary=True, name="freezeDataset")
        self.stats = button("분할 구성표", lambda: show_distribution(owner, preview=self.current),
                            tip="사건·주석·PNG·객체 박스 수와 판정별 분포를 비교합니다.")
        self.fitness = button("연구 적격성", self.check_fitness, name="previewFitness",
                              tip="현재 분할 미리보기의 연구 질문별 조건과 보류 사유를 검사합니다.")
        self.cross = button("기존 분할 대조…", self.compare, tip="다른 프로젝트의 .vrref, dataset.json, 사건표 CSV·JSONL과 대조합니다.")
        self.stats.setEnabled(False)
        self.fitness.setEnabled(False)
        self.summary.setWordWrap(True)
        grid = pad(QGridLayout(), 0, 8)
        for j, (key, box) in enumerate(zip(SPLITS, self.ratios)):
            box.setAccessibleName(SPLIT_NAMES[key] + " 비중")
            grid.addWidget(label(SPLIT_NAMES[key]), 0, 2*j)
            grid.addWidget(box, 0, 2*j+1)
        args = row(label("과제"), self.task, 10, label("비중"), spacing=8)
        grid_bar = QWidget()
        grid_bar.setLayout(grid)
        content = pad(QVBoxLayout(self), 12, 10)
        content.addWidget(row(args, grid_bar, 10, label("시드"), self.seed, None, self.recalc))
        content.addWidget(row(*self.toggles.values(), None, self.reset, spacing=13))
        actions = row(self.summary, self.cross, self.stats, self.fitness, self.freeze)
        actions.layout().setStretch(0, 1)
        content.addWidget(actions)
        content.addWidget(self.counts)
        middle = pad(QHBoxLayout(), 0, 12)
        middle.addWidget(self.groups, 3)
        self.move.setToolTip("같은 원본·사건·근거·배경과 확인한 중복을 함께 이동합니다. "
                             "이미 사용한 묶음은 이전 판본의 분할을 유지합니다.")
        controls = row(row(label("연결 근거", "section"), None, self.choice, self.move),
                       self.details, vertical=True, spacing=6)
        controls.layout().setStretch(1, 1)
        middle.addWidget(controls, 2)
        content.addLayout(middle, 1)
        content.addWidget(self.warning)
        self.task.currentIndexChanged.connect(self.changed)
        self.seed.textChanged.connect(self.changed)
        for w in self.ratios:
            w.valueChanged.connect(self.changed)
        for w in self.toggles.values():
            w.toggled.connect(self.changed)
        self.current = None
        self.members = {}

    def policy(self):
        text = self.seed.text().strip()
        if not re.fullmatch(r"-?[0-9]{1,19}", text) or abs(int(text)) > 2**63 - 1:
            raise ValueError("시드에는 절댓값이 9,223,372,036,854,775,807 이하인 정수를 입력하세요.")
        return Policy(self.task.currentData(), tuple(b.value() for b in self.ratios),
                      int(text), **{k: w.isChecked() for k, w in self.toggles.items()})

    def apply_policy(self, policy):
        self.task.setCurrentIndex(self.task.findData(policy.task))
        self.seed.setText(str(policy.seed))
        self.seed.setCursorPosition(0)
        for field, number in zip(self.ratios, policy.ratios):
            field.setValue(number)
        for key, toggle in self.toggles.items():
            toggle.setChecked(getattr(policy, key))

    def changed(self, *_):
        stream = self.task.currentData() == "stream"
        self.toggles["derivatives"].setEnabled(not stream)
        self.toggles["composites"].setEnabled(not stream and self.toggles["derivatives"].isChecked())
        if stream:
            self.toggles["derivatives"].setChecked(False)
            self.toggles["composites"].setChecked(False)
        self.freeze.setEnabled(False)
        self.stats.setEnabled(False)
        self.fitness.setEnabled(False)
        self.cross.setEnabled(False)
        self.move.setEnabled(False)
        self.warning.setPlainText("조건을 변경했습니다. ‘조건 적용’을 눌러 분할과 포함 자료를 다시 계산하세요.")
        self.current = None

    def compare(self):
        if not self.current:
            return
        dialog = ReferenceDialog(self.owner)
        if dialog.exec():
            self.owner.references = tuple(dialog.references)
            self.owner.recalculate(assignment=dialog.assignment)
        dialog.deleteLater()

    def check_fitness(self):
        if self.current:
            show_fitness(self.owner, preview=self.current, references=self.owner.references,
                         catalog_stamp=self.owner.preview_catalog_stamp)

    def set_plan(self, result):
        self.current = result
        self.stats.setEnabled(True)
        self.fitness.setEnabled(True)
        self.cross.setEnabled(True)
        self.cross.setText(f"기존 분할 {len(self.owner.references)}건…" if self.owner.references else "기존 분할 대조…")
        inputs = result.inputs
        members = defaultdict(list)
        for a, key in result.graph.groups.items():
            members[key].append(a)
        self.members = members
        row_id = self.groups.currentRow()
        selected = self.groups.item(row_id, 0).data(USER) if row_id >= 0 else None
        chosen = 0
        with QSignalBlocker(self.groups):
            self.groups.setRowCount(len(members))
            for row_index, group in enumerate(sorted(members, key=lambda g: (
                    -len(inputs.intersection(members[g])), result.assignment[members[g][0]], g))):
                if group == selected:
                    chosen = row_index
                ids = members[group]
                n = len(inputs.intersection(ids))
                names = ", ".join(result.assets[a]["name"] for a in ids)
                values = (group[:10], SPLIT_NAMES[result.assignment[ids[0]]], f"{n} / {len(ids)}",
                          "고정" if any(a in result.locked for a in ids) else "—", names)
                for j, text in enumerate(values):
                    cell = QTableWidgetItem(text)
                    cell.setData(USER, group)
                    cell.setToolTip(text)
                    self.groups.setItem(row_index, j, cell)
            if members:
                self.groups.setCurrentCell(chosen, 0)
        self._selected()
        self.summary.setText(f"입력 {len(inputs):,}편    ·    사건 ID {len(result.events):,}개    ·    "
                             f"승인 라벨 {len(result.included):,}개    ·    출처 묶음 {len(members):,}개")
        counts = []
        for s, n in result.counts().items():
            share = f" ({n['assets']/len(inputs):.1%})" if inputs else ""
            counts.append(f"{SPLIT_NAMES[s]}  {n['assets']:,}편{share}  /  "
                          f"{n['groups']:,}묶음  /  {n['events']:,}사건  /  {n['labels']:,}라벨")
        self.counts.setText("      ".join(counts))
        notes = result.issues + result.warnings + result.input_warnings
        if self.owner.reference_report and self.owner.reference_report.summary not in notes:
            notes.insert(0, self.owner.reference_report.summary)
        text = _readable("\n".join(notes), result.assets)
        self.warning.setPlainText(text if notes else
                                  "등록한 관계에서 분할 교차가 없습니다. 누락된 사건 연결은 중복 검사와 직접 검수로 확인하세요.")
        self.freeze.setEnabled(not result.issues)

    def _group(self):
        item = self.groups.item(self.groups.currentRow(), 0)
        return self.members.get(item.data(USER), []) if item else []

    def _selected(self, *_):
        ids = self._group()
        v = self.current
        if not ids or not v:
            self.details.clear()
            self.move.setEnabled(False)
            return
        self.choice.setCurrentIndex(self.choice.findData(v.assignment[ids[0]]))
        inputs = v.inputs
        self.move.setEnabled(not any(a in v.locked for a in ids))
        self.details.setPlainText("\n\n".join(
            v.assets[a]["name"] + ("  ·  입력" if a in inputs else "  ·  입력 제외")
            + "\n" + _readable("\n".join(v.graph.reasons(a)), v.assets) for a in ids))

    def _move(self):
        if self.current and self.move.isEnabled():
            assignment = self.current.assignment.copy()
            assignment.update(dict.fromkeys(self._group(), self.choice.currentData()))
            self.owner.recalculate(assignment=assignment)


class VersionPanel(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.project = owner.project
        self.list = QListWidget()
        self.list.setAlternatingRowColors(True)
        self.list.setMinimumWidth(210)
        self.list.currentRowChanged.connect(self.details)
        self.readout = _read_only()
        self.readout.setAccessibleName("판본 기록과 분할 정보")
        self.backup = button("로컬 보관본 저장", self.backup_action, graphic="folder", name="exportBundle")
        self.export = button("연구용 내보내기", self.export_action, graphic="export", primary=True, name="exportResearch")
        self.verify = button("연구용 파일 검증", self.verify_action, name="verifyResearch")
        self.compare = button("이 판본의 조건으로 다시 계산", self.apply_policy, name="reusePolicy",
                              tip="현재 자료에 과제·비중·시드·포함 조건을 적용합니다. 고정 판본은 그대로 둡니다.")
        self.changes = button("판본 간 차이…", self.show_changes, name="compareReleases")
        self.stats = button("분할 구성표", lambda: show_distribution(owner, version=self.key()),
                            tip="이 판본을 고정할 당시의 구성과 판정별 분포를 확인합니다.")
        self.fitness = button("연구 적격성", lambda: show_fitness(owner, version=self.key()),
                              name="versionFitness", tip="이 판본의 고정한 근거와 현재 원장 상태를 검사합니다.")
        self.result = _note("", "warning")
        l = pad(QVBoxLayout(self), 14, 11)
        l.addWidget(row(label("고정 판본", "section"), None, self.stats, self.fitness, self.changes, self.compare))
        top = pad(QHBoxLayout(), 0, 12)
        top.addWidget(self.list, 1)
        top.addWidget(self.readout, 3)
        l.addLayout(top, 1)
        l.addWidget(self.result)
        l.addWidget(row(self.backup, None, self.verify, self.export))
        l.addWidget(_note("로컬 보관본에는 검수 이력, 참조 영상, 보관함과 미작업 자료도 들어갑니다. "
                            "사건 판본은 승인 구간을, 연속 판본은 허용 원본을 처음부터 끝까지 출력합니다. "
                            "텍스트 메모와 권리 범위를 확인하고 로컬 전용 자료는 공유하지 마세요."))

    def key(self):
        item = self.list.currentItem()
        return item.data(USER) if item else None

    def refresh(self, selected=None):
        keep = selected or self.key()
        items = versions(self.project)
        self.changes.setEnabled(len(items) > 1)
        self.changes.setToolTip("고정한 두 판본의 연구 입력·사건별 차이를 확인합니다." if len(items) > 1 else
                                "비교하려면 이 프로젝트에 고정 판본이 두 개 이상 있어야 합니다.")
        n = 0
        with QSignalBlocker(self.list):
            self.list.clear()
            for i, item in enumerate(items):
                day = datetime.fromisoformat(item["created"]).astimezone().strftime("%Y-%m-%d  %H:%M")
                cell = QListWidgetItem(item["name"])
                cell.setToolTip(f"{item['name']}\n{day}")
                cell.setData(USER, item["id"])
                self.list.addItem(cell)
                if item["id"] == keep:
                    n = i
            self.list.setCurrentRow(n if items else -1)
        self.details()

    def details(self, *_):
        key = self.key()
        self.result.clear()
        for b in (self.backup, self.export, self.verify, self.compare, self.stats, self.fitness):
            b.setEnabled(False)
        if not key:
            self.readout.setPlainText("분할·누수 검사에서 입력을 선택하고 첫 판본을 고정하세요.")
            return
        try:
            v = snapshot(self.project, key)
            counts = v["counts"]
            policy = Policy.from_dict(v["policy"])
            self.stream = policy.task == "stream"
            self.export.setText("연속 입력 내보내기" if self.stream else "연구용 내보내기")
            self.verify.setText("연속 입력 검증" if self.stream else "연구용 파일 검증")
            when = datetime.fromisoformat(v["created"]).astimezone().strftime("%Y-%m-%d  %H:%M:%S %Z")
            fingerprint = self.project.rows("SELECT sha256 FROM releases WHERE id=?", (key,))[0]["sha256"]
            fields = [
                v["name"] + "    ·    " + TASKS[policy.task],
                "고정 시각    " + when,
                ("고정 당시 로컬 전용 포함" if policy.local else "고정 당시 사용 허용 확인 자료") +
                f"    ·    시드 {policy.seed}    ·    목표 " + " / ".join(map(str, policy.ratios)),
                "촬영 세션을 함께 묶음" if policy.group_sessions else "세션 사이의 독립성은 보장하지 않음",
                "    ·    ".join((name + (" 포함" if yes else " 제외")) for name, yes in
                              (("모의", policy.simulations), ("파생", policy.derivatives),
                               ("합성", policy.composites and policy.derivatives))), ""]
            for split in SPLITS:
                n = counts[split]
                fields.append(f"{SPLIT_NAMES[split]}     {n['groups']}묶음   {n['events']}사건   {n['assets']}편 "
                              f"(실사 원본 {n['recordings']} · 파생 {n['views']})   {n['labels']}라벨")
            fields.extend(["", f"저장한 영상 {len(v['tables']['assets'])}편  ·  검수 이력 {len(v['tables']['revisions'])}건",
                           f"판본 ID    {key}", "SHA-256   " + fingerprint])
            if v["previous"]:
                fields.append("직전 판본   " + v["previous"])
            fields.extend(["", *v["warnings"]])
            if v["excluded"]:
                fields.append("제외 사유   " + ", ".join(
                    f"{k} {n}" for k, n in Counter(v["excluded"].values()).most_common()))
            self.backup.setEnabled(True)
            self.verify.setEnabled(True)
            self.compare.setEnabled(True)
            self.stats.setEnabled(True)
            self.fitness.setEnabled(True)
            self.readout.setPlainText("\n".join(fields))
            current, issues = review_export(self.project, v)
            history = {r["annotation"]: r["rev"] for r in v["tables"]["revisions"]}
            changed = sum(k in history and r.rev != history[k] for k, r in current.revisions.items())
            old = set(v["included"])
            fields.extend(["", "현재 자료와 대조",
                           f"추가 영상 {len(current.assets)-len(v['tables']['assets'])}편    ·    "
                           f"신규 주석 {len(current.revisions.keys()-history.keys())}개    ·    수정 주석 {changed}개",
                           f"현재 조건에서 새로 포함 가능 {len(current.included-old)}개    ·    "
                           f"기존 포함 중 제외 {len(old-current.included)}개"])
            if issues:
                fields.extend(_readable(s, current.assets) for s in issues)
                self.result.setText("현재 연구용 출력 보류  ·  " + _readable(issues[0], current.assets)[:220])
            self.readout.setPlainText("\n".join(fields))
            self.export.setEnabled(not issues)
        except Exception as exc:
            self.result.setText(str(exc))

    def show_changes(self):
        from .release_compare import ReleaseComparison
        dialog = ReleaseComparison(self.project, self.key(), self)
        dialog.exec()
        dialog.deleteLater()

    def apply_policy(self):
        key = self.key()
        if not key:
            return
        try:
            self.owner.splits.apply_policy(Policy.from_dict(snapshot(self.project, key)["policy"]))
            self.owner.recalculate(selected=key)
            self.owner.tabs.setCurrentWidget(self.owner.splits)
        except Exception as exc:
            self.result.setText(str(exc))

    def backup_action(self):
        key = self.key()
        if not key:
            return
        if QMessageBox.question(self, "로컬 보관본", "이 판본의 원본·근거 영상·이력과 보류 자료를 모두 복사합니다. "
                                "외부 배포용 폴더가 아닙니다. 로컬 저장을 계속할까요?",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        folder = _target(self, "로컬 보관본 저장", f"local-{key[:8]}.vrset")
        if folder:
            saved = run_job(self, "로컬 보관본 저장", lambda p: export_bundle(self.project, key, folder, p))
            self._finish(f"저장 완료  ·  {folder}    시작 화면에서 새 프로젝트로 복원할 수 있습니다." if saved else "")

    def _finish(self, message):
        self.details()
        if message:
            self.result.setText("\n".join(filter(None, (self.result.text(), message))))

    def export_action(self):
        key = self.key()
        if key:
            folder = (_target(self, "연속 원본과 비공개 평가 자료", f"{key[:8]}.vrstream") if self.stream else
                      _target(self, "연구용 PNG·JSONL·CSV·COCO", f"dataset-{key[:8]}"))
            if folder:
                self.research_job(key, folder, True)

    def verify_action(self):
        key = self.key()
        folder = QFileDialog.getExistingDirectory(self, "검증할 연구용 출력 폴더")
        if key and folder:
            self.research_job(key, Path(folder), False)

    def research_job(self, key, folder, write):
        if self.stream:
            from ..streams import export_stream, verify_stream
            fn = export_stream if write else verify_stream
            result = run_job(self, "연속 입력과 시각 대조", lambda p: fn(self.project, key, folder, p))
            self._finish((f"연속 원본 {result['streams']:,}편 · {result['frames']:,}장 · "
                          f"private 폴더는 평가 전용입니다.  {folder}\n"
                          f"목차 SHA-256  {result['manifest_sha256']}") if result is not None else "")
            return
        fn = export_research if write else verify_research
        result = run_job(self, "입력과 정답 대조", lambda p: fn(self.project, key, folder, p))
        self._finish((f"고정 판본 파일 검증 통과  ·  {result['frames']:,}장  ·  사건 주석 {result['labels']:,}개  ·  "
                      f"박스 {result['boxes']:,}개    {folder}") if result is not None else "")


class CocoSource(QDialog):
    """A generic COCO image ID alone cannot identify a frame or video."""
    def __init__(self, project, current, parent):
        super().__init__(parent)
        context_help(self, "COCO.md#studio-형식-가져오기")
        self.setWindowTitle("COCO 박스와 영상 연결")
        self.resize(600, 430)
        self.source = QComboBox()
        self.source.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.source.setMinimumContentsLength(24)
        for info in project.assets():
            meta = json.loads(info["meta"])
            size = f"{meta['width']}×{meta['height']}  {info['frames']:,}장"
            self.source.addItem(f"{info['name']}   ·   {size}   ·   {info['id'][:8]}", info["id"])
        self.source.setCurrentIndex(max(0, self.source.findData(current)))
        self.event_id = QLineEdit()
        self.event_id.setPlaceholderText("일반 COCO만 필수 · 같은 사건은 같은 ID")
        self.target = QLineEdit()
        self.target.setPlaceholderText("일반 COCO만 필수 · 예  보호면 A v1")
        self.actor = QLineEdit()
        self.actor.setPlaceholderText("이름 또는 가명")
        self.manifest = None
        self.pick = button("시각표 선택…", self.pick_manifest, graphic="folder")
        self.clear = button("해제", self.clear_manifest)
        self.clear.setEnabled(False)
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setPlaceholderText("일반 COCO 선택 사항 · frames.json")
        self.path.setAccessibleName("추출 PNG 대조에 쓸 시각표")
        self.confirm = QCheckBox("선택한 영상과 주석의 프레임 순서·크기가 일치함을 확인했습니다.")
        self.save = button("박스 초안 가져오기", self.accept, primary=True)
        self.save.setEnabled(False)
        for field in (self.event_id, self.target, self.actor):
            field.textChanged.connect(self.check)
        self.confirm.toggled.connect(self.check)
        self.source.currentIndexChanged.connect(self.clear_manifest)
        form = pad(QFormLayout(), 0, 10)
        form.addRow("영상", self.source)
        form.addRow("PNG 대조", row(self.path, self.pick, self.clear))
        form.addRow("사건", self.event_id)
        form.addRow("보호 대상", self.target)
        form.addRow("작업자", self.actor)
        layout = pad(QVBoxLayout(self), 20, 13)
        layout.addWidget(_note("일반 COCO는 영상 하나의 장 번호가 필요합니다. 추출한 frames.json을 고르면 "
                               "모든 PNG와 영상을 대조합니다. 생략하면 실제 화소 일치는 확인할 수 없습니다."))
        layout.addLayout(form)
        layout.addWidget(_note("Studio 출력은 원래 사건 ID와 보호 대상을 유지합니다. 두 입력란은 비워 두세요. "
                               "영상 정보에서 출처와 역할을 맞춘 후 원본 주석부터 가져오세요. "
                               "선택 영상의 박스만 읽고 접촉·위험은 판단 불가로 둡니다."))
        layout.addWidget(self.confirm)
        layout.addWidget(row(None, button("취소", self.reject), self.save))

    def clear_manifest(self, *_):
        self.manifest = None
        self.path.clear()
        self.path.setToolTip("")
        self.clear.setEnabled(False)
        self.confirm.setChecked(False)

    def pick_manifest(self):
        path, _ = QFileDialog.getOpenFileName(self, "일반 COCO와 대조할 추출본", "", "추출 시각표 (frames.json)")
        if path:
            self.manifest = Path(path)
            self.path.setText(path)
            self.path.setToolTip(path)
            self.clear.setEnabled(True)
            self.confirm.setChecked(False)

    def check(self, *_):
        event = bool(self.event_id.text().strip())
        target = bool(self.target.text().strip())
        fields = (event and target) or (self.manifest is None and not event and not target)
        self.save.setEnabled(bool(self.confirm.isChecked() and self.source.currentData()
                                  and self.actor.text().strip() and fields))


class DatasetDialog(QDialog):
    """Catalog filter, research selection and immutable versions remain distinct."""
    def __init__(self, project, current=None, parent=None):
        super().__init__(parent)
        from .catalog import CatalogPanel
        self.setWindowTitle("데이터셋 · " + project.name)
        fit_window(self, 1380, 830)
        self.project, self.asset = project, current
        self.jump = None
        self.manual = False
        self.references = ()
        self.reference_report = None
        self.reference_watcher = QFileSystemWatcher(self)
        self.reference_watcher.fileChanged.connect(self._check_references)
        self.tabs = QTabWidget()
        self.catalog = CatalogPanel(project)
        self.catalog.annotateRequested.connect(self.annotate)
        self.catalog.inspectRequested.connect(self.inspect)
        self.catalog.organizeRequested.connect(self.organize)
        self.splits = SplitPanel(self)
        self.versions = VersionPanel(self)
        self.tabs.addTab(self.catalog, "작업 목록 · 통계")
        self.tabs.addTab(self.splits, "분할 · 누수 검사")
        self.tabs.addTab(self.versions, "고정 판본 · 내보내기")
        context_help(self, lambda: ("CATALOG.md", "SPLIT.md", "DATASETS.md#4-고정하고-복원하기")[
            self.tabs.currentIndex()])
        self.status = _note()
        self.import_button = button("주석 가져오기", graphic="plus", name="importLabels")
        menu = QMenu(self.import_button)
        menu.addAction("사건표   CSV · JSONL", self.load_events)
        menu.addAction("객체 박스   COCO", self.load_coco)
        self.import_button.setMenu(menu)
        self.duplicates = button("중복 검수", self.open_duplicates, name="duplicates")
        self.audit = button("전체 무결성 검사", self.check_project, name="auditProject")
        self.refresh = button("새로 고침", self.reload)
        head = row(label("데이터셋", "title"), None, self.refresh, self.import_button,
                   self.duplicates, self.audit, 4, button("닫기", self.reject),
                   margin=(16, 10, 16, 10), name="header")
        body = pad(QVBoxLayout(self), 0, 0)
        body.addWidget(head)
        body.addWidget(self.tabs, 1)
        body.addWidget(row(self.status, margin=(16, 6, 16, 9)))
        saved = versions(self.project)
        note = ""
        if saved:
            try:
                latest = snapshot(self.project, saved[0]["id"])
                self.splits.apply_policy(Policy.from_dict(latest["policy"]))
            except Exception as exc:
                note = str(exc)
        self.recalculate()
        if note:
            self.status.setText("저장된 판본의 조건을 불러올 수 없습니다. " + note)
        if current:
            self.catalog.select_asset(current)

    def _check_references(self):
        preview = self.splits.current
        if preview and self.references:
            r = inspect_references(self.project, preview, self.references)
            if r.stale:
                self.reference_report = r
                self.splits.warning.setPlainText(r.stale)
                self.splits.freeze.setEnabled(False)
                self.status.setText("기존 분할 대조 자료가 바뀌었습니다. 고정 전에 다시 확인하세요.")

    def recalculate(self, checked=False, *, assignment=None, selected=None):
        try:
            catalog_stamp = self.project.catalog_stamp()
            preview = plan(self.project, self.splits.policy(), assignment=assignment)
            self.reference_report = None
            watch_references(self.reference_watcher, self.references)
            if self.references:
                r = self.reference_report = inspect_references(self.project, preview, self.references)
                if r.blocked:
                    preview.issues.append(r.summary)
            self.manual = assignment is not None
            self.catalog.set_plan(preview)
            self.preview_catalog_stamp = catalog_stamp
            self.splits.set_plan(preview)
            self.versions.refresh(selected)
            self.duplicates.setEnabled(len(preview.assets) >= 2)
            self.import_button.setEnabled(any(not a["archived"] for a in preview.assets.values()))
            usage = " · 로컬 전용 포함" if preview.policy.local else ""
            self.status.setText(f"{TASKS[preview.policy.task]}{usage}    ·    "
                                f"분할에 포함한 라벨 {len(preview.included):,}개    ·    "
                                + ("분할·누수 검사에서 보류 사유를 확인하세요." if preview.issues else
                                   "목록 필터는 판본에 포함할 자료를 바꾸지 않습니다."))
            return True
        except Exception as exc:
            self.splits.changed()
            self.splits.warning.setPlainText(str(exc))
            self.status.setText(f"계산을 마치지 못해 이전 결과가 남아 있습니다.  {exc}")
            return False

    def reload(self):
        old = self.splits.current
        self.recalculate(assignment=old.assignment if self.manual and old else None)

    def save_version(self):
        preview = self.splits.current
        if not preview or preview.issues or (self.reference_report and self.reference_report.blocked):
            return
        summary = f"{TASKS[preview.policy.task]}  ·  {len(preview.inputs)}편  ·  {len(preview.included)}라벨"
        warning = "\n".join(preview.warnings + preview.input_warnings)
        question = (summary + "\n이 판본에 사용한 묶음의 분할은 이후에도 고정됩니다.\n" +
                    (warning + "\n" if warning else "") + "\n새 판본 이름")
        name, ok = QInputDialog.getText(self, "검증 후 판본 고정", question)
        if ok:
            key = run_job(self, "영상·라벨·분할 검증",
                          lambda p: freeze(self.project, name, preview, p, references=self.references))
            if key:
                self.recalculate(selected=key)
                self.tabs.setCurrentWidget(self.versions)
                self.status.setText("판본 고정 완료  ·  " + name.strip())

    def _position(self, asset):
        length = self.project.asset(asset)["frames"]
        position, start, stop, _ = self.project.work(asset, "view", [0, 0, length, None])
        return start, stop, position

    def annotate(self, asset, key):
        from .annotation import AnnotationDialog
        try:
            self.asset = asset
            if key:
                entry = LabelBook(self.project).get(key).label
                start, stop = entry.start, entry.stop
                position = entry.first_seen if entry.first_seen is not None else start
            else:
                start, stop, position = self._position(asset)
            dialog = AnnotationDialog(self.project, asset, start, stop, position, self, annotation=key)
            dialog.exec()
            dialog.deleteLater()
            self.reload()
        except Exception as exc:
            error(self, exc)

    def organize(self, ids):
        from .catalog import OrganizeDialog
        if not ids or not self.catalog.plan:
            return
        selection = [self.catalog.plan.assets[a] for a in ids]
        dialog = OrganizeDialog(self.project, selection, self)
        if dialog.exec():
            self.reload()
        dialog.deleteLater()

    def inspect(self, asset):
        from .inspector import Inspector
        try:
            self.asset = asset
            dialog = Inspector(self.project, asset, self._position(asset)[2], None, self)
            if dialog.exec():
                info = self.project.asset(asset)
                if dialog.jump_to is not None and not info["archived"]:
                    self.jump = (asset, dialog.jump_to)
                    self.accept()
                else:
                    self.reload()
            dialog.deleteLater()
        except Exception as exc:
            error(self, exc)

    def open_duplicates(self):
        from .duplicates import DuplicateDialog
        try:
            dialog = DuplicateDialog(self.project, self)
            dialog.exec()
            if dialog.changed:
                self.reload()
            dialog.deleteLater()
        except Exception as exc:
            error(self, exc)

    def check_project(self):
        result = run_job(self, "보관 영상·장별 지문·편집 재현·주석 이력",
                         lambda p: verify_project(self.project, p))
        if result is not None:
            self.reload()
            self.status.setText("자료 무결성 확인  ·  "
                                f"영상 {result['assets']:,}편   {result['frames']:,}장   "
                                f"라벨 {result['annotations']:,}개   이력 {result['revisions']:,}건   판본 {result['versions']:,}개   "
                                f"재검수 필요 {result['stale']:,}개    ·    분할은 ‘분할 · 누수 검사’에서 확인하세요.")
            extra = result["unregistered_media"]
            if extra:
                self.status.setText(f"등록 자료 검증 통과  ·  media 안에 미등록 항목 {len(extra)}개가 있습니다. "
                                    f"보관본에는 포함되지 않습니다.    {extra[0]}")

    def load_events(self):
        path, _ = QFileDialog.getOpenFileName(self, "사건표 가져오기", "", "사건표 (*.csv *.jsonl)")
        if not path:
            return
        actor, ok = QInputDialog.getText(self, "사건표의 라벨을 초안으로 추가",
                                         "일치하는 영상과 스트림, 원본 출처, 시간표가 필요합니다.\n"
                                         "기존 라벨은 그대로 두고 승인과 분할은 승계하지 않습니다.\n\n작업자 이름 또는 가명")
        if ok:
            result = run_job(self, "원본과 사건표 확인",
                             lambda p: import_events(self.project, Path(path), actor, p))
            if result is not None:
                self.reload()
                self.tabs.setCurrentWidget(self.catalog)
                self.status.setText(f"사건표에서 초안 {result['drafts']:,}개 추가  ·  "
                                    f"이미 같은 내용 {result['unchanged']:,}개")

    def load_coco(self):
        from ..coco import import_coco
        path, _ = QFileDialog.getOpenFileName(self, "한 영상의 COCO 박스 가져오기", "", "COCO (*.json)")
        if not path:
            return
        source = CocoSource(self.project, self.asset, self)
        ok = source.exec()
        if not ok:
            source.deleteLater()
            return
        asset = source.source.currentData()
        manifest = source.manifest
        actor, event, target = (w.text().strip() for w in (source.actor, source.event_id, source.target))
        source.deleteLater()
        items = run_job(self, "영상과 박스 대조", lambda p: import_coco(
            self.project, asset, Path(path), actor, event=event, target=target, progress=p, frames_manifest=manifest))
        if items is not None:
            self.reload()
            self.tabs.setCurrentWidget(self.catalog)
            self.catalog.select_asset(asset)
            prefix = "추출 PNG 대조 통과  ·  " if manifest else ""
            self.status.setText(f"{prefix}COCO에서 박스 초안 {len(items):,}개를 추가했습니다. 사건과 가시성을 검수하세요.")
