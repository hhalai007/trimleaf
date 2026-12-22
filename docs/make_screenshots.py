"""Make the pictures in the README from invented data. Run: python docs/make_screenshots.py"""
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from trimleaf import battery as b, memory, vitals  # noqa: E402
from trimleaf.models import App, Snapshot  # noqa: E402
from trimleaf.parsers import BatteryUse  # noqa: E402
from trimleaf.ui import theme, window as w  # noqa: E402
from trimleaf.ui.vitals import LivePanel  # noqa: E402

app = QApplication([])
app.setStyle("Fusion")
memory.ROOT = Path(tempfile.mkdtemp())
theme.FOLDER = Path(tempfile.mkdtemp())
NOW, HOUR = datetime.now().replace(microsecond=0), 3600000
ROWS = [  # package, days unused, % of battery, MB, alerts, critical access, not used, background share
    ("com.example.chatterbox", 0, 6.2, 4100, 41, {"notifications", "camera", "mic"}, set(), .5),
    ("com.example.reelhouse", 0, 11.4, 2300, 6, {"camera"}, set(), .1),
    ("com.example.torchlight", 96, 3.9, 38, 0, {"overlay", "sms", "bglocation", "location"}, {"sms", "bglocation"}, .94),
    ("com.example.dragonquarry", 143, 0, 1900, 0, set(), set(), 0),
    ("com.example.scanbuddy", 61, 0, 120, 0, {"allfiles", "files", "camera"}, {"camera"}, 0),
    ("com.example.tunewave", 3, 2.4, 910, 1, set(), set(), .6),
    ("com.example.turbocleaner", 40, 1.1, 85, 12, {"accessibility", "usage", "install"}, {"usage"}, .9),
    ("com.example.pocketbank", 5, .4, 160, 2, {"camera"}, set(), .2),
    ("com.example.trailmate", 12, 1.9, 240, 0, {"location", "bglocation"}, set(), .7)]


def snapshot(earlier=False):
    apps = []
    for n, (pkg, days, pct, mb, alerts, access, idle, share) in enumerate(ROWS):
        access = access - {"sms"} if earlier else access
        apps.append(App(pkg, uid=10300 + n, days_unused=days, battery_pct=pct, battery_mah=pct * 50, target_sdk=34,
                        background_mah=pct * 50 * share, size=mb * 2 ** 20, access=set(access), idle_access=set(idle),
                        interruptions=alerts, first_install=NOW - timedelta(days=300), version="4.2.1",
                        last_opened=NOW - timedelta(days=days), last_active=NOW,
                        installer="" if "torch" in pkg or "turbo" in pkg else "com.android.vending"))
    details = {10302: b.Detail({"cpu": 90, "gnss": 62, "wakelock": 43}, {"cpu": 90, "gnss": 60, "wakelock": 33}, 3 * HOUR,
                               "x/.AdSyncService", 420, "", 0, 0, "", 90 << 20, 30 << 20, 60000, 0, 3 * HOUR),
               10301: b.Detail({"screen": 390, "cpu": 150, "mobile_radio": 30}, {"cpu": 40}, screen_ms=5 * HOUR),
               10300: b.Detail({"screen": 140, "cpu": 90, "mobile_radio": 80}, {"cpu": 70, "mobile_radio": 80}, HOUR,
                               "x/.MessageSync", 100, "", 0, 0, "", 80 << 20, 300 << 20, 2 * HOUR)}
    s = Snapshot(apps, now=NOW, android="16", model="Example Phone", battery_level="81", battery_temp="29",
                 storage_total=128 * 2 ** 30, storage_free=21 * 2 ** 30, history_start=NOW - timedelta(days=250),
                 battery_hours=26.8, screen_hours=7.1, battery_used=5000, stats_start=NOW - timedelta(days=1.2),
                 settings={"system screen_off_timeout": "120000", "global wifi_scan_always_enabled": "1"})
    G, day = 10 ** 9, NOW - timedelta(hours=24)
    s.storage_parts = [("Photos", 38 * G), ("Apps and their data", 31 * G), ("Videos", 24 * G), ("System", 11 * G),
                       ("Other files", 7 * G), ("Music and audio", 4 * G)]
    minutes = [22, 31, 12, 4, 0, 0, 0, 0, 0, 0, 8, 17, 12, 6, 9, 21, 14, 8, 11, 26, 18, 9, 33, 41, 12]
    s.activity = vitals.Activity(timedelta(minutes=sum(minutes)), 64, 112,
                                 [(day.replace(minute=0, second=0) + timedelta(hours=n), m) for n, m in enumerate(minutes)],
                                 [(p, timedelta(minutes=m)) for p, m in (("com.example.reelhouse", 141), ("com.example.chatterbox", 88),
                                                                         ("com.example.tunewave", 32), ("com.example.trailmate", 12))])

    def sensor(kind, users=(), reading=""):
        return vitals.Sensor(kind, kind, "Example", kind, vitals.SENSORS[kind][0], 100, set(users), reading, "10:42" if reading else "")
    s.details = vitals.Details("Example X1", 8, 3200, 12 * 2 ** 30, "1080 × 2400", 120, NOW - timedelta(days=40), True, True,
                               timedelta(days=3, hours=4), "5G", {"RSSI": "-54", "Link speed": "866Mbps", "Frequency": "5180MHz"},
                               "Good", "Li-ion", 212, 4870,
                               [sensor("accelerometer", (1000, 10302)), sensor("light", (1000,), "182 lx"), sensor("pressure", (), "1,014 hPa"),
                                sensor("proximity", (), "5 cm"), sensor("gyroscope"), sensor("step_counter", (10308,)), sensor("magnetic_field")],
                               [("system_server", 52), ("com.example.torchlight", 31), ("surfaceflinger", 24), ("com.example.chatterbox", 11)])
    s.consumers = b.build(apps, {a.uid: BatteryUse(a.battery_mah, a.background_mah) for a in apps}, details, 5000, 26)
    return s


