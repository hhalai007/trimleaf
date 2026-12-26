"""Small helpers shared by the windows."""
from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, pyqtSignal
from PyQt6.QtWidgets import QTableWidgetItem

def human_size(n: int | None) -> str:
    if n is None:
        return "unknown"
    for unit in ("B", "KB", "MB"):
        if n < 1000:  # as in Android's own settings
            return f"{n:.0f} {unit}"
        n /= 1000
    return f"{n:.1f} GB"


def human_date(t: datetime | None) -> str:
    return t.strftime("%d %b %Y") if t else "unknown"


class _Signals(QObject):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(object)


class Task(QRunnable):
    """Runs fn(emit_progress) off the UI thread; callbacks arrive on the UI thread."""
    _alive: set["Task"] = set()

    def __init__(self, fn, done=None, failed=None, progress=None):
        super().__init__()
        self.setAutoDelete(False)
        self.fn, self.signals = fn, _Signals()
        for signal, slot in ((self.signals.done, done), (self.signals.failed, failed),
                             (self.signals.progress, progress)):
            if slot:
                signal.connect(slot, Qt.ConnectionType.QueuedConnection)
        # Released last: dropping the signals earlier would lose callbacks still queued.
        for signal in (self.signals.done, self.signals.failed):
            signal.connect(lambda *_: Task._alive.discard(self), Qt.ConnectionType.QueuedConnection)

    def run(self):
        try:
            result = self.fn(self.signals.progress.emit)
        except Exception as e:  # noqa: BLE001 - shown to the user
            self.signals.failed.emit(str(e) or type(e).__name__)
        else:
            self.signals.done.emit(result)

    def start(self) -> "Task":
        Task._alive.add(self)
        QThreadPool.globalInstance().start(self)
        return self


class SortItem(QTableWidgetItem):
    """Table cell that sorts by a value rather than its text."""

    def __init__(self, text: str, value=None):
        super().__init__(text)
        self.value = text.lower() if value is None else value
        self.setFlags(self.flags() & ~Qt.ItemFlag.ItemIsEditable)

    def __lt__(self, other):
        try:
            return self.value < other.value
        except (TypeError, AttributeError):
            return super().__lt__(other)
