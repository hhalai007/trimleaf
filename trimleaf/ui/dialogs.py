"""Connect, confirm, revoke and result dialogs."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                             QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QVBoxLayout)

from ..access import CATALOGUE
from ..adb import Adb, Device, Result
from ..models import App
from . import theme
from .common import Task


class ConnectDialog(QDialog):
    def __init__(self, adb: Adb, device: Device | None, parent=None):
        super().__init__(parent)
        self.adb = adb
        self.setWindowTitle("Connect over Wi-Fi")
        self.setMinimumWidth(520)
        box = QVBoxLayout(self)
        intro = QLabel("Phone and computer must be on the same Wi-Fi. On the phone, open "
                       "<b>Settings > Developer options > Wireless debugging</b>.")
        intro.setWordWrap(True)
        box.addWidget(intro)

        self.buttons, self.working = [], False
        if device and device.ready and not device.wireless and not device.serial.startswith("emulator-"):
            g = QGroupBox("Easiest: this phone is already on USB")
            row = QHBoxLayout(g)
            row.addWidget(self._button("Switch it to Wi-Fi", lambda: self._work(
                lambda _: adb.switch_to_wifi(device.serial))))
            row.addWidget(QLabel("You can unplug it afterwards. Lasts until the phone restarts."), 1)
            box.addWidget(g)

        g = QGroupBox("1. Pair (first time only)")
        form = QFormLayout(g)
        self.pair_address, self.code = QLineEdit(), QLineEdit()
        self.pair_address.setPlaceholderText("192.168.1.20:37123")
        self.code.setPlaceholderText("6 digits")
        self.code.setMaxLength(6)
        form.addRow(QLabel("On the phone, tap “Pair device with pairing code”."))
        form.addRow("Address", self.pair_address)
        form.addRow("Code", self.code)
        form.addRow(self._button("Pair", lambda: self._pair()))
        box.addWidget(g)

        g = QGroupBox("2. Connect")
        form = QFormLayout(g)
        self.address = QLineEdit()
        self.address.setPlaceholderText("192.168.1.20:41234")
        form.addRow(QLabel("Use the address on the main Wireless debugging screen. Its port differs from step 1."))
        form.addRow("Address", self.address)
        form.addRow(self._button("Connect", lambda: self._connect()))
        box.addWidget(g)

        self.found = QListWidget()
        self.found.setMaximumHeight(90)
        self.found.itemClicked.connect(self._pick)
        row = QHBoxLayout()
        row.addWidget(QLabel("Found on this network (click to fill in):"), 1)
        row.addWidget(self._button("Search again", self._discover))
        box.addLayout(row)
        box.addWidget(self.found)
        self.message = QLabel()
        self.message.setWordWrap(True)
        box.addWidget(self.message)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setAutoDefault(False)  # or Enter in a field would close the window
        close.rejected.connect(self.reject)
        box.addWidget(close)
        self._discover()

    def keyPressEvent(self, e):
        """Enter does what the field it is pressed in is for."""
        if e.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            super().keyPressEvent(e)
            return
        at = self.focusWidget()
        if isinstance(at, QPushButton):
            at.click()
        elif at is self.found and self.found.currentItem():
            self._pick(self.found.currentItem())
        elif self.working:
            return
        elif at in (self.pair_address, self.code):
            empty = next((f for f in (self.pair_address, self.code) if not f.text().strip()), None)
            empty.setFocus() if empty else self._pair()
        elif at is self.address and self.address.text().strip():
            self._connect()

    def _button(self, text, slot):
        b = QPushButton(text)
        b.setAutoDefault(False)
        b.clicked.connect(lambda: slot())
        self.buttons.append(b)
        return b

    def _busy(self, on: bool):
        self.working = on
        for b in self.buttons:
            b.setEnabled(not on)

    def _work(self, fn, then=None):
        self._busy(True)
        self.message.setText("Working…")

        def done(r: Result):
            self._busy(False)
            self.message.setText(r.output)
            if r.ok:
                (then or self.accept)()

        def failed(text: str):
            self._busy(False)
            self.message.setText(text)
        Task(fn, done, failed).start()

    def _pair(self):
        address, code = self.pair_address.text().strip(), self.code.text().strip()

        def paired():
            self.message.setText("Paired. Now connect with step 2.")
            self._discover()
        self._work(lambda _: self.adb.pair(address, code), paired)

    def _connect(self):
        address = self.address.text().strip()
        self._work(lambda _: self.adb.connect(address))

    def _discover(self):
        def done(rows):
            self.found.clear()
            for name, kind, address in rows:
                item = QListWidgetItem(f"{address}   {'ready to pair' if kind == 'pairing' else 'ready to connect'}"
                                       f"   {name}")
                item.setData(Qt.ItemDataRole.UserRole, (kind, address))
                self.found.addItem(item)
        Task(lambda _: self.adb.discover(), done).start()

    def _pick(self, item):
        kind, address = item.data(Qt.ItemDataRole.UserRole)
        field = self.pair_address if kind == "pairing" else self.address
        field.setText(address)
        (self.code if kind == "pairing" else field).setFocus()


class ConfirmDialog(QDialog):
    """Lists every item that will be touched. Cancel is the default."""

    def __init__(self, title: str, message: str, items: list[str], button: str, skipped: list[str] = (),
                 warnings: list[str] = (), backup: bool = False, backup_text: str = "", must_tick: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(520, 420)
        box = QVBoxLayout(self)
        head = QLabel(message)
        head.setWordWrap(True)
        box.addWidget(head)
        lst = QListWidget()
        lst.addItems(items)
        box.addWidget(lst, 1)
        for text, colour in [*((w, theme.T["warn"]) for w in warnings),
                             *([("Will be skipped: " + ", ".join(skipped), theme.T["ink2"])] if skipped else [])]:
            label = QLabel(text)
            label.setWordWrap(True)
            label.setStyleSheet(f"color: {colour}")
            box.addWidget(label)
        self.backup = QCheckBox(backup_text or "Save a copy of each app's APK first (not its data)")
        self.backup.setVisible(backup)
        box.addWidget(self.backup)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        go = buttons.addButton(button, QDialogButtonBox.ButtonRole.AcceptRole)
        go.setObjectName("primary")
        go.setAutoDefault(False)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        if must_tick:
            tick = QCheckBox(must_tick)
            box.addWidget(tick)
            go.setEnabled(False)
            tick.toggled.connect(go.setEnabled)
        go.setEnabled(go.isEnabled() and bool(items))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)


class ChecklistDialog(QDialog):
    """Pick which of the listed items to go ahead with."""

    def __init__(self, title: str, message: str, items: list[str], button: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(640, 440)
        box = QVBoxLayout(self)
        head = QLabel(message)
        head.setWordWrap(True)
        box.addWidget(head)
        self.list = QListWidget()
        for text in items:
            item = QListWidgetItem(text)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.list.addItem(item)
        box.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        go = buttons.addButton(button, QDialogButtonBox.ButtonRole.AcceptRole)
        go.setAutoDefault(False)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        self.list.itemChanged.connect(lambda _: go.setEnabled(bool(self.chosen())))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def chosen(self) -> list[int]:
        return [i for i in range(self.list.count()) if self.list.item(i).checkState() == Qt.CheckState.Checked]


class RevokeDialog(QDialog):
    def __init__(self, apps: list[App], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Remove access")
        self.setMinimumWidth(480)
        box = QVBoxLayout(self)
        label = QLabel(f"Choose what to take away from {len(apps)} selected app(s). "
                       "Apps can ask again when they next need it.")
        label.setWordWrap(True)
        box.addWidget(label)
        self.checks: dict[str, QCheckBox] = {}
        for item in CATALOGUE:
            holders = [a.name for a in apps if item.key in a.access]
            if not holders:
                continue
            c = QCheckBox(f"{item.label}  ({len(holders)})" + (f": {item.why}" if item.why else ""))
            c.setToolTip(", ".join(holders))
            if item.key == "admin":
                c.setEnabled(False)
                c.setText(f"{item.label}  ({len(holders)}): only the phone's own Settings can turn this off")
            c.toggled.connect(lambda: self.go.setEnabled(bool(self.chosen())))
            self.checks[item.key] = c
            box.addWidget(c)
        if not self.checks:
            box.addWidget(QLabel("None of these apps holds sensitive access."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = buttons.addButton("Remove access", QDialogButtonBox.ButtonRole.AcceptRole)
        self.go.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def chosen(self) -> set[str]:
        return {k for k, c in self.checks.items() if c.isChecked()}


class ResultsDialog(QDialog):
    def __init__(self, title: str, results: list[tuple[str, Result]], total: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(560, 340)
        good = sum(r.ok for _, r in results)
        text = f"<b>{good} of {total} done.</b>"
        if len(results) < total:
            text += f" Stopped early; {total - len(results)} not touched."
        box = QVBoxLayout(self)
        box.addWidget(QLabel(text))
        view = QPlainTextEdit("\n".join(f"{'OK' if r.ok else 'FAILED'}  {name}: {r.output}"
                                        for name, r in sorted(results, key=lambda x: x[1].ok)))
        view.setReadOnly(True)
        box.addWidget(view)
        b = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        b.rejected.connect(self.reject)
        box.addWidget(b)
