"""Tabs built on remembered scans: what changed, and what this app did with what result."""
from __future__ import annotations

from datetime import timedelta

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QTableWidget

from .. import changes
from ..memory import compare
from ..models import friendly_name
from . import theme
from .common import SortItem
from .tools import ToolTab
from .widgets import count


def make_table(headers, stretch):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    t.verticalHeader().setDefaultSectionSize(42)
    t.setShowGrid(False)
    t.verticalHeader().hide()
    return t


class ChangesTab(ToolTab):
    LEVELS = {2: ("Look at this", "bad"), 1: ("Worth knowing", "warn"), 0: ("Routine", None)}

    def __init__(self, window):
        super().__init__(window)
        row = QHBoxLayout()
        row.addWidget(QLabel("Compare now with the scan from"))
        self.when = QComboBox()
        self.when.setMinimumWidth(200)
        self.when.currentIndexChanged.connect(lambda _: self.show_changes())
        row.addWidget(self.when)
        row.addWidget(self.button("Show this app", self.jump, "Opens the selected row in the Apps tab"))
        self.info = QLabel()
        row.addWidget(self.info, 1)
        self.box.addLayout(row)
        self.table = make_table(["Importance", "App", "What changed", "Package"], 2)
        self.table.doubleClicked.connect(lambda _: self.jump())
        self.box.addWidget(self.table, 1)

    def scanned(self):
        self.when.blockSignals(True)
        self.when.clear()
        w = self.window_
        if w.snapshot and w.memory:
            times = w.memory.scan_times()
            older = times[:-1][::-1]  # newest first, without the scan just made
            for t in older:
                self.when.addItem(t.strftime("%a %d %b %Y, %H:%M"), t)
            # Rescans after each action are minutes apart; the last separate visit is the useful default.
            pick = next((i for i, t in enumerate(older) if times[-1] - t >= timedelta(hours=12)), len(older) - 1)
            self.when.setCurrentIndex(pick)
        self.when.blockSignals(False)
        self.show_changes()

    def show_changes(self):
        self.table.setRowCount(0)
        w, t = self.window_, self.when.currentData()
        if not w.snapshot:
            self.info.setText("")
            return
        if t is None:
            self.info.setText("This is the first scan of this phone. Changes show up from the next one.")
            return
        old, new = w.memory.load_scan(t), w.memory.load_scan(w.memory.scan_times()[-1])
        if not old or not new:
            self.info.setText("That scan could not be read.")
            return
        found = compare(old, new)
        top = sum(d.level == 2 for d in found)
        self.info.setText(f"{count(len(found), 'change')}, {top} to look at" if found else "Nothing changed.")
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(found))
        for i, d in enumerate(found):
            label, colour = self.LEVELS[d.level]
            cells = [SortItem(label, -d.level), SortItem(d.name), SortItem(d.text), SortItem(d.package)]
            if colour:
                cells[0].setForeground(theme.color(colour))
            for c, cell in enumerate(cells):
                self.table.setItem(i, c, cell)
        self.table.setSortingEnabled(True)
        self.table.sortItems(0)

    def jump(self):
        row = self.table.currentRow()
        if row >= 0:
            self.window_.show_app(self.table.item(row, 3).text())


class HistoryTab(ToolTab):
    def __init__(self, window):
        super().__init__(window)
        text = QLabel("The battery result compares drain per hour "
                      "on battery before and after, and needs about 6 hours of each. Rescan every day or two to feed it.")
        text.setWordWrap(True)
        text.setObjectName("muted")
        self.box.addWidget(text)
        self.table = make_table(["When", "App", "Change", "Battery result", "Undo"], 2)
        self.table.itemSelectionChanged.connect(self._selection)
        self.box.addWidget(self.table, 1)
        row = QHBoxLayout()
        row.addStretch()
        self.undo_button = self.button("Undo selected…", self.undo)
        row.addWidget(self.undo_button)
        self.box.addLayout(row)
        self._selection()

    def scanned(self):
        w = self.window_
        rows = w.memory.changes() if w.snapshot and w.memory else []
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for i, c in enumerate(rows):
            when = SortItem(c.time.strftime("%d %b %Y, %H:%M"), c.time.timestamp())
            when.setData(Qt.ItemDataRole.UserRole, c)
            app = SortItem(friendly_name(c.package))
            app.setToolTip(c.package)
            e = w.effects.get(c.id)
            result = SortItem(e.verdict if e else "")
            if e:
                result.setForeground(theme.color("good") if e.verdict.startswith("Helped") else
                                     theme.color("bad") if e.verdict.startswith("Did not") else theme.color("ink2"))
                if e.before is not None and e.after is not None:
                    kind = "Background drain" if e.background else "Total drain (changes with how much you use the app)"
                    result.setToolTip(f"{kind}: {e.before:.1f} mAh an hour before, {e.after:.1f} after.\n"
                                      f"Screen on {e.before_screen:.0%} of the time before, {e.after_screen:.0%} after.")
            for col, cell in enumerate((when, app, SortItem(changes.describe(c)), result,
                                        SortItem(changes.undo_note(c)[1]))):
                self.table.setItem(i, col, cell)
        self.table.setSortingEnabled(True)
        self.table.sortItems(0, Qt.SortOrder.DescendingOrder)
        self._selection()

    def selected(self):
        found = [self.table.item(i.row(), 0).data(Qt.ItemDataRole.UserRole)
                 for i in self.table.selectionModel().selectedRows(0)]
        # Newest first, so stacked changes to one app unwind in order.
        return sorted((c for c in found if changes.undo_note(c)[0]), key=lambda c: c.time, reverse=True)

    def _selection(self):
        self.undo_button.setEnabled(bool(self.selected()))

    def undo(self):
        w, picked = self.window_, self.selected()
        if not picked or not w.ready():
            return
        items = [f"{friendly_name(c.package)}: {changes.describe(c)}   ({changes.undo_note(c)[1]})" for c in picked]
        if w.confirm("Undo", f"Undo {count(len(picked), 'change')}?", items, "Undo"):
            target, apps = w.target(), {a.package: a for a in w.snapshot.apps}
            w.bulk("Undo", picked, lambda c: changes.undo(target, c, apps), lambda c: c.package)
