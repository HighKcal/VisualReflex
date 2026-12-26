"""Read-only difference between two frozen research selections."""
from collections import Counter

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLineEdit, QListWidget, QPlainTextEdit, QVBoxLayout,
)

from ..dataset import SPLIT_NAMES, TASKS
from ..exchange import compare_releases
from ..labels import OUTCOMES, RISKS
from ..releases import versions
from .annotation_history import FIELDS
from .guide import context_help
from .jobs import run_job
from .theme import button, fit_window, label, pad, row

_KINDS = {"added": "포함", "removed": "제외", "changed": "변경"}
_FIELDS = {
    **FIELDS, "rev": "검수 판본", "name": "영상 이름", "track": "위치 관측", "group": "출처 묶음",
    "source_groups": "이전 묶음", "parent_rev": "상위 판본", "split": "분할",
    "lineage_sha256": "편집 계보", "evidence_sha256": "근거 연결 지문",
}
_POLICY = {"task": "과제", "ratios": "비중", "seed": "시드", "group_sessions": "세션 묶기",
           "local": "로컬 자료 포함", "simulations": "모의 포함", "derivatives": "파생 포함",
           "composites": "합성 포함"}


def _policy_change(first, second):
    def text(k, v):
        if k == "task":
            return TASKS[v]
        if k == "ratios":
            return "/".join(map(str, v))
        if isinstance(v, bool):
            return "켬" if v else "끔"
        return str(v)
    changed = [f"{name} {text(k, first[k])} → {text(k, second[k])}" for k, name in _POLICY.items()
               if first[k] != second[k]]
    return "    ·    ".join(changed) or "두 판본의 과제와 분할 조건이 같습니다."


def _record(side, item):
    if not item:
        return f"{side}    연구 입력에 없음"
    data = item["data"]
    return (f"{side}    {SPLIT_NAMES[item['split']]}    ·    주석 v{item['rev']}\n"
            f"{item['name']}    ·    {data['start']+1:,} – {data['stop']:,}장\n"
            f"{data['event']}    ·    {data['subject']}    ·    {data['target']}\n"
            f"접촉 여부 {OUTCOMES[data['outcome']]}    ·    위험 {RISKS[data['risk']]}    ·    관측 {len(data['track']):,}장\n"
            f"영상 {item['asset']}\n묶음 {item['group'][:16]}…")


