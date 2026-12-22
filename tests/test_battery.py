import pytest

from trimleaf import battery as b, parsers as p
from trimleaf.models import App

USAGE = """    Capacity: 5000, Computed drain: 4000, actual drain: 4000
    Global
      screen: 646 apps: 646
    UID u0a5: 400 fg: 40.0 (2h 9m) bg: 25.5 (2h 25m 35s) fgs: 200 (1m 29s) cached: 14.5 (1d 0h)
      screen=30 cpu=100 cpu:fg=10 cpu:bg=20 cpu:fgs=60 cpu:cached=10 mobile_radio=270 (1h 2m) mobile_radio:bg=5.5 mobile_radio:fgs=140
      (on battery, screen on) screen=1 cpu=999
    UID u0a6: 0.0201 ( sensors=0.0201 (4s 463ms) )
    UID 1000: 700 bg: 700
      cpu=700 cpu:bg=700
"""
HOUR = 3600000
CHECKIN = f"""9,0,l,bt,1,{20 * HOUR},1,2,3,1797834549290,{15 * HOUR},9,5000,1,1,0
9,10005,l,awl,"",{3 * HOUR},{2 * HOUR}
9,10005,l,wl,*job*/com.a.a/.sync.SyncJob,0,f,0,0,0,0,900,p,5,0,1,7200000,7100000,bp,5,0,1,7100000,0,w,0,0,0,0
9,10005,l,wl,"odd,name",0,f,0,0,0,0,900,p,5,0,1,8,7,bp,5,0,1,7,0,w,0,0,0,0
9,10005,l,wua,*walarm*:x,300
9,10005,l,jb,"com.a.a/.J",50,4,40,3
9,10005,l,nt,1,1,1,1,0,0,0,0,0,0,0,0,0,0,104857600,0,0,1048576
9,10005,l,fg,600000,4
9,10005,l,fgs,{15 * HOUR},4
9,10005,l,sr,-10000,9,9,9,9,{2 * HOUR}
9,10005,l,pr,com.a.a,1,1,1,1,0,4
9,10005,l,pr,broken
"""


def consumer(app=None, mah=400, bg=240, **detail):
    c = b.Consumer(10005, "A", mah, 10, bg, [app or App("com.a.a", uid=10005)], b.Detail(**detail))
    c.reasons = b.diagnose(c, 20)
    b.recommend(c)
    return c


def titles(c):
    return {r.title for r in c.reasons}


def test_parsing():
    capacity, uses = p.parse_battery_use(USAGE)
    assert capacity == 5000 and b.parse_total(USAGE) == 4000
    assert uses[10005].mah == 400 and uses[10005].background_mah == 240  # durations sit between the numbers
    d = b.parse_breakdown(USAGE)
    assert d[10005].parts == {"screen": 30, "cpu": 100, "mobile_radio": 270}
    assert d[10005].background == {"cpu": 90, "mobile_radio": 145.5} and d[10006].parts == {"sensors": 0.0201}
    period = b.parse_checkin(CHECKIN, d)
    assert (period.hours, period.screen_hours, period.start_ms) == (20, 5, 1797834549290)
    a = d[10005]
    assert (a.awake_ms, a.alarms, a.jobs, a.job_ms, a.crashes) == (2 * HOUR, 300, 3, 40, 4)
    assert (a.mobile_bytes, a.wifi_bytes, a.screen_ms, a.service_ms, a.gps_ms) == \
        (104857600, 1048576, 600000, 15 * HOUR, 2 * HOUR)
    assert b._tag(a.awake_by) == "SyncJob"
    assert b.parse_checkin("", {}) == b.Period()


def test_reasons_name_the_behaviour():
    d = b.parse_breakdown(USAGE)
    b.parse_checkin(CHECKIN, d)
    c = consumer(**vars(d[10005]))
    assert titles(c) == {"Keeps the phone awake", "Wakes the phone often", "Uses GPS in the background", "Keeps crashing",
                         "Busy with data in the background", "Never really closes", "Mobile data use in the background"}
    assert c.reasons[0].level == 2 and "15 an hour" in " ".join(r.text for r in c.reasons)


def test_own_use_is_not_blamed_on_the_app():
    c = consumer(bg=20, screen_ms=3 * HOUR, parts={"screen": 300})
    assert titles(c) == {"You use it a lot"} and not c.fixes and "normal use" in c.note


def test_fixes_follow_cause_and_spare_alerting_apps():
    busy = dict(background={"mobile_radio": 200.0}, mobile_bytes=10 ** 9)
    assert consumer(**busy).fixes == ["limit", "datacut"]
    chat = consumer(App("com.a.a", uid=10005, interruptions=9, battery_exempt=True), **busy)
    assert chat.fixes == ["unexempt"] and chat.options[:2] == ["limit", "datacut"] and "alerts" in chat.note
    done = consumer(App("com.a.a", uid=10005, background_restricted=True, data_blocked=True), **busy)
    assert not done.fixes
    keyboard = consumer(App("com.a.a", uid=10005, roles={"keyboard"}), **busy)
    assert not keyboard.fixes and not keyboard.options and "Protected" in keyboard.note
    small = b.Consumer(10005, "A", 1, .1, 1, [App("com.a.a", uid=10005)], b.Detail(**busy))
    small.reasons = b.diagnose(small, 20)
    b.recommend(small)
    assert not small.fixes and "too little" in small.note


def test_shared_uids_are_one_entry():
    apps = [App(f"com.s.p{i}", system=True, uid=1000) for i in range(5)] + [App("com.a.a", uid=10005)]
    _, uses = p.parse_battery_use(USAGE)
    got = b.build(apps, uses, b.parse_breakdown(USAGE), 4000, 20)
    assert [(c.name, c.share, len(c.apps)) for c in got] == [("Android system", 17.5, 5), ("A", 10, 1)]
    assert got[0].app is None and not got[0].fixes and "Android itself" in got[0].note


def test_tips():
    got = b.tips({"system screen_off_timeout": "120000", "global wifi_scan_always_enabled": "1",
                  "global ble_scan_always_enabled": "0", "system screen_brightness_mode": "1"})
    assert [t.key for t in got] == ["system screen_off_timeout", "global wifi_scan_always_enabled"]
    assert "2 min" in got[0].text and b.tips({"system screen_off_timeout": "2147483647"}) == []


def test_settings_are_checked():
    from trimleaf import actions
    with pytest.raises(ValueError):
        actions.put_setting(None, "system x; reboot", "1")
    with pytest.raises(ValueError):
        actions.put_setting(None, "system x", "1; reboot")
