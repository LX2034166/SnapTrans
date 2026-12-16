"""QThread 生命周期追踪器，防止后台线程仍在运行时被 Python GC 析构导致 Qt 致命崩溃。"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Qt

from .logger import get_logger

_log = get_logger("worker")


class WorkerTracker(QObject):
    """持有运行中 QThread 的强引用，直到线程彻底退出后再安全释放。"""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._workers: set[QThread] = set()

    def track(self, worker: QThread) -> QThread:
        self._workers.add(worker)
        worker.finished.connect(
            lambda w=worker: self._on_finished(w),
            Qt.ConnectionType.QueuedConnection,
        )
        return worker

    def _on_finished(self, worker: QThread) -> None:
        # Qt 的 finished 信号可能在底层线程状态完全置位前发出，先短暂 wait 确保退出彻底
        if worker.isRunning():
            worker.wait(200)
        if not worker.isRunning():
            self._workers.discard(worker)
            worker.deleteLater()

    def wait_all(self, timeout_ms: int = 5000) -> None:
        for worker in list(self._workers):
            if worker.isRunning():
                if not worker.wait(timeout_ms):
                    _log.warning(
                        "后台线程 %s 在 %dms 内未结束",
                        type(worker).__name__,
                        timeout_ms,
                    )
            if not worker.isRunning():
                self._workers.discard(worker)
                worker.deleteLater()
