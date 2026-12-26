"""A local reader for the same Korean guides shipped with this checkout."""
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextBlockFormat, QTextCursor, QTextDocument, QTextTable
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QListWidget, QTextBrowser, QVBoxLayout

from .theme import button, fit_window, label, pad, row

DOCS = Path(__file__).resolve().parents[3] / "docs"
TOPICS = {
    "START.md": "처음부터 따라 하기",
    "VIDEO.md": "관찰실 · 단축키",
    "DEMO.md": "모의 예제",
    "CAPTURE.md": "외부 촬영 시계",
    "MOTION.md": "물체 분리와 경로",
    "SERIES.md": "여러 조건 만들기",
    "ANNOTATION.md": "주석과 검수",
    "CATALOG.md": "작업 목록과 통계",
    "DUPLICATES.md": "중복 검수",
    "DATASETS.md": "데이터셋 제작과 복원",
    "SPLIT.md": "분할과 누수",
    "COCO.md": "COCO 객체 박스",
    "INPUTS.md": "연구용 RGB 읽기",
    "STREAM.md": "연속 영상 입력",
    "STUDY.md": "촬영과 판정 근거",
    "FITNESS.md": "연구 적격성",
    "STUDY_DEMO.md": "모의 연속 실습",
    "READING.md": "독립 판독 · 조정",
    "RECOVERY.md": "백업과 복구",
}


def context_help(owner, topic, *pause):
    """Open a local topic on F1 while keeping the caller's in-progress work."""
    def show():
        for stop in pause:
            stop()
        guide = Guide(owner, topic() if callable(topic) else topic)
        guide.setAttribute(Qt.WA_DeleteOnClose)
        guide.open()

    key = QShortcut(QKeySequence("F1"), owner, activated=show)
    key.setAutoRepeat(False)


class Guide(QDialog):
    def __init__(self, parent, topic="START.md"):
        super().__init__(parent)
        self.setWindowTitle("VisualReflex Studio 사용법")
        fit_window(self, 1070, 760)
        self.topics = QListWidget()
        self.topics.setAccessibleName("사용법 목차")
        self.topics.setFixedWidth(181)
        self.topics.setStyleSheet("QListWidget::item { padding: 10px 7px; }")
        self.topics.addItems(list(TOPICS.values()))
        self.text = QTextBrowser()
        self.text.setAccessibleName("사용법 본문")
        self.text.setOpenLinks(False)
        self.text.setOpenExternalLinks(False)
        self.text.setStyleSheet("QTextBrowser { background:#202125; padding:12px; font-size:14px; }")
        self.text.anchorClicked.connect(self._link)
        self.query = QLineEdit()
        self.query.setClearButtonEnabled(True)
        self.query.setPlaceholderText("이 문서에서 찾기    Ctrl+F")
        self.query.setMaximumWidth(310)
        self.query.returnPressed.connect(self.find)
        self.status = label("", "muted")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout = pad(QVBoxLayout(self), 13, 10)
        layout.addWidget(row(label("Studio 사용법", "title"), None, self.query,
                             button("이전", lambda: self.find(True)), button("다음", self.find),
                             button("닫기", self.close)))
        main = pad(QHBoxLayout(), 0, 10)
        main.addWidget(self.topics)
        main.addWidget(self.text, 1)
        layout.addLayout(main, 1)
        layout.addWidget(self.status)
        QShortcut(QKeySequence.Find, self, activated=self._focus_search)
        QShortcut(QKeySequence("F3"), self, activated=self.find)
        QShortcut(QKeySequence("Shift+F3"), self, activated=lambda: self.find(True))
        self.topics.currentRowChanged.connect(self.open_topic)
        self._link(QUrl(topic))

    def open_topic(self, index):
        if index < 0:
            return
        path = DOCS / list(TOPICS)[index]
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            self.text.setPlainText(f"사용법 문서를 열 수 없습니다.\n{exc}")
            return
        self.text.setMarkdown(content)
        self._layout_document()
        self.text.moveCursor(QTextCursor.Start)
        self.status.setText(f"docs/{path.name}    ·    F3 다음 결과    Shift+F3 이전 결과")

    def _layout_document(self):
        doc = self.text.document()
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        for table in doc.rootFrame().childFrames():
            if isinstance(table, QTextTable):
                fmt = table.format()
                fmt.setCellPadding(5)
                fmt.setBorderBrush(QColor("#52545c"))
                table.setFormat(fmt)
        block = doc.begin()
        while block.isValid():
            cursor.setPosition(block.position())
            fmt = block.blockFormat()
            fmt.setNonBreakableLines(False)
            fmt.setLineHeight(118, QTextBlockFormat.ProportionalHeight.value)
            if not cursor.currentTable():
                if fmt.headingLevel() and block.position():
                    fmt.setTopMargin(15)
                fmt.setBottomMargin(8)
            cursor.setBlockFormat(fmt)
            block = block.next()
        cursor.endEditBlock()

    def _link(self, url):
        if url.isRelative() and url.path() in TOPICS:
            self.topics.setCurrentRow(list(TOPICS).index(url.path()))
            if url.hasFragment():
                block = self.text.document().begin()
                while block.isValid():
                    if block.blockFormat().headingLevel():
                        slug = "".join(c for c in block.text().lower() if c.isalnum() or c in " -_")
                        if slug.replace(" ", "-") == url.fragment():
                            self.text.setTextCursor(QTextCursor(block))
                            # Wait for the final width before placing the heading
                            # at the top of the reader, with its instructions below.
                            QTimer.singleShot(0, self, self._scroll_to_heading)
                            return
                    block = block.next()
            self.text.moveCursor(QTextCursor.Start)
        else:
            self.status.setText("참고 위치를 복사할 수 있습니다.    " + url.toString())

    def _scroll_to_heading(self):
        bar = self.text.verticalScrollBar()
        bar.setValue(bar.value() + self.text.cursorRect().top() - 4)

    def _focus_search(self):
        self.query.setFocus()
        self.query.selectAll()

    def find(self, backwards=False):
        term = self.query.text().strip()
        if not term:
            self._focus_search()
            return
        flag = QTextDocument.FindBackward if backwards else QTextDocument.FindFlags()
        if not self.text.find(term, flag):
            self.text.moveCursor(QTextCursor.End if backwards else QTextCursor.Start)
            if not self.text.find(term, flag):
                self.status.setText("이 문서에 일치하는 내용이 없습니다.")
                return
        self.status.setText("F3 다음 결과    Shift+F3 이전 결과")
