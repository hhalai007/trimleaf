"""The phone's own state: live readings, hardware facts, sensors, storage and the last 24 hours of use."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .parsers import parse_battery_state, parse_time, split_sections


def _sections(commands: dict[str, str]) -> str:
    return "; ".join(f"echo; echo @@{k}; {{ {v}; }} 2>/dev/null" for k, v in commands.items())


# --- live ------------------------------------------------------------------------------

LIVE = _sections({
    "uptime": "cat /proc/uptime",
    "stat": "head -1 /proc/stat",
    "clock": "cat /sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq",
    "memory": "head -5 /proc/meminfo",
    "network": "cat /proc/net/dev",
    "battery": "dumpsys battery",
    "current": "cmd battery get -f current_now",
    "heat": "dumpsys thermalservice",
})
HEAT = ("Normal", "Slightly warm", "Warm, slowing a little", "Hot, slowing down", "Very hot", "Critical", "Shutting down")


@dataclass
class Live:
    """One reading. None means the phone does not tell."""
    at: float = 0                       # seconds since the phone started
    busy: float | None = None           # processor ticks: working, and all
    ticks: float | None = None
    clocks: list[int] = field(default_factory=list)     # MHz per core
    memory: int = 0                     # bytes
    memory_free: int = 0
    received: int = 0                   # bytes since start
    sent: int = 0
    level: int | None = None
    charging: bool = False
    volts: float | None = None
    milliamps: float | None = None      # always positive
    charge: float | None = None         # mAh in the battery now
    cpu_heat: float | None = None       # °C
    gpu_heat: float | None = None
    skin_heat: float | None = None
    battery_heat: float | None = None
    heat: int | None = None             # index into HEAT

    @property
    def watts(self) -> float | None:
        return self.volts * self.milliamps / 1000 if self.volts and self.milliamps is not None else None


def _number(text: str) -> float | None:
    m = re.search(r"-?\d+(?:\.\d+)?", text or "")
    return float(m[0]) if m else None


def milliamps(raw: float | None) -> float | None:
    """Android asks for microamps, but some makers report milliamps. A phone that is awake never uses under 15 mA."""
    if raw is None or raw == 0 or abs(raw) >= 2 ** 31 - 1:
        return None
    return abs(raw) if abs(raw) < 15000 else abs(raw) / 1000


def parse_live(text: str) -> Live:
    s = split_sections(text)
    v = Live(at=_number(s.get("uptime", "")) or 0)
    ticks = [int(x) for x in s.get("stat", "").split()[1:9] if x.isdigit()]
    if len(ticks) == 8 and sum(ticks):
        v.ticks, v.busy = sum(ticks), sum(ticks) - ticks[3] - ticks[4]  # idle, and waiting for storage
    v.clocks = [int(x) // 1000 for x in s.get("clock", "").split() if x.isdigit()]
    memory = {m[1]: int(m[2]) * 1024 for m in re.finditer(r"^(\w+):\s+(\d+) kB", s.get("memory", ""), re.M)}
    v.memory, v.memory_free = memory.get("MemTotal", 0), memory.get("MemAvailable", 0)
    for m in re.finditer(r"^\s*(wlan\d|rmnet_data\d+|rmnet\d|ccmni\d+|eth\d):\s*(\d+)(?:\s+\d+){7}\s+(\d+)", s.get("network", ""), re.M):
        v.received += int(m[2])
        v.sent += int(m[3])
    b = parse_battery_state(s.get("battery", ""))
    v.level = int(b["level"]) if b.get("level", "").isdigit() else None
    v.charging = b.get("status") in ("2", "5")
    volts = _number(b.get("voltage", ""))
    v.volts = (volts / 1000 if volts > 100 else volts) if volts else None
    v.milliamps = milliamps(_number(s.get("current", "")))
    charge = _number(b.get("Charge counter") or b.get("charge counter") or "")
    v.charge = (charge / 1000 if charge > 50000 else charge) if charge and charge > 0 else None
    heat = _number(b.get("temperature", ""))
    v.battery_heat = heat / 10 if heat else None
    raw = s.get("heat", "")
    m = re.search(r"Thermal Status: (\d)", raw)
    v.heat = min(int(m[1]), len(HEAT) - 1) if m else None
    newest = raw.partition("Current temperatures from HAL:")[2]
    for kind, name in (("0", "cpu_heat"), ("1", "gpu_heat"), ("3", "skin_heat")):
        for part in (newest, raw):
            found = [float(x) for x, k in re.findall(r"mValue=(-?[\d.]+), mType=(\d+)", part) if k == kind]
            found = [x for x in found if 5 < x < 130]  # some report zeros or placeholders
            if found:
                setattr(v, name, max(found))
                break
    return v


def rate(old: Live | None, new: Live) -> dict[str, float | None]:
    """What only shows between two readings: processor load in %, and bytes per second."""
    out: dict[str, float | None] = {"cpu": None, "down": None, "up": None}
    if old and new.at > old.at:
        if old.ticks and new.ticks and new.ticks > old.ticks:
            out["cpu"] = 100 * min(1, max(0, (new.busy - old.busy) / (new.ticks - old.ticks)))
        if new.received >= old.received and new.sent >= old.sent:
            out["down"] = (new.received - old.received) / (new.at - old.at)
            out["up"] = (new.sent - old.sent) / (new.at - old.at)
    return out


# --- once per scan ---------------------------------------------------------------------

DETAIL = _sections({
    "props": "for p in ro.soc.manufacturer ro.soc.model ro.board.platform ro.build.version.security_patch "
             "ro.boot.verifiedbootstate ro.crypto.state gsm.network.type; do echo \"$p=$(getprop $p)\"; done",
    "uptime": "cat /proc/uptime",
    "cores": "cat /sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq",
    "corecount": "ls /sys/devices/system/cpu | grep -c '^cpu[0-9]'",
    "memory": "head -1 /proc/meminfo",
    "screen": "wm size; wm density",
    "refresh": "dumpsys display | grep -oE '[rR]enderFrameRate[= ][0-9.]+|fps=[0-9.]+' | sort | uniq",
    "battery": "dumpsys battery",
    "wifi": "dumpsys wifi | grep mWifiInfo",
    "processes": "dumpsys cpuinfo | head -40",
    "sensors": "dumpsys sensorservice | sed '/^Previous Registrations/,$d'",
})
SENSORS = {  # type: (name, unit of its first value)
    "accelerometer": ("Accelerometer", ""), "gyroscope": ("Gyroscope", ""), "magnetic_field": ("Compass", ""),
    "pressure": ("Barometer", "hPa"), "light": ("Ambient light", "lx"), "proximity": ("Proximity", "cm"),
    "step_counter": ("Step counter", ""), "step_detector": ("Step detector", ""), "gravity": ("Gravity", ""),
    "linear_acceleration": ("Linear acceleration", ""), "rotation_vector": ("Rotation", ""),
    "game_rotation_vector": ("Game rotation", ""), "geomagnetic_rotation_vector": ("Compass rotation", ""),
    "orientation": ("Orientation", ""), "significant_motion": ("Significant motion", ""), "tilt_detector": ("Tilt", ""),
    "ambient_temperature": ("Air temperature", "°C"), "relative_humidity": ("Humidity", "%"), "heart_rate": ("Heart rate", ""),
    "hinge_angle": ("Hinge angle", "°"), "device_orientation": ("Screen rotation", ""),
    "accelerometer_uncalibrated": ("Accelerometer, raw", ""), "gyroscope_uncalibrated": ("Gyroscope, raw", ""),
    "magnetic_field_uncalibrated": ("Compass, raw", ""), "pick_up_gesture": ("Pick-up", ""), "wake_gesture": ("Wake gesture", ""),
    "low_latency_offbody_detect": ("Off-body", ""), "heart_beat": ("Heart beat", "")}


@dataclass
class Sensor:
    handle: str
    name: str           # as the phone calls it
    maker: str
    kind: str           # "" for the maker's own types
    title: str
    top_hz: float = 0
    users: set[int] = field(default_factory=set)    # uids using it now
    reading: str = ""
    read_at: str = ""


@dataclass
class Details:
    chip: str = ""
    cores: int = 0
    top_mhz: int = 0
    memory: int = 0
    screen: str = ""
    refresh: float = 0
    patch: datetime | None = None
    genuine: bool | None = None         # the system passed its start-up check
    encrypted: bool | None = None
    up: timedelta | None = None
    network: str = ""
    wifi: dict[str, str] = field(default_factory=dict)
    battery_health: str = ""
    battery_kind: str = ""
    cycles: int | None = None
    holds: float | None = None          # mAh in a full charge, worked out from the current level
    sensors: list[Sensor] = field(default_factory=list)
    processes: list[tuple[str, float]] = field(default_factory=list)


_HEALTH = {"2": "Good", "3": "Overheating", "4": "Worn out", "5": "Too much voltage", "6": "Failing", "7": "Cold"}


def parse_details(text: str) -> Details:
    s = split_sections(text)
    d = Details()
    props = dict(re.findall(r"^([\w.]+)=(.*)$", s.get("props", ""), re.M))
    maker, chip = props.get("ro.soc.manufacturer", "").strip(), props.get("ro.soc.model", "").strip()
    maker = {"QTI": "Qualcomm", "MTK": "MediaTek"}.get(maker.upper(), maker)
    d.chip = " ".join(x for x in (maker, chip) if x and x.lower() != "unknown") or props.get("ro.board.platform", "").strip()
    d.cores = int(_number(s.get("corecount", "")) or 0)
    d.top_mhz = max((int(x) // 1000 for x in s.get("cores", "").split() if x.isdigit()), default=0)
    d.memory = int(_number(s.get("memory", "")) or 0) * 1024
    size = re.findall(r"size: (\d+)x(\d+)", s.get("screen", ""))
    d.screen = f"{size[-1][0]} × {size[-1][1]}" if size else ""
    d.refresh = max((float(x) for x in re.findall(r"[= ]([\d.]+)$", s.get("refresh", ""), re.M)), default=0)
    d.patch = parse_time(props.get("ro.build.version.security_patch", "").strip() + " 00:00:00")
    state = props.get("ro.boot.verifiedbootstate", "").strip()
    d.genuine = state == "green" if state else None
    state = props.get("ro.crypto.state", "").strip()
    d.encrypted = state == "encrypted" if state else None
    up = _number(s.get("uptime", ""))
    d.up = timedelta(seconds=up) if up else None
    d.network = ", ".join(dict.fromkeys(x for x in props.get("gsm.network.type", "").strip().split(",")
                                        if x and x not in ("Unknown", "IWLAN")))
    wifi = s.get("wifi", "").strip().splitlines()[:1]
    if wifi and "COMPLETED" in wifi[0]:
        d.wifi = {k: v for k, v in re.findall(r"(?:^|, )(RSSI|Link speed|Frequency|Wi-Fi standard): ([^,]+)", wifi[0])}
    b = parse_battery_state(s.get("battery", ""))
    d.battery_health, d.battery_kind = _HEALTH.get(b.get("health", ""), ""), b.get("technology", "")
    cycles = next((v for k, v in b.items() if "cycle" in k.lower() and v.isdigit()), "")
    d.cycles = int(cycles) if cycles and int(cycles) > 0 else None
    charge, level = _number(b.get("Charge counter", "")), _number(b.get("level", ""))
    if charge and level and level >= 40:  # at a low level, rounding makes this meaningless
        full = (charge / 1000 if charge > 50000 else charge) * 100 / level
        d.holds = full if 500 < full < 50000 else None
    d.sensors = parse_sensors(s.get("sensors", ""))
    d.processes = parse_processes(s.get("processes", ""))
    return d


def parse_sensors(text: str) -> list[Sensor]:
    out: dict[str, Sensor] = {}
    last = None
    for line in text.partition("Sensor List:")[2].splitlines():
        m = re.match(r"^(0x[0-9a-f]+|0{10})\) (.+?)\s*\| (.*?)\s*\| ver: .*?\| type: (\S*?)\((\d+)\)", line)
        if m:
            kind = m[4].removeprefix("android.sensor.") if m[4].startswith("android.sensor.") else ""
            kind = kind if kind in SENSORS else ""
            name = re.sub(r"\s+(Non-wakeup|Wakeup)$", "", m[2])
            handle = "0x00000000" if m[1] == "0" * 10 else m[1]  # how Android writes number zero
            last = out[handle] = Sensor(handle, name, m[3], kind, SENSORS[kind][0] if kind else name)
        elif last and (hz := re.search(r"maxRate=([\d.]+)Hz", line)):
            last.top_hz = float(hz[1])
        elif re.match(r"^(Fusion States|Recent Sensor events)", line):
            break
    # The newest value of each, where the phone does not hide it.
    names: dict[str, list[Sensor]] = {}
    for x in out.values():
        names.setdefault(x.name, []).append(x)
    now: list[Sensor] = []
    for line in text.partition("Recent Sensor events:")[2].splitlines():
        if m := re.match(r"^(\S.*?)\s*(?:Non-wakeup|Wakeup)?: last \d+ events", line):
            now = names.get(m[1], [])
        elif (m := re.match(r"^\s+\d+ \(ts=[\d.]+, wall=(\d+:\d+)[\d:.]*\) (-?[\d.]+),", line)) and len(now) == 1:
            unit = SENSORS[now[0].kind][1] if now[0].kind else ""
            if unit:
                now[0].reading, now[0].read_at = f"{float(m[2]):,.0f} {unit}".replace(" °", "°").replace(" %", "%"), m[1]
        elif re.match(r"^Active sensors:", line):
            break
    # Who listens. Frozen apps stay registered but get nothing.
    for block in re.split(r"^Connection Number: \d+", text, flags=re.M)[1:]:
        m = re.search(r"WakeLockRefCount .*?uid (\d+) .*", block)
        if not m or "has been frozen" in block or "has sensor access: false" in block:
            continue
        for handle in re.findall(r"^\s+.+?\s(0x[0-9a-f]{8}) \|", block, re.M):
            if handle in out:
                out[handle].users.add(int(m[1]))
    return list(out.values())


_THREE = {"accelerometer": "m/s²", "gravity": "m/s²", "linear_acceleration": "m/s²", "gyroscope": "rad/s", "magnetic_field": "µT"}


def live_kinds(sensors: list[Sensor]) -> list[Sensor]:
    """Standard sensors worth watching, once each. The maker's own types are left alone: some do more than measure."""
    out: dict[str, Sensor] = {}
    for s in sensors:
        if s.kind and s.kind not in ("significant_motion", "tilt_detector", "pick_up_gesture", "wake_gesture", "step_detector",
                                     "low_latency_offbody_detect") and not s.kind.endswith("_uncalibrated"):
            out.setdefault(s.kind, s)
    return list(out.values())


