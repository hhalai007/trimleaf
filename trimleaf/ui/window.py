"""Main window."""
from __future__ import annotations

import csv
import html
import sys
from dataclasses import replace
from datetime import datetime, timedelta

from PyQt6.QtCore import QByteArray, QSize, Qt, QTimer
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFrame,
                             QHBoxLayout, QHeaderView, QLineEdit, QMainWindow, QMenu, QMessageBox, QProgressBar,
                             QSpinBox, QSplitter, QStackedWidget, QTabWidget, QTextBrowser,
                             QVBoxLayout, QWidget)

from .. import actions, changes, ratings
from ..access import BY_KEY, CATALOGUE
from ..paths import ASSETS
from ..adb import Adb, AdbError, Phone, Result
from ..memory import BATTERY_KINDS, PhoneMemory, effect
from ..battery import FIX_TEXT
from ..models import PRESETS, App, Criteria, Snapshot, matches
from ..scanner import scan
from . import taskbar, theme
from .common import Task, human_date, human_size
from .dialogs import ConfirmDialog, ConnectDialog, ResultsDialog, RevokeDialog
from .pages import FIX_LABELS, BatteryPage, OverviewPage, WelcomePage
from .documents import DocumentsPage
from .gallery import MediaPage, clear_temp
from .video import VideoPage
from .history import ChangesTab, HistoryTab
from .table import (ACCESS, ALERTS, APP, BATTERY, INSTALLED, OPENED, PACKAGE, REMOVAL, SIZE, STATUS, AppFilter, AppModel, AppTable, RowDelegate,
                    battery_text, opened_text)
from .welcome import AboutDialog, AdbDialog, accepted
from .phonetools import PhoneTab
from .tools import RestoreTab, StorageTab
from .widgets import PresetBar, button, card, count, icon, label

def scan_and_remember(phone: Phone, emit) -> tuple[Snapshot, PhoneMemory, dict]:
    """Scan, save it, and work out how earlier changes affected the battery."""
    s = scan(phone, emit)
    memory, effects = PhoneMemory(s.device_id, s.user), {}
    try:
        memory.remember(s)
        recent = [c for c in memory.changes() if not c.undone and c.kind in BATTERY_KINDS
                  and datetime.now() - c.time < timedelta(days=60)]
        if recent:
            scans = [x for x in map(memory.load_scan, memory.scan_times()[-120:]) if x]
            effects = {c.id: effect(scans, c.package, c.time) for c in recent}
    except OSError as e:
        s.warnings.append(f"This scan could not be saved, so changes cannot be tracked: {e}")
    return s, memory, effects


