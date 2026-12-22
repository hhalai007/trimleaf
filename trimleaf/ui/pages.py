"""The overview and battery pages."""
from __future__ import annotations

from PyQt6.QtCore import QRect, QRectF, QSize, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QListWidget, QListWidgetItem, QScrollArea, QSplitter,
                             QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from ..battery import FIX_TEXT, PARTS, Consumer, tips
from ..changes import LABELS
from ..memory import compare
from ..models import PRESETS, Criteria, matches
from . import theme
from .common import human_date, human_size
from .tools import ToolTab
from .vitals import LivePanel, day_card, phone_card, sensor_card, storage_card
from .widgets import BarRow, Meter, button, card, clear, count, label, paint_avatar, paint_bar

FIX_LABELS = {**LABELS, "bglocation": "Stop background location"}


def scroller() -> tuple[QScrollArea, QVBoxLayout]:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    body = QWidget(objectName="scrollbody")
    area.setWidget(body)
    box = QVBoxLayout(body)
    box.setContentsMargins(0, 0, 8, 0)
    box.setSpacing(14)
    return area, box


class OverviewPage(ToolTab):
    FINDINGS = [
        ("Cleanup candidates", "{apps} you no longer use, still holding critical access"),
        ("Access it does not use", "{apps} with access that went unused for 90 days"),
        ("Noisy (10+ alerts a day)", "{apps} interrupted you 10 or more times in the last day"),
        ("Unused 90+ days", "{apps} not opened for three months"),
        ("Not from an app store", "{apps} that did not come from an app store"),
    ]

    def __init__(self, window):
        super().__init__(window)
        area, self.body = scroller()
        self.box.addWidget(area)

    def scanned(self):
        clear(self.body)
        w, s = self.window_, self.window_.snapshot
        if not s:
            return
        tiles = QHBoxLayout()
        tiles.setSpacing(14)

        def tile(name, value, note, share=None, color="mark"):
            f, box = card()
            box.addWidget(label(name, "muted"))
            box.addWidget(label(value, "value"))
            if share is not None:
                box.addWidget(Meter(share, color))
            box.addWidget(label(note, "muted"))
            box.addStretch()
            tiles.addWidget(f, 1)
        level = int(s.battery_level) if s.battery_level.isdigit() else None
        tile("Battery", f"{level}%" if level is not None else "unknown",
             f"{s.battery_temp}°C" if s.battery_temp else "", None if level is None else level / 100,
             "bad" if level is not None and level <= 15 else "mark")
        if s.storage_total:
            used = 1 - s.storage_free / s.storage_total
            tile("Free storage", human_size(s.storage_free), f"{used:.0%} of {human_size(s.storage_total)} used", used,
                 "bad" if used >= .95 else "warn" if used >= .85 else "mark")
        mine = [a for a in s.apps if not a.system]
        tile("Your apps", str(len(mine)), f"plus {len(s.apps) - len(mine)} system apps")
        if s.screen_hours is not None and s.battery_hours:
            tile("Screen time on battery", f"{s.screen_hours:.1f} h", f"of {s.battery_hours:.0f} h on battery")
        self.body.addLayout(tiles)
        if w.phone:
            self.body.addWidget(LivePanel(w))

        columns = QHBoxLayout()
        columns.setSpacing(14)
        f, box = card()
        box.addWidget(label("Worth your attention", "h2"))
        rows = 0

        def finding(text, note, slot):
            nonlocal rows
            rows += 1
            inset, inner = card("inset", (14, 10, 10, 10), 2)
            line = QHBoxLayout()
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(label(text, "h3", True))
            if note:
                words.addWidget(label(note, "muted", True))
            line.addLayout(words, 1)
            line.addWidget(button("Review", slot, "link"))
            inner.addLayout(line)
            box.addWidget(inset)
        fixes = [c for c in s.consumers if c.fixes]
        if fixes:
            finding(f"{count(len(fixes), 'app')} could use less battery", ", ".join(c.name for c in fixes[:4]),
                    lambda: w.go("battery"))
        alerts = self._important_changes()
        if alerts:
            finding(f"{count(len(alerts), 'important change')} since an earlier scan", alerts[0].name + ": " + alerts[0].text,
                    lambda: w.go("changes"))
        for name, text in self.FINDINGS:
            i = next(i for i, p in enumerate(PRESETS) if p.label == name)
            hits = [a for a in s.apps if matches(a, Criteria()) and PRESETS[i].test(a)]
            if hits:
                hits.sort(key=lambda a: -(a.size or 0))
                finding(text.format(apps=count(len(hits), "app")), ", ".join(a.name for a in hits[:4]), lambda i=i: w.show_preset(i))
        if not rows:
            box.addWidget(label("Nothing stands out. Your phone looks tidy.", "muted"))
        box.addStretch()
        columns.addWidget(f, 3)

        f, box = card()
        box.addWidget(label("Biggest battery users", "h2"))
        if s.consumers:
            box.addWidget(label(f"Share of all battery used since {human_date(s.stats_start)}", "muted", True))
            most = s.consumers[0].share or 1
            for c in s.consumers[:8]:
                box.addWidget(BarRow(c.name, c.share / most, f"{c.share:.1f}%", f"{c.name}\n{c.headline}",
                                     lambda c=c: w.show_consumer(c.uid)))
        else:
            box.addWidget(label("No figures yet. Use the phone unplugged for a while, then rescan.", "muted", True))
        box.addStretch()
        columns.addWidget(f, 2)
        self.body.addLayout(columns)
        if s.details:
            for left, right in ((day_card, storage_card), (phone_card, sensor_card)):
                columns = QHBoxLayout()
                columns.setSpacing(14)
                columns.addWidget(left(s), 3)
                columns.addWidget(right(s), 2)
                self.body.addLayout(columns)
        self.body.addStretch()

    def _important_changes(self):
        tab = self.window_.tools[0]
        t = tab.when.currentData()
        if t is None or not self.window_.memory:
            return []
        old, new = self.window_.memory.load_scan(t), self.window_.memory.load_scan(self.window_.memory.scan_times()[-1])
        return [d for d in compare(old, new) if d.level == 2] if old and new else []


class ConsumerDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.most = 1.0

    def sizeHint(self, option, index):
        return QSize(100, 62)

    def paint(self, p, option, index):
        c, r = index.data(Qt.ItemDataRole.UserRole), option.rect
        p.save()
        on = option.state & QStyle.StateFlag.State_Selected
        hover = option.state & QStyle.StateFlag.State_MouseOver
        p.setRenderHint(p.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.color("soft" if on else "hover" if hover else "surface"))
        p.drawRoundedRect(r.adjusted(4, 2, -4, -2), 9, 9)
        name = c.name if c else "Phone settings"
        paint_avatar(p, QRect(r.x() + 14, r.center().y() - 17, 34, 34), name, c.apps[0].package if c and c.apps else name)
        x, right = r.x() + 60, r.right() - 16
        value = f"{c.share:.1f}%" if c else ""
        font = QFont(p.font())
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(theme.color("ink"))
        vw = p.fontMetrics().horizontalAdvance(value) + 10
        elide = Qt.TextElideMode.ElideRight
        p.drawText(QRect(x, r.y() + 8, right - x - vw, 20), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(name, elide, right - x - vw))
        p.drawText(QRect(right - vw, r.y() + 8, vw, 20), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   value)
        font.setWeight(QFont.Weight.Normal)
        font.setPointSizeF(font.pointSizeF() - .75)
        p.setFont(font)
        p.setPen(theme.color("ink2"))
        fix = "Fix available" if c and c.fixes else ""
        fw = p.fontMetrics().horizontalAdvance(fix) + 10 if fix else 0
        p.drawText(QRect(x, r.y() + 27, right - x - fw, 17), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(c.headline if c else index.data(), elide, right - x - fw))
        if fix:
            p.setPen(theme.color("good"))
            p.drawText(QRect(right - fw, r.y() + 27, fw, 17), Qt.AlignmentFlag.AlignRight |
                       Qt.AlignmentFlag.AlignVCenter, fix)
        if c:
            paint_bar(p, QRectF(x, r.y() + 48, right - x, 4), c.share / self.most)
        p.restore()


