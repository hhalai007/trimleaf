"""Phone settings and one-off commands behind the Phone tools page."""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from .actions import explain, put_setting
from .adb import Phone, Result
from .changes import Target
from .models import App
from .parsers import split_sections

ANIMATIONS = ("global window_animation_scale", "global transition_animation_scale", "global animator_duration_scale")
DNS_MODE, DNS_HOST = "global private_dns_mode", "global private_dns_specifier"


@dataclass(frozen=True)
class Choice:
    """A setting with named values. Each value lists what to write, so it can be undone exactly."""
    title: str
    note: str
    options: tuple[tuple[str, tuple[tuple[str, str], ...]], ...]


def _one(key: str, *options: tuple[str, str]) -> tuple:
    return tuple((name, ((key, value),)) for name, value in options)


CHOICES = {
    "timeout": Choice("Screen turns off after", "Shorter saves battery", _one(
        "system screen_off_timeout", ("15 seconds", "15000"), ("30 seconds", "30000"), ("1 minute", "60000"), ("2 minutes", "120000"),
        ("5 minutes", "300000"), ("10 minutes", "600000"), ("30 minutes", "1800000"))),
    "awake": Choice("Stay on while charging", "Handy while you work on the phone", _one(
        "global stay_on_while_plugged_in", ("Off", "0"), ("On", "7"))),
    "font": Choice("Text size", "", _one("system font_scale", ("Small", "0.85"), ("Normal", "1.0"), ("Large", "1.15"), ("Larger", "1.3"),
                                         ("Largest", "1.5"))),
    "animations": Choice("Animations", "Faster ones make the phone feel quicker", tuple(
        (name, tuple((k, value) for k in ANIMATIONS)) for name, value in (("Normal", "1"), ("Twice as fast", "0.5"), ("Off", "0")))),
    "touches": Choice("Show touches", "A dot where you touch, for recordings", _one("system show_touches", ("Off", "0"), ("On", "1"))),
    "dns": Choice("Private DNS", "Encrypts website lookups. Some choices also block ads or harmful sites. The provider sees which sites "
                  "you look up", (("Off", ((DNS_MODE, "off"),)), ("Automatic", ((DNS_MODE, "opportunistic"),)),
                                  *((name, ((DNS_HOST, host), (DNS_MODE, "hostname"))) for name, host in (
                                      ("AdGuard: blocks ads", "dns.adguard-dns.com"),
                                      ("Quad9: blocks harmful sites", "dns.quad9.net"), ("Cloudflare", "one.one.one.one"))))),
}
# What Android does while a setting was never touched.
DEFAULTS = {**dict.fromkeys(ANIMATIONS, "1"), "system show_touches": "0", "global stay_on_while_plugged_in": "0",
            "system font_scale": "1.0", DNS_MODE: "opportunistic"}
_KEYS = sorted({k for c in CHOICES.values() for _, values in c.options for k, _ in values})

# name: (title, on, off, needs a cable: it would cut the Wi-Fi link we work over)
SWITCHES = {
    "saver": ("Battery saver", "cmd power set-mode 1", "cmd power set-mode 0", False),
    "dark": ("Dark mode", "cmd uimode night yes", "cmd uimode night no", False),
    "dnd": ("Do not disturb", "cmd notification set_dnd priority", "cmd notification set_dnd off", False),
    "bluetooth": ("Bluetooth", "cmd bluetooth_manager enable", "cmd bluetooth_manager disable", False),
    "data": ("Mobile data", "svc data enable", "svc data disable", False),
    "wifi": ("Wi-Fi", "svc wifi enable", "svc wifi disable", True),
    "airplane": ("Airplane mode", "cmd connectivity airplane-mode enable", "cmd connectivity airplane-mode disable", True),
}
_STATE = "; ".join(f"echo; echo @@{k}; {{ {v}; }} 2>/dev/null" for k, v in {
    "settings": "; ".join(f'echo "{k}=$(settings get {k})"' for k in _KEYS),
    "saver": "settings get global low_power", "dark": "cmd uimode night", "dnd": "settings get global zen_mode",
    "bluetooth": "settings get global bluetooth_on", "data": "settings get global mobile_data", "wifi": "settings get global wifi_on",
    "airplane": "settings get global airplane_mode_on"}.items())

KEYS = {"Home": 3, "Back": 4, "Recent apps": 187, "Volume up": 24, "Volume down": 25, "Play or pause": 85, "Screen on or off": 26}


def wireless(serial: str) -> bool:
    return ":" in serial or "_adb-tls" in serial


def read_state(phone: Phone) -> tuple[dict[str, str], dict[str, bool]]:
    """Current settings, and which switches are on. What the phone does not tell is left out."""
    s = split_sections(phone.shell(_STATE, 20).output)
    settings = dict(re.findall(r"^(\w+ \w+)=(\S*)$", s.get("settings", ""), re.M))
    on = {}
    for name in SWITCHES:
        value = s.get(name, "").strip()
        if name == "dark":
            if m := re.search(r"Night mode: (yes|no)", value):
                on[name] = m[1] == "yes"
        elif value.isdigit():
            on[name] = value != "0"
    return settings, on


