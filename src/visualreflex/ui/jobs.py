"""Keep decoding and long disk operations off the GUI thread."""
from __future__ import annotations

import time
from threading import Condition

from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtWidgets import QDialog, QMessageBox, QProgressBar, QVBoxLayout

from ..media import Cancelled, Reader
from .theme import button, label, pad


def error(parent, message):
    box = QMessageBox(QMessageBox.Icon.Warning, "VisualReflex Studio", "", parent=parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(str(message) or "작업을 마칠 수 없습니다.")
    box.exec()


class Task(QThread):
    changed = Signal(str, object, object)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.result = self.failure = None
        self.last = 0
        self.phase = ""

    def update(self, phase, i, n):
        if self.isInterruptionRequested():
            raise Cancelled()
        t = time.monotonic()
        if phase != self.phase or t - self.last > .05:
            self.changed.emit(phase, i, n)
            self.last, self.phase = t, phase

    def run(self):
        try:
            self.result = self.operation(self.update)
        except Exception as exc:
            self.failure = exc


class Job(QDialog):
    """The dialog remains alive until the worker has stopped, including on Esc."""

    def __init__(self, parent, name, operation):
        super().__init__(parent)
        self.setWindowTitle(name)
        self.setMinimumWidth(420)
        self.phase = label(name, "section")
        self.phase.setFixedWidth(404)
        self.count = label("", "number")
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.cancel = button("취소", self.reject)
        layout = pad(QVBoxLayout(self), 24, 14)
        for w in (self.phase, self.bar, self.count, self.cancel):
            layout.addWidget(w)
        self.worker = Task(operation, self)
        self.worker.changed.connect(self.update_bar)
        self.worker.finished.connect(self.accept)

    @Slot(str, object, object)
    def update_bar(self, phase, i, n):
        self.phase.setToolTip(phase)
        self.phase.setAccessibleName(phase)
        text = " ".join(phase.splitlines())
        self.phase.setText(self.phase.fontMetrics().elidedText(text, Qt.ElideMiddle, self.phase.width()))
        self.bar.setRange(0, 1000 if 0 < n and i <= n else 0)
        self.bar.setValue(round(1000 * i / n) if n and i <= n else 0)
        self.count.setText(f"{i:,} / {n:,}" if n else f"{i:,}")

    def reject(self):
        if self.worker.isRunning():
            self.worker.requestInterruption()
            self.cancel.setText("취소 중…")
            self.cancel.setEnabled(False)
        else:
            super().reject()


def run_job(parent, name, operation):
    dialog = Job(parent, name, operation)
    dialog.worker.start()
    dialog.exec()
    dialog.worker.wait()
    result, failure = dialog.worker.result, dialog.worker.failure
    dialog.deleteLater()
    if isinstance(failure, Cancelled):
        return None
    if failure:
        error(parent, failure)
        return None
    return result


class FrameWorker(QThread):
    """Coalesce fast scrubbing. Only the latest outstanding request is kept."""
    ready = Signal(int, int, object)
    failed = Signal(int, str)

    def __init__(self, parent):
        super().__init__(parent)
        self.condition = Condition()
        self.pending = None
        self.stopping = False
        if parent is not None:
            # A hidden dialog can be deleted by its owner without done().
            parent.destroyed.connect(self.stop)

    def request(self, token, path, index, ordinal):
        with self.condition:
            self.pending = token, path, index, ordinal
            self.condition.notify()

    @Slot()
    def stop(self):
        with self.condition:
            self.stopping = True
            self.condition.notify()
        self.wait()

    def superseded(self):
        with self.condition:
            return self.stopping or self.pending is not None

    def run(self):
        reader = None
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.stopping or self.pending is not None)
                    if self.stopping:
                        break
                    token, path, index, i = self.pending
                    self.pending = None
                try:
                    if reader is not None and reader.index is not index:
                        reader.close()
                        reader = None
                    if index is None:
                        continue
                    if reader is None:
                        reader = Reader(path, index, interrupted=self.superseded)
                    self.ready.emit(token, i, reader.frame(i))
                except Cancelled:
                    # The newer request (or shutdown) owns the next signal.
                    continue
                except Exception as exc:
                    self.failed.emit(token, str(exc))
        finally:
            if reader is not None:
                reader.close()
