"""Collects everything the app list needs from a phone."""
from __future__ import annotations

import re
import shlex
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Callable

from . import battery as b, parsers as p, vitals
from .access import BACKGROUND_OP, NOTIFY, OPS, TRACKED, USE_OPS, P, keys_for_permissions
from .adb import AdbError, Phone
from .models import App, Snapshot

# With the app-op at "default", Android falls back to the permission itself.
_OP_PERMISSION = {"SYSTEM_ALERT_WINDOW": P + "SYSTEM_ALERT_WINDOW", "GET_USAGE_STATS": P + "PACKAGE_USAGE_STATS",
                  "MANAGE_EXTERNAL_STORAGE": P + "MANAGE_EXTERNAL_STORAGE", "WRITE_SETTINGS": P + "WRITE_SETTINGS"}
IDLE_DAYS = 90      # unused this long counts as "does not use it"
SETTLE_DAYS = 14    # newer apps have not had a fair chance yet
_ROLES = {"home": "home screen", "sms": "SMS app", "dialer": "phone app"}


def _basics(user: int) -> str:
    get = f"settings get --user {user} secure"
    commands = {
        "epoch": "date +%s",
        "settings": "; ".join(f"echo {k}=$(settings get {k})" for k in b.SETTINGS),
        "datacut": "cmd netpolicy list restrict-background-blacklist",
        "buckets": f"am get-standby-bucket --user {user}",
        "now": "date '+%Y-%m-%d %H:%M:%S'",
        "serial": "getprop ro.serialno",
        "model": "getprop ro.product.manufacturer; getprop ro.product.model",
        "android": "getprop ro.build.version.release; getprop ro.build.version.sdk",
        "battery": "dumpsys battery",
        "storage": "df -k /data",
        "exempt": "dumpsys deviceidle whitelist",
        "accessibility": f"{get} enabled_accessibility_services",
        "listeners": f"{get} enabled_notification_listeners",
        "keyboard": f"{get} default_input_method",
        "home": f"cmd role get-role-holders --user {user} android.app.role.HOME",
        "sms": f"cmd role get-role-holders --user {user} android.app.role.SMS",
        "dialer": f"cmd role get-role-holders --user {user} android.app.role.DIALER",
        "resolvehome": f"cmd package resolve-activity --user {user} --brief -a android.intent.action.MAIN "
                       "-c android.intent.category.HOME",
        "admins": "dumpsys device_policy",
    }
    return "; ".join(f"echo; echo @@{k}; {{ {v}; }} 2>/dev/null" for k, v in commands.items())


