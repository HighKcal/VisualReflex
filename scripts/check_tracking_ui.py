"""Drive the real Studio widgets with QTest. Only file chooser paths are mocked.

QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/python -B scripts/check_tracking_ui.py
The approved throwing clip stays local. No labels or physical judgements.
"""
from dataclasses import asdict
from datetime import datetime, timezone
from fractions import Fraction
from hashlib import sha256
import json
from math import ceil, dist
import os
from pathlib import Path
import platform
import sys
from time import perf_counter_ns, monotonic
import traceback
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import av
import cv2
import numpy as np
import PySide6
from PySide6.QtCore import QEventLoop, QPoint, QTimer, Qt, qInstallMessageHandler
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QDialogButtonBox, QFileDialog, QInputDialog, QLineEdit,
    QMessageBox, QPushButton, QSpinBox, QTabBar,
)

from check import git, snapshot
from check_motion_real import (
    DIGEST, GUARD, H, KEYS, PLATE, ROOT, SOURCE, SPAN, START, STOP, W,
    centroid, check, stats, yellow,
)
from visualreflex.media import file_hash
from visualreflex.ui.editor import Editor, SeriesDialog
from visualreflex.ui.inspector import Inspector
from visualreflex.ui.library import MarkDialog
from visualreflex.ui.motion_editor import MotionEditor
from visualreflex.ui.theme import apply_theme
from visualreflex.ui.window import Studio


def sources():
    paths = [ROOT / name for name in ("pyproject.toml", "uv.lock", "scripts/check.py",
                                      "scripts/check_motion_real.py", "scripts/check_tracking_ui.py")]
    paths.extend(p for p in sorted((ROOT / "src/visualreflex").rglob("*")) if p.suffix in {".py", ".svg"})
    return {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in paths}


