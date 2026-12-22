"""Pure functions turning `dumpsys` text into data. No device access here.

Formats differ between Android versions, so every parser tolerates missing parts
and returns None / empty for "unknown" instead of inventing a zero.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

PACKAGE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")


def valid_package(name: str) -> bool:
    return bool(PACKAGE.match(name))


def parse_time(text: str) -> datetime | None:
    try:
        t = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return t if t.year >= 2000 else None  # 1970 means "never"


def parse_duration(text: str) -> timedelta | None:
    m = re.fullmatch(r"\+?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?(?:(\d+)ms)?", text)
    if not m or not any(m.groups()):
        return None
    d, h, mi, s, ms = (int(x or 0) for x in m.groups())
    return timedelta(days=d, hours=h, minutes=mi, seconds=s, milliseconds=ms)


@dataclass
class RawPackage:
    name: str
    app_id: int = -1
    version: str = ""
    target_sdk: int = 0
    system: bool = False
    installer: str = ""
    code_path: str = ""
    first_install: datetime | None = None
    updated: datetime | None = None
    installed: bool = True
    enabled: bool = True
    suspended: bool = False
    granted: set[str] = field(default_factory=set)


def parse_packages(text: str, user: int = 0) -> dict[str, RawPackage]:
    packages: dict[str, RawPackage] = {}
    pkg: RawPackage | None = None
    block_user: int | None = None
    in_packages = False
    for line in text.splitlines():
        if line and not line[0].isspace():
            in_packages = line.startswith("Packages:")
            pkg = None
            continue
        if not in_packages:
            continue
        m = re.match(r"^  Package \[(.+?)\]", line)
        if m:
            pkg = packages[m.group(1)] = RawPackage(m.group(1))
            block_user = None
            continue
        if pkg is None:
            continue
        s = line.strip()
        m = re.match(r"User (\d+): ", s)
        if m:
            block_user = int(m.group(1))
            if block_user == user:
                pkg.installed = "installed=false" not in s
                pkg.suspended = " suspended=true" in s
                e = re.search(r"\benabled=(\d)", s)
                pkg.enabled = not e or e.group(1) in "01"
            continue
        if block_user is not None and block_user != user:
            continue
        m = re.match(r"([\w.]+): granted=true", s)
        if m:
            pkg.granted.add(m.group(1))
            continue
        key, eq, value = s.partition("=")
        if not eq:
            continue
        if key in ("appId", "userId") and value.isdigit():
            pkg.app_id = int(value)
        elif key == "versionName":
            pkg.version = value
        elif key == "versionCode":
            t = re.search(r"targetSdk=(\d+)", value)
            pkg.target_sdk = int(t.group(1)) if t else 0
        elif key in ("flags", "pkgFlags"):
            if re.search(r"\bSYSTEM\b", value):
                pkg.system = True
        elif key == "installerPackageName":
            pkg.installer = "" if value == "null" else value
        elif key == "codePath":
            pkg.code_path = value
        elif key == "firstInstallTime":
            pkg.first_install = parse_time(value)
        elif key == "lastUpdateTime":
            pkg.updated = parse_time(value)
    return packages


@dataclass
class Usage:
    last_opened: datetime | None = None
    last_active: datetime | None = None  # any component, including background


@dataclass
class UsageReport:
    apps: dict[str, Usage] = field(default_factory=dict)
    # Android only keeps the current period. Before this moment nothing is known.
    history_start: datetime | None = None


def parse_usage(text: str, now: datetime, user: int = 0) -> UsageReport:
    report = UsageReport()
    ago: dict[str, timedelta] = {}
    current = user
    for line in text.splitlines():
        m = re.match(r"^\s*user=(\d+)\s*$", line)
        if m:
            current = int(m.group(1))
            continue
        m = re.search(r"\bpackage=(\S+)", line)
        if not m:
            continue
        name = m.group(1)
        used = re.search(r"\busedByUser=(\S+)", line)
        if used:
            u = re.search(r"\bu=(\d+)", line)
            d = parse_duration(used.group(1))
            if d is not None and int(u.group(1) if u else current) == user:
                ago[name] = d
            continue
        if current != user:
            continue
        times = {k: parse_time(v) for k, v in re.findall(r'\b(lastTime\w*)="([^"]*)"', line)}
        if not times:
            continue
        app = report.apps.setdefault(name, Usage())
        opened = [t for k, t in times.items() if t and k in ("lastTime", "lastTimeUsed", "lastTimeVisible")]
        every = [t for t in times.values() if t]
        app.last_opened = max([*opened, *([app.last_opened] if app.last_opened else [])], default=None)
        app.last_active = max([*every, *([app.last_active] if app.last_active else [])], default=None)
        if every and (report.history_start is None or min(every) < report.history_start):
            report.history_start = min(every)
    for name, d in ago.items():
        app = report.apps.setdefault(name, Usage())
        if app.last_opened is None:  # this counter outlives the period above
            app.last_opened = now - d
    return report


def uid_number(text: str) -> int | None:
    m = re.fullmatch(r"u(\d+)a(\d+)", text)
    if m:
        return int(m.group(1)) * 100000 + 10000 + int(m.group(2))
    return int(text) if text.isdigit() else None


@dataclass
class BatteryUse:
    mah: float
    background_mah: float | None = None


def parse_battery_use(text: str) -> tuple[int | None, dict[int, BatteryUse]]:
    """(battery capacity in mAh, use per uid) since the last full charge."""
    m = re.search(r"Capacity: (\d+)", text)
    capacity = int(m.group(1)) if m else None
    uses: dict[int, BatteryUse] = {}
    for m in re.finditer(r"^\s+U[Ii][Dd] (\w+): ([\d.]+(?:[eE][-+]?\d+)?)([^\n]*)", text, re.M):
        uid = uid_number(m.group(1))
        if uid is None:
            continue
        parts = dict(re.findall(r"\b(fg|bg|fgs|cached): ([\d.]+(?:[eE][-+]?\d+)?)", m.group(3)))
        bg = sum(float(v) for k, v in parts.items() if k != "fg") if parts else None
        uses[uid] = BatteryUse(float(m.group(2)), bg)
    return capacity, uses


def parse_sizes(text: str) -> dict[str, tuple[int, int, int]]:
    """package -> (app, data including cache, cache) bytes; empty if not collected yet."""
    def row(title: str) -> list:
        m = re.search(rf"^{title}: (\[.*\])\s*$", text, re.M)
        try:
            return json.loads(m.group(1)) if m else []
        except ValueError:
            return []
    names, app, data, cache = map(row, ("Package Names", "App Sizes", "App Data Sizes", "Cache Sizes"))
    if not names or not len(names) == len(app) == len(data) == len(cache):
        return {}
    return {n: (int(a), int(d), int(c)) for n, a, d, c in zip(names, app, data, cache)}


def parse_appops(text: str, ops: set[str], user: int = 0) -> dict[str, dict[str, str]]:
    """package -> {op: mode}. A mode set for the whole uid beats the package's own mode."""
    result: dict[str, dict[str, str]] = {}
    uid_modes: dict[str, str] = {}
    active, package = False, None
    for line in text.splitlines():
        m = re.match(r"^\s+Uid (\w+):", line)
        if m:
            uid = uid_number(m.group(1))
            active, package, uid_modes = uid is not None and uid // 100000 == user, None, {}
            continue
        if not active:
            continue
        m = re.match(r"^\s+Package (\S+):\s*$", line)
        if m:
            package = result.setdefault(m.group(1), {})
            package.update(uid_modes)
            continue
        m = re.match(r"^\s+([A-Z_]+)(?:: mode=(\w+)| \((\w+)\s*\))", line)
        if not m or m.group(1) not in ops:
            continue
        op, mode = m.group(1), m.group(2) or m.group(3)
        if package is None:
            if mode != "default":
                uid_modes[op] = mode
        elif op not in uid_modes:
            package[op] = mode
    return result


