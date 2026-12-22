"""Overview cards about the phone itself: live readings, the last 24 hours, storage, sensors and hardware."""
from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timedelta

from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout, QHeaderView, QTableWidget, QToolTip, QVBoxLayout, QWidget

from .. import vitals
from ..models import Snapshot, friendly_name
from ..onphone import Senses
from . import theme
from .common import SortItem, Task, human_size
from .widgets import BarRow, Meter, button, card, count, label

EVERY = 3000    # ms between readings
KEPT = 60       # readings in a line: three minutes
LEAST = {"accelerometer": 2, "linear_acceleration": 2, "gravity": 1, "gyroscope": 1, "magnetic_field": 10, "orientation": 20, "light": 10,
         "pressure": .5, "proximity": 5, "step_counter": 10, "hinge_angle": 20}   # smallest change that fills a sensor's graph


def spoken(t: timedelta) -> str:
    minutes = round(t.total_seconds() / 60)
    if minutes >= 2880:
        return f"{minutes // 1440} days"
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


def facts(rows: list[tuple[str, str]]) -> QWidget:
    w = QWidget()
    grid = QGridLayout(w)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(16)
    grid.setVerticalSpacing(7)
    for n, (name, value) in enumerate(rows):
        grid.addWidget(label(name, "muted"), n, 0, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(label(value, "", True), n, 1)
    grid.setColumnStretch(1, 1)
    return w


class Line(QWidget):
    """The last few minutes of one reading."""

    def __init__(self, top: float | None = None, least: float = 1):
        super().__init__()
        self.values: deque = deque(maxlen=KEPT)
        self.top, self.least = top, least
        self.setFixedHeight(34)

    def add(self, value: float | None):
        self.values.append(value)
        self.update()

    def paintEvent(self, _):
        known = [v for v in self.values if v is not None]
        if len(known) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width() - 6, self.height() - 6
        low = 0 if self.top else min(known)
        high = self.top or max(known)
        if not self.top and high - low < self.least:  # do not blow a tiny wobble up into drama
            low, high = (low + high - self.least) / 2, (low + high + self.least) / 2
        path, joined, last = QPainterPath(), False, None
        for n, v in enumerate(self.values):
            if v is None:
                joined = False
                continue
            at = QPointF(3 + w * (KEPT - len(self.values) + n) / (KEPT - 1), 3 + h * (1 - (min(v, high) - low) / (high - low)))
            path.lineTo(at) if joined else path.moveTo(at)
            joined, last = True, at
        p.setPen(QPen(theme.color("mark"), 2, cap=Qt.PenCapStyle.RoundCap, join=Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.color("mark"))
        p.drawEllipse(last, 3, 3)


class LivePanel(QWidget):
    """Reads the phone every few seconds, only while it can be seen."""

    def __init__(self, window):
        super().__init__()
        self.window_, self.phone = window, window.phone
        self.last: vitals.Live | None = None
        self.waiting, self.failures = False, 0
        self.power: deque = deque(maxlen=20)
        frame, box = card()
        head = QHBoxLayout()
        head.addWidget(label("Live", "h2"))
        self.note = label("Reading…", "muted")
        head.addWidget(self.note, 1)
        self.pause = button("Pause", self._toggle, "link")
        head.addWidget(self.pause)
        box.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(22)
        self.cells = {}
        for key, name, top in (("cpu", "Processor", 100), ("memory", "Memory in use", 100), ("heat", "Temperature", None),
                               ("power", "Battery power", None), ("net", "Network", None)):
            column = QVBoxLayout()
            column.setSpacing(2)
            value, small, line = label("–", "h1"), label("", "muted"), Line(top)
            small.setMinimumWidth(1)
            for x in (label(name, "muted"), value, small, line):
                column.addWidget(x)
            row.addLayout(column, 1)
            self.cells[key] = (value, small, line)
        box.addLayout(row)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        self.timer = QTimer(self)
        self.timer.setInterval(EVERY)
        self.timer.timeout.connect(self.read)
        self.paused = False

    def showEvent(self, e):
        super().showEvent(e)
        if not self.paused:
            self.timer.start()
            QTimer.singleShot(50, self.read)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def _toggle(self):
        self.paused = not self.paused
        self.pause.setText("Resume" if self.paused else "Pause")
        if self.paused:
            self.timer.stop()
            self.note.setText("Paused")
        else:
            self.timer.start()
            self.read()

    def read(self):
        w = self.window_
        if self.waiting or self.paused or not self.phone or w.phone is not self.phone or w.isMinimized() or not self.isVisible():
            return
        phone, self.waiting = self.phone, True

        def failed(text):
            self.waiting = False
            self.failures += 1
            self.last = None
            if self.failures >= 2:
                self.note.setText("The phone is not answering.")

        def done(v):
            self.waiting = False
            if not v.at:
                failed("")
                return
            self.failures = 0
            try:
                self.show_reading(v)
            except RuntimeError:
                pass  # the page was rebuilt meanwhile
        Task(lambda _: vitals.parse_live(phone.shell(vitals.LIVE, 12).output), done, failed).start()

    def _set(self, key, text, small, value):
        a, b, line = self.cells[key]
        a.setText(text)
        b.setText(small)
        b.setToolTip(small)
        line.add(value)

    def show_reading(self, v: vitals.Live):
        r = vitals.rate(self.last, v)
        self.last = v
        cpu = r["cpu"]
        self._set("cpu", f"{cpu:.0f}%" if cpu is not None else "–",
                  f"up to {max(v.clocks) / 1000:.1f} GHz now" if v.clocks else "", cpu)
        if v.memory:
            share = 100 * (1 - v.memory_free / v.memory)
            self._set("memory", f"{share:.0f}%", f"{human_size(v.memory_free)} free", share)
        hot = v.skin_heat or v.battery_heat
        parts = [f"{name}: {x:.0f}°C" for name, x in (("Outside of the phone", v.skin_heat), ("Battery", v.battery_heat),
                                                      ("Processor", v.cpu_heat), ("Graphics", v.gpu_heat)) if x]
        self._set("heat", f"{hot:.0f}°C" if hot else "–", f"processor {v.cpu_heat:.0f}°C" if v.cpu_heat else "", hot)
        for x in self.cells["heat"][:2]:
            x.setToolTip("\n".join(parts))
        watts = v.watts
        if watts is None:
            self._set("power", "–", "charging" if v.charging else "not reported", None)
        else:
            if self.power and self.power[-1][0] != v.charging:
                self.power.clear()
            self.power.append((v.charging, v.milliamps))
            small = "charging" if v.charging else "in use"
            if not v.charging and v.charge and len(self.power) >= 5:
                mean = sum(m for _, m in self.power) / len(self.power)
                small = f"about {max(1, round(v.charge / mean))} h left like this"
            self._set("power", f"{watts:.1f} W", small, watts)
        down, up = r["down"], r["up"]
        self._set("net", f"{human_size(down)}/s" if down is not None else "–",
                  f"sending {human_size(up)}/s" if up is not None else "", (down or 0) / 1024 if down is not None else None)
        state = "Every 3 seconds"
        if v.heat is not None:
            state += f"   ·   Heat: {vitals.HEAT[v.heat].lower()}"
        self.note.setText(state)


class Hours(QWidget):
    """Minutes of screen time in each hour."""

    def __init__(self, hours: list[tuple[datetime, float]]):
        super().__init__()
        self.hours = hours
        self.setFixedHeight(104)
        self.setMouseTracking(True)

    def _slot(self):
        return self.width() / max(1, len(self.hours))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        slot, base = self._slot(), self.height() - 20
        p.setPen(QPen(theme.color("line"), 1))
        p.drawLine(0, base, self.width(), base)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.color("mark"))
        wide = min(18.0, slot - 3)
        for n, (_, minutes) in enumerate(self.hours):
            tall = (base - 6) * min(1, minutes / 60)
            if tall < 1:
                continue
            box, r = QRectF(n * slot + (slot - wide) / 2, base - tall, wide, tall), min(4.0, tall / 2)
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.WindingFill)
            path.addRoundedRect(box, r, r)
            path.addRect(QRectF(box.x(), box.y() + r, wide, tall - r))
            p.drawPath(path)
        p.setPen(theme.color("ink2"))
        for n, (hour, _) in enumerate(self.hours):
            if hour.hour % 6 == 0:
                p.drawText(QRectF((n + .5) * slot - 30, base + 3, 60, 17), Qt.AlignmentFlag.AlignCenter, f"{hour:%H:%M}")

    def mouseMoveEvent(self, e):
        n = int(e.position().x() / self._slot())
        if 0 <= n < len(self.hours):
            hour, minutes = self.hours[n]
            QToolTip.showText(e.globalPosition().toPoint(), f"{hour:%H:%M} to {hour + timedelta(hours=1):%H:%M}: "
                                                            f"{minutes:.0f} min of screen time", self)


