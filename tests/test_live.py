"""End to end on a real emulator. Skipped unless LIVE_EMULATOR and LIVE_APKS are set.

LIVE_EMULATOR must be an emulator serial: these tests delete things.
LIVE_APKS is a folder with alpha.apk and beta.apk (com.example.*) that request camera, SMS and overlay.
"""
import os
from pathlib import Path

import pytest

from trimleaf import actions as act
from trimleaf.adb import Adb, Phone
from trimleaf.scanner import scan

SERIAL, APKS = os.environ.get("LIVE_EMULATOR", ""), os.environ.get("LIVE_APKS", "")
pytestmark = pytest.mark.skipif(not (SERIAL.startswith("emulator-") and APKS), reason="no emulator given")


@pytest.fixture(scope="module")
def phone():
    p = Phone(Adb(), SERIAL)
    for n in ("alpha", "beta"):
        p.run("uninstall", f"com.example.{n}")
        assert p.run("install", "-g", str(Path(APKS) / f"{n}.apk"), timeout=60).ok
    return p


def get(phone, pkg):
    return next((a for a in scan(phone).apps if a.package == pkg), None)


def test_access_background_disable(phone):
    a = get(phone, "com.example.alpha")
    assert {"camera", "sms", "overlay"} <= a.access and a.enabled and a.sideloaded
    r = act.revoke(phone, a, 0, {"camera", "sms", "overlay"})
    assert r.ok, r.output
    assert act.limit_background(phone, a, 0, True).ok
    assert act.set_enabled(phone, a, 0, False).ok
    assert act.force_stop(phone, a, 0).ok
    a = get(phone, "com.example.alpha")
    assert not a.access and a.background_restricted and not a.enabled
    assert act.set_enabled(phone, a, 0, True).ok and act.limit_background(phone, a, 0, False).ok
    assert act.clear_data(phone, a, 0).ok
    a = get(phone, "com.example.alpha")
    assert a.enabled and not a.background_restricted


def test_backup_uninstall_reinstall(phone, tmp_path):
    b = get(phone, "com.example.beta")
    saved = act.backup_apk(phone, b, 0, tmp_path)
    assert saved.ok, saved.output
    assert act.uninstall(phone, b, 0).ok
    assert "beta" not in phone.shell("pm list packages com.example").output
    again = act.uninstall(phone, b, 0)
    assert not again.ok and "not installed" in again.output
    assert act.install_apks(phone, [str(f) for f in Path(saved.output).iterdir()]).ok
    assert act.uninstall(phone, b, 0, keep_data=True).ok
    assert act.install_apks(phone, [str(Path(APKS) / "beta.apk")]).ok


def test_system_app_round_trip(phone):
    y = get(phone, "com.google.android.youtube")
    assert act.uninstall(phone, y, 0).ok
    s = scan(phone)
    assert "com.google.android.youtube" in s.removed_system
    r = act.restore_system(phone, "com.google.android.youtube", 0)
    assert r.ok, r.output
    assert get(phone, "com.google.android.youtube")


def test_accessibility_revoke_keeps_others(phone):
    # Android drops services that do not exist, so this uses two real ones.
    talkback = "com.google.android.marvin.talkback"
    menu = "com.android.systemui.accessibility.accessibilitymenu/.AccessibilityMenuService"
    phone.shell(f"settings put secure enabled_accessibility_services {talkback}/.TalkBackService:{menu}")
    try:
        a = get(phone, talkback)
        assert "accessibility" in a.access
        r = act.revoke(phone, a, 0, {"accessibility"})
        assert r.ok, r.output
        left = phone.shell("settings get secure enabled_accessibility_services").output
        assert "accessibilitymenu" in left and "marvin" not in left
    finally:
        phone.shell("settings delete secure enabled_accessibility_services")


def test_storage(phone, tmp_path):
    root = "/storage/emulated/0"
    phone.shell(f"dd if=/dev/zero of=\"{root}/Download/it's \\$big.bin\" bs=1048576 count=3; "
                f"mkdir -p {root}/Android/media/com.gone.app; echo x > {root}/Android/media/com.gone.app/f")
    files = act.find_large_files(phone, 0, 2)
    big = next(f for f in files if f.path.endswith("it's $big.bin"))
    assert big.size == 3 * 2 ** 20
    assert act.delete_path(phone, big.path, 0).ok
    left = act.find_leftovers(phone, 0, scan(phone).known_packages)
    assert [f.path for f in left] == [f"{root}/Android/media/com.gone.app"]
    assert act.delete_path(phone, left[0].path, 0, folder=True).ok
    assert act.find_leftovers(phone, 0, scan(phone).known_packages) == []
    assert act.trim_caches(phone).ok


def test_phone_tools(phone, tmp_path):
    assert act.set_animation_scale(phone, "0.5").ok
    assert phone.shell("settings get global window_animation_scale").output.strip() == "0.5"
    shot = act.screenshot(phone, str(tmp_path / "s.png"))
    assert shot.ok, shot.output
    assert (tmp_path / "s.png").read_bytes()[:4] == b"\x89PNG"
    assert act.open_app_info(phone, get(phone, "com.example.alpha")).ok
