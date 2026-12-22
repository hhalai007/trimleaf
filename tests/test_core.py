from datetime import datetime, timedelta

import pytest

from trimleaf import actions, parsers as p
from trimleaf.adb import Adb, Device, Phone, Result, parse_devices, parse_mdns, valid_host_port
from trimleaf.models import PRESETS, App, Criteria, matches
from trimleaf.scanner import _fill_usage, scan

NOW = datetime(2026, 12, 22, 12, 0, 0)
PACKAGES = """Packages:
  Package [com.example.alpha] (c7adde5):
    appId=10209
    codePath=/data/app/~~x==/com.example.alpha-y==
    versionCode=1 minSdk=24 targetSdk=28
    versionName=1.0 beta
    flags=[ ALLOW_CLEAR_USER_DATA ALLOW_BACKUP ]
    installerPackageName=null
    requested permissions:
      android.permission.CAMERA
    install permissions:
      android.permission.INTERNET: granted=true
    User 0: ceDataInode=3 installed=true hidden=false suspended=false stopped=true enabled=3 instant=false
      firstInstallTime=2026-01-02 03:04:05
      runtime permissions:
        android.permission.READ_SMS: granted=true, flags=[ USER_SET]
        android.permission.CAMERA: granted=false, flags=[ USER_SET]
    User 10: ceDataInode=3 installed=false hidden=false suspended=false enabled=0 instant=false
      firstInstallTime=2020-01-02 03:04:05
      runtime permissions:
        android.permission.CAMERA: granted=true, flags=[ USER_SET]
  Package [com.sys.app] (1):
    userId=1000
    pkgFlags=[ SYSTEM HAS_CODE UPDATED_SYSTEM_APP ]
    User 0: installed=false hidden=false enabled=0
Hidden system packages:
  Package [com.example.alpha] (zzz):
    versionName=OLD
"""


def test_packages_respect_user_and_hidden_section():
    got = p.parse_packages(PACKAGES)
    a, s = got["com.example.alpha"], got["com.sys.app"]
    assert (a.app_id, a.version, a.target_sdk, a.system, a.enabled) == (10209, "1.0 beta", 28, False, False)
    assert a.granted == {"android.permission.INTERNET", "android.permission.READ_SMS"}
    assert a.first_install == datetime(2026, 1, 2, 3, 4, 5)
    assert s.system and not s.installed and s.app_id == 1000
    assert "android.permission.CAMERA" in p.parse_packages(PACKAGES, 10)["com.example.alpha"].granted


USAGE = """user=0
  package=com.a totalTimeUsed="00:01" lastTimeUsed="2026-12-01 12:00:00" lastTimeComponentUsed="2026-12-20 12:00:00"
  package=com.a totalTimeUsed="00:01" lastTimeUsed="2026-11-01 12:00:00"
  package=com.b lastTimeUsed="1970-01-01 05:00:00" lastTimeComponentUsed="2026-10-01 12:00:00"
  package=com.b u=0 bucket=10 used=+1s usedByUser=<uninitialized> x
  package=com.c lastTimeUsed="1970-01-01 05:00:00"
  package=com.c u=0 bucket=10 used=+1s usedByUser=+200d1h2m3s4ms x
user=10
  package=com.b lastTimeUsed="2026-12-22 05:00:00"
"""


def test_usage():
    r = p.parse_usage(USAGE, NOW)
    assert r.apps["com.a"].last_opened == datetime(2026, 12, 1, 12)
    assert r.apps["com.a"].last_active == datetime(2026, 12, 20, 12)
    assert r.apps["com.b"].last_opened is None
    assert (NOW - r.apps["com.c"].last_opened).days == 200
    assert r.history_start == datetime(2026, 10, 1, 12)


def test_no_record_never_claims_more_than_history():
    r = p.parse_usage(USAGE, NOW)
    old = App("com.b", first_install=datetime(2019, 1, 1))
    _fill_usage(old, r, NOW)
    assert old.never_opened and old.days_unused == 82  # since records begin, not since 2019
    new = App("com.zzz", first_install=NOW - timedelta(days=3))
    _fill_usage(new, r, NOW)
    assert new.never_opened and new.days_unused == 3
    unknown = App("com.b")
    _fill_usage(unknown, p.UsageReport(), NOW)
    assert unknown.days_unused is None and not unknown.never_opened