class _Stream(QObject):
    reading = pyqtSignal(object)
    stopped = pyqtSignal(str)


class SensorsDialog(QDialog):
    """Live values, five times a second, while it is open."""

    def __init__(self, sensors, names, phone=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("All sensors")
        self.resize(1000, 700)
        self.phone, self.senses, self.gone = phone, None, False
        self.stream = _Stream()
        self.stream.reading.connect(self.show_reading)
        self.stream.stopped.connect(self._stopped)
        box = QVBoxLayout(self)
        head = QHBoxLayout()
        self.note = label("Starting…", "muted")
        head.addWidget(self.note, 1)
        self.again = button("Start again", self.start)
        self.again.hide()
        head.addWidget(self.again)
        box.addLayout(head)
        live = vitals.live_kinds(sensors)
        # Some phones list a sensor twice and only one of the two answers, so listen to both.
        copies = {s.kind: [int(x.handle, 16) for x in sensors if x.kind == s.kind] for s in live}
        self.handles = [f"{h:x}" for found in copies.values() for h in found]
        first = {id(s) for s in live}
        order = sorted(sensors, key=lambda s: (id(s) not in first, not s.kind, s.title.lower()))
        t = self.table = QTableWidget(len(order), 5)
        t.setHorizontalHeaderLabels(["Sensor", "Now", "Last 12 seconds", "Part", "In use by"])
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(42)
        t.setShowGrid(False)
        t.setEditTriggers(t.EditTrigger.NoEditTriggers)
        t.setSelectionMode(t.SelectionMode.NoSelection)
        self.rows = {}
        for n, s in enumerate(order):
            for c, text in ((0, s.title), (1, f"{s.reading} at {s.read_at}" if s.reading else ""), (3, f"{s.name}, {s.maker}"),
                            (4, ", ".join(names(s.users)))):
                cell = SortItem(text)
                cell.setToolTip(text)
                t.setItem(n, c, cell)
            if id(s) in first:
                line = Line(least=LEAST.get(s.kind, .2))
                t.setCellWidget(n, 2, line)
                self.rows[s.kind] = (copies[s.kind], t.item(n, 1), line)
        bar = t.horizontalHeader()
        bar.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for c, width in enumerate((160, 290, 170, 190)):
            t.setColumnWidth(c, width)
        bar.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        box.addWidget(t, 1)
        box.addWidget(label("Live readings cover the standard sensors. The maker's own types are listed below them without values. "
                            "Listening uses a little extra battery and stops when you close this window.", "muted", True))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        if phone and self.handles:
            self.start()
        else:
            self.note.setText("Latest readings from the last scan")

    def start(self):
        self.again.hide()
        self.note.setText("Starting…")
        phone, handles, stream = self.phone, self.handles, self.stream

        def run():
            try:
                senses = Senses(phone, handles)
                if self.gone:
                    senses.close()
                    return
                self.senses = senses
                for values in senses.lines():
                    if self.gone:
                        break
                    stream.reading.emit(values)
            except Exception as e:  # noqa: BLE001 - shown to the user
                if not self.gone:
                    stream.stopped.emit(str(e))
            finally:
                if self.senses:
                    self.senses.close()
        threading.Thread(target=run, daemon=True).start()

    def show_reading(self, values: dict[int, list[float]]):
        if self.gone:
            return
        self.note.setText("Live, 5 times a second")
        for kind, (handles, cell, line) in self.rows.items():
            got = next((values[h] for h in handles if h in values), None)
            if got and all(abs(x) < 1e20 for x in got):  # some send nonsense for "unknown"
                text, number = vitals.spell(kind, got)
                cell.setText(text)
                line.add(number)

    def _stopped(self, text: str):
        if not self.gone:
            self.note.setText(text)
            self.again.show()

    def done(self, code):
        self.gone = True
        if self.senses:
            self.senses.close()
        super().done(code)


def _names(s: Snapshot):
    by_uid: dict[int, str] = {}
    for a in s.apps:
        by_uid.setdefault(a.uid, a.name)

    def names(uids) -> list[str]:
        return sorted({by_uid.get(u, "Android") if u >= 10000 else "Android" for u in uids}, key=lambda n: (n == "Android", n))
    return names


def day_card(s: Snapshot):
    frame, box = card()
    box.addWidget(label("Last 24 hours", "h2"))
    a = s.activity
    if not a:
        box.addWidget(label("This phone does not share its usage record.", "muted", True))
        box.addStretch()
        return frame
    alerts = sum(x.interruptions or 0 for x in s.apps)
    row = QHBoxLayout()
    for value, name in ((spoken(a.screen), "screen time"), (f"{a.unlocks:,}", "unlocks"), (f"{a.wakes:,}", "times the screen lit up"),
                        (f"{alerts:,}", "alerts")):
        column = QVBoxLayout()
        column.setSpacing(0)
        column.addWidget(label(value, "h2"))
        column.addWidget(label(name, "muted", True))
        row.addLayout(column, 1)
    box.addLayout(row)
    box.addWidget(label("Minutes of screen time per hour", "muted"))
    box.addWidget(Hours(a.hours))
    known = {x.package: x for x in s.apps}
    top = [(known[p].name if p in known else friendly_name(p), t) for p, t in a.apps
           if not (p in known and "home screen" in known[p].roles)][:6]
    if top:
        box.addWidget(label("Most used apps", "h3"))
        for name, t in top:
            box.addWidget(BarRow(name, t / top[0][1], spoken(t)))
    box.addStretch()
    return frame


def storage_card(s: Snapshot):
    frame, box = card()
    box.addWidget(label("What fills the storage", "h2"))
    if s.storage_parts:
        for name, size in s.storage_parts:
            box.addWidget(BarRow(name, size / s.storage_parts[0][1], human_size(size)))
        box.addWidget(label("Android counts this about once a day, so it can lag behind.", "muted", True))
    else:
        box.addWidget(label("The phone has not counted this yet.", "muted", True))
    cache = sum(a.cache or 0 for a in s.apps)
    if cache > 2 ** 30:
        box.addWidget(label(f"{human_size(cache)} of it is app cache, which can be cleared under Clean up.", "", True))
    box.addStretch()
    return frame


def phone_card(s: Snapshot):
    frame, box = card()
    box.addWidget(label("This phone", "h2"))
    d, rows = s.details, []
    rows.append(("Model", s.model))
    patch = ""
    if d.patch and s.now:
        months = (s.now - d.patch).days // 30
        patch = f", security update of {d.patch:%B %Y}" + (f" ({months} months old)" if months >= 6 else "")
    rows.append(("Android", s.android + patch))
    if d.chip or d.cores:
        speed = f"{d.cores} cores" + (f", up to {d.top_mhz / 1000:.1f} GHz" if d.top_mhz else "") if d.cores else ""
        rows.append(("Processor", ", ".join(x for x in (d.chip, speed) if x)))
    if d.memory:
        rows.append(("Memory", human_size(d.memory)))
    if d.screen:
        rows.append(("Screen", d.screen + (f", {d.refresh:.0f} Hz" if d.refresh else "")))
    battery = [x for x in (d.battery_kind, f"health {d.battery_health.lower()}" if d.battery_health else "",
                           f"{d.holds:,.0f} mAh as the phone reports it" if d.holds else "",
                           f"{d.cycles:,} charge cycles" if d.cycles else "") if x]
    if battery:
        rows.append(("Battery", ", ".join(battery)))
    if d.wifi:
        signal = int(d.wifi.get("RSSI", "-100"))
        word = "excellent" if signal >= -55 else "good" if signal >= -67 else "fair" if signal >= -75 else "weak"
        rows.append(("Wi-Fi", ", ".join(x for x in (f"{word} signal ({signal} dBm)", d.wifi.get("Link speed", "").replace("Mbps", " Mbps"),
                                                    f"{int(d.wifi['Frequency'].rstrip('MHz')) / 1000:.1f} GHz" if "Frequency" in d.wifi
                                                    else "") if x)))
    if d.network:
        rows.append(("Mobile network", d.network))
    if d.up:
        rows.append(("Running for", spoken(d.up)))
    safe = [x for x in ("storage encrypted" if d.encrypted else "storage not encrypted" if d.encrypted is False else "",
                        "original system" if d.genuine else "modified or unlocked system" if d.genuine is False else "") if x]
    if safe:
        rows.append(("Protection", ", ".join(safe)))
    box.addWidget(facts([(a, b) for a, b in rows if b]))
    if d.processes and d.cores:
        box.addWidget(label("Processor use in the last minutes", "h3"))
        most = d.processes[0][1]
        for name, share in d.processes[:5]:
            title = friendly_name(name) if name.count(".") >= 2 else name
            box.addWidget(BarRow(title, share / most, f"{share / d.cores:.1f}%", f"{name}: {share / d.cores:.1f}% of the whole processor"))
    box.addStretch()
    return frame


def sensor_card(s: Snapshot):
    frame, box = card()
    head = QHBoxLayout()
    head.addWidget(label("Sensors", "h2"), 1)
    sensors, names = s.details.sensors, _names(s)
    box.addLayout(head)
    if not sensors:
        box.addWidget(label("This phone does not list its sensors.", "muted", True))
        box.addStretch()
        return frame
    head.addWidget(button("Show all", lambda: SensorsDialog(sensors, names, getattr(frame.window(), "phone", None), frame.window()).exec(), "link"))
    box.addWidget(label(f"{count(len(sensors), 'sensor')}, {sum(bool(x.users) for x in sensors)} in use when scanned", "muted"))
    readings = [(x.title, f"{x.reading} at {x.read_at}") for x in sensors if x.reading]
    if readings:
        box.addWidget(label("Latest readings", "h3"))
        box.addWidget(facts(readings[:6]))
    using: dict[str, list[str]] = {}
    for x in sensors:
        if x.kind:
            for n in names(x.users):
                using.setdefault(n, []).append(x.title)
    box.addWidget(label("Who was using them", "h3"))
    if using:
        box.addWidget(facts([(n, ", ".join(sorted(set(v)))) for n, v in sorted(using.items(), key=lambda i: (i[0] == "Android", i[0]))][:8]))
    else:
        box.addWidget(label("No app.", "muted"))
    box.addStretch()
    return frame


def report(s: Snapshot) -> str:
    """Plain text to keep or to send to a repair shop. No serial number, addresses or app list."""
    d, a, out = s.details, s.activity, [f"Phone report, {s.now:%d %b %Y %H:%M}", ""]

    def add(name, value):
        if value:
            out.append(f"{name:<18}{value}")
    add("Model", s.model)
    add("Android", s.android)
    add("Security update", f"{d.patch:%Y-%m-%d}" if d.patch else "")
    add("Processor", f"{d.chip}, {d.cores} cores, up to {d.top_mhz} MHz")
    add("Memory", human_size(d.memory))
    add("Screen", f"{d.screen}, {d.refresh:.0f} Hz" if d.refresh else d.screen)
    add("Battery", f"{s.battery_level}%, {s.battery_temp}°C, health {d.battery_health.lower() or 'unknown'}")
    add("Capacity", f"{d.holds:,.0f} mAh as the phone reports it" if d.holds else "")
    add("Charge cycles", str(d.cycles or ""))
    add("Storage", f"{human_size(s.storage_free)} free of {human_size(s.storage_total)}")
    for name, size in s.storage_parts:
        add("  " + name[:15], human_size(size))
    add("Running for", spoken(d.up) if d.up else "")
    if a:
        out += ["", "Last 24 hours"]
        add("Screen time", spoken(a.screen))
        add("Unlocks", str(a.unlocks))
    out += ["", f"Sensors ({len(d.sensors)})", *(f"  {x.title}: {x.name}, {x.maker}" for x in d.sensors if x.kind)]
    return "\n".join(out) + "\n"
