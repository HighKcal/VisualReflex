"""Observation room. The accepted decoded frame is the only editing cursor."""
from __future__ import annotations

import time
from fractions import Fraction
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer, QSize, QSignalBlocker
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QInputDialog, QLineEdit, QMenu, QMessageBox,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ..project import Project, inherited_time
from ..media import file_identity
from ..frames import extract, verify_extraction
from ..timing import clock
from .controls import Filmstrip, FrameView
from .jobs import FrameWorker, error, run_job
from .library import MarkDialog, Reel, USER, last_selection
from .theme import button, icon, label, pad, row


class Viewer(QWidget):
    importRequested = Signal()
    loaded = Signal()
    seekingChanged = Signal()
    inspectRequested = Signal()
    status = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.project = self.asset = self.index = self.rgb = self.source = None
        self.position = self.cursor = self.token = 0
        self.start, self.stop = 0, 1
        self.selected = None
        self._saved_view = None
        self.marks = []
        self.waiting = False
        self.seeking = False
        self.pending_boundary = None
        self.source_identity = None
        self.worker = FrameWorker(self)
        self.worker.ready.connect(self._accept)
        self.worker.failed.connect(self._failed)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.left_list = Reel("rail")
        self.left_list.itemClicked.connect(lambda item: self.select(item.data(USER)))
        self.left_list.itemActivated.connect(lambda item: self.select(item.data(USER)))
        self.left_list.customContextMenuRequested.connect(self._video_menu)
        self.search = QLineEdit()
        self.search.setPlaceholderText("영상 검색")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._first_match)
        self.search.hide()
        self.archive = button("보관함", self.show_archive, flat=True)
        self.left = row(
            row(label("영상", "section"), None,
                button("", self.toggle_search, graphic="search", tip="영상 검색  /", flat=True),
                margin=(12, 5, 4, 2)),
            row(self.search, margin=(8, 0, 8, 0)), self.left_list, self.archive,
            vertical=True, spacing=0, name="leftRail",
        )
        self.left.setFixedWidth(154)
        self.right_list = Reel("ranges")
        self.right_list.itemClicked.connect(lambda item: self.goto_mark(item.data(USER)))
        self.right_list.itemActivated.connect(lambda item: self.goto_mark(item.data(USER)))
        self.right_list.customContextMenuRequested.connect(self._mark_menu)
        self.mark_count = label("", "muted")
        self.empty_marks = label("I와 O로 양 끝을 지정하고\n구간을 저장하세요.", "muted")
        self.empty_marks.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_marks.setWordWrap(True)
        self.right = row(
            row(label("관심 구간", "section"), self.mark_count, None,
                button("", self.mark_dialog, graphic="plus", tip="구간 저장  S", flat=True),
                margin=(12, 5, 4, 2)),
            self.empty_marks, self.right_list,
            vertical=True, spacing=4, name="rightRail",
        )
        self.right.setFixedWidth(178)
        self.view = FrameView()
        self.view.zoomChanged.connect(self._zoom_readout)
        self.view.hovered.connect(self._hovered)
        self.empty_title = label("첫 영상을 가져오세요", "title")
        self.empty_note = label("여기에 영상 파일을 놓아도 됩니다.", "muted")
        self.empty_note.setWordWrap(True)
        self.empty_note.setMaximumWidth(440)
        for w in (self.empty_title, self.empty_note):
            w.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_button = button("영상 가져오기", self.empty_action, graphic="plus", primary=True)
        self.empty = row(None, self.empty_title, self.empty_note, 10,
                         row(None, self.empty_button, None), None, vertical=True, margin=20)
        self.stage = QStackedWidget()
        self.stage.addWidget(self.empty)
        self.stage.addWidget(self.view)
        self.viewport = row(self.left, self.stage, self.right, spacing=0)
        self.viewport.layout().setStretch(1, 1)
        self.strip = Filmstrip()
        self.strip.seekRequested.connect(self.seek)
        self.strip.rangeChanged.connect(self.change_range)
        self.frame_number = button("0000", self.jump, tip="프레임 번호로 이동  G", name="ordinal")
        self.total = label("/  0000", "muted")
        self.elapsed = button("00:00:00.000", self.jump_time, tip="표시 시각으로 이동  T", name="elapsed")
        self.play = button("", self.toggle_playback, tip="재생 / 정지  Space", name="play")
        self.play.setFixedSize(40, 40)
        self.play.setIconSize(QSize(21, 21))
        self.play.setIcon(icon("play", "#151619", 21))
        self.speed = QComboBox()
        self.speed.setToolTip("보기 배속 · 출력 시간은 변하지 않습니다")
        self.speed.setFixedWidth(80)
        for value in (0.05, .1, .25, .5, .75, 1, 1.5, 2, 4):
            self.speed.addItem(f"{value:g}×", value)
        self.speed.setCurrentIndex(5)
        self.speed.currentIndexChanged.connect(self._reset_timer)
        self.loop = button("구간 반복", self._repeat, graphic="loop", tip="구간 반복  L", flat=True, name="loop")
        self.loop.setCheckable(True)
        self.save = button("구간 저장", self.mark_dialog, graphic="mark", primary=True,
                           tip="현재 구간 저장  S", name="saveRange")
        self.in_btn = button("I  시작", self.set_in, tip="현재 장을 시작으로 지정  I", flat=True)
        self.out_btn = button("O  끝", self.set_out, tip="현재 장을 끝으로 지정  O", flat=True)
        readout = row(
            row(label("프레임", "muted"), row(self.frame_number, self.total, spacing=4),
                vertical=True, spacing=0),
            row(label("표시 시각", "muted"), self.elapsed, vertical=True, spacing=0), spacing=18)
        controls = row(
            button("", lambda: self.step(-10), graphic="back", tip="10장 뒤로  Shift+←", flat=True),
            button("", lambda: self.step(-1), graphic="prev", tip="이전 장  ←", flat=True, name="previous"),
            self.play,
            button("", lambda: self.step(1), graphic="next", tip="다음 장  →", flat=True, name="next"),
            button("", lambda: self.step(10), graphic="forth", tip="10장 앞으로  Shift+→", flat=True),
            self.speed, spacing=6)
        self.position_info = label("", "muted")
        self.range_info = label("", "number")
        self.detail = button("시간 확대", self._detail, graphic="search", tip="확대 눈금  Z", flat=True)
        self.detail.setCheckable(True)
        self.zoom = QComboBox()
        self.zoom.setAccessibleName("영상 확대 배율")
        for text, value in [("화면 맞춤", 0), ("50%", .5), ("100%", 1), ("200%", 2),
                            ("400%", 4), ("800%", 8), ("1600%", 16)]:
            self.zoom.addItem(text, value)
        self.zoom.setFixedWidth(116)
        self.zoom.activated.connect(lambda i: self.view.set_zoom(self.zoom.itemData(i)))
        self.console = row(
            row(readout, None, controls, None, self.in_btn, self.out_btn, self.loop, self.save,
                margin=(16, 6, 16, 2), spacing=6),
            self.strip,
            row(self.position_info, None, self.range_info,
                button("", self.clear_range, graphic="clear", tip="구간 지정 해제", flat=True),
                None, self.detail, margin=(16, 0, 12, 3), spacing=4),
            name="console", vertical=True, spacing=2)
        body = pad(QVBoxLayout(self), 0, 0)
        body.addWidget(self.viewport, 1)
        body.addWidget(self.console)
        self.console.setEnabled(False)
        self.right.setEnabled(False)
        self.worker.start()

    def set_compact(self, compact):
        self.in_btn.setText("I" if compact else "I  시작")
        self.out_btn.setText("O" if compact else "O  끝")
        self.loop.setText("" if compact else "구간 반복")
        self.save.setText("" if compact else "구간 저장")
        self.left.setFixedWidth(122 if compact else 154)
        self.right.setFixedWidth(136 if compact else 178)

    def shutdown(self):
        self.pause()
        self.worker.stop()

    def set_project(self, project: Project):
        cards = self._cards(project)
        key = last_selection(project)
        self._remember()
        self.project, self.asset = project, None
        self.search.clear()
        self._show_cards(cards)
        self.left_list.select_key(key)
        selected = self.left_list.currentItem() or self.left_list.item(0)
        self.select(selected.data(USER) if selected else None)

    def refresh(self):
        self._show_cards(self._cards(self.project) if self.project else [])

    def _cards(self, project):
        # Validate paths before releasing the previous session or clearing its view.
        cards = []
        for asset in project.cards():
            key = asset["id"]
            tag = "원본" if asset["kind"] == "original" else "파생"
            jpg = asset["jpeg"]
            if not project.location(key, asset["suffix"]).is_file():
                tag, jpg = "누락", None
            search = " ".join(asset[k] for k in ("name", "tags", "session", "notes"))
            item = self.left_list.card(key, asset["name"], f"{tag}  {asset['frames']:,} F", jpg)
            item.setData(USER + 2, search)
            cards.append(item)
        return cards

    def _show_cards(self, cards):
        self.left_list.clear()
        for item in cards:
            self.left_list.addItem(item)
        self.left_list.select_key(self.asset)
        self._filter()

    def _filter(self):
        word = self.search.text().casefold().strip()
        for n in range(self.left_list.count()):
            item = self.left_list.item(n)
            item.setHidden(word not in item.data(USER + 2).casefold())

    def _first_match(self):
        for n in range(self.left_list.count()):
            item = self.left_list.item(n)
            if not item.isHidden():
                self.select(item.data(USER))
                self.setFocus()
                return

    def toggle_search(self):
        self.left.show()
        if self.search.isVisible() and self.search.hasFocus():
            self.search.clear()
            self.search.hide()
        else:
            self.search.show()
            self.search.selectAll()
            self.search.setFocus()

    def _video_menu(self, pos):
        item = self.left_list.itemAt(pos)
        if not item:
            return
        self.select(item.data(USER))
        menu = QMenu(self)
        menu.addAction("영상 정보와 정리", self.inspectRequested.emit)
        menu.addAction("보관함으로 이동", self.archive_current)
        menu.exec(self.left_list.viewport().mapToGlobal(pos))

    def show_archive(self):
        self.pause()
        items = [x for x in self.project.assets(archived=True) if x["archived"]]
        if not items:
            QMessageBox.information(self, "보관함", "보관된 영상이 없습니다. 영상의 오른쪽 메뉴에서 보관할 수 있습니다.")
            return
        choices = [f"{i+1}. {x['name']}" for i, x in enumerate(items)]
        text, ok = QInputDialog.getItem(self, "보관함", "다시 표시할 영상", choices, 0, False)
        if ok:
            key = items[choices.index(text)]["id"]
            self.project.update(key, archived=0)
            self.refresh()
            self.select(key)

    def archive_current(self):
        self.pause()
        self.project.update(self.asset, archived=1)
        self.refresh()
        self.select(self.left_list.item(0).data(USER) if self.left_list.count() else None)

    def empty_action(self):
        if self.asset is None:
            self.importRequested.emit()
            return
        path, _ = QFileDialog.getOpenFileName(self, "같은 내용의 원본 다시 연결")
        if path:
            def reconnect(update):
                self.project.relink(self.asset, Path(path), update)
                return True
            if run_job(self, "원본 확인", reconnect):
                self.refresh()
                self.select(self.asset)

    def _remember(self):
        if self.asset and self.index and self.rgb is not None:
            view = [self.position, self.start, self.stop, self.selected]
            if view != self._saved_view:
                self.project.save_work(self.asset, "view", view)
                self._saved_view = view

    def select(self, asset, frame=None):
        self.pause()
        self._remember()
        self.token += 1
        self.asset = asset
        self.index = self.rgb = self.source = self.selected = None
        self._saved_view = None
        self.waiting = False
        self.pending_boundary = self.source_identity = None
        self._seeking(False)
        self.marks = []
        self.position = self.cursor = 0
        self.start, self.stop = 0, 1
        self.left_list.select_key(asset)
        current = self.left_list.currentItem()
        if not current or current.isHidden():
            self.search.clear()
            if current:
                self.left_list.scrollToItem(current)
        self.right_list.clear()
        self.mark_count.setText("")
        self.empty_marks.setVisible(True)
        self.view.set_frame(None)
        self.view.set_zoom(0)
        self.view.set_overlay()
        self.strip.set_source(None, {})
        self.frame_number.setText("0000")
        self.elapsed.setText("00:00:00.000")
        self.total.setText("/  0000")
        self.range_info.setText("")
        self.position_info.setText("")
        self.loop.setChecked(False)
        self.console.setEnabled(False)
        self.right.setEnabled(False)
        self.stage.setCurrentWidget(self.empty)
        self.loaded.emit()
        if not asset:
            self.worker.request(self.token, None, None, 0)
            self.empty_title.setText("첫 영상을 가져오세요")
            self.empty_note.setText("여기에 영상 파일을 놓아도 됩니다.")
            self.empty_button.setText("영상 가져오기")
            return
        self.empty_title.setText("영상 열기")
        self.empty_note.setText("첫 화면을 준비하고 있습니다.")
        self.empty_button.setText("원본 다시 연결")
        try:
            self.source = self.project.path(asset)
            self.index = self.project.index(asset)
            if not self.source.is_file():
                raise FileNotFoundError("프로젝트의 영상 보관본이 누락되었습니다. 같은 원본을 다시 연결하세요.")
            info = self.project.asset(asset)
            self.inherited_time = inherited_time(info)
            if self.source.stat().st_size != info["size"]:
                raise ValueError("영상 보관본의 크기가 변경되었습니다.")
            self.source_identity = file_identity(self.source)
            t = self.index.timeline
            last, a, b, selected = self.project.work(asset, "view", [0, 0, len(t), None])
            last = max(0, min(last, len(t) - 1))
            self._saved_view = [last, a, b, selected]
            self.selected = selected
            self.strip.set_source(t, self.index.thumbnails)
            self.view.set_aspect(float(Fraction(self.index.meta["sar"])))
            self.change_range(a, b, keep=True)
            self.reload_marks()
            self.total.setText(f"/  {len(t):04}")
            self.request(last if frame is None else frame)
        except Exception as exc:
            self._failed(self.token, str(exc))

    def _seeking(self, pending):
        if self.seeking == pending:
            return
        self.seeking = pending
        self.save.setEnabled(not pending)
        self.seekingChanged.emit()

    def require_frame(self):
        self.pause()
        if self.waiting:
            self.status.emit(f"{self.cursor+1:,}번째 장을 읽는 중입니다. 표시가 끝나면 다시 실행하세요.")
            return False
        if self.rgb is None:
            return False
        try:
            if file_identity(self.source) != self.source_identity:
                raise ValueError("열어 둔 영상이 변경되었습니다. 파일 무결성을 확인하고 다시 여세요.")
        except (ValueError, OSError) as exc:
            self._failed(self.token, str(exc))
            return False
        return True

    def request(self, i):
        if not self.index:
            return
        if self.pending_boundary is not None:
            self.pending_boundary = None
            self.status.emit("다른 장으로 이동해 대기 중인 구간 지정은 취소했습니다.")
        self.cursor = max(0, min(i, len(self.index.timeline) - 1))
        self.token += 1
        self.waiting = True
        if not self.timer.isActive():
            self._seeking(True)
            self.position_info.setText(f"{self.cursor+1:,}번째 장으로 이동 중…")
        self.worker.request(self.token, self.source, self.index, self.cursor)

    def _accept(self, token, i, rgb):
        if token != self.token or self.index is None:
            return
        first = self.rgb is None
        self.rgb, self.position, self.waiting = rgb, i, False
        self._seeking(False)
        self.view.set_frame(rgb)
        self.strip.set_position(i)
        self.frame_number.setText(f"{i+1:04}")
        self.elapsed.setText(clock(self.index.timeline.times[i]))
        self._hovered(-1, -1)
        if first:
            last_selection(self.project, self.asset)
            self.stage.setCurrentWidget(self.view)
            self.console.setEnabled(True)
            self.right.setEnabled(True)
            self.loaded.emit()
        if self.pending_boundary is not None:
            boundary = self.pending_boundary
            self.pending_boundary = None
            self._boundary(boundary)

    def _failed(self, token, message):
        if token == self.token:
            self.pause()
            self.waiting = False
            self.index = self.rgb = None
            self.pending_boundary = None
            self._seeking(False)
            self.view.set_frame(None)
            self.stage.setCurrentWidget(self.empty)
            self.empty_title.setText("영상을 표시할 수 없습니다")
            self.empty_note.setText(message)
            self.empty_button.setText("원본 다시 연결")
            self.console.setEnabled(False)
            self.right.setEnabled(False)
            self.loaded.emit()

    def _zoom_readout(self, scale):
        with QSignalBlocker(self.zoom):
            if self.zoom.count() > 7:
                self.zoom.removeItem(7)
            i = self.zoom.findData(scale)
            if i < 0:
                self.zoom.addItem(f"{scale * 100:.0f}%", scale)
                i = self.zoom.count() - 1
            self.zoom.setCurrentIndex(i)

    def _hovered(self, x, y):
        if self.rgb is None or self.seeking:
            return
        if 0 <= x < self.rgb.shape[1] and 0 <= y < self.rgb.shape[0]:
            r, g, b = self.rgb[y, x]
            self.position_info.setText(f"({x}, {y})  ·  RGB {r} {g} {b}")
        else:
            t = self.index.timeline
            note = t.estimate_note(self.position, inherited=self.inherited_time)
            pts = t.stamps[self.position].pts
            raw = f"    ·    PTS {pts}" if pts is not None else ""
            self.position_info.setText(f"{float(t.end):.3f}초{raw}" + (f"   ⚠ {note}" if note else ""))

    def seek(self, i):
        self.pause()
        self.request(i)

    def step(self, amount):
        self.seek(self.cursor + amount)

    def jump(self):
        if self.index:
            self.pause()
            n, ok = QInputDialog.getInt(self, "프레임으로 이동", "프레임 번호",
                                        self.position + 1, 1, len(self.index.timeline))
            if ok:
                self.seek(n - 1)

    def jump_time(self):
        if self.index:
            self.pause()
            t = self.index.timeline
            initial = round(float(t.times[self.position] * 1000), 4)
            ms, ok = QInputDialog.getDouble(self, "시각으로 이동", "처음부터의 표시 시간 (ms)",
                                            initial, 0, float(t.end * 1000), 4)
            if ok and ms != initial:
                i = t.at(Fraction(str(ms)) / 1000)
                self.seek(len(t) - 1 if i is None else i)

    def pause(self):
        if self.timer.isActive():
            self.timer.stop()
            self.play.setIcon(icon("play", "#151619", 21))
            if self.waiting:
                self._seeking(True)
                self.position_info.setText(f"{self.cursor+1:,}번째 장으로 이동 중…")

    def _reset_timer(self):
        if self.index:
            self.epoch = time.monotonic()
            self.reference = self.index.timeline.times[self.cursor]

    def toggle_playback(self):
        if self.timer.isActive():
            self.pause()
        elif self.index and self.rgb is not None:
            if self.loop.isChecked():
                if not self.start <= self.cursor < self.stop:
                    self.request(self.start)
            elif self.cursor == len(self.index.timeline) - 1:
                self.request(0)
            self._reset_timer()
            self.play.setIcon(icon("pause", "#151619", 21))
            self.timer.start(5)

    def _tick(self):
        if not self.index or self.waiting:
            return
        t, i = self.index.timeline, self.position
        elapsed = (time.monotonic() - self.epoch) * self.speed.currentData()
        if elapsed < float(t.boundary(i + 1) - self.reference):
            return
        # Never silently discard a source frame to meet wall-clock speed.
        if self.loop.isChecked() and i + 1 >= self.stop:
            self.request(self.start)
            self._reset_timer()
        elif i + 1 < len(t):
            self.request(i + 1)
        else:
            self.pause()

    def _repeat(self):
        if self.loop.isChecked() and self.index and not self.start <= self.cursor < self.stop:
            self.request(self.start)
            self._reset_timer()

    def _detail(self):
        self.strip.set_detail(self.detail.isChecked())
        self.detail.setText("확대 닫기" if self.detail.isChecked() else "시간 확대")

    def change_range(self, start, stop, keep=False):
        if not self.index:
            return
        self.pause()
        t = self.index.timeline
        t.check(start, stop)
        if not keep:
            self.selected = None
            self.right_list.select_key(None)
        self.start, self.stop = start, stop
        self.strip.set_range(start, stop)
        duration = float(t.boundary(stop) - t.times[start])
        self.range_info.setText(f"I {start+1:04}    O {stop:04}    {stop-start:,} F   ·   {duration:.3f} s")

    def clear_range(self):
        if self.index:
            self.change_range(0, len(self.index.timeline))
            self.loop.setChecked(False)

    def _boundary(self, which):
        self.pause()
        if self.waiting:
            self.pending_boundary = which
            self.position_info.setText(f"{self.cursor+1:,}번째 장을 읽은 뒤 {which} 지정")
        elif self.require_frame():
            if which == "I":
                self.change_range(self.position, max(self.position + 1, self.stop))
            else:
                self.change_range(min(self.position, self.start), self.position + 1)

    def set_in(self):
        self._boundary("I")

    def set_out(self):
        self._boundary("O")

    def reload_marks(self):
        self.marks = self.project.marks(self.asset)
        self.mark_count.setText(str(len(self.marks)))
        self.empty_marks.setVisible(not self.marks)
        self.right_list.clear()
        for r in self.marks:
            thumb = self.index.thumbnails.get(r["start"])
            self.right_list.add_card(r["id"], r["name"], f"{r['start']+1:04} – {r['stop']:04}",
                                     thumb, r["name"] + "\n" + r["note"])
        self.right_list.select_key(self.selected)

    def mark_dialog(self, checked=False, *, mark=None):
        if not self.require_frame():
            return
        old = next((m for m in self.marks if m["id"] == mark), {})
        dlg = MarkDialog(old.get("start", self.start), old.get("stop", self.stop),
                         len(self.index.timeline), old.get("name", f"구간 {len(self.marks)+1:02}"),
                         old.get("note", ""), self)
        if dlg.exec():
            a, b = dlg.a.value() - 1, dlg.b.value()
            try:
                self.selected = self.project.save_mark(self.asset, dlg.name.text(), a, b,
                                                       dlg.note.toPlainText(), mark)
                if a not in self.index.thumbnails:
                    self.index.thumbnails[a] = self.project.thumbnail(self.asset, a)
                self.change_range(a, b, keep=True)
                self.reload_marks()
                self.status.emit(f"관심 구간 저장됨  ·  {dlg.name.text()}")
            except Exception as exc:
                error(self, exc)

    def goto_mark(self, key):
        if not self.index:
            return
        r = next((m for m in self.marks if m["id"] == key), None)
        if r:
            self.selected = key
            self.right_list.select_key(key)
            self.change_range(r["start"], r["stop"], keep=True)
            self.seek(self.start)

    def next_mark(self, step):
        if self.marks:
            ids = [r["id"] for r in self.marks]
            i = ids.index(self.selected) if self.selected in ids else (-1 if step > 0 else 0)
            self.goto_mark(ids[(i + step) % len(ids)])

    def _mark_menu(self, pos):
        item = self.right_list.itemAt(pos)
        if item:
            key = item.data(USER)
            menu = QMenu(self)
            edit = menu.addAction("이름·범위·메모 편집")
            remove = menu.addAction("구간 삭제")
            result = menu.exec(self.right_list.viewport().mapToGlobal(pos))
            if result == edit:
                self.mark_dialog(mark=key)
            if result == remove and QMessageBox.question(
                    self, "관심 구간 삭제", "저장된 구간만 삭제할까요? 원본 영상은 유지됩니다."
            ) == QMessageBox.StandardButton.Yes:
                self.project.delete_mark(key)
                self.selected = None
                self.reload_marks()

    def export_frames(self, single=True):
        if not self.require_frame():
            return
        start, stop = (self.position, self.position + 1) if single else (self.start, self.stop)
        path = QFileDialog.getExistingDirectory(self, "PNG를 담을 상위 폴더 선택")
        if path:
            folder = Path(path) / f"frames-{self.asset[:8]}-{start+1:08}-{stop:08}"
            if folder.exists():
                suffix = 2
                while folder.with_name(f"{folder.name}-{suffix}").exists():
                    suffix += 1
                folder = folder.with_name(f"{folder.name}-{suffix}")
            results = run_job(self, "오버레이 없는 PNG 추출", lambda progress: extract(
                self.project, self.asset, start, stop, folder, progress))
            if results:
                self.status.emit(f"PNG {len(results)}장 저장  ·  {folder}")

    def check_frames(self):
        if not self.require_frame():
            return
        path, _ = QFileDialog.getOpenFileName(self, "현재 영상과 추출한 PNG 비교", "", "추출 시각표 (frames.json)")
        if path:
            result = run_job(self, "추출 PNG와 영상 대조", lambda progress: verify_extraction(
                self.project, self.asset, Path(path), progress))
            if result:
                self.status.emit(f"추출 PNG {result['count']:,}장 대조 통과  ·  {result['start']+1:,}~"
                                 f"{result['stop']:,}번 장  ·  RGB·시각·계보 일치  ·  관측용")