def scan(phone: Phone, progress: Callable[[str], None] = lambda _: None) -> Snapshot:
    progress("Reading apps, usage, battery and permissions…")
    r = phone.shell("am get-current-user", timeout=20)
    if not r.ok:
        raise AdbError(r.output.strip() or "The phone did not answer.")
    user = int(r.output.strip()) if r.output.strip().isdigit() else 0
    ops = "|".join([*OPS, BACKGROUND_OP, "WAKE_LOCK"])
    commands = {
        "packages": "dumpsys -t 60 package packages",
        "usage": "dumpsys -t 60 usagestats | grep -E '^ *user=|lastTime|usedByUser=|NOTIFICATION_INTERRUPTION|type=("
                 + vitals.EVENTS + ")'",
        "battery": "dumpsys -t 60 batterystats --usage",
        "checkin": "dumpsys -t 60 batterystats --checkin | "
                   "grep -E '^[0-9]+,[0-9]+,l,(bt|wl|awl|wua|jb|nt|fg|fgs|sr|pr),'",
        "sizes": "dumpsys -t 60 diskstats",
        "ops": f"dumpsys -t 60 appops | grep -E '^ +(Uid|Package) |^ +({ops}):|^ +[A-Z_]+ \\(|Access: \\['",
        "basics": _basics(user),
        "details": vitals.DETAIL,
    }
    with ThreadPoolExecutor(4) as pool:
        futures = {k: pool.submit(phone.shell, v, 90) for k, v in commands.items()}
        out = {k: f.result().output for k, f in futures.items()}

    raw = p.parse_packages(out["packages"], user)
    if not raw:
        raise AdbError("Could not read the app list:\n" + out["packages"][:300].strip())
    basics = p.split_sections(out["basics"])
    warnings = []

    now = p.parse_time(basics.get("now", "").strip()) or datetime.now()
    usage = p.parse_usage(out["usage"], now, user)
    if not any(u.last_opened for u in usage.apps.values()):
        warnings.append("Usage history is unavailable, so unused apps cannot be found.")
        usage = p.UsageReport()

    capacity, battery = p.parse_battery_use(out["battery"])
    if capacity is None:  # older Android has no --usage
        capacity, battery = p.parse_battery_use(phone.shell(
            "dumpsys -t 60 batterystats --charged | grep -E 'Capacity:|^ +U[iI][dD] [u0-9a]+:'", 90).output)
    total = b.parse_total(out["battery"]) or sum(u.mah for u in battery.values()) or None
    details = b.parse_breakdown(out["battery"])
    period = b.parse_checkin(out["checkin"], details)
    if not battery:
        warnings.append("No battery figures yet. Android collects them while the phone is unplugged.")

    modes = p.parse_appops(out["ops"], {*OPS, BACKGROUND_OP, "WAKE_LOCK"}, user)
    if not modes:
        warnings.append("Special access (such as draw over apps) could not be read.")
    uses = p.parse_access_use(out["ops"], USE_OPS, user)
    alerts = p.parse_interruptions(out["usage"], user)
    services = {"accessibility": p.parse_components(basics.get("accessibility", "")),
                "notifications": p.parse_components(basics.get("listeners", ""))}
    admins = p.parse_admins(basics.get("admins", ""), user)
    exempt = {f[1] for f in (line.split(",") for line in basics.get("exempt", "").splitlines())
              if len(f) == 3 and f[0].strip() == "user"}

    roles: dict[str, set[str]] = {}
    for key, label in _ROLES.items():
        for line in basics.get(key, "").split():
            roles.setdefault(line, set()).add(label)
    for key, label in (("keyboard", "keyboard"), ("resolvehome", "home screen")):
        for m in re.finditer(r"^([\w.]+)/\S+$", basics.get(key, ""), re.M):
            roles.setdefault(m.group(1), set()).add(label)

    sizes = p.parse_sizes(out["sizes"])
    apk_sizes: dict[str, int] = {}
    if not sizes:
        progress("Measuring app sizes…")
        apk_sizes = _apk_sizes(phone, [r for r in raw.values() if r.installed and r.code_path.startswith("/data/")])
        warnings.append("The phone has not measured app data yet, so sizes show the installed app only.")

    cut = set(re.findall(r"\d+", basics.get("datacut", "").rpartition(":")[2]))
    buckets = {m[1]: int(m[2]) for m in re.finditer(r"^([\w.]+): (\d+)$", basics.get("buckets", ""), re.M)}
    installed = {n: r for n, r in raw.items() if r.installed}
    uid_users = Counter(r.app_id for r in installed.values())
    apps = []
    for name, r in installed.items():
        app = App(name, system=r.system, uid=user * 100000 + r.app_id, version=r.version, target_sdk=r.target_sdk,
                  installer=r.installer, code_path=r.code_path, first_install=r.first_install,
                  enabled=r.enabled, suspended=r.suspended, permissions=r.granted,
                  battery_exempt=name in exempt, roles=roles.get(name, set()), shared_uid=uid_users[r.app_id])
        _fill_usage(app, usage, now)
        if battery:
            use = battery.get(app.uid)
            app.battery_mah = use.mah if use else 0.0
            app.background_mah = use.background_mah if use else None
            app.battery_pct = 100 * app.battery_mah / total if total else None
        if name in sizes:
            code, data, cache = sizes[name]
            app.size, app.cache = code + data, cache  # Android counts cache inside data
        elif name in apk_sizes:
            app.size, app.apk_size_only = apk_sizes[name], True
        mode = modes.get(name, {})
        app.background_restricted = mode.get(BACKGROUND_OP) in ("ignore", "deny")
        app.wake_blocked = mode.get("WAKE_LOCK") in ("ignore", "deny")
        app.data_blocked, app.bucket = str(app.uid) in cut, buckets.get(name)
        app.access = keys_for_permissions(r.granted)
        for op, key in OPS.items():
            m = mode.get(op, "default")
            if m == "allow" or (m == "default" and _OP_PERMISSION.get(op) in r.granted):
                app.access.add(key)
        for key, found in services.items():
            if name in found:
                app.access.add(key)
                app.components[key] = found[name]
        if name in admins:
            app.access.add("admin")
        apps.append(app)

    sdk = basics.get("android", "").split()[-1:]
    sdk = int(sdk[0]) if sdk and sdk[0].isdigit() else 0
    for app in apps:
        app.access_used = uses.get(app.package, {})
        if uses:  # an empty log means "cannot tell", never "unused"
            app.idle_access = _idle(app, now)
        if usage.apps and sdk >= 28:
            app.interruptions = alerts[app.package]
        if sdk >= 33:
            app.notifications_on = NOTIFY in app.permissions
    consumers = b.build(apps, battery, details, total, period.hours)
    epoch = basics.get("epoch", "").strip()
    stats_start = now - timedelta(seconds=int(epoch) - period.start_ms / 1000) \
        if epoch.isdigit() and period.start_ms else None
    settings = dict(re.findall(r"^(\w+ \w+)=(\S+)$", basics.get("settings", ""), re.M))

    state = p.parse_battery_state(basics.get("battery", ""))
    df = re.search(r"^\S+\s+(\d+)\s+\d+\s+(\d+)\s+\d+%", basics.get("storage", ""), re.M)
    android = basics.get("android", "").split()
    temp = state.get("temperature", "")
    total_space, free = (int(df.group(1)) * 1024, int(df.group(2)) * 1024) if df else (0, 0)
    return Snapshot(
        details=vitals.parse_details(out["details"]), activity=vitals.parse_activity(out["usage"], now, user),
        storage_parts=vitals.parse_storage(out["sizes"], total_space - free),
        apps=sorted(apps, key=lambda a: a.name.lower()), user=user, now=now, capacity=capacity,
        removed_system=sorted(n for n, r in raw.items() if r.system and not r.installed),
        known_packages=set(raw), warnings=warnings, history_start=usage.history_start,
        battery_level=state.get("level", ""), battery_temp=f"{int(temp) / 10:.0f}" if temp.isdigit() else "",
        storage_total=total_space, storage_free=free,
        android=android[0] if android else "", sdk=sdk,
        device_id=basics.get("serial", "").strip() or phone.serial, stats_start=stats_start,
        battery_hours=period.hours, screen_hours=period.screen_hours, battery_used=total,
        consumers=consumers, settings=settings,
        model=" ".join(basics.get("model", "").split()))


