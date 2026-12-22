"""Documents page: find, preview and clear out files."""
from __future__ import annotations

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QTimer
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLineEdit, QPlainTextEdit,
                             QSplitter, QStackedWidget, QTableWidget, QWidget)

from .. import actions, docs, media
from ..media import Item
from . import theme
from .common import SortItem, Task, human_date, human_size
from .filework import DateFilter, copy_files, delete_files, years_of
from .tools import ToolTab
from .widgets import FlowLayout, button, card, label, wrapping

PREVIEW_LIMIT = 40 * 2 ** 20


class DocumentsPage(ToolTab):
    VIEWS = [("all", "All"), ("same", "Identical copies"), ("versions", "Several versions"), ("large", "Large (10 MB+)"),
             ("old", "Untouched for a year"), ("whatsapp", "From WhatsApp"), ("empty", "Empty")]

    def __init__(self, window):
        super().__init__(window)
        self.items: list[Item] = []
        self.shown: list[Item] = []
        self.groups: list[list[Item]] = []
        self.same: list[list[Item]] | None = None
        self.ticks: set[Item] = set()
        self.loaded_for = self.loading_for = None
        self.view = "all"
        chips = QWidget()
        flow = wrapping(chips, FlowLayout(chips))
        self.chips = {}
        for key, name in self.VIEWS:
            b = button(name, lambda key=key: self.choose(key), "chip")
            b.setCheckable(True)
            self.chips[key] = b
            flow.addWidget(b)
        self.box.addWidget(chips)
        row = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Search name or folder")
        self.search.setClearButtonEnabled(True)
        self.kind = QComboBox()
        self.kind.addItem("Any type", "")
        for k in docs.TYPES:
            self.kind.addItem(k, k)
        self.dates = DateFilter()
        self.info = label("", "muted")
        row.addWidget(self.search, 1)
        for w in (self.kind, self.dates, self.info):
            row.addWidget(w)
        self.box.addLayout(row)
        self._soon = QTimer(self, singleShot=True, interval=200)
        self._soon.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda _: self._soon.start())
        self.kind.currentIndexChanged.connect(lambda _: self.refresh())
        self.dates.changed.connect(self.refresh)

        self.table = QTableWidget(0, 4, objectName="flush")
        self.table.setHorizontalHeaderLabels(["Name", "Type", "Size", "Changed"])
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 104), (2, 82), (3, 108)):
            head.resizeSection(col, width)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(54)
        self.table.itemChanged.connect(self._ticked)
        self._peek = QTimer(self, singleShot=True, interval=250)  # not while arrowing through the list
        self._peek.timeout.connect(self.preview)
        self.table.itemSelectionChanged.connect(self._peek.start)
        left, inner = card(margins=(2, 2, 2, 8))
        inner.addWidget(self.table)

        self.side, inner = card(margins=(14, 12, 14, 14))
        self.name = label("", "h3", True)
        self.facts = label("Pick a document to preview it.", "muted", True)
        inner.addWidget(self.name)
        inner.addWidget(self.facts)
        self.stack = QStackedWidget()
        self.blank, self.text = QWidget(), QPlainTextEdit(readOnly=True)
        self.stack.addWidget(self.blank)
        self.stack.addWidget(self.text)
        self.pdf = self.pdf_view = self.pdf_data = None
        inner.addWidget(self.stack, 1)
        self.external = button("Open in another app", self.open_external)
        self.external.setEnabled(False)
        inner.addWidget(self.external)
        self.side.setMinimumWidth(260)
        split = QSplitter()
        split.setHandleWidth(14)
        split.addWidget(left)
        split.addWidget(self.side)
        split.setChildrenCollapsible(False)
        split.setSizes([680, 380])
        self.box.addWidget(split, 1)

        frame, inner = card("actionbar", (14, 9, 10, 9))
        row = QHBoxLayout()
        self.chosen = label()
        self.spares = button("Tick all but the first of each group", self.tick_spares, "link")
        self.tick_all = button("Tick all shown", lambda: self._tick(self.shown, True), "link")
        self.untick = button("Untick all", lambda: self._tick(list(self.ticks), False), "link")
        self.copy = button("Copy to computer…", lambda: copy_files(self.window_, list(self.ticks)))
        self.delete = button("Delete from phone…", self.remove, "danger")
        for w in (self.chosen, self.spares, self.tick_all, self.untick):
            row.addWidget(w)
        row.addStretch()
        row.addWidget(self.copy)
        row.addWidget(self.delete)
        inner.addLayout(row)
        self.box.addWidget(frame)
        self._selection()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.side.setVisible(self.width() >= 820)

    # --- loading ---
    def scanned(self):
        w = self.window_
        self.loaded_for = None  # a rescan also looks for new files
        if not w.snapshot:
            self.loading_for = None
            self.items, self.same = [], None
            self.ticks.clear()
            self.refresh()
        elif w.page == "documents":
            self.ensure()

    def ensure(self):
        w = self.window_
        if not w.snapshot or not w.phone:
            return
        key = (w.phone.serial, w.snapshot.user)
        if key in (self.loaded_for, self.loading_for):
            return
        self.loading_for = key
        self.info.setText("Refreshing…" if self.items else "Searching the phone, about 20 seconds…")
        phone, user = w.phone, w.snapshot.user

        def done(items):
            if self.loading_for != key:
                return
            self.loaded_for, self.loading_for = key, None
            self.items, self.same = items, None
            self.ticks.intersection_update(items)
            self.dates.set_years(years_of(items))
            self.refresh()

        def failed(text):
            self.loading_for = None
            self.info.setText(text)
        Task(lambda _: docs.list_documents(phone, user), done, failed).start()

    def choose(self, key):
        self.view = key
        if key == "same" and self.same is None and self.items:
            phone, items = self.window_.phone, self.items
            self.info.setText("Comparing files of equal size…")

            def done(groups):
                if self.items is items:
                    # Keep the oldest: it is usually the original, and copies came later.
                    self.same = sorted((sorted(g, key=lambda i: (i.taken, len(i.path))) for g in groups),
                                       key=lambda g: -sum(i.size for i in g[1:]))
                    if self.view == "same":
                        self.refresh()
            Task(lambda emit: actions.identical(phone, docs.by_size(items), emit), done, self.info.setText,
                 self.info.setText).start()
        self.refresh()

    # --- list ---
    def refresh(self):
        for key, b in self.chips.items():
            b.setChecked(key == self.view)
        words, kind = self.search.text().lower().split(), self.kind.currentData()
        items = [i for i in self.dates.filter(self.items) if (not kind or docs.kind(i) == kind)
                 and all(w in i.path.lower() for w in words)]
        self.groups = []
        if self.view in ("same", "versions"):
            some = set(items)
            if self.view == "same":
                groups = self.same or []
            else:
                groups = docs.versions(items)
            self.groups = [g for g in ([i for i in g if i in some] for g in groups) if len(g) > 1]
            items = [i for g in self.groups for i in g]
        else:
            now = media.datetime.now().timestamp()
            items = [i for i in items if {
                "large": i.size >= docs.LARGE, "old": 0 < i.taken < now - 365 * 86400, "whatsapp": i.whatsapp,
                "empty": i.size == 0}.get(self.view, True)]
            if self.view == "large":
                items.sort(key=lambda i: -i.size)
        self.shown = items
        self._fill()
        if self.items and not (self.view == "same" and self.same is None):
            self.info.setText(f"{len(items):,} files, {human_size(sum(i.size for i in items))}" if items else "Nothing here.")
        self._selection()

    def _fill(self):
        t = self.table
        t.blockSignals(True)
        t.setSortingEnabled(False)
        t.setRowCount(len(self.shown))
        first = {g[0]: len(g) for g in self.groups}
        what = "oldest" if self.view == "same" else "newest"

        def name(i):
            if not self.groups:
                return f"{i.name}\n{i.folder}"
            return f"{i.name}\n{i.folder}   ·   {what} of {first[i]}" if i in first else f"      ↳  {i.name}\n            {i.folder}"
        for row, i in enumerate(self.shown):
            cells = [SortItem(name(i)), SortItem(docs.kind(i)), SortItem(human_size(i.size), i.size),
                     SortItem(human_date(i.when), i.taken)]
            cells[0].setFlags(cells[0].flags() | Qt.ItemFlag.ItemIsUserCheckable)
            cells[0].setCheckState(Qt.CheckState.Checked if i in self.ticks else Qt.CheckState.Unchecked)
            cells[0].setData(Qt.ItemDataRole.UserRole, i)
            for c, cell in enumerate(cells):
                cell.setToolTip(i.path)
                if c:
                    cell.setForeground(theme.color("ink2"))
                t.setItem(row, c, cell)
        t.setSortingEnabled(not self.groups)  # sorting would tear groups apart
        if not self.groups:
            t.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        t.blockSignals(False)

    def _ticked(self, cell):
        if cell.column() == 0:
            i = cell.data(Qt.ItemDataRole.UserRole)
            (self.ticks.add if cell.checkState() == Qt.CheckState.Checked else self.ticks.discard)(i)
            self._selection()

    def _tick(self, items, on):
        (self.ticks.update if on else self.ticks.difference_update)(items)
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            cell = self.table.item(row, 0)
            cell.setCheckState(Qt.CheckState.Checked if cell.data(Qt.ItemDataRole.UserRole) in self.ticks
                               else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._selection()

    def tick_spares(self):
        self.ticks.difference_update(g[0] for g in self.groups)
        self._tick([i for g in self.groups for i in g[1:]], True)

    def _selection(self):
        n = len(self.ticks)
        self.chosen.setText(f"<b>{n:,} ticked</b>, {human_size(sum(i.size for i in self.ticks))}" if n else
                            "Tick documents to copy or delete them.")
        for b in (self.copy, self.delete, self.untick):
            b.setVisible(bool(n))
        self.spares.setVisible(bool(self.groups))
        self.tick_all.setVisible(bool(self.shown) and not self.groups)

    def remove(self):
        # Where an identical copy stays, name it, so it is checked again before anything goes.
        keep = {}
        for g in self.same or []:
            stays = next((i for i in g if i not in self.ticks), None)
            if stays:
                keep |= {i: stays for i in g if i in self.ticks}

        def finished(gone):
            dead = set(gone)
            self.items = [i for i in self.items if i not in dead]
            self.same = [g for g in ([i for i in g if i not in dead] for g in self.same) if len(g) > 1] \
                if self.same is not None else None
            self.ticks -= dead
            self.refresh()
        delete_files(self.window_, list(self.ticks), finished, keep)

    # --- preview ---
    def current(self) -> Item | None:
        rows = self.table.selectionModel().selectedRows(0)
        return self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole) if rows else None

    def preview(self):
        i, w = self.current(), self.window_
        self.external.setEnabled(bool(i))
        self.stack.setCurrentWidget(self.blank)
        if not i or not w.phone:
            self.name.setText("")
            self.facts.setText("Pick a document to preview it.")
            return
        facts = f"{docs.kind(i)}, {human_size(i.size)}, {human_date(i.when)}\n{i.path.partition('/0/')[2] or i.path}"
        self.name.setText(i.name)
        ext, phone = media.extension(i.path), w.phone
        is_pdf, is_text = ext == "pdf", docs.kind(i) == "Text" or ext == "csv"
        if not (is_pdf or is_text) or is_pdf and i.size > PREVIEW_LIMIT:
            self.facts.setText(facts + "\nNo preview for this type. Open it in another app to read it."
                               if not is_pdf else facts + "\nToo large to preview here.")
            return
        self.facts.setText(facts + "\nLoading…")
        command = f"head -c {60000 if is_text else PREVIEW_LIMIT} {actions.shlex.quote(i.path)}"

        def done(raw):
            if self.current() != i:
                return
            self.facts.setText(facts if raw else facts + "\nIt could not be loaded.")
            if is_text and raw:
                self.text.setPlainText(raw.decode("utf-8", "replace"))
                self.stack.setCurrentWidget(self.text)
            elif raw:
                self._show_pdf(raw, facts)
        Task(lambda _: phone.read_bytes(command, 120), done, self.facts.setText).start()

    def _show_pdf(self, raw, facts):
        try:
            from PyQt6.QtPdf import QPdfDocument
            from PyQt6.QtPdfWidgets import QPdfView
        except ImportError:
            self.facts.setText(facts + "\nThis copy of Trimleaf cannot show PDFs. Open it in another app.")
            return
        if self.pdf is None:
            self.pdf, self.pdf_view = QPdfDocument(self), QPdfView(self)
            self.pdf_view.setPageMode(QPdfView.PageMode.MultiPage)
            self.pdf_view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
            self.pdf_view.setDocument(self.pdf)
            self.stack.addWidget(self.pdf_view)
        self.pdf.close()
        old, self.pdf_data = self.pdf_data, QBuffer(self)
        self.pdf_data.setData(QByteArray(raw))
        self.pdf_data.open(QIODevice.OpenModeFlag.ReadOnly)
        self.pdf.load(self.pdf_data)
        if old:
            old.deleteLater()
        if self.pdf.status() == QPdfDocument.Status.Ready:
            self.facts.setText(facts.replace("\n", f", {self.pdf.pageCount()} page{'s' * (self.pdf.pageCount() != 1)}\n", 1))
            self.stack.setCurrentWidget(self.pdf_view)
        else:
            self.facts.setText(facts + "\nIt is damaged or needs a password.")

    def open_external(self):
        i = self.current()
        if i and self.window_.phone:
            from .gallery import open_elsewhere
            open_elsewhere(self.window_.phone, i, self.window_.statusBar().showMessage)