class BatteryPage(ToolTab):
    def __init__(self, window):
        super().__init__(window)
        top, row = card(margins=(18, 12, 14, 12))
        line = QHBoxLayout()
        self.summary = label("", "muted", True)
        line.addWidget(self.summary, 1)
        self.fix_all = button("Apply recommended fixes…", self.apply_all, "primary")
        line.addWidget(self.fix_all)
        row.addLayout(line)
        self.box.addWidget(top)
        self.list = QListWidget(objectName="flush")
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.delegate = ConsumerDelegate(self.list)
        self.list.setItemDelegate(self.delegate)
        self.list.currentItemChanged.connect(lambda *_: self.show_detail())
        left, inner = card(margins=(4, 6, 4, 6))
        inner.addWidget(self.list)
        area, self.detail = scroller()
        split = QSplitter()
        split.setHandleWidth(14)
        split.addWidget(left)
        split.addWidget(area)
        split.setSizes([430, 560])
        split.setChildrenCollapsible(False)
        self.box.addWidget(split, 1)

    def scanned(self):
        s = self.window_.snapshot
        keep = self.current()
        self.list.blockSignals(True)
        self.list.clear()
        if s:
            advice = tips(s.settings)
            if advice:
                item = QListWidgetItem(f"{count(len(advice), 'way')} to save battery")
                self.list.addItem(item)
            for c in s.consumers[:80]:
                item = QListWidgetItem(c.name)
                item.setData(Qt.ItemDataRole.UserRole, c)
                self.list.addItem(item)
            self.delegate.most = s.consumers[0].share if s.consumers else 1
            if s.consumers:
                hours = f" over {s.battery_hours:.0f} hours on battery" if s.battery_hours else ""
                screen = f", {s.screen_hours:.1f} of them with the screen on" if s.screen_hours is not None else ""
                self.summary.setText(f"{s.battery_used:,.0f} mAh used since {human_date(s.stats_start)}{hours}{screen}. "
                                     "These are Android's own estimates. Pick an app to see why it drains.")
            else:
                self.summary.setText("Android has no battery figures yet. Use the phone unplugged, then rescan.")
        self.list.blockSignals(False)
        n = len(self.recommended())
        self.fix_all.setText(f"Apply {count(n, 'recommended fix', 'recommended fixes')}…" if n else "No fixes needed")
        self.fix_all.setEnabled(bool(n))
        self.select(keep.uid if keep else None)
        self.show_detail()

    def current(self) -> Consumer | None:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def select(self, uid):
        found = first = None
        for i in range(self.list.count()):
            c = self.list.item(i).data(Qt.ItemDataRole.UserRole)
            if c and first is None:
                first = i
            if c and c.uid == uid:
                found = i
        if self.list.count():
            self.list.setCurrentRow(found if found is not None else first or 0)

    def recommended(self):
        s = self.window_.snapshot
        return [(c.app, k) for c in s.consumers for k in c.fixes] if s else []

    def apply_all(self):
        self.window_.apply_fixes(self.recommended())

    def show_detail(self):
        clear(self.detail)
        w, c = self.window_, self.current()
        if not w.snapshot or not self.list.currentItem():
            return
        if c is None:
            self._phone_settings()
            return
        f, box = card()
        head = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(c.name, "h1", True))
        background = f", {c.background_mah:,.0f} mAh of it in the background" if c.background_mah is not None else ""
        words.addWidget(label(f"{c.share:.1f}% of all use: {c.mah:,.0f} mAh{background}", "muted", True))
        head.addLayout(words, 1)
        if c.app:
            head.addWidget(button("App details", lambda: w.show_app(c.app.package), "link"),
                           alignment=Qt.AlignmentFlag.AlignTop)
        box.addLayout(head)
        self.detail.addWidget(f)

        f, box = card()
        box.addWidget(label("Why it uses battery", "h2"))
        for r in c.reasons:
            inset, inner = card("inset", (14, 10, 14, 10), 2)
            line = QHBoxLayout()
            line.addWidget(label(r.title, "h3", True), 1)
            line.addWidget(label({2: "Main cause", 1: "Adds to it"}.get(r.level, ""), "muted"))
            inner.addLayout(line)
            inner.addWidget(label(r.text, "muted", True))
            box.addWidget(inset)
        if not c.reasons:
            box.addWidget(label("No single cause stands out.", "muted"))
        self.detail.addWidget(f)

        f, box = card()
        box.addWidget(label("What you can do", "h2"))
        if c.note:
            box.addWidget(label(c.note, "muted", True))
        for title, kinds, name in (("Recommended", c.fixes, "primary"), ("Possible, with a cost", c.options, "")):
            if kinds:
                box.addWidget(label(title, "h3"))
            for k in kinds:
                line = QHBoxLayout()
                words = QVBoxLayout()
                words.setSpacing(1)
                words.addWidget(label(FIX_LABELS[k]))
                words.addWidget(label(FIX_TEXT[k], "muted", True))
                line.addLayout(words, 1)
                line.addWidget(button("Apply…", lambda k=k: w.apply_fixes([(c.app, k)]), name))
                box.addLayout(line)
        if not (c.fixes or c.options or c.note):
            box.addWidget(label("No fix is needed.", "muted"))
        self.detail.addWidget(f)

        parts = sorted(((v, k) for k, v in c.detail.parts.items() if v >= 0.01 * c.mah), reverse=True)
        if parts:
            f, box = card()
            box.addWidget(label("Where the energy went", "h2"))
            box.addWidget(label("mAh by part of the phone", "muted"))
            for v, k in parts:
                bg = c.detail.background.get(k, 0)
                box.addWidget(BarRow(PARTS[k], v / parts[0][0], f"{v:,.1f}",
                                     f"{PARTS[k]}: {v:,.1f} mAh, {bg:,.1f} of it in the background"))
            self.detail.addWidget(f)
        self.detail.addStretch()

    def _phone_settings(self):
        w = self.window_
        f, box = card()
        box.addWidget(label("Phone settings", "h1"))
        box.addWidget(label("These affect the whole phone. Each one can be undone from “Undo and results”.", "muted", True))
        for t in tips(w.snapshot.settings):
            inset, inner = card("inset", (14, 10, 12, 10), 2)
            line = QHBoxLayout()
            words = QVBoxLayout()
            words.setSpacing(2)
            words.addWidget(label(t.title, "h3", True))
            words.addWidget(label(t.text, "muted", True))
            line.addLayout(words, 1)
            line.addWidget(button("Apply", lambda t=t: w.apply_tip(t), "primary"))
            inner.addLayout(line)
            box.addWidget(inset)
        self.detail.addWidget(f)
        self.detail.addStretch()