class NoPhone:
    def devices(self):
        return []


class ExamplePhone:
    """Answers live readings with numbers that wander a little."""
    serial, n = "example", 0

    def shell(self, command, timeout=0):
        from math import sin
        from types import SimpleNamespace
        ExamplePhone.n = n = self.n + 1
        busy = sum(30 + 14 * sin(k / 2) + 6 * sin(k * 1.7) for k in range(n))
        text = (f"@@uptime\n{n * 3 + 100}\n@@stat\ncpu {int(busy * 100)} 0 0 {int(n * 10000 - busy * 100)} 0 0 0 0\n@@clock\n2400000\n"
                f"@@memory\nMemTotal: 12582912 kB\nMemAvailable: {int(5400000 + 500000 * sin(n / 4))} kB\n"
                f"@@network\nwlan0: {int(n * 2.4e6 + 9e5 * sin(n))} 0 0 0 0 0 0 0 {n * 180000} 0\n@@battery\n  level: 81\n  status: 3\n"
                f"  voltage: 4010\n  temperature: 291\n  Charge counter: 3944000\n@@current\n{int(-420 - 130 * sin(n / 3))}\n"
                f"@@heat\nThermal Status: 0\nTemperature{{mValue={33 + sin(n / 6):.1f}, mType=3, mName=skin}}\n"
                f"Temperature{{mValue=46.0, mType=0, mName=CPU}}\n")
        return SimpleNamespace(output=text, ok=True)


for mode, pages in (("light", ("overview", "apps", "battery")), ("dark", ("overview", "apps", "battery"))):
    theme.apply(app, mode)
    x = w.Window(NoPhone())
    x.timer.stop()
    x.poll = lambda: None
    x._devices = lambda _: None
    x.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    x.resize(1280, 800)
    x.show()
    mem = memory.PhoneMemory(mode)
    mem.remember(snapshot(True), NOW - timedelta(days=3))
    now = snapshot()
    mem.remember(now, NOW)
    for _ in range(30):  # let the first, empty device list arrive before adding ours
        app.processEvents()
        time.sleep(.01)
    x.devices.addItem("Example Phone (USB)", "example")
    x.devices.setCurrentIndex(0)
    x.phone = ExamplePhone()
    x.show_snapshot(now, mem, {})
    x.table.selectRow(next(r for r in range(x.proxy.rowCount()) if "torch" in x.proxy.index(r, w.PACKAGE).data()))
    x.model.set_checked(["com.example.torchlight", "com.example.dragonquarry"], True)
    x.battery_page.select(10302)
    for page in pages:
        x.go(page)
        x.resize(1280, 1160 if page == "overview" else 800)
        if page == "overview":
            live = next(iter(x.findChildren(LivePanel)))
            live.timer.stop()
            for _ in range(45):
                live.show_reading(vitals.parse_live(x.phone.shell("").output))
        for _ in range(12):
            app.processEvents()
            time.sleep(.01)
        x.grab().save(str(root / "docs/images" / f"{page}-{mode}.png"))
