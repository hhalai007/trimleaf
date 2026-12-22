import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from trimleaf import actions, changes, parsers as p
from trimleaf.access import USE_OPS
from trimleaf.adb import Phone, Result
from trimleaf.memory import PhoneMemory, compare, effect
from trimleaf.models import App, Snapshot
from trimleaf.scanner import _idle

NOW = datetime(2026, 12, 22, 12)


def snap(apps, now=NOW, start=None, **kw):
    return Snapshot(apps, now=now, history_start=start or now - timedelta(days=50), **kw)


def test_usage_memory_outlives_androids_reset():
    mem, old = PhoneMemory("p"), datetime(2020, 1, 1)
    # First look: records go back to 1 June, app b was opened on 1 July.
    t1 = datetime(2026, 12, 20)
    b = App("com.b.b", first_install=old, last_opened=datetime(2026, 7, 1), days_unused=172)
    mem.remember(snap([b], t1, datetime(2026, 6, 1)), t1)
    # Android dropped its older records on 19 December, before our last look: nothing was missed.
    t2 = datetime(2026, 12, 30)
    a = App("com.a.a", first_install=old, never_opened=True, days_unused=11)
    b = App("com.b.b", first_install=old, never_opened=True, days_unused=11)
    s = snap([a, b], t2, datetime(2026, 12, 19))
    mem.remember(s, t2)
    assert a.never_opened and a.days_unused == (t2 - datetime(2026, 6, 1)).days
    assert not b.never_opened and b.days_unused == (t2 - datetime(2026, 7, 1)).days
    # A new period that began after our last look leaves a gap: claim only what is known.
    t3 = datetime(2027, 3, 1)
    a = App("com.a.a", first_install=old, never_opened=True)
    b = App("com.b.b", first_install=old, never_opened=True)
    mem.remember(snap([a, b], t3, datetime(2027, 2, 1)), t3)
    assert a.days_unused == b.days_unused == 28 and b.never_opened


def test_old_scans_are_thinned():
    mem = PhoneMemory("p")
    for d, h in ((10, 9), (10, 18), (5, 9), (1, 9), (1, 10), (0, 0)):
        mem.remember(snap([]), NOW - timedelta(days=d) + timedelta(hours=h - 12))
    assert [t.strftime("%d %H") for t in mem.scan_times()] == ["12 18", "17 09", "21 09", "21 10", "22 00"]


def test_compare():
    def scan(*apps):
        mem = PhoneMemory("c")
        mem.remember(snap(list(apps)), NOW)
        return mem.load_scan(NOW)
    old = scan(App("com.a.a", size=10 ** 8, installer="com.android.vending", version="1"), App("com.gone.x"))
    new = scan(App("com.a.a", size=10 ** 9, installer="com.android.vending", version="2", access={"sms", "camera"}),
               App("com.new.apk", access={"accessibility"}))
    got = [(d.level, d.package, d.text) for d in compare(old, new)]
    assert (2, "com.new.apk", "New app, not from an app store. Has: Accessibility service") in got
    assert (2, "com.a.a", "Gained access: SMS, Camera") in got
    assert (1, "com.a.a", "Grew by 858 MB") in got and (0, "com.a.a", "Updated from 1 to 2") in got
    assert (1, "com.gone.x", "Removed") in got and compare(new, new) == []


def battery_scan(when, start, hours, mah, bg):
    return {"time": when.isoformat(), "battery": {"start": start.isoformat(), "hours": hours, "screen": hours / 4},
            "apps": {"com.a.a": {"mah": mah, "background": bg}}}


def test_effect_before_and_after():
    d = timedelta(days=1)
    change = NOW
    scans = [battery_scan(NOW - 2 * d, NOW - 3 * d, 10, 100, 80), battery_scan(NOW - d / 24, NOW - d, 10, 100, 80),
             battery_scan(NOW + d / 24, NOW - d, 11, 120, 100),   # same charge, spans the change: ignored
             battery_scan(NOW + d / 2, NOW - d, 19, 130, 104)]    # same charge: only the 8 new hours count
    e = effect(scans, "com.a.a", change)
    assert (e.before_hours, e.after_hours, e.before, e.after, e.background) == (20, 8, 8, 0.5, True)
    assert e.verdict.startswith("Helped: 94%")
    assert effect(scans[:3], "com.a.a", change).verdict.startswith("Too early")
    assert effect(scans[2:], "com.a.a", change).verdict.startswith("Not enough")
    assert effect(scans, "com.other", change).before is None


OPS = """  Uid u0a5:
    Package com.a.a:
      CAMERA (allow):
        null=[
          Access: [top-s] 2026-12-01 10:00:00.123 (-21d)
          Access: [bg-s] 2026-12-03 10:00:00.123 (-19d) duration=+1s
          Reject: [bg-s]2026-12-09 10:00:00.123 (-13d)
        ]
      MONITOR_LOCATION (allow / switch COARSE_LOCATION=allow):
          Access: [bg-s] 2026-12-05 10:00:00.123 (-1d)
      FINE_LOCATION (allow):
          Access: [cch-s] 2026-12-04 10:00:00.123 (-1d)
  Uid u10a5:
    Package com.a.a:
      READ_SMS (allow):
          Access: [bg-s] 2026-12-05 10:00:00.123 (-1d)
"""