def save(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")


def virtual_display(run):
    # Pass an ASCII relative path. The platform plugin misreads a UTF-8 argv path.
    check(Path.cwd().resolve() == ROOT, "저장소 루트에서 실행하세요.")
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        folder = run / key
        folder.mkdir(mode=0o700)
        os.environ[key] = str(folder)
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["QT_SCALE_FACTOR"] = "1"
    cfg = run / "offscreen.json"
    save(cfg, {"screens": [dict(name="Local", width=1440, height=900, logicalDpi=96,
                                logicalBaseDpi=96, dpr=1.0, x=0, y=0)]})
    app = QApplication(["tracking-ui", "-platform", f"offscreen:configfile={cfg.relative_to(ROOT)}"])
    check(app.platformName() == "offscreen" and app.primaryScreen().size().toTuple() == (1440, 900),
          "가상 화면 구성을 확인하세요.")
    app.setOrganizationName("VisualReflex-Local-QA")
    app.setApplicationName("Studio")
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    return app


class Exercise:
    def __init__(self, app, run, result, log):
        self.app, self.run, self.result, self.log = app, run, result, log
        self.t0 = perf_counter_ns()
        self.errors = []
        self.guard_test = False
        self.window = None
        self.watch = QTimer(interval=50)
        self.watch.timeout.connect(self.dismiss_error)
        self.preview, self.original, self.erased = {}, {}, {}

    def record(self, action, **values):
        elapsed = (perf_counter_ns() - self.t0) / 1e6
        print(json.dumps(dict(ms=round(elapsed, 3), action=action, **values), ensure_ascii=False),
              file=self.log, flush=True)

    def dismiss_error(self):
        dialog = self.app.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            if self.guard_test and "보호 영역" in dialog.text():
                self.result["series_block"] = dialog.text()
                self.record("blocked", detail=dialog.text())
                dialog.grab().save(str(self.run / "14-blocked.png"))
                QTest.mouseClick(dialog.button(QMessageBox.Ok), Qt.LeftButton)
                return
            self.errors.append(dialog.text())
            dialog.grab().save(str(self.run / "error.png"))
            dialog.reject()

    def wait(self, predicate, timeout=20):
        due = monotonic() + timeout
        while not predicate():
            check(not self.errors, str(self.errors))
            check(monotonic() < due, "화면 응답 시간 초과")
            loop = QEventLoop()
            QTimer.singleShot(5, loop.quit)
            loop.exec()

    def capture(self, widget, name):
        QTest.qWait(35)
        check(widget.isVisible() and widget.grab().save(str(self.run / f"{name}.png")), name)
        self.record("capture", name=name, size=widget.size().toTuple())
        check(not self.errors, str(self.errors))

    def modal(self, cls, trigger, act):
        seen, failures = [], []

        def enter():
            w = self.app.activeModalWidget()
            seen.append(type(w).__name__)
            try:
                check(isinstance(w, cls), f"예상 창 {cls.__name__}, 실제 {seen}")
                self.record("open", title=w.windowTitle())
                act(w)
                check(not w.isVisible(), f"{w.windowTitle()} 창이 닫히지 않았습니다.")
            except Exception as exc:
                failures.append(exc)
                if w and w.isVisible():
                    w.grab().save(str(self.run / f"failure-{type(w).__name__}.png"))
                    w.reject()

        timer = QTimer(singleShot=True)
        timer.timeout.connect(enter)
        timer.start(60)
        trigger()
        timer.stop()
        if failures:
            raise failures[0]
        check(len(seen) == 1 and not self.errors, f"{cls.__name__} 열기 실패 {self.errors}")

    def click(self, widget, pos=None):
        check(widget is not None and widget.isVisible() and widget.isEnabled(),
              f"조작 불가 {widget!r}")
        pos = pos or widget.rect().center()
        name = widget.accessibleName() or widget.objectName() or type(widget).__name__
        if isinstance(widget, QPushButton):
            name = widget.text() or name
        top = widget.window()
        if not top.isActiveWindow() and top is self.app.activeModalWidget():
            top.activateWindow()
            self.app.processEvents()
        hit = top.childAt(widget.mapTo(top, pos))
        check(hit is widget or (hit and widget.isAncestorOf(hit)), f"가려진 조작 {name} {pos} {hit}")
        self.record("click", widget=name, xy=pos.toTuple())
        QTest.mouseClick(widget, Qt.LeftButton, pos=pos)
        QTest.qWait(5)
        check(not self.errors, str(self.errors))

    def key(self, widget, key):
        check(widget.isVisible() and widget.isEnabled(), f"키 입력 불가 {widget!r}")
        self.record("key", widget=type(widget).__name__, key=key.name)
        QTest.keyClick(widget, key)
        QTest.qWait(3)

    def shortcut(self, key):
        # Reactivate our own virtual window after a nested dialog.
        self.window.activateWindow()
        self.app.processEvents()
        self.click(self.window.viewer.view)
        self.key(self.window.viewer, key)

    def text(self, widget, value):
        line = widget if isinstance(widget, QLineEdit) else widget.lineEdit()
        self.click(line)
        self.record("text", field=widget.accessibleName(), value=value)
        QTest.keyClick(line, Qt.Key_A, Qt.ControlModifier)
        QTest.keyClicks(line, str(value))
        self.key(line, Qt.Key_Tab)
        actual = widget.text() if isinstance(widget, QLineEdit) else widget.value()
        check(actual == value, f"입력 불일치 {actual} / {value}")

    def choose(self, combo, data):
        index = combo.findData(data)
        check(index >= 0, f"선택지 없음 {data}")
        self.click(combo)
        view = combo.view()
        check(view.isVisible(), "선택 목록 열기 실패")
        self.key(view, Qt.Key_Home)
        for _ in range(index):
            self.key(view, Qt.Key_Down)
        self.key(view, Qt.Key_Return)
        check(combo.currentData() == data, f"선택 실패 {combo.currentText()}")
        self.record("choice", value=combo.currentText())

    def tab(self, tabs, title):
        bar = tabs if isinstance(tabs, QTabBar) else tabs.tabBar()
        i = next(i for i in range(bar.count()) if bar.tabText(i) == title)
        self.click(bar, bar.tabRect(i).center())
        check(bar.currentIndex() == i, title)

    def prompt(self, dialog, value):
        self.text(dialog.findChild(QSpinBox if isinstance(value, int) else QLineEdit), value)
        self.click(dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok))

    def ready(self, pos):
        v = self.window.viewer
        self.wait(lambda: not v.waiting)
        check(v.rgb is not None and v.position == v.cursor == pos, v.empty_note.text())

    def inspector(self, d):
        self.tab(d.tabs, "정리")
        self.choose(d.origin, "recording")
        self.choose(d.rights, "local")
        self.click(d.findChild(QPushButton, "applyInspector"))

    def setup(self):
        w = self.window
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.run)):
            self.modal(QInputDialog, lambda: self.click(w.welcome.new_button), lambda d: self.prompt(d, "ThrowUI"))
        with patch.object(QFileDialog, "getOpenFileNames", return_value=([str(SOURCE)], "")):
            self.click(w.import_btn)
        self.ready(0)
        self.modal(Inspector, lambda: self.shortcut(Qt.Key_D), self.inspector)
        v = w.viewer
        self.source = v.asset
        info = w.project.asset(v.asset)
        check((info["sha256"], info["rights"], info["origin"]) == (DIGEST, "local", "recording"),
              "등록 정보 불일치")
        check(v.rgb.shape == (H, W, 3) and len(v.index.timeline) == 418, "원본 표시 크기·장수")
        for key, pos in [(Qt.Key_I, START), (Qt.Key_O, STOP - 1)]:
            self.modal(QInputDialog, lambda: self.shortcut(Qt.Key_G), lambda d: self.prompt(d, pos + 1))
            self.ready(pos)
            self.shortcut(key)
        check((v.start, v.stop) == (START, STOP), v.range_info.text())
        self.modal(MarkDialog, lambda: self.shortcut(Qt.Key_S), lambda d: self.click(d.submit))
        self.click(v.right_list.viewport(), v.right_list.visualItemRect(v.right_list.item(0)).center())
        self.ready(START)
        self.capture(w, "01-range")

    def track(self, m):
        check(not m.observed and not m.target and not m.pending and m.i == START, "빈 초안 필요")
        for field, value in zip(m.fields, asdict(KEYS[START]).values(), strict=True):
            self.text(field, value)
        check(m.observed == {START: KEYS[START]}, "첫 박스 수치 입력 실패")
        self.click(m.track_button)
        self.wait(lambda: m.track_button.text() == "끝까지 추적")
        self.result["shape_stop"] = m.message.text()
        check("추적 중지" in m.message.text() and not m.pending, m.message.text())
        self.capture(m, "02-template-stop")
        self.choose(m.tracker, "color")
        t0 = perf_counter_ns()
        self.click(m.track_button)
        self.wait(lambda: m.track_button.text() == "끝까지 추적")
        self.result["track_ms"] = (perf_counter_ns() - t0) / 1e6
        check(len(m.observed) == 1 and sorted(m.pending) == list(SPAN)[1:], m.message.text())
        for button in (m.check_button, m.apply_button):
            self.click(button)
            check(m.isVisible() and "검수" in m.message.text() and not m.motion, "미검수 통과")
        self.result["review_block"] = m.message.text()
        self.capture(m, "03-review-required")
        rows = []
        table = m.key_list
        self.click(table.viewport(), table.visualItemRect(table.item(0, 0)).center())
        for i in list(SPAN)[1:]:
            self.key(table, Qt.Key_Down)
            check(i == m.i and "검수 대기" in m.readout.text(), m.readout.text())
            b, score, method = m.pending[i]
            check(method == "suggested_color", method)
            y = centroid(m.view._rgb)
            rows.append(dict(frame=i + 1, box=asdict(b), score=float(score), centroid=y.tolist(),
                             error=dist(b.center, y)))
            if i == 298:
                self.capture(m, "04-color")
        self.result["tracking"] = dict(proposals=rows, min_score=min(r["score"] for r in rows),
                                       error=stats([r["error"] for r in rows]))
        self.text(m.frame_no, START + 2)
        self.click(m.use_one)
        check(len(m.pending) == 24 and len(m.observed) == 2, "현재 제안 반영 실패")
        self.text(m.frame_no, 299)
        self.text(m.fields[0], 19.5)
        self.text(m.fields[1], 113.5)
        check(max(m.pending) == 297 and set(m.observed) == {START, START + 1, 298},
              "중간 수동 수정 이후 제안 무효화 실패")
        self.result["discarded_on_edit"] = 24 - len(m.pending)
        self.capture(m, "05-manual")
        self.click(m.track_button)
        self.wait(lambda: m.track_button.text() == "끝까지 추적")
        for i in (299, 300):
            self.text(m.frame_no, i + 1)
            b, score, method = m.pending[i]
            self.record("revised", frame=i + 1, box=asdict(b), score=score,
                        error=dist(centroid(m.view._rgb), b.center))
        self.click(m.use_all)
        check(not m.pending and sorted(m.observed) == list(SPAN), m.message.text())
        self.methods = {str(i): "manual" if i in (START, 298) else "suggested_color" for i in SPAN}
        check({str(k): v for k, v in m.methods.items()} == self.methods, "수정 출처 불일치")
        self.result["methods"] = self.methods

    def edit(self, d):
        check(d.motion is None and not d.queue, "초안 또는 큐가 비어 있지 않습니다.")
        self.tab(d.tabs, "물체")
        self.modal(MotionEditor, lambda: self.click(d.motion_btn), self.motion)
        self.wait(lambda: not d.refresh_timer.isActive())
        check(d.motion is not None and d.motion.tempo == "2", d.motion_note.text())
        self.text(d.name, "Right-2x")
        self.preview_all(d)
        self.click(d.add)
        check(len(d.queue) == 1, "단건 추가 실패")
        self.text(d.name, "Throw")
        self.modal(SeriesDialog, lambda: self.click(d.series_btn), self.series)
        check(len(d.queue) == 7, f"예상 목록 7개 / 현재 {len(d.queue)}개")
        self.entries = [(name, json.loads(json.dumps(recipe.to_dict()))) for name, recipe in d.queue]
        self.result["queue"] = [name for name, _ in self.entries]
        self.click(d.save)
        self.capture(d, "16-queue")
        self.key(d, Qt.Key_Escape)

    def protect(self, m):
        self.click(m.protect)
        v = m.view
        scale = min(v.width() / W, v.height() / H)
        x, y = (v.width() - W * scale) / 2, (v.height() - H * scale) / 2
        a = QPoint(ceil(x), ceil(y + GUARD * scale))
        b = QPoint(ceil(x + W * scale) - 1, ceil(y + H * scale) - 1)
        self.record("drag", start=a.toTuple(), end=b.toTuple())
        QTest.mousePress(v, Qt.LeftButton, pos=a)
        QTest.mouseMove(v, (a + b) / 2)
        QTest.mouseRelease(v, Qt.LeftButton, pos=b)
        check(m.occluder == (0, GUARD, W, H - GUARD), m.protected.text())
        self.result["protected"] = m.occluder

    def images(self, m, mode):
        self.click(m.views[mode])
        self.click(m.rail, QPoint(49, 15))
        frames = {}
        for i in SPAN:
            if i != START:
                self.key(m.rail, Qt.Key_Right)
            check(m.i == i and m.view._rgb is not None, m.message.text())
            frames[i] = m.view._rgb
        return frames

    def mask(self, m):
        self.tab(m.tabs, "분리·복원")
        self.text(m.frame_no, 293)
        self.choose(m.shape, "rect")
        self.choose(m.shape, "ellipse")
        self.text(m.feather, 1.25)
        self.protect(m)
        self.capture(m, "06-guard")
        self.choose(m.plate_asset, self.source)
        self.text(m.plate_frame, PLATE + 1)
        self.click(m.plate_view)
        check("310번째" in m.readout.text(), m.readout.text())
        self.capture(m, "07-plate")
        self.click(m.views["remove"])
        plate = m.view._rgb
        self.choose(m.plate_asset, None)
        local = m.view._rgb
        self.click(m.views["restore"])
        self.capture(m, "08-restore")
        self.result["plate_difference_pixels"] = int(np.any(local != plate, axis=2).sum())
        check(self.result["plate_difference_pixels"] > 0, "배경 복원 방식이 반영되지 않았습니다.")
        self.erased = self.images(m, "remove")

    def path(self, m):
        self.tab(m.tabs, "목표 경로")
        self.choose(m.preset, "right")
        self.click(m.generate)
        check(sorted(m.target) == [START, START + 13, STOP - 1], m.message.text())
        self.capture(m, "09-default")
        self.click(m.check_button)
        self.result["default_check"] = m.message.text()
        check("보이지 않을 수" in m.message.text(), "전 구간 가림 경고 누락")
        self.capture(m, "10-warning")
        samples = self.images(m, "move")
        hidden = sum(np.array_equal(samples[i], self.erased[i]) for i in SPAN)
        self.result["default_hidden"] = hidden
        check(hidden == len(SPAN), "중앙 경로의 가림 조건 확인 필요")
        self.capture(m, "10-occluded")
        self.click(m.views["original"])
        for row, (i, y) in enumerate(zip((START, START + 13, STOP - 1), (49, 67, 82), strict=True)):
            self.click(m.key_list.viewport(), m.key_list.visualItemRect(m.key_list.item(row, 0)).center())
            check(m.i == i, "목표 키 선택 실패")
            self.text(m.fields[1], y)
            check(m.target[i].y == y, f"목표 키 적용 실패 {i}")
        self.text(m.tempo, "2")
        self.text(m.frame_no, START + 7)
        self.capture(m, "11-adjust")
        t0 = perf_counter_ns()
        self.click(m.check_button)
        self.result["clip_check_ms"] = (perf_counter_ns() - t0) / 1e6
        check("26장 렌더링 성공" in m.message.text(), m.message.text())
        self.capture(m, "12-checked")
        self.result["targets"] = {str(i): asdict(b) for i, b in m.target.items()}
        self.click(m.apply_button)

    def motion(self, m):
        self.track(m)
        self.mask(m)
        self.path(m)

    def preview_all(self, d):
        self.key(d.slider, Qt.Key_Home)
        for k, i in enumerate(SPAN):
            if k:
                self.key(d.slider, Qt.Key_Right)
            check(d.slider.value() == k and d.a._rgb is not None and d.b._rgb is not None, d.warning.text())
            self.original[i] = d.a._rgb
            self.preview[i] = d.b._rgb
            self.record("preview", source=i, image=sha256(d.b._rgb).hexdigest())
            if k == 6:
                self.capture(d, "13-preview")
            check(np.array_equal(self.original[i][GUARD:], self.preview[i][GUARD:]), "보호 영역 누출")
            check(np.array_equal(self.preview[i], self.erased[i]) == (k >= len(SPAN) // 2),
                  f"물체 배속 불일치 {i}")

    def series(self, dialog):
        self.text(dialog.tempos, "1")
        for item in ("miss_right", "restore", "remove"):
            box = dialog.paths[item]
            self.click(box, QPoint(8, box.height() // 2))
            check(box.isChecked(), item)
        self.guard_test = True
        self.click(dialog.confirm)
        self.guard_test = False
        check(dialog.isVisible() and "series_block" in self.result and len(dialog.editor.queue) == 1,
              "전 구간 가림 차단 또는 목록 보존 실패")
        self.text(dialog.centre_y, 25)
        self.capture(dialog, "15-series")
        t0 = perf_counter_ns()
        self.click(dialog.confirm)
        self.result["series_preflight_ms"] = (perf_counter_ns() - t0) / 1e6

    def batch(self, d):
        check(d.table.rowCount() == 7 and d.name.text() == "Throw", "초안·목록 재열기 실패")
        check(d.motion is not None and len(d.motion.observed) == 26, "원본 키 누락")
        check(all(name == expected and json.loads(json.dumps(recipe.to_dict())) == entry
                  for (name, recipe), (expected, entry) in zip(d.queue, self.entries, strict=True)),
              "재열기 후 생성 목록이 달라졌습니다.")
        self.tab(d.tabs, "물체")
        self.capture(d, "17-reopened")
        t0 = perf_counter_ns()
        self.click(d.batch)
        self.result["render_ms"] = (perf_counter_ns() - t0) / 1e6
        check(len(d.created) == len(self.entries) and not d.queue, "생성 또는 큐 정리 실패")
        self.created = d.created.copy()

    def reopen(self, asset):
        path = self.window.project.root
        self.window.close()
        check(not self.window.viewer.worker.isRunning(), "프레임 작업 스레드 종료 실패")
        self.window = Studio()
        self.window.show()
        QTest.qWait(70)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(path)):
            self.click(self.window.welcome.open_button)
        self.ready(START if asset == self.source else 0)
        check(self.window.viewer.asset == asset, "영상 선택 복원 실패")
        if asset == self.source:
            v = self.window.viewer
            check((v.start, v.stop) == (START, STOP) and v.selected, "구간 복원 실패")

    def verify_outputs(self):
        p, v = self.window.project, self.window.viewer
        self.result["source_copy"] = file_hash(p.path(self.source))
        check(self.result["source_copy"] == DIGEST and len(p.assets()) == 8, "관리 사본 불일치")
        check(not p.rows("SELECT 1 FROM annotations LIMIT 1"), "예상하지 않은 주석")
        check(not p.work(self.source, "batch")["items"], "생성 목록 잔류")
        self.result["outputs"] = []
        reel = v.left_list
        for n, (asset, (name, edit)) in enumerate(zip(self.created, self.entries, strict=True)):
            item = reel.item(n + 1)
            bar = reel.verticalScrollBar()
            target = reel.visualItemRect(item).center()
            if not reel.viewport().rect().contains(target):
                self.click(bar, QPoint(bar.width() // 2, 24 if target.y() < 0 else bar.height() - 24))
            self.click(reel.viewport(), reel.visualItemRect(item).center())
            self.ready(0)
            info = p.asset(asset)
            recipe = json.loads(info["recipe"])
            check(v.asset == asset and info["name"] == name and info["kind"] == "composite", name)
            check(file_hash(p.path(asset)) == info["sha256"] and recipe["edit"] == edit, name)
            check(recipe["parents"] == {"source": DIGEST} and recipe["physical_truth"] == "invalid",
                  "합성본 계보·물리 판정 오류")
            t, motion, mapping = v.index.timeline, edit["motion"], p.mapping(asset)
            check(t.times == tuple(Fraction(k, 30) for k in range(26)) and t.end == Fraction(26, 30),
                  f"시각표 불일치 {name}")
            check(motion["methods"] == self.methods and motion["occluder"] == list(self.result["protected"])
                  and motion["plate"] is None, "물체 설정 복원 실패")
            frames, errors = [], []
            track = motion["target"] if motion["mode"] == "move" else motion["observed"]
            knots = sorted(int(j) for j in track)
            for k, i in enumerate(SPAN):
                if k:
                    self.shortcut(Qt.Key_Right)
                    self.ready(k)
                rgb = v.rgb
                donor = START + (2 if n == 0 else 1) * k
                if n == 6 or donor >= STOP:
                    donor = None
                check(mapping[k] == [i, donor], f"원본·물체 대응 불일치 {k}")
                check(np.array_equal(rgb[GUARD:], self.original[i][GUARD:]), "보호 픽셀 불일치")
                if n == 0:
                    check(np.array_equal(rgb, self.preview[i]), "미리보기와 출력 화소 불일치")
                if k == 6:
                    self.capture(self.window, f"19-{n}-decoded")
                changed = np.any(rgb != self.erased[i], axis=2)
                bright = yellow(rgb) & changed[:GUARD]
                row = dict(ordinal=k, source=i, donor=donor, changed=int(changed.sum()),
                           bright=int(bright.sum()), rgb=sha256(rgb).hexdigest())
                if donor is not None and row["changed"]:
                    # This one source has uniform 1/30 s steps. Derive the expected
                    # box from the recorded keys independently of the app renderer.
                    x, y, w, h = (np.interp(donor, knots, [track[str(j)][field] for j in knots])
                                  for field in ("x", "y", "w", "h"))
                    r, c = np.nonzero(changed)
                    inside = (x <= c + .5) & (c + .5 < x + w) & (y <= r + .5) & (r + .5 < y + h)
                    check(inside.all(), f"목표 밖 변화 {name} {k}")
                    check(row["bright"] > 0, f"노란 부분 없음 {name} {k}")
                    by, bx = np.nonzero(bright)
                    row["yellow_center"] = [float(bx.mean() + .5), float(by.mean() + .5)]
                    if 0 <= x and x + w <= W and 0 <= y and y + h <= GUARD:
                        row["error"] = dist(row["yellow_center"], (x + .5 * w, y + .5 * h))
                        errors.append(row["error"])
                frames.append(row)
            visible = sum(f["changed"] > 0 for f in frames)
            check(visible == (13, 26, 26, 26, 25, 26, 0)[n], f"{name} 변화 장수 {visible}")
            self.result["outputs"].append(dict(name=name, id=asset, sha256=info["sha256"], visible=visible,
                                               complete=len(errors), error=stats(errors) if errors else None,
                                               physical_truth=recipe["physical_truth"], frames=frames))
        self.result["guard_pixels"] = len(self.created) * len(SPAN) * W * (H - GUARD)
        self.result["total_frames"] = len(self.created) * len(SPAN)

    def execute(self):
        self.watch.start()
        sys.excepthook = lambda typ, exc, tb: self.errors.append("".join(traceback.format_exception(typ, exc, tb)))
        try:
            self.window = Studio()
            self.window.show()
            QTest.qWait(80)
            self.setup()
            self.modal(Editor, lambda: self.shortcut(Qt.Key_E), self.edit)
            self.reopen(self.source)
            self.modal(Editor, lambda: self.shortcut(Qt.Key_E), self.batch)
            self.ready(0)
            self.reopen(self.created[-1])
            self.capture(self.window, "18-published")
            self.verify_outputs()
        finally:
            if self.window:
                self.window.close()
            self.app.processEvents()
            self.watch.stop()
            sys.excepthook = sys.__excepthook__
        check(not self.errors and not self.window.viewer.worker.isRunning(), str(self.errors))
        self.record("closed")


def main():
    run = ROOT / "artifacts/qa/tracking-ui" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    run.mkdir(parents=True)
    print(run.relative_to(ROOT), flush=True)
    files = sources()
    with ZipFile(run / "source.zip", "x", ZIP_DEFLATED) as z:
        for path, data in files.items():
            z.writestr(path, data)
    result = dict(run=run.name, source=SOURCE.name, input_before=file_hash(SOURCE), passed=False,
                  source_sha256=snapshot(files), commit=git("rev-parse", "HEAD"),
                  cpu=next(s.split(":", 1)[1].strip() for s in Path("/proc/cpuinfo").read_text().splitlines()
                           if s.startswith("model name")),
                  git=git("--no-optional-locks", "status", "--short", "--branch", "-uall"),
                  platform=platform.platform(), python=platform.python_version(), av=av.__version__,
                  qt=PySide6.__version__, opencv=cv2.__version__, numpy=np.__version__,
                  command="QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/python -B scripts/check_tracking_ui.py")
    try:
        check(result["input_before"] == DIGEST, "원본 SHA-256 불일치")
        with (run / "events.jsonl").open("x") as log, (run / "qt.log").open("x") as qt:
            old = qInstallMessageHandler(lambda level, _, msg: print(level.name, msg, file=qt, flush=True))
            try:
                app = virtual_display(run)
                exercise = Exercise(app, run, result, log)
                exercise.execute()
            finally:
                qInstallMessageHandler(old)
        result["passed"] = True
    except BaseException:
        result["error"] = traceback.format_exc()
        raise
    finally:
        result["input_after"] = file_hash(SOURCE) if SOURCE.is_file() else None
        result["passed"] &= result["input_after"] == DIGEST
        now = snapshot(sources())
        result["changed"] = [k for k in files.keys() | now.keys() if result["source_sha256"].get(k) != now.get(k)]
        result["passed"] &= not result["changed"]
        save(run / "run.json", result)
    check(result["input_after"] == DIGEST, "검사 후 원본 지문 불일치")
    check(result["passed"], f"검사 도중 변경된 코드 {result['changed']}")
    print("실사 화면 확인 완료", run.relative_to(ROOT))


if __name__ == "__main__":
    main()
