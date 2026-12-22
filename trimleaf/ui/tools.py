"""Tabs beside the app list: storage clean-up and removed system apps."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QListWidget, QPushButton,
                             QSpinBox, QTableWidget, QVBoxLayout, QWidget)

from .. import actions
from ..models import friendly_name
from .common import SortItem, human_date, human_size


DUPLICATE_NOTE = ("WhatsApp copies: a photo deleted here also disappears from its chat on this phone. "
                  "The copy that stays is shown in the last column.")


class ToolTab(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window_ = window
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(12)

    def button(self, text, slot, tip=""):
        b = QPushButton(text)
        b.setToolTip(tip)
        b.clicked.connect(lambda: slot())
        return b

    def scanned(self):
        """Called after each scan, or with no snapshot when the phone changes."""


class StorageTab(ToolTab):
    def __init__(self, window):
        super().__init__(window)
        row = QHBoxLayout()
        self.min_mb = QSpinBox()
        self.min_mb.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.min_mb.setFixedWidth(90)
        self.min_mb.setRange(1, 10000)
        self.min_mb.setValue(50)
        self.min_mb.setSuffix(" MB")
        row.addWidget(QLabel("Files larger than"))
        row.addWidget(self.min_mb)
        row.addWidget(self.button("Find large files", self.find_large))
        row.addWidget(self.button("Find duplicate media", self.find_duplicates,
                                  "Photos, videos, audio and PDFs that are identical, byte for byte"))
        row.addWidget(self.button("Find leftovers of removed apps", self.find_leftovers,
                                  "Folders in Android/data, media and obb whose app is no longer installed"))
        row.addWidget(self.button("Clear all app caches", self.trim,
                                  "Temporary files only. Apps rebuild them as needed."))
        row.addStretch()
        self.box.addLayout(row)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["File", "Size", "Changed", "Identical copy that stays"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.setIconSize(QSize(44, 44))
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.doubleClicked.connect(lambda i: self.view(i.row()))
        self.table.verticalScrollBar().valueChanged.connect(lambda _: self._icons())
        self.box.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.info = QLabel("Select rows to copy or delete (Ctrl or Shift for several).")
        row.addWidget(self.info, 1)
        self.look = self.button("View", self.view_selected, "Or double-click a row")
        self.copy = self.button("Copy to computer…", self.pull)
        self.delete = self.button("Delete from phone…", self.remove)
        self.delete.setObjectName("danger")
        row.addWidget(self.look)
        row.addWidget(self.copy)
        row.addWidget(self.delete)
        self.box.addLayout(row)
        self.folders, self.previews = False, None
        self.fill([], False)

    def scanned(self):
        if not self.window_.snapshot:  # results stay valid across rescans of the same phone
            self.fill([], False)

    def fill(self, files, folders):
        self.folders = folders
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(files))
        for i, f in enumerate(files):
            place, _, name = f.path.partition("/storage/emulated/")[2].partition("/")[2].rpartition("/")
            path = SortItem(f"{name}\n{place}" if place else name)
            path.setToolTip(f.path)
            path.setData(Qt.ItemDataRole.UserRole, f)
            self.table.setItem(i, 0, path)
            self.table.setItem(i, 1, SortItem(human_size(f.size), f.size))
            self.table.setItem(i, 2, SortItem(human_date(f.modified), f.modified.timestamp() if f.modified else 0))
            self.table.setItem(i, 3, SortItem(getattr(f, "keep", "").partition("/storage/emulated/")[2].partition("/")[2]))
        self.table.setColumnHidden(3, not any(getattr(f, "keep", "") for f in files))
        self.table.setColumnWidth(3, 330)
        self.table.setSortingEnabled(True)
        self.table.sortItems(1, Qt.SortOrder.DescendingOrder)
        self._selection()
        self.table.verticalHeader().setDefaultSectionSize(56)
        if files and not folders:
            self.window_.media.ensure(self._show_previews)

    # --- previews ---
    def _media(self, f):
        lib = self.window_.media.library
        return lib.item(f.path, f.size, f.modified.timestamp() if f.modified else 0) if lib and not self.folders else None

    def _show_previews(self):
        """Give photo and video rows a picture and a readable name."""
        page = self.window_.media
        if not page.previews:
            return
        if self.previews is not page.previews:
            self.previews = page.previews
            self.previews.arrived.connect(self._icons)
        self.table.verticalHeader().setDefaultSectionSize(56)
        self._icons()

    def _icons(self):
        page = self.window_.media
        if self.folders or not page.previews or not self.table.rowCount():
            return
        first = max(0, self.table.rowAt(0))
        last = self.table.rowAt(self.table.viewport().height() - 1)
        missing = []
        for row in range(first, (last if last >= 0 else self.table.rowCount() - 1) + 1):
            cell = self.table.item(row, 0)
            item = self._media(cell.data(Qt.ItemDataRole.UserRole)) if cell else None
            if item and cell.icon().isNull():
                image = page.previews.get(item)
                if image is not None:
                    cell.setIcon(QIcon(QPixmap.fromImage(image)))
                else:
                    missing.append(item)
        if missing and self.isVisible():
            page.previews.want(missing)

    def view(self, row):
        page = self.window_.media
        items = {}
        for r in range(self.table.rowCount()):
            f = self.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
            item = self._media(f)
            if item:
                items[r] = item
        if row in items:
            page.show_viewer(list(items.values()), list(items).index(row))
        else:
            self.window_.statusBar().showMessage("Only photos and videos can be viewed here.", 5000)

    def view_selected(self):
        rows = self.table.selectionModel().selectedRows(0)
        if rows:
            self.view(rows[0].row())

    def selected(self):
        return [self.table.item(i.row(), 0).data(Qt.ItemDataRole.UserRole)
                for i in self.table.selectionModel().selectedRows(0)]

    def _selection(self):
        files = self.selected()
        self.copy.setEnabled(bool(files))
        self.look.setEnabled(bool(files) and not self.folders)
        self.delete.setEnabled(bool(files))
        if files:
            self.info.setText(f"{len(files)} selected, {human_size(sum(f.size for f in files))}")

    def _find(self, label, fn, folders, note="", stoppable=False):
        serial = self.window_.phone.serial if self.window_.phone else ""

        def done(files):
            if not self.window_.phone or self.window_.phone.serial != serial:
                return
            self.fill(files, folders)
            self.info.setText(f"Found {len(files)}, {human_size(sum(f.size for f in files))} in total. {note}")
        self.window_.background(label, fn, done, stoppable)

    def find_large(self):
        w, mb = self.window_, self.min_mb.value()
        if w.ready():
            phone, user = w.phone, w.snapshot.user
            self._find("Looking for large files…", lambda _: actions.find_large_files(phone, user, mb), False)

    def find_duplicates(self):
        w = self.window_
        if w.ready():
            phone, user = w.phone, w.snapshot.user
            self._find("Looking for duplicates…", lambda emit: actions.find_duplicates(
                phone, user, progress=emit, cancelled=lambda: w.stop), False, DUPLICATE_NOTE, True)

    def find_leftovers(self):
        w = self.window_
        if w.ready():
            phone, user, known = w.phone, w.snapshot.user, w.snapshot.known_packages
            self._find("Looking for leftovers…", lambda _: actions.find_leftovers(phone, user, known), True)

    def trim(self):
        w = self.window_
        if w.ready():
            phone = w.phone
            w.quick("Clearing caches…", "clear caches", lambda: actions.trim_caches(phone), rescan=True)

    def pull(self):
        w, files = self.window_, self.selected()
        folder = QFileDialog.getExistingDirectory(self, "Copy to folder")
        if not folder or not w.ready():
            return
        phone = w.phone

        def work(f):
            target = Path(folder) / f.path.rsplit("/", 1)[1]
            if target.exists():
                return actions.Result(False, "Already exists in that folder; not overwritten")
            r = phone.run("pull", "-a", f.path, str(target), timeout=1800)
            return actions.Result(r.ok, str(target) if r.ok else actions.explain(r.output))
        w.bulk("Copy to computer", files, work, lambda f: f.path, rescan=False)

    def remove(self):
        w, files, folders = self.window_, self.selected(), self.folders
        if not w.ready():
            return
        size = human_size(sum(f.size for f in files))
        if not w.confirm("Delete from phone", f"Permanently delete {len(files)} item(s), {size}? "
                         "This cannot be undone." + ("\nOne identical copy of each stays."
                         if all(isinstance(f, actions.Duplicate) for f in files) else ""), [f.path for f in files], "Delete permanently"):
            return
        phone, user = w.phone, w.snapshot.user

        def work(f):
            if isinstance(f, actions.Duplicate):
                return actions.delete_duplicate(phone, f, user)
            return actions.delete_path(phone, f.path, user, folders)

        def finished(results):
            gone = {name for name, r in results if r.ok}
            for row in reversed(range(self.table.rowCount())):
                if self.table.item(row, 0).data(Qt.ItemDataRole.UserRole).path in gone:
                    self.table.removeRow(row)
        w.bulk("Delete", files, work, lambda f: f.path,
               rescan=False, finished=finished)


class RestoreTab(ToolTab):
    def __init__(self, window):
        super().__init__(window)
        text = QLabel("System apps that were removed for this user. Their original copy is still on the phone, "
                      "so they can be put back without a download.")
        text.setWordWrap(True)
        self.box.addWidget(text)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.box.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self.button("Restore selected", self.restore))
        self.box.addLayout(row)

    def scanned(self):
        self.list.clear()
        if self.window_.snapshot:
            for package in self.window_.snapshot.removed_system:
                self.list.addItem(f"{friendly_name(package)}   {package}")
                self.list.item(self.list.count() - 1).setData(Qt.ItemDataRole.UserRole, package)

    def restore(self):
        w = self.window_
        packages = [i.data(Qt.ItemDataRole.UserRole) for i in self.list.selectedItems()]
        if packages and w.ready():
            phone, user = w.phone, w.snapshot.user
            w.bulk("Restore", packages, lambda p: actions.restore_system(phone, p, user), str)