def test_battery_old_and_new_format():
    cap, use = p.parse_battery_use("    Capacity: 3000, Computed drain: 285\n"
                                   "    UID u0a144: 0.0201 fg: 0.01 bg: 0.005 fgs: 0.002 ( sensors=0.0201 (4s) )\n"
                                   "    Uid u0a9: 12.5 ( cpu=1 )\n    UID 1010: 9.69e-06 ( wifi=1 )\n")
    assert cap == 3000 and use[10144].mah == 0.0201 and use[10144].background_mah == pytest.approx(0.007)
    assert use[10009].mah == 12.5 and use[10009].background_mah is None and use[1010].mah < 1e-4
    assert p.uid_number("u10a5") == 1010005


def test_sizes():
    text = 'Package Names: ["a.b","c.d"]\nApp Sizes: [1,2]\nApp Data Sizes: [30,40]\nCache Sizes: [5,6]\n'
    assert p.parse_sizes(text) == {"a.b": (1, 30, 5), "c.d": (2, 40, 6)}
    assert p.parse_sizes("Latency: 1ms") == {} == p.parse_sizes(text.replace("[1,2]", "[1]"))


def test_appops_uid_mode_wins():
    text = """  Uid u0a1:
      MANAGE_EXTERNAL_STORAGE: mode=allow
      SYSTEM_ALERT_WINDOW: mode=ignore
    Package com.a:
      SYSTEM_ALERT_WINDOW (allow):
      MANAGE_EXTERNAL_STORAGE (default):
  Uid u0a2:
    Package com.b:
      SYSTEM_ALERT_WINDOW (allow):
  Uid u10a1:
    Package com.a:
      SYSTEM_ALERT_WINDOW (allow):
"""
    got = p.parse_appops(text, {"MANAGE_EXTERNAL_STORAGE", "SYSTEM_ALERT_WINDOW"})
    assert got == {"com.a": {"MANAGE_EXTERNAL_STORAGE": "allow", "SYSTEM_ALERT_WINDOW": "ignore"},
                   "com.b": {"SYSTEM_ALERT_WINDOW": "allow"}}


def test_admins_and_components():
    text = "  Enabled Device Admins (User 0, provisioningState: 0):\n    com.x/.Admin:\n      uid=1\n" \
           "  Enabled Device Admins (User 10, provisioningState: 0):\n    com.y/.Admin:\n"
    assert p.parse_admins(text) == {"com.x"}
    assert p.parse_components("null\n") == {}
    assert p.parse_components("a.b/.S:c.d/.T:a.b/.U\n") == {"a.b": ["a.b/.S", "a.b/.U"], "c.d": ["c.d/.T"]}


def test_devices_and_mdns():
    d = parse_devices("List of devices attached\nR5  device product:x model:Pixel_8 device:y\nZZ unauthorized usb:1\n")
    assert d == [Device("R5", "device", "Pixel_8"), Device("ZZ", "unauthorized")]
    assert parse_mdns("List\nadb-1 _adb-tls-pairing._tcp. 10.0.0.2:4000\nadb-1\t_adb-tls-connect._tcp\t10.0.0.2:5000") \
        == [("adb-1", "pairing", "10.0.0.2:4000"), ("adb-1", "connect", "10.0.0.2:5000")]
    assert valid_host_port("192.168.1.2:5555")
    assert not any(map(valid_host_port, ("192.168.1.2", "-x:5555", "a b:1", "h:99999")))


def test_unknown_values_never_match_a_threshold():
    a = App("com.a.b")
    for c in (Criteria(min_unused=1), Criteria(min_battery_pct=0.1), Criteria(min_size_mb=1)):
        assert not matches(a, c)
    presets = {x.label: x for x in PRESETS}
    for name in ("Unused 30+ days", "Battery drainers", "Never opened", "Large (500 MB+)", "Cleanup candidates"):
        assert not presets[name].test(a)
    keyboard = App("com.k.b", days_unused=400, roles={"keyboard"})
    assert not presets["Unused 90+ days"].test(keyboard)


class FakePhone(Phone):
    def __init__(self, answer="Success"):
        self.serial, self.answer, self.sent = "fake", answer, []

    def shell(self, command, timeout=30):
        self.sent.append(command)
        return Result(True, self.answer)


