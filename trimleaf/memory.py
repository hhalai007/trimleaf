"""What this computer remembers about each phone: past scans, usage and changes made.

Everything stays in data/phones/ on this computer.
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .access import BY_KEY
from .adb import HOME
from .models import App, Snapshot, friendly_name

ROOT = HOME / "data" / "phones"
_STAMP = "%Y%m%d-%H%M%S"


def _iso(t: datetime | None) -> str | None:
    return t.isoformat(timespec="seconds") if t else None


def _time(text) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class PhoneMemory:
    def __init__(self, device_id: str, user: int = 0, root: Path | None = None):
        # The same phone has different adb serials on USB and Wi-Fi, so its own id is used, hashed.
        key = hashlib.sha256(f"{device_id}/{user}".encode()).hexdigest()[:16]
        self.folder = (root or ROOT) / key

    # --- scans ----------------------------------------------------------------
    def scan_times(self) -> list[datetime]:
        times = []
        for f in (self.folder / "scans").glob("*.json"):
            try:
                times.append(datetime.strptime(f.stem, _STAMP))
            except ValueError:
                pass
        return sorted(times)

    def _scan_path(self, t: datetime) -> Path:
        return self.folder / "scans" / f"{t.strftime(_STAMP)}.json"

    def load_scan(self, t: datetime) -> dict | None:
        data = _read(self._scan_path(t))
        return data if isinstance(data, dict) and isinstance(data.get("apps"), dict) else None

    def remember(self, s: Snapshot, when: datetime | None = None) -> None:
        """Extend the phone's own usage history with ours, then save this scan."""
        when = (when or datetime.now()).replace(microsecond=0)
        self._merge_usage(s)
        _write(self._scan_path(when), record(s, when))
        self._prune(when)

    def _merge_usage(self, s: Snapshot) -> None:
        if not s.history_start or not s.now:
            return
        path = self.folder / "usage.json"
        old = _read(path) or {}
        last, covered = _time(old.get("last_scan")), _time(old.get("covered_from"))
        opened = old.get("opened", {})
        if not last or not covered or s.history_start > last:
            # Android started over after our last look: launches in between may be lost.
            covered, opened = s.history_start, {}
        covered = min(covered, s.history_start)
        for a in s.apps:
            if a.never_opened:
                before = _time(opened.get(a.package))
                if before and (not a.first_install or before >= a.first_install):
                    a.last_opened, a.never_opened = before, False
                    a.days_unused = max(0, (s.now - before).days)
                else:
                    a.days_unused = max(0, (s.now - max(t for t in (a.first_install, covered) if t)).days)
            if a.last_opened:
                opened[a.package] = _iso(a.last_opened)
        s.history_start = covered
        _write(path, {"last_scan": _iso(s.now), "covered_from": _iso(covered), "opened": opened})

    def _prune(self, now: datetime) -> None:
        """Keep every scan of the last 3 days, then one a day for about a year."""
        keep_day = None
        for t in reversed(self.scan_times()):
            if now - t < timedelta(days=3):
                continue
            if t.date() == keep_day or now - t > timedelta(days=400):
                self._scan_path(t).unlink(missing_ok=True)
            keep_day = t.date()

    # --- changes made with this app -------------------------------------------
    def add_change(self, kind: str, app: App, detail: dict) -> None:
        self._append({"id": uuid.uuid4().hex, "time": _iso(datetime.now()), "kind": kind,
                      "package": app.package, "system": app.system, "detail": detail})

    def mark_undone(self, change_id: str) -> None:
        self._append({"undone": change_id})

    def _append(self, row: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / "changes.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def changes(self) -> list["Change"]:
        """Newest first."""
        try:
            lines = (self.folder / "changes.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: dict[str, Change] = {}
        for line in lines:
            try:
                row = json.loads(line)
                if "undone" in row:
                    if row["undone"] in out:
                        out[row["undone"]].undone = True
                else:
                    out[row["id"]] = Change(row["id"], datetime.fromisoformat(row["time"]), row["kind"],
                                            row["package"], bool(row.get("system")), row.get("detail") or {})
            except (ValueError, KeyError, TypeError):
                continue  # a half-written line must not hide the rest
        return list(out.values())[::-1]


@dataclass
class Change:
    id: str
    time: datetime
    kind: str
    package: str
    system: bool
    detail: dict
    undone: bool = False


def record(s: Snapshot, when: datetime) -> dict:
    apps = {}
    for a in s.apps:
        apps[a.package] = {
            "system": a.system, "version": a.version, "enabled": a.enabled, "access": sorted(a.access),
            "exempt": a.battery_exempt, "limited": a.background_restricted, "sideloaded": a.sideloaded,
            "size": None if a.apk_size_only else a.size, "mah": a.battery_mah,
            "background": a.background_mah}
    return {"time": _iso(when), "apps": apps, "battery": {
        "start": _iso(when - (s.now - s.stats_start)) if s.stats_start and s.now else None,
        "hours": s.battery_hours, "screen": s.screen_hours}}


# --- comparing scans ------------------------------------------------------------

@dataclass(frozen=True)
class Difference:
    level: int  # 2 = look at this, 1 = worth knowing, 0 = routine
    package: str
    text: str

    @property
    def name(self) -> str:
        return friendly_name(self.package)


def compare(old: dict, new: dict, grown_mb: int = 200) -> list[Difference]:
    before, after, out = old["apps"], new["apps"], []

    def labels(keys):
        return ", ".join(BY_KEY[k].label for k in BY_KEY if k in keys)

    def critical(keys):
        return any(BY_KEY[k].critical for k in keys if k in BY_KEY)
    for name, a in after.items():
        access = set(a["access"])
        b = before.get(name)
        if b is None:
            text = "New app" if not a["system"] else "New system app"
            if a["sideloaded"]:
                text += ", not from an app store"
            if access:
                text += f". Has: {labels(access)}"
            out.append(Difference(2 if a["sideloaded"] or critical(access) and not a["system"] else 1, name, text))
            continue
        gained, lost = access - set(b["access"]), set(b["access"]) - access
        if gained:
            out.append(Difference(2 if critical(gained) else 1, name, f"Gained access: {labels(gained)}"))
        if lost:
            out.append(Difference(0, name, f"Lost access: {labels(lost)}"))
        if a["exempt"] and not b["exempt"]:
            out.append(Difference(1, name, "Now exempt from battery limits"))
        if b["limited"] and not a["limited"]:
            out.append(Difference(1, name, "Background limit was lifted"))
        if a["enabled"] != b["enabled"]:
            out.append(Difference(1 if a["enabled"] else 0, name, "Turned on" if a["enabled"] else "Disabled"))
        if a["size"] is not None and b["size"] is not None and a["size"] - b["size"] >= grown_mb * 2 ** 20:
            out.append(Difference(1, name, f"Grew by {(a['size'] - b['size']) / 2 ** 20:,.0f} MB"))
        if a["version"] != b["version"]:
            out.append(Difference(0, name, f"Updated from {b['version'] or '?'} to {a['version'] or '?'}"))
    out += [Difference(1 if not b["system"] else 0, n, "Removed") for n, b in before.items() if n not in after]
    return sorted(out, key=lambda d: (-d.level, d.name.lower()))


# --- did a change help the battery? ------------------------------------------------

BATTERY_KINDS = {"limit": "Limited background", "disable": "Disabled", "revoke": "Removed access",
                 "silence": "Silenced", "force_stop": "Force stopped", "datacut": "Blocked background data",
                 "unexempt": "Ended battery exemption", "rest": "Slept sooner", "nowake": "Blocked keeping awake"}


@dataclass
class Effect:
    before: float | None = None  # mAh per hour on battery
    after: float | None = None
    before_hours: float = 0
    after_hours: float = 0
    before_screen: float = 0     # share of the time with the screen on
    after_screen: float = 0
    background: bool = False     # compares background use only, which your own use does not sway
    needed: float = 6

    @property
    def verdict(self) -> str:
        if self.before_hours < self.needed:
            return "Not enough battery data from before the change"
        if self.after_hours < self.needed:
            return f"Too early: {self.after_hours:.0f} of {self.needed:.0f} hours on battery measured"
        if max(self.before, self.after) < 0.5:
            return "Hardly used any battery either way"
        ratio = self.after / self.before if self.before else 9
        if ratio <= 0.7:
            return f"Helped: {100 * (1 - ratio):.0f}% less drain"
        if ratio >= 1.3:
            return "Did not help: drain went up"
        return "No clear difference"


def _periods(scans: list[dict], package: str):
    """(start, end, hours, screen hours, mAh, background mAh) for each stretch between scans."""
    last = None
    for s in scans:
        b, app, end = s.get("battery") or {}, s["apps"].get(package), _time(s.get("time"))
        start, hours = _time(b.get("start")), b.get("hours")
        if not start or hours is None or not end or not app or app.get("mah") is None:
            last = None
            continue
        now = (hours, b.get("screen") or 0, app["mah"], app.get("background"))
        # Android's counters start again after a full charge; within one run, take the difference.
        if last and abs((start - last[0]).total_seconds()) < 180 and hours >= last[2][0]:
            old = last[2]
            bg = now[3] - old[3] if now[3] is not None and old[3] is not None else None
            row = (last[1], end, now[0] - old[0], now[1] - old[1], now[2] - old[2], bg)
        else:
            row = (start, end, *now)
        if row[2] > 0 and row[4] >= 0:
            yield row
        last = (start, end, now)


def effect(scans: list[dict], package: str, changed: datetime, until: datetime | None = None) -> Effect:
    before, after = [], []
    for row in _periods(scans, package):
        if row[1] <= changed:
            before.append(row)
        elif row[0] >= changed and (until is None or row[1] <= until):
            after.append(row)  # stretches spanning the change belong to neither side
    e = Effect(before_hours=sum(r[2] for r in before), after_hours=sum(r[2] for r in after))
    e.background = bool(before and after) and all(r[5] is not None and r[5] >= 0 for r in before + after)
    col = 5 if e.background else 4
    if e.before_hours:
        e.before = sum(r[col] for r in before) / e.before_hours
        e.before_screen = sum(r[3] for r in before) / e.before_hours
    if e.after_hours:
        e.after = sum(r[col] for r in after) / e.after_hours
        e.after_screen = sum(r[3] for r in after) / e.after_hours
    return e