def parse_access_use(text: str, op_keys: dict[str, str], user: int = 0) -> dict[str, dict[str, datetime]]:
    """package -> {access key: last time it was really used}, from the app-ops log."""
    result: dict[str, dict[str, datetime]] = {}
    active, package, op = False, None, None
    for line in text.splitlines():
        m = re.match(r"^\s+Uid (\w+):", line)
        if m:
            uid = uid_number(m.group(1))
            active, package, op = uid is not None and uid // 100000 == user, None, None
            continue
        m = re.match(r"^\s+Package (\S+):\s*$", line)
        if m:
            package, op = m.group(1), None
            continue
        m = re.match(r"^\s+([A-Z][A-Z_]+) \(", line)
        if m:
            op = m.group(1)
            continue
        m = re.match(r"^\s+Access: \[(\w+)-\w+\] (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)", line)
        if not (m and active and package and op in op_keys):
            continue
        when = parse_time(m.group(2))
        keys = [op_keys[op]]
        if keys == ["location"] and m.group(1) in ("bg", "cch"):
            keys.append("bglocation")
        used = result.setdefault(package, {})
        for key in keys if when else ():
            used[key] = max(when, used.get(key, when))
    return result


def parse_interruptions(text: str, user: int = 0) -> Counter:
    """Notifications that made a sound, vibrated or popped up in the last 24 hours, per app."""
    counts, current = Counter(), user
    for line in text.splitlines():
        m = re.match(r"^\s*user=(\d+)\s*$", line)
        if m:
            current = int(m.group(1))
        m = re.search(r"type=NOTIFICATION_INTERRUPTION package=(\S+)", line)
        if m and current == user:
            counts[m.group(1)] += 1
    return counts


def parse_components(text: str) -> dict[str, list[str]]:
    """Colon-separated components -> package -> [component]."""
    out: dict[str, list[str]] = {}
    for item in text.strip().split(":"):
        if "/" in item:
            out.setdefault(item.split("/")[0], []).append(item)
    return out


def parse_admins(text: str, user: int = 0) -> set[str]:
    admins, active = set(), False
    for line in text.splitlines():
        m = re.search(r"Enabled Device Admins \(User (\d+)", line)
        if m:
            active = int(m.group(1)) == user
            continue
        m = re.match(r"^\s+([\w.]+)/[\w.$]+:\s*$", line)
        if m and active:
            admins.add(m.group(1))
    return admins


def parse_battery_state(text: str) -> dict[str, str]:
    return {k: v for k, v in re.findall(r"^\s+([A-Za-z ]+): (\S+)\s*$", text, re.M)}


def split_sections(text: str) -> dict[str, str]:
    """Output of `echo @@name; command; ...` -> name -> text."""
    parts = re.split(r"^@@(\w+)\n", text, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))