def test_protected_apps_are_never_touched():
    phone = FakePhone()
    for a in (App("com.android.systemui", system=True, uid=10100), App("com.x.y", system=True, uid=1000),
              App("com.my.keys", uid=10200, roles={"keyboard"}), App("com.my.home", uid=10201, roles={"home screen"})):
        for r in (actions.uninstall(phone, a, 0), actions.clear_data(phone, a, 0), actions.force_stop(phone, a, 0),
                  actions.set_enabled(phone, a, 0, False), actions.limit_background(phone, a, 0, True),
                  actions.revoke(phone, a, 0, {"sms"})):
            assert not r.ok and r.output.startswith("Skipped")
    assert phone.sent == []


def test_shell_injection_and_path_escapes_are_refused():
    phone = FakePhone()
    with pytest.raises(ValueError):
        actions.uninstall(phone, App("com.a.b; reboot", uid=10200), 0)
    for path in ("/data/x", "/storage/emulated/0/", "/storage/emulated/0/../x", "/storage/emulated/0/a//b"):
        assert not actions.delete_path(phone, path, 0).ok
    for path in ("/storage/emulated/0/DCIM", "/storage/emulated/0/Android/data", "/storage/emulated/0/DCIM/data/a.b"):
        assert not actions.delete_path(phone, path, 0, folder=True).ok
    assert phone.sent == []
    phone.answer = ""
    assert actions.delete_path(phone, "/storage/emulated/0/a '$(x).mp4", 0).ok
    assert """'/storage/emulated/0/a '"'"'$(x).mp4'""" in phone.sent[0]


def test_accessibility_revoke_keeps_other_services():
    phone = FakePhone("com.good/.S:com.bad/.T")
    actions._drop_accessibility(phone, "com.bad", 0)
    assert phone.sent[1].endswith("enabled_accessibility_services com.good/.S")


def test_bulk_continues_after_failure_and_stops_on_cancel():
    def work(x):
        if x == 1:
            raise RuntimeError("boom")
        return Result(True, "Done")
    got = actions.run_bulk([0, 1, 2], work, str, "s", "t")
    assert [r.ok for _, r in got] == [True, False, True]
    assert len(actions.HISTORY.read_text().splitlines()) == 3
    seen = []
    assert len(actions.run_bulk([0, 2, 3], work, str, "s", "t", lambda *a: seen.append(a), lambda: len(seen) >= 2)) == 2


def test_adb_timeout_is_reported():
    import sys
    a = Adb(sys.executable)
    r = a.run("-c", "import time; time.sleep(5)", timeout=0.5)
    assert not r.ok and "Timed out" in r.output


def test_ratings(tmp_path, monkeypatch):
    import io
    import json

    from trimleaf import ratings
    good = json.dumps({"com.a.b": {"removal": "Unsafe", "description": "x", "neededBy": []},
                       "com.a.c": {"removal": "Recommended"}, "com.a.d": {"removal": "Mystery"}}).encode()
    path = tmp_path / "data" / "r.json"
    assert ratings.load(path) == {}
    monkeypatch.setattr(ratings.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(good))
    assert set(ratings.download(path)) == {"com.a.b", "com.a.c"} == set(ratings.load(path))
    monkeypatch.setattr(ratings.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"[]"))
    with pytest.raises(ValueError):
        ratings.download(path)
    assert path.read_bytes() == good  # a bad download keeps the old list
    system = [App(n, system=True, uid=10200) for n in ("com.a.b", "com.a.c", "com.a.d")]
    ratings.apply(system, ratings.load(path))
    assert [a.removal for a in system] == ["Keep", "Safe", "Unrated"]
    assert not actions.uninstall(FakePhone(), system[0], 0).ok
    mine = App("com.a.b", uid=10200)
    ratings.apply([mine], ratings.load(path))
    assert mine.removal == "" and not mine.protected


def test_adb_archive_is_unpacked_safely(tmp_path):
    import io
    import zipfile

    from trimleaf import platform_tools
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as z:
        for name in ("platform-tools/adb.exe", "platform-tools/fastboot.exe", "../adb.exe", "platform-tools/x/adb.exe"):
            z.writestr(name, "x")
    assert platform_tools.unpack(raw.getvalue(), tmp_path / "pt").name == "adb.exe"
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["adb.exe"]