class WelcomePage(QWidget):
    def __init__(self, window):
        super().__init__()
        grid = QGridLayout(self)
        f, box = card(margins=(34, 30, 34, 30), spacing=12)
        f.setFixedWidth(560)
        self.title = label("Connect your phone", "h1", True)
        box.addWidget(self.title)
        self.text = label("", "muted", True)
        box.addWidget(self.text)
        for n, text in enumerate((
                "On the phone, open <b>Settings &gt; About phone</b> and tap <b>Build number</b> seven times.",
                "In <b>Developer options</b>, turn on <b>USB debugging</b>.",
                "Plug the phone in, unlock it and tap <b>Allow</b>. Scanning starts by itself."), 1):
            row = QHBoxLayout()
            number = label(str(n), "h2")
            number.setFixedWidth(22)
            row.addWidget(number, alignment=Qt.AlignmentFlag.AlignTop)
            row.addWidget(label(text, "", True), 1)
            box.addLayout(row)
        box.addWidget(button("Connect over Wi-Fi instead…", window.connect_wifi, "primary"),
                      alignment=Qt.AlignmentFlag.AlignLeft)
        box.addWidget(label("Scanning only reads. Nothing on the phone changes until you choose it.", "muted", True))
        grid.addWidget(f, 0, 0, Qt.AlignmentFlag.AlignCenter)

    def show_state(self, scanning: bool, waiting: bool):
        self.title.setText("Reading your phone…" if scanning else "Connect your phone")
        self.text.setText("This takes about 10 to 20 seconds." if scanning else
                          "Unlock the phone and accept the “Allow USB debugging” prompt." if waiting else
                          "Use a USB cable the first time. It is the simplest way.")