def spell(kind: str, values: list[float]) -> tuple[str, float]:
    """A reading in words, and one number to draw."""
    v = [round(x, 2) + 0.0 if abs(x) >= .05 or kind.endswith("vector") else 0.0 for x in values]  # no "-0.0"
    if kind in _THREE and len(v) >= 3:
        size = sum(x * x for x in v[:3]) ** .5
        return f"{size:.1f} {_THREE[kind]}   (x {v[0]:.1f}, y {v[1]:.1f}, z {v[2]:.1f})", size
    if kind == "orientation" and len(v) >= 3:
        side = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[round(v[0] / 45) % 8]
        return f"{v[0]:.0f}° {side}, tilted {v[1]:.0f}° / {v[2]:.0f}°", v[0]
    if kind == "proximity":
        return ("Something is close" if v[0] < 1 else "Nothing close") + f" ({v[0]:.0f} cm)", v[0]
    if kind == "step_counter":
        return f"{v[0]:,.0f} steps since the phone started", v[0]
    if kind == "pressure":
        return f"{v[0]:,.2f} hPa", v[0]
    unit = SENSORS[kind][1]
    if unit:
        return f"{v[0]:,.0f} {unit}".replace(" °", "°").replace(" %", "%"), v[0]
    return ", ".join(f"{x:.2f}" for x in v[:4]), v[0]


