"""Serialize hardware operations and report background work to Qt."""

from threading import Event

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from .indi import Cancelled


class Operation(QThread):
    progress = pyqtSignal(str)
    frame_ready = pyqtSignal(object, str)
    result = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, task, parent):
        super().__init__(parent)
        self.task = task
        self.cancel = Event()

    def run(self):
        try:
            result = self.task(self.cancel, self.progress.emit, self.frame_ready.emit)
        except Cancelled as error:
            self.failed.emit(str(error))
        except Exception as error:
            self.failed.emit(str(error) or type(error).__name__)
        else:
            self.result.emit(result)


class Session(QObject):
    busy_changed = pyqtSignal(bool)
    progress = pyqtSignal(str)
    frame_ready = pyqtSignal(object, str)
    finished = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.operation = None

    def start(self, task, completed=None):
        if self.operation is not None:
            self.progress.emit("已有设备操作正在执行")
            return False
        operation = Operation(task, self)
        self.operation = operation
        operation.progress.connect(self.progress)
        operation.frame_ready.connect(self.frame_ready)
        operation.result.connect(self.completed)
        if completed is not None:
            operation.result.connect(completed)
        operation.failed.connect(self.finished)
        operation.finished.connect(self.clear)
        self.busy_changed.emit(True)
        operation.start()
        return True

    def completed(self, result):
        if isinstance(result, str):
            self.finished.emit(result)

    def clear(self):
        operation, self.operation = self.operation, None
        operation.deleteLater()
        self.busy_changed.emit(False)

    def stop(self):
        if self.operation is not None:
            self.operation.cancel.set()
            self.progress.emit("正在请求停止…")
