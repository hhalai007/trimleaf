"""Shared by the photo and document pages: date filter, copying and deleting."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from pathlib import Path

from PyQt6.QtCore import QDate, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QDateEdit, QFileDialog, QHBoxLayout, QWidget

from .. import actions
from ..adb import Result
from ..media import Item
from .common import human_size
from .widgets import count, label


class DateFilter(QWidget):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.pick = QComboBox()
        self.start, self.end = QDateEdit(), QDateEdit()
        self.dash = label("to", "muted")
        row.addWidget(self.pick)
        for w in (self.start, self.dash, self.end):
            row.addWidget(w)
        for w in (self.start, self.end):
            w.setCalendarPopup(True)
            w.setDisplayFormat("dd MMM yyyy")
            w.setDate(QDate.currentDate())
            w.dateChanged.connect(lambda _: self.changed.emit())
        self.start.setDate(QDate.currentDate().addMonths(-1))
        self.set_years([])
        self.pick.currentIndexChanged.connect(self._picked)
        self._picked(quiet=True)

    def set_years(self, years: list[int]):
        """Offer the years that really occur."""
        keep = self.pick.currentData()
        self.pick.blockSignals(True)
        self.pick.clear()
        for text, value in (("Any date", ("any",)), ("Last 7 days", ("last", 7)), ("Last 30 days", ("last", 30)),
                            ("Last 12 months", ("last", 365)), ("Older than 1 year", ("before", 365)),
                            ("Older than 2 years", ("before", 730)), ("Older than 5 years", ("before", 1826)),
                            *((str(y), ("year", y)) for y in sorted(set(years), reverse=True)),
                            ("Choose dates…", ("custom",))):
            self.pick.addItem(text, value)
        found = next((n for n in range(self.pick.count()) if self.pick.itemData(n) == keep), 0)
        self.pick.setCurrentIndex(found)
        self.pick.blockSignals(False)

    def reset(self):
        self.pick.setCurrentIndex(0)

    def _picked(self, *_, quiet=False):
        custom = self.pick.currentData() == ("custom",)
        for w in (self.start, self.dash, self.end):
            w.setVisible(custom)
        if not quiet:
            self.changed.emit()

    def bounds(self, now: datetime | None = None) -> tuple[float, float] | None:
        """(from, before) in seconds, or None for any date."""
        now, value = now or datetime.now(), self.pick.currentData()
        if value[0] == "last":
            return (datetime.combine(now.date(), time()) - timedelta(days=value[1] - 1)).timestamp(), float("inf")
        if value[0] == "before":
            return 1, (now - timedelta(days=value[1])).timestamp()  # from 1: no date is not "old"
        if value[0] == "year":
            return datetime(value[1], 1, 1).timestamp(), datetime(value[1] + 1, 1, 1).timestamp()
        if value[0] == "custom":
            a, b = sorted((self.start.date().toPyDate(), self.end.date().toPyDate()))
            return datetime.combine(a, time()).timestamp(), datetime.combine(b + timedelta(days=1), time()).timestamp()
        return None

    def filter(self, items: list[Item]) -> list[Item]:
        limits = self.bounds()
        return [i for i in items if limits[0] <= i.taken < limits[1]] if limits else items


def years_of(items: list[Item]) -> list[int]:
    return list({w.year for i in items if (w := i.when)})


def copy_files(window, items: list[Item]) -> None:
    folder = QFileDialog.getExistingDirectory(window, "Copy to folder")
    if folder and window.ready():
        phone = window.phone
        window.bulk("Copy to computer", sorted(items, key=lambda i: i.path),
                    lambda i: actions.save_copy(phone, i.path, i.size, Path(folder)), lambda i: i.path, rescan=False)


def delete_files(window, items: list[Item], finished, keep: dict[Item, Item] | None = None) -> None:
    """Ask, optionally copy first, delete in chunks, then finished(items really gone).

    `keep` names the identical copy that stays; such files are compared once more before deleting.
    """
    if not items or not window.ready():
        return
    keep = keep or {}
    size = human_size(sum(i.size for i in items))
    extra = ["WhatsApp files also disappear from their chats on this phone."] if any(i.whatsapp for i in items) else []
    if any(not i.video and i.mime.startswith("image/") or i.video for i in items):
        extra.append("Photo apps that sync may delete their online copy too.")
    d = window.confirm("Delete from phone", f"Permanently delete {count(len(items), 'file')} ({size}) from the phone? "
                       "This cannot be undone.", [i.path for i in items], "Delete permanently", warnings=extra,
                       backup=True, backup_text="Copy each one to this computer first, and delete it only if the copy is complete")
    if not d:
        return
    folder = None
    if d.backup.isChecked():
        chosen = QFileDialog.getExistingDirectory(window, "Copy to folder")
        if not chosen:
            return
        folder = Path(chosen)
    phone, user, gone = window.phone, window.snapshot.user, []
    items = sorted(items, key=lambda i: i.path)
    chunks = [items[k:k + 40] for k in range(0, len(items), 40)]

    def work(chunk):
        good, problems = [], []
        for i in chunk:
            if folder:
                r = actions.save_copy(phone, i.path, i.size, folder)
                if not r.ok:
                    problems.append(f"{i.name}: not deleted, {r.output}")
                    continue
            if i in keep:
                r = actions.delete_duplicate(phone, actions.Duplicate(i.path, i.size, None, keep[i].path), user)
                gone.append(i) if r.ok else problems.append(f"{i.name}: {r.output}")
            else:
                good.append(i)
        if good:
            left = actions.delete_files(phone, [i.path for i in good], user)
            gone.extend(i for i in good if i.path not in left)
            problems += [f"{p.rsplit('/', 1)[1]}: the phone would not delete it" for p in left]
        return Result(not problems, "; ".join(problems) or "Deleted")
    window.bulk("Delete", chunks, work, lambda c: f"{count(len(c), 'file')} from {c[0].folder}", rescan=False,
                finished=lambda _: finished(gone))
