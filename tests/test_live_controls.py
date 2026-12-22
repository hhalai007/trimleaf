"""Uses every phone tool on an emulator. Set LIVE_EMULATOR, such as emulator-5584."""
import os

import pytest

from trimleaf import controls as c, memory, scanner, vitals
from trimleaf.adb import Adb, Phone
from trimleaf.changes import Target, undo

SERIAL = os.environ.get("LIVE_EMULATOR", "")
pytestmark = pytest.mark.skipif(not SERIAL.startswith("emulator-"), reason="no emulator given")


@pytest.fixture
def phone():
    return Phone(Adb(), SERIAL)


def test_every_setting_and_its_undo(phone, tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "ROOT", tmp_path)
    mem = memory.PhoneMemory("x")
    t = Target(phone, 0, mem)
    for name, choice in c.CHOICES.items():
        before = c.read_state(phone)[0]
        now = c.current(choice, before)
        option = 1 if now != 1 else 0
        assert c.choose(t, name, option).ok, name
        assert c.current(choice, c.read_state(phone)[0]) == option, name
        assert undo(t, mem.changes()[0], {}).ok, name
        assert c.read_state(phone)[0] == before, name


def test_switches(phone):
    state = c.read_state(phone)[1]
    assert set(state) == set(c.SWITCHES)
    for name in ("dark", "dnd", "bluetooth", "wifi"):
        r = c.switch(phone, name, not state[name])
        assert r.ok, (name, r.output)
        for _ in range(8):
            phone.shell("sleep 1")
            if c.read_state(phone)[1][name] != state[name]:
                break
        else:
            pytest.fail(name)
        c.switch(phone, name, state[name])


def test_sending_typing_and_recording(phone, tmp_path):
    f = tmp_path / "it's a $note.txt"
    f.write_text("hi")
    assert c.send_file(phone, str(f), 0).ok
    assert not c.send_file(phone, str(f), 0).ok  # not overwritten
    phone.shell("rm -f '/sdcard/Download/it'\\''s a $note.txt'")
    assert c.press(phone, "Home").ok and c.open_link(phone, "https://example.com/?a=1&b=2").ok
    assert c.type_text(phone, "a b & 'c' $d").ok
    assert c.record(phone, str(tmp_path / "s.mp4"), 3).ok and (tmp_path / "s.mp4").stat().st_size > 1000
    assert c.save_log(phone, str(tmp_path / "l.txt")).ok


def test_readings(phone):
    a = vitals.parse_live(phone.shell(vitals.LIVE, 20).output)
    phone.shell("sleep 1")
    b = vitals.parse_live(phone.shell(vitals.LIVE, 20).output)
    assert 0 <= vitals.rate(a, b)["cpu"] <= 100 and a.memory > a.memory_free > 0 and a.level is not None
    s = scanner.scan(phone)
    assert s.details.sensors and s.details.cores and s.details.screen and s.details.up and s.activity


def test_live_sensors_and_nothing_left_behind(phone):
    from trimleaf.onphone import Senses
    sensors = [x for x in vitals.parse_sensors(phone.shell("dumpsys sensorservice", 30).output) if x.kind]
    s, seen = Senses(phone, [x.handle for x in sensors]), {}
    for n, values in enumerate(s.lines()):
        seen |= values
        if n == 10:
            s.close()
            break
    assert any(int(x.handle, 16) in seen for x in sensors if x.kind == "accelerometer")
    phone.shell("sleep 3")
    assert phone.shell("ps -A -o ARGS | grep -c '^app_process / Senses'").output.strip() == "0"
