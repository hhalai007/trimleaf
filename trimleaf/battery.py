"""Why an app uses battery, and what would help.

Two Android sources are combined: `batterystats --usage` says how much energy went to which part of
the phone, `batterystats --checkin` says what the app was doing at the time.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field

from .models import NAMES, App
from .parsers import uid_number

PARTS = {"screen": "Screen", "cpu": "Processor", "mobile_radio": "Mobile data", "wifi": "Wi-Fi", "gnss": "GPS",
         "audio": "Sound", "video": "Video", "camera": "Camera", "bluetooth": "Bluetooth", "sensors": "Sensors",
         "wakelock": "Keeping awake", "flashlight": "Flashlight", "phone": "Calls"}
SYSTEM_UIDS = {0: "Android kernel", 1000: "Android system", 1001: "Phone network service", 1002: "Bluetooth service",
               1010: "Wi-Fi service", 1013: "Media service", 1021: "GPS service", 1036: "System log",
               1041: "Sound service", 1046: "Media codecs", 1047: "Camera service", 1073: "Network service",
               2000: "ADB (this connection)"}


@dataclass
class Detail:
    """What one uid did since the counters started."""
    parts: dict[str, float] = field(default_factory=dict)       # component -> mAh
    background: dict[str, float] = field(default_factory=dict)  # the same, while not on screen
    awake_ms: int = 0           # background time it kept the processor awake
    awake_by: str = ""
    alarms: int = 0
    alarm_by: str = ""
    job_ms: int = 0
    jobs: int = 0
    job_by: str = ""
    mobile_bytes: int = 0       # in the background
    wifi_bytes: int = 0
    screen_ms: int = 0
    service_ms: int = 0
    gps_ms: int = 0             # in the background
    crashes: int = 0


@dataclass
class Period:
    start_ms: int | None = None
    hours: float | None = None
    screen_hours: float | None = None


def parse_total(text: str) -> float | None:
    m = re.search(r"Computed drain: ([\d.]+)", text)
    return float(m.group(1)) if m and float(m.group(1)) else None


def parse_breakdown(text: str) -> dict[int, Detail]:
    out: dict[int, Detail] = {}
    current = None
    for line in text.splitlines():
        m = re.match(r"^\s+U[Ii][Dd] (\w+): \S+(.*)$", line)
        if m:
            uid = uid_number(m.group(1))
            current = out.setdefault(uid, Detail()) if uid is not None else None
            line = m.group(2)
        elif current is None or line.strip().startswith("("):  # sub-totals per screen state
            continue
        for part, state, value in re.findall(r"(?<![\w:])([a-z_]+)(?::(\w+))?=([\d.]+(?:[eE][-+]?\d+)?)", line):
            if part not in PARTS or current is None:
                continue
            if not state:
                current.parts[part] = float(value)
            elif state in ("bg", "fgs", "cached"):
                current.background[part] = current.background.get(part, 0) + float(value)
    return out


def _n(fields: list[str], i: int) -> int:
    try:
        return max(0, int(fields[i]))
    except (IndexError, ValueError):
        return 0


def parse_checkin(text: str, details: dict[int, Detail]) -> Period:
    """Adds behaviour to `details`, creating entries as needed."""
    period = Period()
    top: dict[tuple[int, str], int] = {}

    def best(uid: int, kind: str, amount: int) -> bool:
        if amount > top.get((uid, kind), 0):
            top[uid, kind] = amount
            return True
        return False
    for f in csv.reader(line for line in text.splitlines() if ",l," in line):
        if len(f) < 5 or not f[1].isdigit() or f[2] != "l":
            continue
        kind, v = f[3], f[4:]
        if kind == "bt":
            on, off = _n(v, 1), _n(v, 6)
            period = Period(_n(v, 5) or None, on / 3.6e6, max(0, on - off) / 3.6e6)
            continue
        uid = int(f[1])
        if kind not in ("wl", "awl", "wua", "jb", "nt", "fg", "fgs", "sr", "pr"):
            continue
        d = details.setdefault(uid, Detail())
        if kind == "awl":
            d.awake_ms = _n(v, len(v) - 1)
        elif kind == "wl" and "bp" in v[1:]:
            if best(uid, kind, _n(v, v.index("bp", 1) - 1)):
                d.awake_by = v[0]
        elif kind == "wua":
            d.alarms += _n(v, 1)
            if best(uid, kind, _n(v, 1)):
                d.alarm_by = v[0]
        elif kind == "jb":
            d.job_ms += _n(v, 3)
            d.jobs += _n(v, 4)
            if best(uid, kind, _n(v, 3)):
                d.job_by = v[0]
        elif kind == "nt":
            d.mobile_bytes, d.wifi_bytes = _n(v, 14) + _n(v, 15), _n(v, 16) + _n(v, 17)
        elif kind == "fg":
            d.screen_ms = _n(v, 0)
        elif kind == "fgs":
            d.service_ms = _n(v, 0)
        elif kind == "sr" and v[0] == "-10000":
            d.gps_ms = _n(v, 5)
        elif kind == "pr":
            d.crashes += _n(v, 6)
    return period


@dataclass(frozen=True)
class Reason:
    level: int      # 2 = main cause, 1 = contributes, 0 = context
    title: str
    text: str
    background: bool = True


@dataclass
class Consumer:
    """One line in the battery ranking. Android counts per uid, which several apps can share."""
    uid: int
    name: str
    mah: float
    share: float                     # % of everything used in the period
    background_mah: float | None
    apps: list[App] = field(default_factory=list)
    detail: Detail = field(default_factory=Detail)
    reasons: list[Reason] = field(default_factory=list)
    fixes: list[str] = field(default_factory=list)   # recommended
    options: list[str] = field(default_factory=list)  # possible, with a cost
    note: str = ""

    @property
    def app(self) -> App | None:
        return self.apps[0] if len(self.apps) == 1 else None

    @property
    def headline(self) -> str:
        return self.reasons[0].title if self.reasons else "No single cause stands out"


def _time(ms: float) -> str:
    minutes = round(ms / 60000)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


def _size(n: float) -> str:
    return f"{n / 2 ** 30:.1f} GB" if n >= 2 ** 30 else f"{n / 2 ** 20:.0f} MB"


def _tag(name: str) -> str:
    """Shorten an internal name like *job*/com.app/.sync.SyncJob to something readable."""
    name = re.sub(r"^\*[\w-]+\*:?/?", "", name).strip("*")
    return re.split(r"[/.:$]", name.rstrip("/.:$"))[-1][:40] or name[:40]


def diagnose(c: Consumer, hours: float) -> list[Reason]:
    d, out = c.detail, []
    hours = max(hours, 0.5)
    period_ms = hours * 3.6e6

    def add(level, title, text, background=True):
        out.append(Reason(level, title, text, background))
    awake = d.awake_ms / period_ms
    if awake >= 0.02:
        add(2 if awake >= 0.08 else 1, "Keeps the phone awake",
            f"Stopped the processor from sleeping for {_time(d.awake_ms)} in the background"
            + (f", mostly for “{_tag(d.awake_by)}”." if d.awake_by else "."))
    rate = d.alarms / hours
    if rate >= 3:
        add(2 if rate >= 12 else 1, "Wakes the phone often",
            f"Set off {d.alarms:,} wake-up alarms, about {rate:.0f} an hour.")
    if d.gps_ms >= 0.005 * period_ms:
        add(2 if d.gps_ms >= 0.05 * period_ms else 1, "Uses GPS in the background",
            f"Followed your location for {_time(d.gps_ms)} while not on screen.")
    data_day = (d.mobile_bytes + d.wifi_bytes) / hours * 24
    if data_day >= 50 * 2 ** 20:
        add(2 if data_day >= 500 * 2 ** 20 else 1, "Busy with data in the background",
            f"Moved {_size(d.mobile_bytes)} over mobile data and {_size(d.wifi_bytes)} over Wi-Fi while not on screen.")
    if d.job_ms >= 0.01 * period_ms or d.jobs / hours >= 15:
        add(2 if d.job_ms >= 0.06 * period_ms else 1, "Runs many background tasks",
            f"Ran {d.jobs:,} tasks taking {_time(d.job_ms)}"
            + (f", mostly “{_tag(d.job_by)}”." if d.job_by else "."))
    if d.service_ms >= 0.4 * period_ms:
        add(1, "Never really closes", f"Kept a service running for {_time(d.service_ms)}, with a permanent notification.")
    part = max(d.background, key=d.background.get, default="")
    if c.mah and part and (c.background_mah or 0) >= 0.35 * c.mah:
        title = "Works hard in the background" if part == "cpu" else f"{PARTS[part]} use in the background"
        add(2 if c.background_mah >= 0.6 * c.mah else 1, title,
            f"{min(100, 100 * c.background_mah / c.mah):.0f}% of its battery use happened while it was not on screen, "
            f"mostly on: {PARTS[part].lower()}.")
    if d.crashes >= 3:
        add(1, "Keeps crashing", f"Crashed {d.crashes} times. Restarting costs battery; try updating or reinstalling it.")
    own = max(0.0, c.mah - (c.background_mah or 0)) if c.background_mah is not None else 0
    if c.mah and own >= 0.6 * c.mah and d.screen_ms >= 10 * 60000:
        add(2, "You use it a lot", f"On screen for {_time(d.screen_ms)}, which caused {100 * own / c.mah:.0f}% of its "
            "battery use. Limiting it in the background would change little.", False)
    if c.app and c.app.battery_exempt and any(r.background for r in out):
        add(1, "Exempt from battery limits", "Android is not allowed to hold it back.")
    if c.mah and not out:
        part = max(d.parts, key=d.parts.get, default="")
        if part and d.parts[part] >= 0.4 * c.mah:
            add(0, f"Mostly {PARTS[part].lower()}", f"{100 * d.parts[part] / c.mah:.0f}% of its use went there. "
                "Nothing unusual stands out.", False)
    return sorted(out, key=lambda r: -r.level)


FIX_TEXT = {
    "limit": "Stop it running in the background. Alerts may arrive late or not at all.",
    "unexempt": "Let Android manage it like other apps.",
    "datacut": "No mobile data unless it is on screen. Wi-Fi still works.",
    "rest": "Android lets it run only about once a day, until you next open it.",
    "nowake": "It can no longer keep the phone awake. Music, downloads or tracking may stop with the screen off.",
    "bglocation": "Location only while you use it.",
}


def recommend(c: Consumer) -> None:
    """Pick fixes that match the causes. Apps that send alerts are only touched gently."""
    app = c.app
    if not app:
        c.note = ("Part of Android itself, usually working on behalf of apps. It cannot be limited on its own."
                  if c.uid % 100000 < 10000 or any(a.system for a in c.apps) or not c.apps else
                  "Several apps share this entry, so the cause cannot be pinned to one.")
        return
    if app.protected:
        c.note = f"Protected: {app.protected}."
        return
    causes = {r.title for r in c.reasons if r.background and r.level}
    if not causes:
        c.note = "Nothing to fix: this is normal use." if c.reasons else ""
        return
    if c.share < 0.3:
        c.note = "It uses too little battery for a fix to matter."
        return
    if app.battery_exempt:
        c.fixes.append("unexempt")
    if "bglocation" in app.access and "Uses GPS in the background" in causes:
        c.fixes.append("bglocation")
    strong = [] if app.background_restricted else ["limit"]
    if causes & {"Busy with data in the background", "Mobile data use in the background"} and not app.data_blocked and c.detail.mobile_bytes >= 5 * 2 ** 20:
        strong.append("datacut")
    # Being the texting app, or having alerted you today, means late delivery would be noticed.
    if app.roles or app.interruptions or app.system:
        c.options += strong
        c.note = ("It is a system app, so stronger limits are your call." if app.system and not app.interruptions else
                  "It sends you alerts, so stronger limits are your call: they could arrive late.")
    else:
        c.fixes += strong
    if not app.background_restricted and app.bucket != 45:
        c.options.append("rest")
    if "Keeps the phone awake" in causes and not app.wake_blocked:
        c.options.append("nowake")


def build(apps: list[App], uses: dict, details: dict[int, Detail], total: float | None,
          hours: float | None) -> list[Consumer]:
    by_uid: dict[int, list[App]] = {}
    for a in apps:
        by_uid.setdefault(a.uid, []).append(a)
    total = total or sum(u.mah for u in uses.values()) or 1
    out = []
    for uid, use in uses.items():
        if use.mah < 0.1:
            continue
        members = by_uid.get(uid, [])
        if uid in SYSTEM_UIDS:
            name = SYSTEM_UIDS[uid]
        elif members:
            lead = min(members, key=lambda a: (a.package not in NAMES, len(a.package)))
            name = lead.name + (f" and {len(members) - 1} more" if len(members) > 1 else "")
        else:
            name = f"System process {uid}" if uid % 100000 < 10000 else f"Removed app ({uid})"
        c = Consumer(uid, name, use.mah, 100 * use.mah / total, use.background_mah, members,
                     details.get(uid, Detail()))
        if hours:
            c.reasons = diagnose(c, hours)
        recommend(c)
        out.append(c)
    return sorted(out, key=lambda c: -c.mah)


# --- settings of the phone itself ---------------------------------------------------

@dataclass(frozen=True)
class Tip:
    key: str        # "namespace name"
    title: str
    text: str
    value: str      # what to change it to


SETTINGS = ("system screen_off_timeout", "system screen_brightness_mode", "global wifi_scan_always_enabled",
            "global ble_scan_always_enabled", "secure doze_always_on", "global mobile_data_always_on")


def tips(settings: dict[str, str]) -> list[Tip]:
    out = []

    def on(key):
        return settings.get(key) == "1"
    timeout = settings.get("system screen_off_timeout", "")
    if timeout.isdigit() and 60000 < int(timeout) < 2 ** 31 - 1:
        out.append(Tip("system screen_off_timeout", "Turn the screen off sooner",
                       f"It stays on for {_time(int(timeout))} after your last touch. This makes it 1 minute.", "60000"))
    if settings.get("system screen_brightness_mode") == "0":
        out.append(Tip("system screen_brightness_mode", "Adjust brightness automatically",
                       "Fixed brightness wastes power indoors.", "1"))
    if on("global wifi_scan_always_enabled"):
        out.append(Tip("global wifi_scan_always_enabled", "Stop Wi-Fi scanning while Wi-Fi is off",
                       "Used to refine location. Location gets slightly less exact indoors.", "0"))
    if on("global ble_scan_always_enabled"):
        out.append(Tip("global ble_scan_always_enabled", "Stop Bluetooth scanning while Bluetooth is off",
                       "Used to refine location. Location gets slightly less exact indoors.", "0"))
    if on("secure doze_always_on"):
        out.append(Tip("secure doze_always_on", "Turn off the always-on display",
                       "It lights part of the screen all day.", "0"))
    if on("global mobile_data_always_on"):
        out.append(Tip("global mobile_data_always_on", "Let mobile data sleep on Wi-Fi",
                       "A developer option keeps it connected all the time.", "0"))
    return out