def test_access_use_and_idle():
    used = p.parse_access_use(OPS, USE_OPS)["com.a.a"]
    loc = datetime(2026, 12, 4, 10)
    assert used == {"camera": datetime(2026, 12, 3, 10), "location": loc, "bglocation": loc}
    a = App("com.a.a", first_install=datetime(2025, 1, 1), access={"camera", "sms", "admin", "files"}, access_used=used)
    assert _idle(a, NOW) == {"sms"}  # admin and files leave no dependable record, so nothing is claimed
    assert _idle(a, NOW + timedelta(days=100)) == {"sms", "camera"}
    a.first_install = NOW - timedelta(days=3)
    assert _idle(a, NOW) == set()


def test_interruptions():
    line = '    time="x" type=NOTIFICATION_INTERRUPTION package=com.a.a channelId=c flags=0x0\n'
    assert p.parse_interruptions(f"user=0\n{line}{line}user=10\n{line}") == {"com.a.a": 2}


class Scripted(Phone):
    def __init__(self, answers):
        self.serial, self.answers, self.sent = "fake", answers, []

    def shell(self, command, timeout=30):
        self.sent.append(command)
        return Result(True, next((v for k, v in self.answers.items() if k in command), ""))


def test_duplicates_keep_the_camera_copy():
    r, h = "/storage/emulated/0", "a" * 32
    files = [(f"{r}/WhatsApp/Media/x.jpg", 5000, 100), (f"{r}/DCIM/x.jpg", 5000, 900), (f"{r}/Download/y.jpg", 5000, 1),
             (f"{r}/Music/solo.mp3", 7000, 1), (f"{r}/.thumbs/x.jpg", 5000, 1)]
    phone = Scripted({"find ": "\n".join(f"{s}|{t}|{n}" for n, s, t in files),
                      "md5sum": f"{h}  {files[0][0]}\n{h}  {files[1][0]}\n{'b' * 32}  {files[2][0]}\n"})
    got = actions.find_duplicates(phone, 0)
    assert [(f.path, f.keep) for f in got] == [(files[0][0], files[1][0])]
    assert "solo" not in phone.sent[1] and ".thumbs" not in phone.sent[1]
    assert not actions.delete_duplicate(phone, got[0], 0).ok  # cmp did not say SAME
    assert not any(c.startswith("rm") for c in phone.sent)


def test_undo_rules():
    mem = PhoneMemory("u")
    mine, sys_ = App("com.a.a"), App("com.s.s", system=True)
    for kind, app in (("uninstall", mine), ("uninstall", sys_), ("clear_data", mine), ("disable", mine)):
        mem.add_change(kind, app, {})
    newest = mem.changes()
    assert [changes.undo_note(c)[0] for c in newest] == [True, False, True, False]
    mem.mark_undone(newest[0].id)
    with open(mem.folder / "changes.jsonl", "a") as f:
        f.write('{"id": "half')
    assert mem.changes()[0].undone and len(mem.changes()) == 4


def test_recipe_round_trip(tmp_path):
    mem = PhoneMemory("r")
    a, b, c = App("com.a.a"), App("com.b.b"), App("com.c.c")
    for kind, app, detail in (("limit", a, {}), ("limit", b, {}), ("unlimit", b, {}), ("uninstall", c, {}),
                              ("revoke", a, {"keys": ["sms"]}), ("revoke", a, {"keys": ["camera"]})):
        mem.add_change(kind, app, detail)
    recipe = changes.make_recipe(snap([a, b], removed_system=["com.s.s"]), mem.changes())
    assert recipe["limit"] == ["com.a.a"] and recipe["uninstall"] == ["com.c.c", "com.s.s"]
    assert recipe["revoke"] == {"com.a.a": ["camera", "sms"]}
    recipe["disable"] = ["com.x; reboot", 5, "com.android.systemui"]
    recipe["revoke"]["com.a.a"].append("nonsense")
    path = tmp_path / "r.json"
    path.write_text(json.dumps(recipe))
    loaded = changes.read_recipe(str(path))
    assert loaded["disable"] == ["com.android.systemui"] and loaded["revoke"] == {"com.a.a": ["camera", "sms"]}
    other = snap([App("com.a.a", access={"sms"}), App("com.c.c"), App("com.android.systemui", system=True)], model="B")
    steps = changes.plan_recipe(loaded, other, SimpleNamespace())
    assert [(s.kind, s.app.package, s.keys) for s in steps] == [
        ("uninstall", "com.c.c", ()), ("limit", "com.a.a", ()), ("revoke", "com.a.a", ("sms",))]
    path.write_text("[1]")
    with pytest.raises(ValueError):
        changes.read_recipe(str(path))
