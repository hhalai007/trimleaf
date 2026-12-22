from datetime import datetime, timedelta

import pytest
from PyQt6.QtWidgets import QApplication

from trimleaf import controls, vitals
from trimleaf.adb import Result
from trimleaf.changes import Target, undo
from trimleaf.models import App, Snapshot

QAPP = QApplication.instance() or QApplication([])

LIVE = """
@@uptime
100.5 700.0
@@stat
cpu  100 0 50 800 50 0 0 0 0 0
@@clock
600000
2400000
@@memory
MemTotal:       8000000 kB
MemFree:         100000 kB
MemAvailable:   2000000 kB
@@network
 wlan0: 1000 5 0 0 0 0 0 0 200 3 0 0 0 0 0 0
rmnet_ipa0: 999 5 0 0 0 0 0 0 999 3 0 0 0 0 0 0
rmnet_data1: 10 5 0 0 0 0 0 0 20 3 0 0 0 0 0 0
@@battery
  status: 3
  level: 80
  voltage: 4000
  temperature: 312
  Charge counter: 4000000
@@current
-500
@@heat
Thermal Status: 2
Cached temperatures:
	Temperature{mValue=90.0, mType=0, mName=CPU0, mStatus=0}
	Temperature{mValue=35.5, mType=3, mName=skin, mStatus=0}
Current temperatures from HAL:
	Temperature{mValue=41.0, mType=0, mName=CPU0, mStatus=0}
	Temperature{mValue=44.0, mType=0, mName=CPU1, mStatus=0}
"""


def test_live_reading_and_rates():
    a = vitals.parse_live(LIVE)
    assert (a.clocks, a.level, a.charging, a.received, a.sent) == ([600, 2400], 80, False, 1010, 220)
    assert (a.cpu_heat, a.skin_heat, a.battery_heat, a.heat) == (44.0, 35.5, 31.2, 2)  # the newest list wins, gaps are filled
    assert a.watts == pytest.approx(2.0) and a.charge == 4000
    b = vitals.parse_live(LIVE.replace("100.5 700", "102.5 700").replace("cpu  100 0 50 800", "cpu  150 0 50 850")
                          .replace("wlan0: 1000", "wlan0: 3000"))
    assert vitals.rate(a, b) == {"cpu": 50, "down": 1000, "up": 0}
    assert vitals.rate(None, a)["cpu"] is None
    empty = vitals.parse_live("")
    assert empty.watts is None and empty.level is None and vitals.rate(a, empty)["cpu"] is None


def test_current_in_either_unit():
    assert vitals.milliamps(-1862) == 1862 and vitals.milliamps(850000) == 850
    assert vitals.milliamps(0) is None and vitals.milliamps(-2147483648) is None


SENSORS = """Sensor List:
0x0000000b) abc Accelerometer Non-wakeup | acme            | ver: 1 | type: android.sensor.accelerometer(1) | perm: n/a | flags: 0x0
	continuous | minRate=1.00Hz | maxRate=479.85Hz | FIFO
0x0000003d) Light Sensor       | acme            | ver: 1 | type: android.sensor.light(5) | perm: n/a | flags: 0x0
0x000a272a) raiseup  Wakeup    | acme            | ver: 1 | type: android.sensor.raiseup_detect(66538) | perm: n/a | flags: 0x0
Fusion States:
Recent Sensor events:
Light Sensor: last 2 events
	 1 (ts=1.0, wall=19:10:01.205) 6.00, 6.00,
	 2 (ts=2.0, wall=19:11:02.316) 41.70, 5.00,
Active sensors:
Connection Number: 0
com.a Connection 0x1 has been frozen ***
	 com.a.X | WakeLockRefCount 0 | uid 10001 | cache size 0 | has sensor access: true
	 abc Accelerometer Non-wakeup 0x0000000b | first flush pending: false
Connection Number: 1
	 com.b.Y | WakeLockRefCount 0 | uid 10002 | cache size 0 | has sensor access: true
	 abc Accelerometer Non-wakeup 0x0000000b | first flush pending: false
	 raiseup  Wakeup 0x000a272a | first flush pending: false
"""


def test_sensors():
    a, light, own = vitals.parse_sensors(SENSORS)
    assert (a.title, a.maker, a.users, a.top_hz) == ("Accelerometer", "acme", {10002}, 479.85)  # the frozen app gets nothing
    assert (light.reading, light.read_at) == ("42 lx", "19:11")
    assert (own.kind, own.title, own.users) == ("", "raiseup", {10002})
    assert vitals.parse_sensors("") == []
    assert vitals.parse_sensors(SENSORS.replace("0x0000000b)", "0000000000)"))[0].handle == "0x00000000"


def test_a_day_of_use():
    now = datetime(2026, 5, 2, 12, 0)

    def e(t, kind, package="a"):
        return f'    time="2026-05-{t}:00" type={kind} package={package} flags=0x0'
    text = "\n".join(["user=0", e("01 11:00", "SCREEN_INTERACTIVE"),  # older than a day
                      e("01 12:10", "SCREEN_NON_INTERACTIVE"),         # was already on: 10 minutes
                      e("02 09:50", "SCREEN_INTERACTIVE"), e("02 09:50", "KEYGUARD_HIDDEN"),
                      e("02 09:50", "ACTIVITY_RESUMED", "com.x"), e("02 10:05", "ACTIVITY_RESUMED", "com.y"),
                      e("02 10:05", "ACTIVITY_PAUSED", "com.x"), e("02 10:20", "SCREEN_NON_INTERACTIVE"),
                      "user=10", e("02 11:00", "SCREEN_INTERACTIVE")])
    a = vitals.parse_activity(text, now)
    assert a.screen == timedelta(minutes=40) and (a.unlocks, a.wakes) == (1, 1)
    assert a.apps == [("com.x", timedelta(minutes=15)), ("com.y", timedelta(minutes=15))]
    assert {h.hour: m for h, m in a.hours if m} == {12: 10, 9: 10, 10: 20}
    assert vitals.parse_activity("", now) is None