def _fill_usage(app: App, usage: p.UsageReport, now: datetime) -> None:
    record = usage.apps.get(app.package)
    if record:
        app.last_opened, app.last_active = record.last_opened, record.last_active
    if app.last_opened:
        app.days_unused = max(0, (now - app.last_opened).days)
    elif usage.history_start:
        # Only claim what is known: idle since it was installed, or since records begin.
        app.never_opened = True
        since = max(t for t in (app.first_install, usage.history_start) if t)
        app.days_unused = max(0, (now - since).days)


def _idle(app: App, now: datetime) -> set[str]:
    if app.roles or app.first_install and now - app.first_install < timedelta(days=SETTLE_DAYS):
        return set()
    return {k for k in app.access & TRACKED
            if k not in app.access_used or now - app.access_used[k] >= timedelta(days=IDLE_DAYS)}


def _apk_sizes(phone: Phone, packages: list[p.RawPackage]) -> dict[str, int]:
    by_path = {r.code_path: r.name for r in packages}
    paths, sizes = list(by_path), {}
    for i in range(0, len(paths), 80):  # keep under the Windows command length limit
        out = phone.shell("du -sk " + " ".join(map(shlex.quote, paths[i:i + 80])) + " 2>/dev/null", 60).output
        for m in re.finditer(r"^(\d+)\s+(\S+)$", out, re.M):
            if m.group(2) in by_path:
                sizes[by_path[m.group(2)]] = int(m.group(1)) * 1024
    return sizes
