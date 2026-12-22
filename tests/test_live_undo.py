"""Undo, recipes and duplicates on a real emulator. Same switches as test_live.py; uses com.example.gamma."""
import json
import os
from pathlib import Path

import pytest

from trimleaf import actions as act, changes
from trimleaf.adb import Adb, Phone
from trimleaf.memory import PhoneMemory
from trimleaf.scanner import scan

SERIAL, APKS = os.environ.get("LIVE_EMULATOR", ""), os.environ.get("LIVE_APKS", "")
pytestmark = pytest.mark.skipif(not (SERIAL.startswith("emulator-") and APKS), reason="no emulator given")
PKG = "com.example.gamma"


@pytest.fixture
def t():
    p = Phone(Adb(), SERIAL)
    p.run("uninstall", PKG)
    assert p.run("install", "-g", str(Path(APKS) / "gamma.apk"), timeout=60).ok
    return changes.Target(p, 0, PhoneMemory("live"))


def apps(t):
    return {a.package: a for a in scan(t.phone).apps}


def undo_all(t):
    now = apps(t)
    for c in t.memory.changes():
        if changes.undo_note(c)[0]:
            r = changes.undo(t, c, now)
            assert r.ok, (c.kind, r.output)


def test_undo_every_reversible_change(t):
    before = apps(t)[PKG]
    assert before.notifications_on and before.access == {"camera", "sms", "overlay"}
    for kind in ("limit", "silence", "revoke", "disable"):
        r = changes.perform(t, kind, before, {"camera", "sms", "overlay"})
        assert r.ok, (kind, r.output)
    mid = apps(t)[PKG]
    assert not mid.access and not mid.enabled and mid.background_restricted and mid.notifications_on is False
    undo_all(t)
    after = apps(t)[PKG]
    assert (after.access, after.enabled, after.background_restricted, after.notifications_on) == \
        (before.access, True, False, True)
    assert all(c.undone for c in t.memory.changes())


def test_undo_uninstall_from_backup_and_recipe(t, tmp_path, monkeypatch):
    monkeypatch.setattr(act.backup_apk, "__defaults__", (tmp_path,))
    app = apps(t)[PKG]
    assert changes.perform(t, "uninstall", app, backup=True).ok
    s = scan(t.phone)
    recipe = tmp_path / "recipe.json"
    recipe.write_text(json.dumps(changes.make_recipe(s, t.memory.changes())))
    undo_all(t)
    assert PKG in apps(t)
    steps = changes.plan_recipe(changes.read_recipe(str(recipe)), scan(t.phone), t)
    mine = [x for x in steps if x.app.package == PKG]
    assert [x.kind for x in mine] == ["uninstall"]
    assert changes.perform(mine[0].target, mine[0].kind, mine[0].app).ok and PKG not in apps(t)


def test_duplicates(t):
    root = "/storage/emulated/0"
    t.phone.shell(f"mkdir -p {root}/DCIM/t {root}/Download/t; head -c 300000 /dev/urandom > {root}/DCIM/t/a.jpg; "
                  f"cp {root}/DCIM/t/a.jpg \"{root}/Download/t/it's a copy.jpg\"; "
                  f"head -c 300000 /dev/urandom > {root}/Download/t/other.jpg")
    try:
        found = [f for f in act.find_duplicates(t.phone, 0) if "/t/" in f.path]
        assert [(f.path, f.keep) for f in found] == [(f"{root}/Download/t/it's a copy.jpg", f"{root}/DCIM/t/a.jpg")]
        assert act.delete_duplicate(t.phone, found[0], 0).ok
        assert not act.delete_duplicate(t.phone, found[0], 0).ok
        assert t.phone.shell(f"ls {root}/DCIM/t").output.strip() == "a.jpg"
    finally:
        t.phone.shell(f"rm -rf {root}/DCIM/t {root}/Download/t")


def test_battery_fixes_and_undo(t):
    from trimleaf.battery import Tip
    from trimleaf.actions import exempt_from_limits
    assert exempt_from_limits(t.phone, PKG).ok
    s = scan(t.phone)
    app = next(a for a in s.apps if a.package == PKG)
    assert app.battery_exempt and not app.data_blocked and not app.wake_blocked and app.bucket
    for kind in ("unexempt", "datacut", "rest", "nowake"):
        r = changes.perform(t, kind, app)
        assert r.ok, (kind, r.output)
    now = apps(t)[PKG]
    assert (now.battery_exempt, now.data_blocked, now.wake_blocked, now.bucket) == (False, True, True, 45)
    key = "global wifi_scan_always_enabled"
    old = s.settings[key]
    assert changes.change_setting(t, Tip(key, "x", "", "0" if old != "0" else "1"), old).ok
    assert scan(t.phone).settings[key] != old
    undo_all(t)
    s = scan(t.phone)
    now = next(a for a in s.apps if a.package == PKG)
    assert (now.battery_exempt, now.data_blocked, now.wake_blocked) == (True, False, False) and now.bucket != 45
    assert s.settings[key] == old
