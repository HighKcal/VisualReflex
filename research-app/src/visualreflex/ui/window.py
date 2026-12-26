"""Desktop integration. Processing and the project store have no Qt imports."""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog, QInputDialog, QLabel, QMainWindow, QMenu, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)

from ..media import video_tracks
from ..project import Project, writer_lock
from ..render import reproduce
from .jobs import error, run_job
from .library import Welcome, remember
from .theme import ACCENT, button, fit_window, icon, label, pad, row
from .viewer import Viewer

VIDEO_FILTER = ("영상 파일 (*.mp4 *.MP4 *.mov *.MOV *.mkv *.webm *.avi *.m4v *.mts *.m2ts "
                "*.ogv *.mpg *.mpeg *.ts *.3gp *.mxf *.wmv *.flv);;모든 파일 (*)")


class _ClipTitle(QLabel):
    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setProperty("role", "section")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def title(self, text):
        self.setToolTip(text)
        self.setText(self.fontMetrics().elidedText(text, Qt.ElideMiddle, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.title(self.toolTip())


class Studio(QMainWindow):
    def __init__(self):
        super().__init__()
        self.project = None
        self._session = ExitStack()
        self.setWindowTitle("VisualReflex Studio")
        self.setAcceptDrops(True)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.welcome = Welcome()
        self.welcome.new.connect(self.new_project)
        self.welcome.demo.connect(self.make_demo)
        self.welcome.load.connect(self.choose_project)
        self.welcome.restore.connect(self.restore)
        self.welcome.guide.connect(self.help)
        self.guide = None
        self.welcome.recent.connect(self.open_project)
        self.stack.addWidget(self.welcome)
        self.viewer = Viewer()
        self.viewer.importRequested.connect(self.import_files)
        self.viewer.loaded.connect(self._update)
        self.viewer.seekingChanged.connect(self._frame_actions)
        self.viewer.inspectRequested.connect(self.inspect)
        self.viewer.status.connect(self.message)
        self.workspace = QWidget()
        body = pad(QVBoxLayout(self.workspace), 0, 0)
        self._header()
        body.addWidget(self.header)
        body.addWidget(self.viewer, 1)
        self.stack.addWidget(self.workspace)
        self.setMinimumSize(752, 480)
        fit_window(self, 1440, 900)
        self._shortcuts()
        self._update()

    def _header(self):
        logo = label()
        logo.setPixmap(icon("brand", ACCENT, 30).pixmap(30, 30))
        self.name = label("VisualReflex Studio", "section")
        self.project_button = button("프로젝트", graphic="folder", flat=True, name="projectMenu")
        self.project_button.setMaximumWidth(190)
        menu = QMenu(self.project_button)
        menu.addAction("새 프로젝트    Ctrl+N", self.new_project)
        menu.addAction("프로젝트 열기    Ctrl+O", self.choose_project)
        menu.addAction("모의 예제 만들기", self.make_demo)
        menu.addAction("프로젝트 전체 백업…", self.backup)
        menu.addAction("독립 판독과 조정…    Shift+A", self.study)
        menu.addAction("로컬 보관본에서 복원", self.restore)
        menu.addSeparator()
        menu.addAction("영상 스트림 선택해 가져오기…", self.choose_stream)
        menu.addAction("프로젝트 이름 변경", self.rename_project)
        menu.addAction("시작 화면으로", self.home)
        self.project_button.setMenu(menu)
        self.clip = _ClipTitle()
        self.import_btn = button("가져오기", self.import_files, graphic="plus",
                                 tip="로컬 동영상 가져오기  Ctrl+I", name="importVideo")
        self.compare_btn = button("비교", self.compare, graphic="compare", flat=True,
                                  tip="두 영상 비교와 동기화  C", name="compare")
        self.edit_btn = button("편집", self.edit, graphic="edit", flat=True,
                               tip="구간 편집과 일괄 생성  E   ·   만든 조건 다시 편집  Shift+E", name="edit")
        self.label_btn = button("라벨", self.annotate, graphic="label", flat=True, tip="사건과 검수  A", name="annotate")
        self.dataset_btn = button("데이터셋", self.datasets, graphic="data", flat=True,
                                  tip="목록·통계·분할·판본  B", name="datasets")
        self.inspect_btn = button("", self.inspect, graphic="info", flat=True, tip="영상 정보와 정리  D")
        self.export_btn = button("", graphic="export", flat=True, tip="추출과 재현")
        export = QMenu(self.export_btn)
        export.addAction("현재 프레임 PNG    Ctrl+E", lambda: self.viewer.export_frames(True))
        export.addAction("선택 구간 전체 PNG", lambda: self.viewer.export_frames(False))
        export.addAction("동영상 파일 복사", self.export_movie)
        self.variant = export.addAction("만든 조건 다시 편집…    Shift+E", lambda: self.edit(variant=True))
        self.replay = export.addAction("저장된 조건으로 재생성", self.repeat_edit)
        export.addSeparator()
        export.addAction("추출 PNG와 현재 영상 대조…", self.viewer.check_frames)
        self.export_btn.setMenu(export)
        self.focus_btn = button("", self.focus_view, graphic="focus", tip="집중 보기  V", flat=True)
        self._condense = {b: b.text() for b in
                          (self.import_btn, self.compare_btn, self.edit_btn, self.label_btn, self.dataset_btn)}
        self.header = row(
            logo, self.name, 6, self.project_button, label("›", "muted"), self.clip,
            self.import_btn, self.compare_btn, self.edit_btn, self.label_btn, self.dataset_btn,
            self.viewer.zoom, self.inspect_btn, self.export_btn, self.focus_btn,
            button("?", self.help, tip="사용법과 단축키  F1", flat=True),
            name="header", margin=(16, 9, 10, 9), spacing=4,
        )
        self.header.layout().setStretch(5, 1)

    def _shortcuts(self):
        v = self.viewer
        for key, f in {
            "Ctrl+N": self.new_project, "Ctrl+O": self.choose_project, "?": self.help, "F1": self.help,
        }.items():
            QShortcut(QKeySequence(key), self, activated=f)
        for key, f in {
            "Ctrl+I": self.import_files, "/": v.toggle_search, "V": self.focus_view,
            "[": lambda: v.next_mark(-1), "]": lambda: v.next_mark(1),
            "G": v.jump, "T": v.jump_time, "F": lambda: v.view.set_zoom(0),
            "I": v.set_in, "O": v.set_out, "S": v.mark_dialog, "L": v.loop.click,
            "Z": v.detail.click, "Space": v.toggle_playback, "Left": lambda: v.step(-1),
            "Right": lambda: v.step(1), "Shift+Left": lambda: v.step(-10),
            "Shift+Right": lambda: v.step(10), "Home": lambda: v.seek(0),
            "End": lambda: v.seek(len(v.index.timeline) - 1) if v.index else None,
            "Ctrl+E": lambda: v.export_frames(True), "D": self.inspect, "C": self.compare,
            "E": self.edit, "Shift+E": self.variant.trigger, "Shift+D": self.capture,
            "A": self.annotate, "Shift+A": self.study, "B": self.datasets,
        }.items():
            shortcut = QShortcut(QKeySequence(key), self.workspace, activated=f)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

    def message(self, text):
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        bar.show()
        bar.showMessage(text, 6500)
        if not hasattr(self, "_bar_connected"):
            bar.messageChanged.connect(lambda text: bar.setVisible(bool(text)))
            self._bar_connected = True

    def _frame_actions(self):
        v = self.viewer
        active = v.rgb is not None and not v.seeking
        self.inspect_btn.setEnabled(bool(v.asset) and not v.seeking)
        self.edit_btn.setEnabled(active)
        self.export_btn.setEnabled(active)
        self.label_btn.setEnabled(active)
        self.compare_btn.setEnabled(active and v.left_list.count() > 1)
        v.zoom.setEnabled(active)

    def _update(self):
        self._frame_actions()
        v = self.viewer
        info = self.project.asset(v.asset) if self.project and v.asset else None
        self.replay.setEnabled(bool(info and info["recipe"]))
        self.variant.setEnabled(self.replay.isEnabled())
        self.clip.title(info["name"] if info else "")
        if self.project:
            name = self.project.name
            self._project_title()
            self.project_button.setToolTip(f"{name}\n{self.project.root}")
            if self.stack.currentWidget() is self.workspace:
                self.setWindowTitle(f"{name}   ·   VisualReflex Studio")

    def _project_title(self):
        if self.project:
            b = self.project_button
            title = b.fontMetrics().elidedText(self.project.name, Qt.ElideMiddle, b.maximumWidth() - 62)
            b.setText(title.replace("&", "&&"))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.name.setVisible(self.width() >= 1220)
        compact = self.width() < 970
        for b, title in self._condense.items():
            b.setText("" if compact and (b != self.import_btn or self.width() < 870) else title)
        self.project_button.setMaximumWidth(135 if compact else 190)
        self._project_title()
        self.viewer.set_compact(compact)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            v = self.viewer
            if v.search.isVisible():
                v.search.clear()
                v.search.hide()
            else:
                v.left.show()
                v.right.show()
            v.setFocus()
            return
        super().keyPressEvent(event)

    def focus_view(self):
        show = self.viewer.left.isHidden()
        self.viewer.left.setVisible(show)
        self.viewer.right.setVisible(show)

    def home(self):
        try:
            self.viewer.select(None)  # Save the last view before releasing the writer.
        except Exception as exc:
            error(self, exc)
            return
        self.viewer.project = self.project = None
        self._session.close()
        self.stack.setCurrentWidget(self.welcome)
        self.welcome.refresh()
        self.setWindowTitle("VisualReflex Studio")

    def new_project(self):
        self.viewer.pause()
        name, ok = QInputDialog.getText(self, "새 프로젝트", "프로젝트 이름")
        if not ok:
            return
        name = name.strip()
        if not name or name in {".", ".."} or "/" in name:
            error(self, "슬래시가 없는 프로젝트 이름을 입력하세요.")
            return
        folder = QFileDialog.getExistingDirectory(self, "프로젝트를 만들 상위 폴더 선택", str(Path.home()))
        if folder:
            try:
                self.set_project(Project.create(Path(folder) / (name + ".vrstudio"), name))
            except Exception as exc:
                error(self, exc)

    def rename_project(self):
        self.viewer.pause()
        name, ok = QInputDialog.getText(self, "프로젝트 이름 변경", "표시할 이름", text=self.project.name)
        if ok:
            try:
                self.project.rename(name)
                remember(self.project)
                self._update()
            except Exception as exc:
                error(self, exc)

    def make_demo(self):
        from ..demo import create_demo
        from .datasets import project_target
        self.viewer.pause()
        target = project_target(self, "모의 예제 · 새 프로젝트", "VisualReflex-모의-예제")
        if target:
            project = run_job(self, "모의 영상과 검수 예제 만들기", lambda p: create_demo(target, p))
            if project:
                self.set_project(project)
                self.message("모의 예제입니다. E로 편집, A로 라벨 검수, B로 분할과 판본을 확인하세요.")

    def choose_project(self):
        self.viewer.pause()
        path = QFileDialog.getExistingDirectory(self, "VisualReflex 프로젝트 폴더 열기")
        if path:
            self.open_project(path)

    def open_project(self, path):
        try:
            self.set_project(Path(path))
        except Exception as exc:
            error(self, exc)

    def set_project(self, project: Project | Path):
        # Acquire before opening an existing project, including any DB migration.
        # A failed open must leave the previous project's session intact.
        root = project.root if isinstance(project, Project) else project.expanduser().resolve()
        switching = self.project is None or self.project.root != root
        with ExitStack() as pending:
            if switching:
                pending.enter_context(writer_lock(root))
            if not isinstance(project, Project):
                project = Project(root)
            previous = self.project
            self.project = project
            try:
                self.viewer.set_project(project)
            finally:
                if self.viewer.project is project and switching:
                    self._session.close()
                    self._session = pending.pop_all()
                elif self.viewer.project is not project:
                    self.project = previous
            self.stack.setCurrentWidget(self.workspace)
            self._update()
            remember(project)
            self.viewer.setFocus()

    def choose_stream(self):
        self.viewer.pause()
        path, _ = QFileDialog.getOpenFileName(self, "영상 스트림을 고를 파일", "", VIDEO_FILTER)
        if not path:
            return
        tracks = run_job(self, "영상 스트림 확인", lambda p: video_tracks(Path(path)))
        if tracks:
            text, ok = QInputDialog.getItem(
                self, "영상 스트림 선택", "한 번에 한 스트림을 등록합니다. 같은 파일의 모든 스트림은 함께 분할됩니다.",
                list(tracks), 0, False)
            if ok:
                self.import_files(paths=[path], stream=tracks[text])

    def import_files(self, checked=False, *, paths=None, stream=None):
        self.viewer.pause()
        if paths is None:
            paths, _ = QFileDialog.getOpenFileNames(self, "촬영 영상 가져오기", "", VIDEO_FILTER)
        if not paths:
            return
        imported, failures = [], []
        existing = {x["id"] for x in self.project.assets(archived=True)}

        def load(progress):
            from ..media import Cancelled
            for i, path in enumerate(paths):
                try:
                    def tick(phase, n, total):
                        progress(f"{i + 1}/{len(paths)}  ·  {Path(path).name}  ·  {phase}", n, total)
                    imported.append(self.project.import_video(Path(path), tick, stream=stream))
                except Cancelled:
                    raise
                except Exception as exc:
                    failures.append(f"{Path(path).name}  ·  {exc}")
        run_job(self, "영상 가져오기", load)
        self.viewer.search.clear()
        self.viewer.refresh()
        if imported:
            self.viewer.select(imported[0])
            added = len(set(imported) - existing)
            note = f"영상 {added}개 추가  ·  기존 파일과 일치 {len(imported) - added}개"
            if stream is None and self.viewer.index and len(self.viewer.index.meta["video_streams"]) > 1:
                note += "  ·  다른 시점은 프로젝트 메뉴의 ‘영상 스트림 선택해 가져오기’를 쓰세요."
            self.message(note)
        if failures:
            error(self, "\n".join(failures))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and all(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if len(files) == 1 and files[0].is_dir():
            self.open_project(files[0])
        elif files:
            if self.stack.currentWidget() == self.welcome:
                self.new_project()
            if self.stack.currentWidget() == self.workspace:
                self.import_files(paths=files)
        event.acceptProposedAction()

    def compare(self):
        if self.compare_btn.isEnabled() and self.viewer.require_frame():
            from .compare import CompareDialog
            self.viewer.pause()
            try:
                dialog = CompareDialog(self.project, self.viewer.asset, self.viewer.position, self)
                dialog.exec()
                dialog.deleteLater()
            except Exception as exc:
                error(self, exc)

    def inspect(self):
        v = self.viewer
        if not v.asset or v.waiting:
            return
        v.pause()
        try:
            from .inspector import Inspector
            dialog = Inspector(self.project, v.asset, v.position, v.rgb, self)
            if dialog.exec():
                if self.project.asset(v.asset)["archived"]:
                    v.refresh()
                    v.select(v.left_list.item(0).data(Qt.UserRole) if v.left_list.count() else None)
                else:
                    v.refresh()
                    self._update()
                    if dialog.jump_to is not None:
                        v.seek(dialog.jump_to)
            dialog.deleteLater()
        except Exception as exc:
            error(self, exc)

    def capture(self):
        v = self.viewer
        if v.asset and v.require_frame():
            from .capture import CaptureDialog
            v.pause()
            try:
                dialog = CaptureDialog(self.project, v.asset, v.position, self)
                dialog.exec()
                dialog.deleteLater()
            except Exception as exc:
                error(self, exc)

    def edit(self, *, variant=False):
        v = self.viewer
        if v.require_frame():
            from .editor import Editor
            v.pause()
            try:
                if variant:
                    dialog = Editor.from_derivative(self.project, v.asset, v.position, self)
                else:
                    dialog = Editor(self.project, v.asset, v.start, v.stop, v.position, self)
                dialog.exec()
                if dialog.created:
                    v.refresh()
                    v.select(dialog.created[-1])
                dialog.deleteLater()
            except Exception as exc:
                error(self, exc)

    def repeat_edit(self):
        v = self.viewer
        v.pause()
        asset = run_job(self, "조건 재현", lambda p: reproduce(self.project, v.asset, p))
        if asset:
            match = self.project.asset(asset)["sha256"] == self.project.asset(v.asset)["sha256"]
            v.refresh()
            v.select(asset)
            self.message("다시 생성한 영상이 바이트까지 일치합니다." if match else
                         "파일 지문이 다릅니다. 재현 환경 및 비교 화면을 확인하세요.")

    def export_movie(self):
        v = self.viewer
        v.pause()
        info = self.project.asset(v.asset)
        name = info["name"]
        if not name.lower().endswith(info["suffix"]):
            name += info["suffix"]
        path, _ = QFileDialog.getSaveFileName(self, "동영상 파일 복사", str(Path.home() / Path(name).name))
        if not path:
            return

        project, asset = self.project, v.asset
        if run_job(self, "동영상 복사", lambda progress: project.export_movie(asset, Path(path), progress)):
            self.message(f"동영상 복사 완료  ·  {path}")

    def annotate(self, checked=False, *, annotation=None):
        v = self.viewer
        if not v.require_frame():
            return
        from .annotation import AnnotationDialog
        v.pause()
        try:
            dialog = AnnotationDialog(self.project, v.asset, v.start, v.stop, v.position,
                                      self, annotation=annotation)
            dialog.exec()
            dialog.deleteLater()
            self._update()
        except Exception as exc:
            error(self, exc)

    def study(self):
        from .study import StudyDialog
        self.viewer.pause()
        # Hide the title, clip thumbnails, names and markers behind the dialog.
        background = QWidget()
        self.stack.addWidget(background)
        self.stack.setCurrentWidget(background)
        self.statusBar().clearMessage()
        self.setWindowTitle("독립 판독 · VisualReflex Studio")
        try:
            dialog = StudyDialog(self.project, parent=self)
            dialog.exec()
            dialog.deleteLater()
        except Exception as exc:
            error(self, exc)
        finally:
            self.stack.setCurrentWidget(self.workspace)
            self.stack.removeWidget(background)
            background.deleteLater()
            self._update()

    def backup(self):
        from ..backup import backup
        self.viewer.pause()
        path, _ = QFileDialog.getSaveFileName(self, "비공개 전체 백업 · 초안과 모든 판본 포함 · 새 폴더 이름",
                                               f"{self.project.root.stem}.vrbackup")
        if path:
            project = self.project
            result = run_job(self, "원장·영상 백업과 검증", lambda tick: backup(project, Path(path), tick))
            if result:
                self.message(f"전체 백업 완료 · {path} · 비공개로 보관하세요.")

    def restore(self):
        from .datasets import restore_dialog
        self.viewer.pause()
        try:
            project = restore_dialog(self)
            if project:
                self.set_project(project)
                self.message("보관본의 영상·편집·라벨·분할을 검증하고 복원했습니다.")
        except Exception as exc:
            error(self, exc)

    def datasets(self):
        from .datasets import DatasetDialog
        v = self.viewer
        v.pause()
        try:
            v._remember()
            dialog = DatasetDialog(self.project, v.asset, self)
            dialog.exec()
            v.refresh()
            if dialog.jump:
                v.select(*dialog.jump)
            elif not v.asset or self.project.asset(v.asset)["archived"]:
                v.select(v.left_list.item(0).data(Qt.UserRole) if v.left_list.count() else None)
            dialog.deleteLater()
            self._update()
        except Exception as exc:
            error(self, exc)

    def help(self):
        from .guide import Guide
        self.viewer.pause()
        if self.guide is None:
            self.guide = Guide(self)
        self.guide.show()
        self.guide.activateWindow()

    def closeEvent(self, event):
        if self.guide:
            self.guide.close()
        self.viewer.shutdown()
        try:
            self.viewer._remember()
        except Exception as exc:
            error(self, exc)
        finally:
            self._session.close()
        event.accept()