class Window(QMainWindow):
    def __init__(self, adb: Adb):
        super().__init__()
        self.adb = adb
        self.phone: Phone | None = None
        self.snapshot: Snapshot | None = None
        self.memory: PhoneMemory | None = None
        self.effects: dict = {}
        self.device_list: list = []
        self.busy = self.stop = False
        self.polling = False
        self.ratings = ratings.load()
        self.setWindowTitle("Trimleaf")
        self.setMinimumSize(900, 540)
        self._build()
        self._update_selection()
        self.timer = QTimer(self, interval=3000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.poll()

    # --- layout ---------------------------------------------------------------
    PAGES = [("overview", "Overview", "How your phone is doing"),
             ("apps", "Apps", "Tick apps, then choose what to do with them"),
             ("battery", "Battery", "What drains it, why, and what helps"),
             ("changes", "What changed", "Differences between scans"),
             ("media", "Photos and videos", "Look through them, and find what you can let go"),
             ("videos", "Video analyzer", "Who is in a video and when, and moments by what they show"),
             ("documents", "Documents", "PDFs, office files and downloads: read them, clear them out"),
             ("storage", "Clean up", "Duplicates, large files and leftovers"),
             ("undo", "Undo and results", "What you changed, and whether it helped"),
             ("phone", "Phone tools", "Settings, switches, recording, maintenance and more")]

    def _build(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._sidebar())
        main = QVBoxLayout()
        main.setContentsMargins(26, 20, 26, 16)
        main.setSpacing(14)
        outer.addLayout(main, 1)

        head = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(1)
        self.title, self.subtitle = label("", "h1"), label("", "muted")
        words.addWidget(self.title)
        words.addWidget(self.subtitle)
        head.addLayout(words, 1)
        self.rate = button("", self.get_ratings, "",
                           "Downloads the UAD-ng community's removal ratings for system apps from GitHub")
        self._name_ratings_button()
        self.rescan = button("Rescan", self.scan)
        head.addWidget(self.rate)
        head.addWidget(self.rescan)
        main.addLayout(head)

        self.notice, box = card("notice", (14, 9, 14, 9))
        self.warning = label("", "", True)
        box.addWidget(self.warning)
        self.notice.hide()
        main.addWidget(self.notice)

        self.stack = QStackedWidget()
        main.addWidget(self.stack, 1)
        self.welcome = WelcomePage(self)
        self.stack.addWidget(self.welcome)
        self.tools = [ChangesTab(self), HistoryTab(self), StorageTab(self), RestoreTab(self), PhoneTab(self)]
        self.overview, self.battery_page, self.media = OverviewPage(self), BatteryPage(self), MediaPage(self)
        self.documents, self.videos = DocumentsPage(self), VideoPage(self)
        undo = QTabWidget()
        undo.addTab(self.tools[1], "Changes you made")
        undo.addTab(self.tools[3], "Removed system apps")
        self.pages = {"overview": self.overview, "apps": self._apps_tab(), "battery": self.battery_page,
                      "changes": self.tools[0], "media": self.media, "videos": self.videos, "documents": self.documents, "storage": self.tools[2], "undo": undo, "phone": self.tools[4]}
        for page in self.pages.values():
            self.stack.addWidget(page)

        self.progress = QProgressBar()
        self.progress.setFixedWidth(180)
        self.cancel = button("Stop", self._cancel, "link")
        self.statusBar().setSizeGripEnabled(False)
        self.statusBar().messageChanged.connect(lambda text: self.statusBar().setVisible(bool(text) or self.busy))
        self.statusBar().hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.statusBar().addPermanentWidget(self.cancel)
        self.progress.hide()
        self.cancel.hide()
        self.page = "overview"
        self.go("overview")

    def _sidebar(self) -> QWidget:
        side = QFrame(objectName="sidebar")
        side.setFixedWidth(232)
        box = QVBoxLayout(side)
        box.setContentsMargins(14, 18, 14, 12)
        box.setSpacing(2)
        brand = QHBoxLayout()
        brand.setContentsMargins(6, 0, 0, 10)
        brand.setSpacing(10)
        logo = label()
        pix = QPixmap(str(ASSETS / "trimleaf.png")).scaled(56, 56, transformMode=Qt.TransformationMode.SmoothTransformation)
        pix.setDevicePixelRatio(2)
        logo.setPixmap(pix)
        brand.addWidget(logo)
        brand.addWidget(label("Trimleaf", "brand"), 1)
        box.addLayout(brand)
        self.devices = QComboBox()
        self.devices.setPlaceholderText("No phone connected")
        self.devices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.devices.activated.connect(self._choose)
        box.addWidget(self.devices)
        self.summary = label("", "muted", True)
        self.summary.setContentsMargins(6, 2, 0, 8)
        box.addWidget(self.summary)
        self.nav = {}
        for key, name, _ in self.PAGES:
            b = button(name, lambda key=key: self.go(key), "nav")
            b.setCheckable(True)
            b.setProperty("glyph", key)
            b.setIconSize(QSize(17, 17))
            self.nav[key] = b
            box.addWidget(b)
        box.addStretch()
        self.wifi = button("Connect over Wi-Fi…", self.connect_wifi, "nav")
        self.wifi.setProperty("glyph", "wifi")
        self.theme_button = button("", self.toggle_theme, "nav")
        self.theme_button.setProperty("glyph", "theme")
        self.about = button("About", lambda: AboutDialog(self).exec(), "nav")
        self.about.setProperty("glyph", "about")
        for b in (self.wifi, self.theme_button, self.about):
            b.setIconSize(QSize(17, 17))
            box.addWidget(b)
        self._paint_icons()
        return side

    def _paint_icons(self):
        for b in (*self.nav.values(), self.wifi, self.theme_button, self.about):
            b.setIcon(icon(b.property("glyph"), theme.color("ink2")))
        self.theme_button.setText("Light mode" if theme.is_dark() else "Dark mode")

    def toggle_theme(self):
        mode = "light" if theme.is_dark() else "dark"
        theme.save_settings(theme=mode)
        theme.apply(QApplication.instance(), mode)
        self._paint_icons()
        for t in (self.tools[0], self.tools[1], self.overview, self.battery_page):
            t.scanned()  # these hold colours chosen when they were filled
        self._show_details()

    def go(self, key: str):
        self.page = key
        _, name, about = next(p for p in self.PAGES if p[0] == key)
        for k, b in self.nav.items():
            b.setChecked(k == key)
        self.title.setText(name)
        self.subtitle.setText(about)
        self.rate.setVisible(key == "apps")
        self._show_notice()
        if key == "media":
            self.media.ensure()
        elif key == "documents":
            self.documents.ensure()
        elif key == "videos":
            self.videos.ensure()
        self._place()

    def _show_notice(self):
        self.notice.setVisible(bool(self.warning.text() and self.snapshot) and self.page in ("overview", "apps", "battery"))

    def _place(self):
        """Without a scanned phone, every page is the welcome page, except the video analyzer: it also opens files from here."""
        self.welcome.show_state(self.busy, bool(self.device_list) and not self.phone)
        self.stack.setCurrentWidget(self.pages[self.page] if self.snapshot or self.page == "videos" else self.welcome)

    def show_preset(self, i: int):
        self.reset_filters()
        self.presets.setCurrentRow(i)
        self.go("apps")

    def show_consumer(self, uid: int):
        self.battery_page.select(uid)
        self.go("battery")

    def _apps_tab(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        self.auto_kind = False
        self.model = AppModel()
        self.proxy = AppFilter(self.model)

        bar = QHBoxLayout()
        self.search = QLineEdit(placeholderText="Search name or package")
        self.search.setClearButtonEnabled(True)
        self.kind = QComboBox()
        for text, value in (("My apps", "user"), ("System apps", "system"), ("All apps", "all")):
            self.kind.addItem(text, value)
        self.more_filters = button("Filters", self._toggle_filters)
        self.export = button("Export list…", self.export_csv)
        bar.addWidget(self.search, 1)
        for w in (self.kind, self.more_filters, self.export):
            bar.addWidget(w)
        box.addLayout(bar)

        self.unused = QSpinBox(maximum=3650, specialValueText="any", suffix=" days")
        self.battery = QDoubleSpinBox(maximum=100, decimals=1, singleStep=0.5, specialValueText="any", suffix=" %")
        self.min_size = QSpinBox(maximum=100000, singleStep=50, specialValueText="any", suffix=" MB")
        self.access = QComboBox()
        self.access.addItem("Any access", "")
        self.access.addItem("Any critical access", "critical")
        for a in CATALOGUE:
            self.access.addItem(a.label, a.key)
        self.filters, inner = card(margins=(16, 11, 12, 11))
        row = QHBoxLayout()
        row.setSpacing(10)
        for text, w in (("Unused for", self.unused), ("Battery at least", self.battery), ("Size at least", self.min_size)):
            w.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            w.setFixedWidth(92)
            row.addWidget(label(text, "muted"))
            row.addWidget(w)
            w.valueChanged.connect(self.refilter)
        row.addWidget(self.access)
        row.addStretch()
        row.addWidget(button("Reset", self.reset_filters, "link"))
        inner.addLayout(row)
        self.filters.hide()
        box.addWidget(self.filters)
        self.search.textChanged.connect(self.refilter)
        self.kind.currentIndexChanged.connect(self.refilter)
        self.access.currentIndexChanged.connect(self.refilter)

        self.presets = PresetBar(PRESETS)
        self.presets.currentRowChanged.connect(self._choose_preset)
        box.addWidget(self.presets)

        self.table = AppTable(objectName="flush")
        self.table.setModel(self.proxy)
        self.delegate = RowDelegate(self.table)
        self.table.setItemDelegate(self.delegate)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(APP, Qt.SortOrder.AscendingOrder)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(RowDelegate.HEIGHT)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setHighlightSections(False)
        for col, width in ((OPENED, 118), (BATTERY, 82), (SIZE, 78), (ALERTS, 88), (ACCESS, 205), (REMOVAL, 96),
                           (STATUS, 130), (INSTALLED, 95)):
            head.resizeSection(col, width)
        head.setMinimumSectionSize(60)
        head.setSectionResizeMode(APP, QHeaderView.ResizeMode.Stretch)
        for col in (PACKAGE, INSTALLED, STATUS):  # shown under the name and in the details
            self.table.setColumnHidden(col, True)
        self.table.selectionModel().currentRowChanged.connect(self._show_details)
        self.model.checked_changed.connect(self._update_selection)
        left, inner = card(margins=(2, 2, 2, 8))
        inner.addWidget(self.table)

        self.details = QTextBrowser(objectName="flush")
        side, side_box = card(margins=(14, 12, 10, 14))
        side_box.addWidget(self.details)
        row = QHBoxLayout()
        self.why = button("Battery details", self._show_why)
        self.on_phone = button("Open on phone", self._open_on_phone, "", "Opens this app's settings on the phone")
        row.addWidget(self.why)
        row.addWidget(self.on_phone)
        side_box.addLayout(row)
        side.setMinimumWidth(280)
        self.side = side
        split = QSplitter()
        split.setHandleWidth(14)
        split.addWidget(left)
        split.addWidget(side)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 1)
        split.setSizes([800, 290])
        box.addWidget(split, 1)

        self.action_bar = QFrame(objectName="actionbar")
        row = QHBoxLayout(self.action_bar)
        row.setContentsMargins(14, 9, 10, 9)
        self.tick_all = button("Tick all shown", lambda: self.model.set_checked(
            [a.package for a in self.proxy.shown()], True), "link")
        self.untick = button("Untick all", lambda: self.model.set_checked(list(self.model.checked), False), "link")
        self.selected = label()
        row.addWidget(self.selected)
        row.addWidget(self.tick_all)
        row.addWidget(self.untick)
        row.addStretch()
        self.action_buttons = []

        def add(text, slot, tip, name=""):
            b = button(text, slot, name, tip)
            row.addWidget(b)
            self.action_buttons.append(b)
            return b
        add("Remove access…", self.revoke, "Take away permissions and special access")
        add("Limit background…", lambda: self.limit(True), "Stop them running and using battery in the background")
        more = add("More", lambda: None, "", "menu")
        menu = QMenu(more)
        for text, slot in (("Remove unused access…", self.revoke_idle), (None, None),
                           ("Uninstall but keep data…", lambda: self.uninstall(True)),
                           ("Clear data…", self.clear_data), ("Force stop", self.force_stop), (None, None),
                           ("Disable…", lambda: self.enable(False)), ("Enable", lambda: self.enable(True)),
                           ("Allow background again", lambda: self.limit(False)), (None, None),
                           ("Silence notifications…", lambda: self.silence(True)),
                           ("Allow notifications", lambda: self.silence(False)), (None, None),
                           ("Save APKs to computer", self.backup)):
            if text:
                menu.addAction(text).triggered.connect(lambda _=False, s=slot: s())
            else:
                menu.addSeparator()
        more.setMenu(menu)
        add("Uninstall…", self.uninstall, "Remove the apps and everything they stored", "danger")
        box.addWidget(self.action_bar)
        return page

    # --- window placement -----------------------------------------------------
    def place(self):
        """Open where it was left, or centred; always inside a screen that exists now."""
        saved = theme.load_settings().get("window")
        if not (isinstance(saved, str) and self.restoreGeometry(QByteArray.fromBase64(saved.encode()))):
            area = (self.screen() or QApplication.primaryScreen()).availableGeometry()
            self.resize(min(1360, area.width() * 9 // 10), min(860, area.height() * 9 // 10))
            self.move(area.center() - self.rect().center())
        taskbar.claim_window(int(self.winId()))
        self.show()
        QTimer.singleShot(0, self.fit)  # the title bar's height is only known once shown
        self.windowHandle().screenChanged.connect(lambda _: QTimer.singleShot(400, self.fit))

    def fit(self):
        if self.isMaximized() or self.isFullScreen() or self.isMinimized():
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            QTimer.singleShot(300, self.fit)  # still being dragged
            return
        area, frame, inner = self.screen().availableGeometry(), self.frameGeometry(), self.geometry()
        extra_w, extra_h = frame.width() - inner.width(), frame.height() - inner.height()
        w, h = min(inner.width(), area.width() - extra_w), min(inner.height(), area.height() - extra_h)
        if (w, h) != (inner.width(), inner.height()):
            self.resize(w, h)
        x = max(area.x(), min(frame.x(), area.x() + area.width() - w - extra_w))
        y = max(area.y(), min(frame.y(), area.y() + area.height() - h - extra_h))
        if (x, y) != (frame.x(), frame.y()):
            self.move(x, y)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.side.setVisible(self.width() >= 1180)  # the list matters more than the details

    def closeEvent(self, e):
        theme.save_settings(window=bytes(self.saveGeometry().toBase64()).decode())
        self.media.shut()
        self.videos.shut()
        clear_temp()
        super().closeEvent(e)

    def _toggle_filters(self):
        self.filters.setVisible(self.filters.isHidden())

    def _show_why(self):
        app = self.current()
        if app:
            self.show_consumer(app.uid)

    # --- battery fixes --------------------------------------------------------
    def apply_fixes(self, fixes: list[tuple[App, str]]):
        if not fixes or not self.ready():
            return
        n = len({a.package for a, _ in fixes})
        items = [f"{a.name}: {FIX_LABELS[k]}" for a, k in fixes]
        effects = "\n".join(f"• {FIX_LABELS[k]}: {FIX_TEXT[k]}" for k in dict.fromkeys(k for _, k in fixes))
        if not self.confirm("Save battery", f"Make {count(len(fixes), 'change')} to {count(n, 'app')}? You can undo each one later."
                            f"\n\n{effects}", items, "Apply"):
            return
        target = self.target()

        def work(fix):
            app, kind = fix
            if kind == "bglocation":
                return changes.perform(target, "revoke", app, {"bglocation"})
            return changes.perform(target, kind, app)
        self.bulk("Save battery", fixes, work, lambda f: f"{f[0].package}: {FIX_LABELS[f[1]]}")

    def apply_tip(self, tip):
        if self.ready():
            target, old = self.target(), self.snapshot.settings[tip.key]
            self.quick("Changing the setting…", tip.title, lambda: changes.change_setting(target, tip, old), rescan=True)

    # --- devices and scanning -------------------------------------------------
    def poll(self):
        if self.busy or self.polling:
            return
        self.polling = True

        def failed(text):
            self.polling = False
            self.statusBar().showMessage(f"adb: {text}")
        Task(lambda _: self.adb.devices(), self._devices, failed).start()

    def _devices(self, devices):
        self.polling = False
        if self.busy:
            return
        self.device_list = devices
        current = self.phone.serial if self.phone else None
        rows = [(d.label, d.serial) for d in devices]
        shown = [(self.devices.itemText(i), self.devices.itemData(i)) for i in range(self.devices.count())]
        if rows != shown and not self.devices.view().isVisible():
            self.devices.clear()
            for label, serial in rows:
                self.devices.addItem(label, serial)
        ready = [d.serial for d in devices if d.ready]
        if current in ready:
            self.devices.setCurrentIndex(self.devices.findData(current))
        elif current:
            self._set_phone(None)
            self.summary.setText("The phone disconnected.")
        if not self.snapshot:
            self._place()
        if not self.phone and ready:
            self._set_phone(ready[0])

    def _choose(self, _):
        serial = self.devices.currentData()
        if any(d.serial == serial and d.ready for d in self.device_list):
            if not self.phone or serial != self.phone.serial:
                self._set_phone(serial)
        elif serial:
            QMessageBox.information(self, "Phone not ready", "Unlock the phone and accept the "
                                    "“Allow USB debugging” prompt, then wait a moment.")

    def _set_phone(self, serial: str | None):
        self.phone = Phone(self.adb, serial) if serial else None
        self.snapshot, self.memory, self.effects = None, None, {}
        self.model.set_apps([], keep_checked=False)
        self.details.clear()
        self.notice.hide()
        self.summary.clear()
        self._place()
        for t in (*self.tools, self.overview, self.battery_page, self.media, self.documents):
            t.scanned()
        if serial:
            self.devices.setCurrentIndex(self.devices.findData(serial))
            self.scan()

    def connect_wifi(self):
        serial = self.devices.currentData()
        device = next((d for d in self.device_list if d.serial == serial), None)
        ConnectDialog(self.adb, device, self).exec()
        self.poll()

    def scan(self):
        if not self.phone:
            return
        phone = self.phone
        self.background("Scanning…", lambda emit: scan_and_remember(phone, emit),
                        lambda got: self.show_snapshot(*got))

    def target(self) -> changes.Target:
        return changes.Target(self.phone, self.snapshot.user, self.memory)

    def show_app(self, package: str):
        app = next((a for a in self.model.apps if a.package == package), None)
        if not app:
            self.statusBar().showMessage("That app is not on the phone any more.", 5000)
            return
        self.reset_filters()
        self.kind.setCurrentIndex(self.kind.findData("system" if app.system else "user"))
        row = self.proxy.mapFromSource(self.model.index(self.model.apps.index(app), 0)).row()
        self.go("apps")
        self.table.selectRow(row)
        self.table.scrollTo(self.proxy.index(row, 0))

    def show_snapshot(self, s: Snapshot, memory: PhoneMemory | None = None, effects: dict | None = None):
        self.snapshot, self.memory, self.effects = s, memory, effects or {}
        ratings.apply(s.apps, self.ratings)
        self.model.set_apps(s.apps, keep_checked=True)
        self.summary.setText(f"{s.model}, Android {s.android}")
        self.delegate.scale = max((a.battery_pct or 0 for a in s.apps if a.shared_uid == 1), default=0) or 1
        notes = list(s.warnings)
        if s.history_start and (s.now - s.history_start).days < 30:
            notes.append(f"The phone's usage records only go back to {human_date(s.history_start)}, "
                         "so older inactivity cannot be proven yet.")
        self.warning.setText("\n".join(notes))
        self._show_notice()
        for t in (*self.tools, self.overview, self.battery_page, self.media, self.documents):
            t.scanned()
        self.refilter()
        self._place()
        self.details.clear()

    def _name_ratings_button(self):
        self.rate.setText("Update ratings" if self.ratings else "Get removal ratings")

    def get_ratings(self):
        def done(found):
            self.ratings = found
            self._name_ratings_button()
            if self.snapshot:
                ratings.apply(self.snapshot.apps, found)
                self.model.set_apps(self.snapshot.apps, keep_checked=True)
                self.refilter()
            self.statusBar().showMessage(f"Ratings loaded for {len(found)} packages", 8000)
        self.background("Downloading ratings…", lambda _: ratings.download(), done)

    # --- filtering ------------------------------------------------------------
    def _choose_preset(self, row):
        # Presets about system apps switch the list there, and back again afterwards.
        kind = PRESETS[row].kind
        if kind or self.auto_kind:
            self.kind.setCurrentIndex(self.kind.findData(kind or "user"))
        self.auto_kind = bool(kind)
        self.refilter()

    def criteria(self) -> Criteria:
        return Criteria(self.search.text(), self.kind.currentData(), self.unused.value(), self.battery.value(),
                        self.min_size.value(), self.access.currentData())

    def refilter(self, *_):
        c = self.criteria()
        self.proxy.apply(c, PRESETS[self.presets.currentRow()])
        for i, p in enumerate(PRESETS):
            own = replace(c, kind=p.kind) if p.kind else c
            n = sum(p.test(a) and matches(a, own) for a in self.model.apps)
            self.presets.set_count(i, p.label, n, bool(self.snapshot))
        self.table.setColumnHidden(REMOVAL, self.kind.currentData() == "user")
        self.table.fit_columns()
        self._update_selection()

    def reset_filters(self):
        self.search.clear()
        self.kind.setCurrentIndex(0)
        self.access.setCurrentIndex(0)
        for w in (self.unused, self.battery, self.min_size):
            w.setValue(0)
        self.presets.setCurrentRow(0)

    def picked(self) -> list[App]:
        return [a for a in self.model.apps if a.package in self.model.checked]

    def _update_selection(self):
        apps = self.picked()
        hidden = sum(not self.proxy.accepts(a) for a in apps)
        text = "Tick apps to act on them."
        if apps:
            text = f"<b>{len(apps)} ticked</b>, {human_size(sum(a.size or 0 for a in apps))}"
            if hidden:
                text += f" <span style='color:{theme.T['warn']}'>({hidden} hidden by the filter)</span>"
        self.selected.setText(text)
        for b in self.action_buttons:
            b.setEnabled(bool(apps) and not self.busy)
        for b in (self.tick_all, self.untick, self.export, self.rescan):
            b.setEnabled(bool(self.snapshot) and not self.busy)
        self.on_phone.setEnabled(self.current() is not None and not self.busy)
        self.why.setEnabled(self.current() is not None)
        self.untick.setVisible(bool(apps))
        for b in self.action_buttons:
            b.setVisible(bool(apps))
        self.devices.setEnabled(not self.busy)
        self.wifi.setEnabled(not self.busy)
        self.rate.setEnabled(not self.busy)

    def current(self) -> App | None:
        i = self.table.currentIndex()
        return self.model.apps[self.proxy.mapToSource(i).row()] if i.isValid() else None

    def _show_details(self, *_):
        a = self.current()
        self.on_phone.setEnabled(a is not None and not self.busy)
        self.why.setEnabled(a is not None)
        if not a:
            self.details.setHtml(f"<p style='color:{theme.T['ink2']}'>Pick an app to see its details.</p>")
            return
        rows = [("Version", a.version), ("Installed", human_date(a.first_install)),
                ("From", "Preinstalled" if a.system else a.installer or "unknown source (APK)"),
                ("Built for", f"Android API {a.target_sdk}"), ("Last opened", opened_text(a)),
                ("Last active", human_date(a.last_active) + " (any background work)" if a.last_active else "no record"),
                ("Battery", battery_text(a) + (f" ({a.battery_mah:.1f} mAh)" if a.battery_mah else "")),
                ("In background", f"{a.background_mah:.1f} mAh" if a.background_mah is not None else "not reported"),
                ("Size", human_size(a.size) + (" (app only)" if a.apk_size_only else "")),
                ("Cache", human_size(a.cache)), ("Alerts", "unknown" if a.interruptions is None else f"{a.interruptions} in the last 24 hours"),
                ("Status", a.status or "Normal")]
        if a.system:
            rows.append(("Removal", a.removal))
        out = [f"<h3>{html.escape(a.name)}</h3><p>{html.escape(a.package)}</p>"]
        if a.protected:
            out.append(f"<p style='color:{theme.T['warn']}'>Protected: {a.protected}.</p>")
        out.append("<table cellpadding='2'>" + "".join(
            f"<tr><td><b>{k}</b></td><td>{html.escape(v)}</td></tr>" for k, v in rows) + "</table><h4>Access</h4>")
        lines = []
        for key, item in BY_KEY.items():
            if key in a.access:
                mark = f"color:{theme.T['bad']}" if item.critical else ""
                used = a.access_used.get(key)
                note = f"<br>last used {human_date(used)}" if used else \
                    "<br><b>no recorded use</b>" if key in a.idle_access else ""
                lines.append(f"<li><span style='{mark}'>{item.label}</span>{': ' + item.why if item.why else ''}"
                             f"{note}</li>")
        out.append(f"<ul>{''.join(lines)}</ul>" if lines else "<p>No sensitive access.</p>")
        if a.about:
            out.append(f"<h4>What it is</h4><p>{html.escape(a.about).replace(chr(10), '<br>')}</p>"
                       f"<p style='color:{theme.T['ink2']}'>Source: UAD-ng</p>")
        self.details.setHtml("".join(out))

    # --- running work ---------------------------------------------------------
    def ready(self) -> bool:
        if self.busy:
            self.statusBar().showMessage("Wait for the current job to finish.", 4000)
        elif not self.phone or not self.snapshot:
            self.statusBar().showMessage("Connect a phone first.", 4000)
        else:
            return True
        return False

    def _set_busy(self, on: bool, message=""):
        self.busy = on
        self.progress.setVisible(on)
        self.progress.setRange(0, 0)
        self.cancel.setVisible(False)
        self.statusBar().showMessage(message)
        if not self.snapshot:
            self._place()
        self._update_selection()

    def background(self, label, fn, done, stoppable=False):
        if self.busy:
            return
        self.stop = False
        self._set_busy(True, label)
        self.cancel.setEnabled(stoppable)
        self.cancel.setVisible(stoppable)

        def ok(result):
            self._set_busy(False)
            done(result)

        def failed(text):
            self._set_busy(False)
            QMessageBox.warning(self, "That did not work", text)
        Task(fn, ok, failed, lambda text: self.statusBar().showMessage(str(text))).start()

    def quick(self, label, action, fn, rescan=False):
        serial = self.phone.serial

        def work(_):
            r = fn()
            actions.log(serial, action, "phone", r)
            return r

        def done(r: Result):
            if r.ok:
                self.statusBar().showMessage(r.output.strip() or "Done", 8000)
            else:
                QMessageBox.warning(self, "That did not work", actions.explain(r.output))
            if rescan:
                self.scan()
        self.background(label, work, done)

    def bulk(self, action, items, work, title, rescan=True, finished=None):
        if self.busy or not items:
            return
        serial = self.phone.serial

        def done(results):
            if finished:
                finished(results)
            if len(results) < len(items) or any(not r.ok for _, r in results):
                ResultsDialog(action, results, len(items), self).exec()
            else:
                self.statusBar().showMessage(f"{action}: all {len(results)} done", 8000)
            if rescan:
                self.scan()

        def run(emit):
            return actions.run_bulk(items, work, title, serial, action,
                                    lambda i, n, t: emit(f"{action} {i + 1} of {n}: {t}"), lambda: self.stop)
        self.background(f"{action}…", run, done, stoppable=True)

    def _cancel(self):
        self.stop = True
        self.cancel.setEnabled(False)
        self.statusBar().showMessage("Stopping after the current item…")

    def confirm(self, title, message, items, button, **kw):
        d = ConfirmDialog(title, message, items, button, parent=self, **kw)
        return d if d.exec() else None

    # --- app actions ----------------------------------------------------------
    def _targets(self, title, message, button, **kw):
        """Confirm, then return (apps, dialog); protected apps are left out."""
        if not self.ready():
            return None
        apps = self.picked()
        allowed = [a for a in apps if not a.protected]
        warnings = kw.pop("warnings", [])
        roles = [f"{a.name} is your {r}" for a in allowed for r in a.roles]
        if roles:
            warnings = [*warnings, "Careful: " + "; ".join(roles) + "."]
        system = [a for a in allowed if a.system]
        if system and kw.pop("guard_system", False):
            kw["must_tick"] = f"I understand that {len(system)} of these are system apps and features may stop working"
            warnings = [*warnings, *self._removal_warnings(allowed)]
        kw.pop("guard_system", None)
        d = self.confirm(title, message.format(apps=count(len(allowed), "app")),
                         [f"{a.name}   ({a.package})" + (f"   {a.removal}" if a.system else "") for a in allowed], button,
                         skipped=[f"{a.name} ({a.protected})" for a in apps if a.protected], warnings=warnings, **kw)
        return (allowed, d) if d else None

    def _removal_warnings(self, apps: list[App]) -> list[str]:
        out = []
        for level, text in (("High risk", "High risk, may break important features"),
                            ("Unrated", "No removal rating, so the effect is unknown")):
            names = [a.name for a in apps if a.removal == level]
            if names:
                out.append(f"{text}: {', '.join(names)}.")
        going = {a.package for a in apps}
        staying = {a.package: a.name for a in self.model.apps if a.enabled and a.package not in going}
        for a in apps:
            users = [staying[p] for p in a.needed_by if p in staying]
            if users:
                out.append(f"{a.name} is needed by {', '.join(users)}.")
        return out

    def _on_apps(self, kind, apps, keys=lambda a: set(), backup=False, **kw):
        target = self.target()
        self.bulk(changes.LABELS[kind], apps, lambda a: changes.perform(target, kind, a, keys(a), backup),
                  lambda a: a.package, **kw)

    def uninstall(self, keep_data=False):
        what = ("Remove {apps} but leave their data on the phone, for a later reinstall?" if keep_data else
                "Remove {apps} and all their data? Anything not backed up online, such as chats, "
                "notes or saves, is lost.")
        warnings = []
        if any(a.system for a in self.picked()):
            warnings.append("System apps can be put back from the “Removed system apps” tab.")
        if any(a.never_opened for a in self.picked()):
            warnings.append("Some of these have no usage record. Widgets and background helpers can be in use "
                            "without ever being opened.")
        got = self._targets("Uninstall", what, "Uninstall", backup=True, guard_system=True, warnings=warnings)
        if not got:
            return
        apps, dialog = got
        self._on_apps("uninstall_keep" if keep_data else "uninstall", apps, backup=dialog.backup.isChecked())

    def clear_data(self):
        got = self._targets("Clear data", "Reset {apps} to how they were when first installed? Accounts, "
                            "settings and files inside them are lost.", "Clear data", guard_system=True)
        if got:
            self._on_apps("clear_data", got[0])

    def enable(self, on):
        if on:
            if self.ready():
                self._on_apps("enable", [a for a in self.picked() if not a.enabled])
            return
        got = self._targets("Disable", "Disable {apps}? They stop running and disappear from the home screen, "
                            "but keep their data. You can enable them again here.", "Disable", guard_system=True)
        if got:
            self._on_apps("disable", got[0])

    def force_stop(self):
        if self.ready():
            self._on_apps("force_stop", self.picked())

    def limit(self, on):
        if on:
            got = self._targets("Limit background", "Stop {apps} from running in the background? Their "
                                "notifications may arrive late or not at all.", "Limit")
            if got:
                self._on_apps("limit", got[0])
        elif self.ready():
            self._on_apps("unlimit", [a for a in self.picked() if a.background_restricted])

    def revoke(self):
        if not self.ready():
            return
        apps = [a for a in self.picked() if not a.protected]
        d = RevokeDialog(apps, self)
        if d.exec():
            keys = d.chosen()
            self._on_apps("revoke", [a for a in apps if a.access & keys], lambda a: keys)

    def revoke_idle(self):
        if not self.ready():
            return
        apps = [a for a in self.picked() if a.idle_access and not a.protected]
        if not apps:
            QMessageBox.information(self, "Nothing unused", "None of the ticked apps holds access that has gone unused "
                                    "for 90 days. Apps installed in the last 14 days are left out.")
            return
        items = [f"{a.name}: {', '.join(BY_KEY[k].label for k in BY_KEY if k in a.idle_access)}" for a in apps]
        if self.confirm("Remove unused access", f"Take away access that {count(len(apps), 'app')} hold but have no recorded use "
                        "of in 90 days? You can undo this later.", items, "Remove access"):
            self._on_apps("revoke", apps, lambda a: a.idle_access)

    def silence(self, on):
        if not on:
            if self.ready():
                self._on_apps("unsilence", [a for a in self.picked() if not a.notifications_on])
            return
        got = self._targets("Silence notifications", "Turn off all notifications from {apps}? This includes important "
                            "ones, such as messages, calls or bank alerts.", "Silence")
        if got:
            self._on_apps("silence", got[0])

    def backup(self):
        if self.ready():
            phone, user = self.phone, self.snapshot.user
            self.bulk("Save APK", self.picked(), lambda a: actions.backup_apk(phone, a, user), lambda a: a.package,
                      rescan=False, finished=lambda _: QMessageBox.information(self, "Saved", f"APKs are in {actions.BACKUPS}"))

    def _open_on_phone(self):
        app = self.current()
        if app and self.ready():
            phone = self.phone
            self.quick("Opening on the phone…", "open settings", lambda: actions.open_app_info(phone, app))

    def export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export the shown list", "apps.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["Name", "Package", "Type", "Last opened", "Days unused", "No usage record", "Battery %",
                            "Size bytes", "Access", "Installer", "Installed", "Status", "Removal",
                            "Alerts in 24 hours", "Access not used"])
                for a in self.proxy.shown():
                    w.writerow([a.name, a.package, "system" if a.system else "user", a.last_opened or "",
                                "" if a.days_unused is None else a.days_unused, a.never_opened,
                                "" if a.battery_pct is None else round(a.battery_pct, 2), a.size or "",
                                "; ".join(BY_KEY[k].label for k in BY_KEY if k in a.access), a.installer,
                                a.first_install or "", a.status, a.removal,
                                "" if a.interruptions is None else a.interruptions,
                                "; ".join(BY_KEY[k].label for k in BY_KEY if k in a.idle_access)])
        except OSError as e:
            QMessageBox.warning(self, "Could not save", str(e))
        else:
            self.statusBar().showMessage(f"Saved {path}", 8000)


def main() -> int:
    taskbar.claim_process()
    app = QApplication(sys.argv)
    app.setApplicationName("Trimleaf")
    app.setWindowIcon(QIcon(str(ASSETS / "trimleaf.ico")))
    app.setStyle("Fusion")
    theme.apply(app, theme.load_mode())
    if "--self-check" in sys.argv:
        return self_check(sys.argv[-1])
    if not accepted():
        return 0
    try:
        adb = Adb()
    except AdbError:
        if not AdbDialog().exec():
            return 1
        adb = Adb()
    window = Window(adb)
    window.place()
    return app.exec()


def self_check(report: str) -> int:
    """For the packaged build: load every page and bundled file without a phone, and write what happened."""
    import traceback
    try:
        import onnxruntime
        import PyQt6.QtMultimediaWidgets  # noqa: F401
        import PyQt6.QtPdfWidgets  # noqa: F401

        from ..onphone import DEX

        class NoPhone:
            def devices(self):
                return []
        window = Window(NoPhone())
        for key in window.pages:
            window.go(key)
        assert "CPUExecutionProvider" in onnxruntime.get_available_providers()
        # With the models at hand, use them for real.
        import numpy as np

        from .. import faces, scenes
        if faces.installed():
            assert faces.find(np.zeros((640, 640, 3), np.uint8), .6).shape == (0, 15)
            assert faces.read(np.zeros((192, 192, 3), np.uint8), np.arange(15.0)).shape == (128,)
        if scenes.installed():
            assert abs(float(scenes.meaning("car") @ scenes.meaning("car")) - .3) < .3 and scenes.whole(
                (ASSETS / "trimleaf.png").read_bytes()).shape == (scenes.SIZE,)
            assert scenes.closer((ASSETS / "trimleaf.png").read_bytes()).shape == (4, scenes.SIZE)
        from PyQt6.QtGui import QImage

        from .. import film, reader, videos, vision
        film._load()    # the video libraries that come with Qt
        if faces.installed() and scenes.installed():
            seen = videos.examine(0, np.zeros((360, 640, 3), np.uint8), True)
            assert seen.whole.shape == (scenes.SIZE,) and not seen.faces and seen.still
        if vision.installed(scenes.LANGUAGES):
            assert len(scenes.Pieces()("گاڑی")) > 2
        if reader.installed():
            assert reader.read(QImage(str(ASSETS / "trimleaf.png"))) is not None
        assert len((ASSETS / "letters.txt").read_text(encoding="utf-8").split("\n")) == 18708
        assert DEX.stat().st_size > 5000 and not QApplication.windowIcon().isNull()
        assert not window.nav["apps"].icon().isNull()
        text, code = "ok", 0
    except Exception:  # noqa: BLE001
        text, code = traceback.format_exc(), 1
    with open(report, "w", encoding="utf-8") as f:
        f.write(text)
    return code