def _same(a: str, b: str) -> bool:
    try:
        return float(a) == float(b)
    except ValueError:
        return a == b


def current(choice: Choice, settings: dict[str, str]) -> int | None:
    """Which option the phone is set to now."""
    for n, (_, values) in enumerate(choice.options):
        if all(_same(DEFAULTS.get(k, "") if settings.get(k, "null") in ("", "null") else settings[k], v) for k, v in values):
            return n
    return None


def choose(t: Target, name: str, option: int) -> Result:
    choice = CHOICES[name]
    label, values = choice.options[option]
    settings, _ = read_state(t.phone)
    before = []
    for key, value in values:
        old = settings.get(key) or "null"
        r = put_setting(t.phone, key, value) if not _same(old, value) else Result(True, "")
        if not r.ok:
            for k, v in reversed(before):  # never leave it half done
                put_setting(t.phone, k, v)
            return r
        before.append((key, old))
    if t.memory:
        first, *more = reversed(before)
        t.memory.add_change("setting", App("android", system=True), {"key": first[0], "old": first[1], "more": more,
                                                                     "title": f"{choice.title}: {label}"})
    return Result(True, f"{choice.title}: {label}")


def switch(phone: Phone, name: str, on: bool) -> Result:
    title, yes, no, cable = SWITCHES[name]
    if cable and wireless(phone.serial):
        return Result(False, "This would cut the Wi-Fi connection Trimleaf is using. Connect with a cable first.")
    r = phone.shell(yes if on else no, 20)
    bad = re.search(r"exception|error|unknown command|not allowed|denied", r.output, re.I)
    return Result(True, f"{title} is {'on' if on else 'off'}") if r.ok and not bad else Result(False, r.output.strip() or "No answer")


def press(phone: Phone, key: str) -> Result:
    r = phone.shell(f"input keyevent {KEYS[key]}", 15)
    return Result(r.ok, key if r.ok else r.output)


def type_text(phone: Phone, text: str) -> Result:
    if not text or not text.isascii() or not text.isprintable():
        return Result(False, "Android can only type plain English letters, digits and signs this way, on one line.")
    r = phone.shell("input text " + shlex.quote(text.replace(" ", "%s")), 30)
    return Result(r.ok and "xception" not in r.output, "Typed" if r.ok else r.output)


def open_link(phone: Phone, link: str) -> Result:
    link = link.strip()
    if not re.fullmatch(r"https?://[^\s'\"\\]+", link):
        return Result(False, "Enter a full address that starts with https://")
    r = phone.shell("am start -a android.intent.action.VIEW -d " + shlex.quote(link), 20)
    return Result(r.ok and "Error" not in r.output, "Opened on the phone" if r.ok and "Error" not in r.output else r.output)


def send_file(phone: Phone, path: str, user: int) -> Result:
    folder = f"/storage/emulated/{user}/Download"
    name = Path(path).name
    if phone.shell(f"[ -e {shlex.quote(f'{folder}/{name}')} ] && echo there").output.strip() == "there":
        return Result(False, "A file with this name is already in Download; not overwritten")
    r = phone.run("push", path, f"{folder}/{name}", timeout=1800)
    return Result(r.ok, "Saved in Download" if r.ok else explain(r.output))


def record(phone: Phone, target: str, seconds: int) -> Result:
    remote = "/data/local/tmp/trimleaf-screen.mp4"
    phone.shell(f"screenrecord --time-limit {int(seconds)} {remote}", seconds + 30)
    r = phone.run("pull", remote, target, timeout=300)
    phone.shell(f"rm -f {remote}")
    return Result(r.ok, target if r.ok else "The phone could not record its screen. " + explain(r.output))


def save_log(phone: Phone, target: str) -> Result:
    r = phone.shell("logcat -d -v threadtime -t 20000", 90)
    if not r.ok or not r.output.strip():
        return Result(False, r.output or "The log is empty")
    Path(target).write_text(r.output, encoding="utf-8")
    return Result(True, target)


def bug_report(phone: Phone, target: str) -> Result:
    r = phone.run("bugreport", target, timeout=900)
    done = r.ok and Path(target).is_file()
    return Result(done, target if done else explain(r.output))


def optimize_apps(phone: Phone) -> Result:
    r = phone.shell("cmd package bg-dexopt-job", 3600)
    done = r.ok and bool(re.search(r"Success|Job finished", r.output))  # the wording depends on the Android version
    return Result(done, "Android finished optimizing the apps" if done else r.output.strip() or "The phone stopped early")


def power(phone: Phone, how: str) -> Result:
    command = {"restart": ("reboot",), "off": ("shell", "reboot", "-p"), "recovery": ("reboot", "recovery"),
               "bootloader": ("reboot", "bootloader")}[how]
    return phone.run(*command, timeout=30)


def stop_debugging(phone: Phone) -> Result:
    # The link drops the moment this works, so an error here means little.
    r = phone.shell("settings put global adb_wifi_enabled 0; settings put global adb_enabled 0", 10)
    if "xception" in r.output:
        return Result(False, r.output)
    return Result(True, "USB debugging is off. Turn it on again in Developer options when you need it.")
