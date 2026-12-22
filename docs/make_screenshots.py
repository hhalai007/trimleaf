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

from trimleaf import battery as b, memory  # noqa: E402
from trimleaf.models import App, Snapshot  # noqa: E402
from trimleaf.parsers import BatteryUse  # noqa: E402
from trimleaf.ui import theme, window as w  # noqa: E402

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
    s.consumers = b.build(apps, {a.uid: BatteryUse(a.battery_mah, a.background_mah) for a in apps}, details, 5000, 26)
    return s


class NoPhone:
    def devices(self):
        return []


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
    x.show_snapshot(now, mem, {})
    x.table.selectRow(next(r for r in range(x.proxy.rowCount()) if "torch" in x.proxy.index(r, w.PACKAGE).data()))
    x.model.set_checked(["com.example.torchlight", "com.example.dragonquarry"], True)
    x.battery_page.select(10302)
    for page in pages:
        x.go(page)
        for _ in range(12):
            app.processEvents()
            time.sleep(.01)
        x.grab().save(str(root / "docs/images" / f"{page}-{mode}.png"))