class ReleaseComparison(QDialog):
    def __init__(self, project, selected, parent):
        super().__init__(parent)
        self.project = project
        self.setWindowTitle("판본 간 차이 · VisualReflex Studio")
        fit_window(self, 1080, 655)
        context_help(self, "DATASETS.md#두-고정-판본의-연구-입력-비교")
        releases = versions(project)
        self.base, self.target = QComboBox(), QComboBox()
        for widget, name in ((self.base, "기준 판본"), (self.target, "대상 판본")):
            widget.setAccessibleName(name)
            widget.setMinimumContentsLength(10)
            widget.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            for item in releases:
                widget.addItem(item["name"], item["id"])
                widget.setItemData(widget.count()-1, item["name"]+"\n"+item["id"], Qt.ToolTipRole)
        index = max(0, self.target.findData(selected))
        self.target.setCurrentIndex(index)
        self.base.setCurrentIndex(index+1 if index+1 < len(releases) else index-1)
        self.run = button("차이 확인", self.compare, primary=True)
        self.summary = label("", "section")
        self.policy = label("", "muted")
        self.kind = QComboBox()
        self.kind.addItem("모든 차이", None)
        for key, name in _KINDS.items():
            self.kind.addItem(name, key)
        self.kind.setAccessibleName("주석 변경 종류")
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setPlaceholderText("사건·영상·물체·주석 ID 검색")
        self.query.setAccessibleName("변경된 주석 검색")
        self.status = label("", "muted")
        self.items = QListWidget()
        self.items.setAccessibleName("연구 입력 차이")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setAccessibleName("선택한 주석의 판본별 차이")
        self.footer = label("고정 당시의 연구 입력을 대조합니다. 현재 사용 가능 여부는 고정 판본 탭에서 확인하세요.", "muted")
        for item in (self.summary, self.policy, self.footer):
            item.setWordWrap(True)
        body = pad(QVBoxLayout(self), 15, 11)
        body.addWidget(row(label("연구 입력 비교", "title"), None, button("닫기", self.reject)))
        head = row(label("기준"), self.base, label("→  대상"), self.target, 8, self.run)
        head.layout().setStretch(1, 1)
        head.layout().setStretch(3, 1)
        body.addWidget(head)
        body.addWidget(self.summary)
        body.addWidget(self.policy)
        body.addWidget(row(self.kind, self.query, self.status))
        bottom = pad(QHBoxLayout(), 0, 10)
        bottom.addWidget(self.items, 4)
        bottom.addWidget(self.details, 6)
        body.addLayout(bottom, 1)
        body.addWidget(self.footer)
        self.items.currentRowChanged.connect(self.inspect)
        self.kind.currentIndexChanged.connect(self.filter)
        self.query.textChanged.connect(self.filter)
        self.base.currentIndexChanged.connect(self.reset)
        self.target.currentIndexChanged.connect(self.reset)
        self.reset()

    def reset(self):
        self.changes = []
        self.run.setEnabled(self.base.currentData() != self.target.currentData())
        self.summary.setText("기준과 대상을 선택하고 차이 확인을 누르세요." if self.run.isEnabled()
                             else "서로 다른 두 판본을 선택하세요.")
        self.policy.clear()
        self.items.clear()
        self.details.clear()
        self.status.clear()

    def compare(self):
        a, b = self.base.currentData(), self.target.currentData()
        result = run_job(self, "두 판본의 연구 입력 대조", lambda p: compare_releases(self.project, a, b, p))
        if result is None:
            return
        self.changes = result["changes"]
        counts = Counter(x["kind"] for x in self.changes)
        old, new = result["labels"]
        labels = "   ·   ".join(f"{name} {counts[k]:,}" for k, name in _KINDS.items())
        frames = [f"{SPLIT_NAMES[s]} {n['before']:,} → {n['after']:,}장  (+{n['added']:,} / −{n['removed']:,})"
                  for s, n in result["frames"].items()]
        self.summary.setText(f"주석 {old:,} → {new:,}개    ·    {labels}\n" + "     ".join(frames))
        self.policy.setText(_policy_change(*result["policy"]))
        with QSignalBlocker(self.kind), QSignalBlocker(self.query):
            self.kind.setCurrentIndex(0)
            self.query.clear()
        self.filter()

    def filter(self):
        with QSignalBlocker(self.items):
            self.items.clear()
            self.visible = []
            kind, text = self.kind.currentData(), self.query.text().strip().casefold()
            for change in self.changes:
                if kind and kind != change["kind"]:
                    continue
                if text and text not in change["id"] and not any(
                        text in _record("", change[side]).casefold() for side in ("before", "after")):
                    continue
                self.visible.append(change)
                row = change["after"] or change["before"]
                self.items.addItem(f"{_KINDS[change['kind']]}   {row['data']['event']}   ·   {row['name']}")
        self.status.setText(f"{len(self.visible):,} / {len(self.changes):,}개")
        self.items.setCurrentRow(0 if self.visible else -1)
        if not self.visible:
            self.details.setPlainText("조건에 맞는 변경이 없습니다.")

    def inspect(self, i):
        if i < 0:
            return
        item = self.visible[i]
        reason = ("선택되지 않은 이유    " + item["reason"]) if item["reason"] else ""
        if not reason:
            reason = "변경 항목   " + ", ".join(_FIELDS.get(k, k) for k in item["fields"])
            if item["observations"]:
                reason += f"  ·  관측 변경 {item['observations']:,}장"
        self.details.setPlainText("\n\n".join((reason, _record("기준", item["before"]),
                                              _record("대상", item["after"]), "주석 " + item["id"])))