def parse_processes(text: str) -> list[tuple[str, float]]:
    """Process name and its share of one core, over the last few minutes."""
    total: Counter = Counter()
    for m in re.finditer(r"^\s+\+?([\d.]+)% \d+/([^:\s]+)(?::\S*)?: ", text, re.M):
        total[m[2]] += float(m[1])
    return [(n, v) for n, v in total.most_common(12) if v >= .5]


# --- storage ---------------------------------------------------------------------------

def parse_storage(text: str, used: int) -> list[tuple[str, int]]:
    """What fills the storage, from Android's own daily count. Largest first; the rest is the system."""
    v = {m[1]: int(m[2]) for m in re.finditer(r"^([A-Z][\w ]+) Size: (\d+)$", text, re.M)}
    if not v.get("App"):
        return []
    parts = [("Apps and their data", v["App"] + v.get("App Data", 0)), ("Photos", v.get("Photos", 0)),
             ("Videos", v.get("Videos", 0)), ("Music and audio", v.get("Audio", 0)), ("Downloads", v.get("Downloads", 0)),
             ("Other files", v.get("Other", 0))]
    parts.append(("System", used - sum(n for _, n in parts)))
    return sorted(((k, n) for k, n in parts if n > 50 * 2 ** 20), key=lambda x: -x[1])