def test_storage_parts_never_go_negative():
    g = 10 ** 9
    text = f"App Size: {3 * g}\nApp Data Size: {2 * g}\nPhotos Size: {4 * g}\nVideos Size: 0\nSystem Size: {900 * g}\n"
    assert vitals.parse_storage(text, 12 * g) == [("Apps and their data", 5 * g), ("Photos", 4 * g), ("System", 3 * g)]
    assert [k for k, _ in vitals.parse_storage(text, 6 * g)] == ["Apps and their data", "Photos"]
    assert vitals.parse_storage("", g) == []


class Settings:
    """A phone that only knows settings."""
    serial = "usb1"

    def __init__(self, refuse=""):
        self.values, self.refuse = {"global private_dns_mode": "off"}, refuse

    def shell(self, command, timeout=30):
        if command.startswith("echo"):
            return Result(True, "@@settings\n" + "".join(f"{k}={self.values.get(k, 'null')}\n" for k in controls._KEYS))
        what, _, rest = command.removeprefix("settings ").partition(" ")
        key = " ".join(rest.split()[:2])
        if what == "put" and key != self.refuse:
            self.values[key] = rest.split()[2]
        elif what == "delete":
            self.values.pop(key, None)
        return Result(True, self.values.get(key, "null") if what == "get" else "")


def test_settings_are_undone_completely(tmp_path, monkeypatch):
    from trimleaf import memory
    monkeypatch.setattr(memory, "ROOT", tmp_path)
    phone, mem = Settings(), memory.PhoneMemory("x")
    before = dict(phone.values)
    t = Target(phone, 0, mem)
    assert controls.choose(t, "dns", 3).ok and phone.values["global private_dns_specifier"] == "dns.quad9.net"
    assert controls.current(controls.CHOICES["dns"], controls.read_state(phone)[0]) == 3
    assert undo(t, mem.changes()[0], {}).ok and phone.values == before
    # When the second half is refused, the first half is taken back.
    phone = Settings(refuse="global private_dns_mode")
    assert not controls.choose(Target(phone, 0, mem), "dns", 2).ok and phone.values == before


def test_untouched_settings_show_their_default():
    c = controls.CHOICES
    assert [controls.current(c[k], {}) for k in ("animations", "touches", "font", "dns", "timeout")] == [0, 0, 1, 1, None]
    assert controls.current(c["font"], {"system font_scale": "1.15"}) == 2


def test_optimizing_understands_both_answers():
    class Phone:
        def __init__(self, answer):
            self.shell = lambda *a: Result(True, answer)
    assert controls.optimize_apps(Phone("Success")).ok
    assert controls.optimize_apps(Phone("Job running...\nJob finished. See logs for details")).ok
    assert not controls.optimize_apps(Phone("Failure: cancelled")).ok


def test_nothing_cuts_its_own_connection_or_slips_into_the_shell():
    class Never:
        serial = "192.168.1.5:5555"

        def shell(self, *a):
            raise AssertionError(a)
    assert not controls.switch(Never(), "wifi", False).ok and not controls.switch(Never(), "airplane", True).ok
    for link in ("javascript:alert(1)", "https://a.b/'; reboot; '", "file:///sdcard/x", ""):
        assert not controls.open_link(Never(), link).ok
    assert not controls.type_text(Never(), "a\nb").ok and not controls.type_text(Never(), "é").ok


def test_pages_show_whatever_is_known():
    from trimleaf.ui import vitals as v
    s = Snapshot([App("com.b", uid=10002)], now=datetime(2026, 5, 2), model="M", android="16", details=vitals.parse_details(""))
    for make in (v.day_card, v.storage_card, v.phone_card, v.sensor_card):
        assert make(s)
    s.details = vitals.parse_details("@@sensors\n" + SENSORS)
    assert v._names(s)({10002, 1000}) == ["B", "Android"]
    assert "Accelerometer" in v.report(s) and v.sensor_card(s)


def test_live_sensor_window(monkeypatch):
    from trimleaf.ui import vitals as v
    sensors = vitals.parse_sensors(SENSORS)
    assert [s.kind for s in vitals.live_kinds(sensors + sensors)] == ["accelerometer", "light"]
    assert vitals.spell("accelerometer", [0, 3, 4]) == ("5.0 m/s²   (x 0.0, y 3.0, z 4.0)", 5)
    assert vitals.spell("proximity", [0.0])[0].startswith("Something is close") and "NW" in vitals.spell("orientation", [320, 1, 2])[0]
    closed = []

    class Fake:
        def __init__(self, phone, handles):
            assert handles == ["b", "3d"]

        def lines(self):
            yield {0x0b: [0.0, 3.0, 4.0]}
            raise RuntimeError("gone")

        def close(self):
            closed.append(1)
    monkeypatch.setattr(v, "Senses", Fake)
    d = v.SensorsDialog(sensors, v._names(Snapshot([])), object())
    for _ in range(200):
        QAPP.processEvents()
        if d.note.text() == "gone" and closed:
            break
        __import__("time").sleep(.01)
    assert d.note.text() == "gone" and not d.again.isHidden()
    assert d.rows["accelerometer"][1].text().startswith("5.0 m/s²") and d.table.rowCount() == 3
    d.reject()