# --- the last 24 hours -----------------------------------------------------------------

EVENTS = "ACTIVITY_RESUMED|ACTIVITY_PAUSED|SCREEN_INTERACTIVE|SCREEN_NON_INTERACTIVE|KEYGUARD_HIDDEN|DEVICE_SHUTDOWN"


@dataclass
class Activity:
    screen: timedelta = timedelta()
    unlocks: int = 0
    wakes: int = 0
    hours: list[tuple[datetime, float]] = field(default_factory=list)   # start of the hour, minutes of screen
    apps: list[tuple[str, timedelta]] = field(default_factory=list)     # longest first


def parse_activity(text: str, now: datetime, user: int = 0) -> Activity | None:
    start, current = now - timedelta(hours=24), user
    events = []
    for line in text.splitlines():
        if m := re.match(r"^\s*user=(\d+)\s*$", line):
            current = int(m[1])
        elif (m := re.search(rf'time="([^"]+)" type=({EVENTS})\b(?: package=(\S+))?', line)) and current == user:
            t = parse_time(m[1])
            if t and start <= t <= now:
                events.append((t, m[2], m[3] or ""))
    if not any(kind.startswith("SCREEN") for _, kind, _ in events):
        return None
    events.sort(key=lambda e: e[0])
    out, apps, shown = Activity(), Counter(), []
    first = next(kind for _, kind, _ in events if kind.startswith("SCREEN"))
    lit = start if first == "SCREEN_NON_INTERACTIVE" else None
    app = since = None

    def leave(t):
        nonlocal app
        if app:
            apps[app] += (t - since).total_seconds()
        app = None
    for t, kind, package in events:
        if kind == "SCREEN_INTERACTIVE":
            out.wakes += 1
            lit = lit or t
        elif kind in ("SCREEN_NON_INTERACTIVE", "DEVICE_SHUTDOWN"):
            leave(t)
            if lit:
                shown.append((lit, t))
            lit = None
        elif kind == "KEYGUARD_HIDDEN":
            out.unlocks += 1
        elif kind == "ACTIVITY_RESUMED":
            leave(t)
            app, since = package, t
        elif package == app:
            leave(t)
    leave(now)
    if lit:
        shown.append((lit, now))
    out.screen = sum((b - a for a, b in shown), timedelta())
    hour = start.replace(minute=0, second=0, microsecond=0)
    while hour <= now:
        end = hour + timedelta(hours=1)
        out.hours.append((hour, sum(max(0.0, (min(b, end) - max(a, hour)).total_seconds()) for a, b in shown) / 60))
        hour = end
    out.apps = [(p, timedelta(seconds=n)) for p, n in apps.most_common() if n >= 30]
    return out
