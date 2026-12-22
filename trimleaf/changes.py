"""App changes with a memory: do them, undo them, and carry them to another phone."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import actions
from .access import BY_KEY
from .adb import Phone, Result
from .memory import Change, PhoneMemory
from .models import App, Snapshot, friendly_name
from .parsers import valid_package

LABELS = {"uninstall": "Uninstall", "uninstall_keep": "Uninstall, keep data", "disable": "Disable", "enable": "Enable",
          "limit": "Limit background", "unlimit": "Allow background", "silence": "Silence notifications",
          "unsilence": "Allow notifications", "revoke": "Remove access", "clear_data": "Clear data",
          "force_stop": "Force stop", "unexempt": "End battery exemption",
          "datacut": "Block background mobile data", "rest": "Put to sleep sooner", "nowake": "Stop keeping phone awake"}


@dataclass
class Target:
    phone: Phone
    user: int
    memory: PhoneMemory | None


def perform(t: Target, kind: str, app: App, keys: set[str] = frozenset(), backup: bool = False) -> Result:
    phone, user, detail = t.phone, t.user, {}
    if kind in ("uninstall", "uninstall_keep"):
        if backup and not app.protected:
            saved = actions.backup_apk(phone, app, user)
            if not saved.ok:
                return Result(False, f"Not removed. {saved.output}")
            detail["backup"] = saved.output
        r = actions.uninstall(phone, app, user, kind == "uninstall_keep")
    elif kind in ("disable", "enable"):
        detail["enabled"] = app.enabled
        r = actions.set_enabled(phone, app, user, kind == "enable")
    elif kind in ("limit", "unlimit"):
        detail.update(limited=app.background_restricted, exempt=app.battery_exempt)
        r = actions.limit_background(phone, app, user, kind == "limit")
    elif kind in ("silence", "unsilence"):
        detail["on"] = app.notifications_on
        r = actions.set_notifications(phone, app, user, kind == "unsilence")
    elif kind == "unexempt":
        r = actions.end_exemption(phone, app)
    elif kind == "datacut":
        detail["blocked"] = app.data_blocked
        r = actions.set_background_data(phone, app, True)
    elif kind == "rest":
        detail["bucket"] = app.bucket
        r = actions.set_bucket(phone, app, user, 45)
    elif kind == "nowake":
        detail["blocked"] = app.wake_blocked
        r = actions.set_wake(phone, app, user, True)
    elif kind == "revoke":
        r = actions.revoke(phone, app, user, set(keys))
        detail = r.detail
    elif kind == "clear_data":
        r = actions.clear_data(phone, app, user)
    elif kind == "force_stop":
        r = actions.force_stop(phone, app, user)
    else:
        raise ValueError(kind)
    # A partly failed revoke still changed something, and that part must be undoable.
    if t.memory and (r.ok and (kind != "revoke" or detail.get("keys")) or kind == "revoke" and detail.get("keys")):
        try:
            t.memory.add_change(kind, app, detail)
        except OSError as e:
            return Result(r.ok, f"{r.output} (could not be saved for undo: {e})")
    return r


def change_setting(t: Target, tip, old: str) -> Result:
    r = actions.put_setting(t.phone, tip.key, tip.value)
    if r.ok and t.memory:
        t.memory.add_change("setting", App("android", system=True), {"key": tip.key, "old": old, "title": tip.title})
    return r


def describe(c: Change) -> str:
    if c.kind == "setting":
        return c.detail.get("title", "Phone setting")
    text = LABELS.get(c.kind, c.kind)
    if c.kind == "revoke":
        text += ": " + ", ".join(BY_KEY[k].label for k in c.detail.get("keys", ()) if k in BY_KEY)
    return text


def _backup_files(c: Change) -> list[str]:
    folder = c.detail.get("backup")
    return sorted(map(str, Path(folder).glob("*.apk"))) if folder else []


def undo_note(c: Change) -> tuple[bool, str]:
    """(can it be undone, what that brings back or why not)"""
    if c.undone:
        return False, "Already undone"
    if c.kind in ("uninstall", "uninstall_keep"):
        data = "its data was kept" if c.kind == "uninstall_keep" else "but not its data"
        if c.system:
            return True, f"Puts the app back, {data}"
        if _backup_files(c):
            return True, f"Reinstalls the saved APK, {data}"
        return False, f"Reinstall it from the app store ({data})"
    if c.kind == "clear_data":
        return False, "Deleted data cannot be brought back"
    if c.kind == "force_stop":
        return False, "Nothing to undo: open the app to start it"
    return True, "Puts it back as it was"


def undo(t: Target, c: Change, apps: dict[str, App]) -> Result:
    ok, why = undo_note(c)
    if not ok:
        return Result(False, why)
    phone, user = t.phone, t.user
    if c.kind == "setting":
        for key, old in ((c.detail["key"], c.detail["old"]), *c.detail.get("more", ())):
            r = actions.put_setting(phone, key, old or "null")
            if not r.ok:
                break
    elif c.kind in ("uninstall", "uninstall_keep"):
        r = actions.restore_system(phone, c.package, user) if c.system else \
            actions.install_apks(phone, _backup_files(c))
    else:
        app = apps.get(c.package)
        if not app:
            return Result(False, "The app is no longer installed.")
        if c.kind in ("disable", "enable"):
            r = actions.set_enabled(phone, app, user, bool(c.detail.get("enabled")))
        elif c.kind in ("limit", "unlimit"):
            r = actions.limit_background(phone, app, user, bool(c.detail.get("limited")))
            if r.ok and c.detail.get("exempt") and not c.detail.get("limited"):
                r = actions.exempt_from_limits(phone, c.package)
        elif c.kind in ("silence", "unsilence"):
            r = actions.set_notifications(phone, app, user, bool(c.detail.get("on")))
        elif c.kind == "unexempt":
            r = actions.exempt_from_limits(phone, c.package)
        elif c.kind == "datacut":
            r = actions.set_background_data(phone, app, bool(c.detail.get("blocked")))
        elif c.kind == "rest":
            r = actions.set_bucket(phone, app, user, c.detail.get("bucket") or 10)
        elif c.kind == "nowake":
            r = actions.set_wake(phone, app, user, bool(c.detail.get("blocked")))
        elif c.kind == "revoke":
            r = actions.give_back(phone, c.package, user, c.detail)
        else:
            return Result(False, "This change cannot be undone.")
    if r.ok and t.memory:
        t.memory.mark_undone(c.id)
    return r


# --- recipes: the same clean-up on another phone -----------------------------------

RECIPE_KINDS = ("uninstall", "disable", "limit", "silence", "unexempt", "datacut", "revoke")
_REVERSE = {"enable": "disable", "unlimit": "limit", "unsilence": "silence"}


def make_recipe(s: Snapshot, changes: list[Change]) -> dict:
    """Every change still in force, plus system apps already missing from this phone."""
    steps: dict[str, dict] = {k: {} for k in RECIPE_KINDS}
    for c in reversed(changes):  # oldest first, so later changes win
        if c.undone:
            continue
        if c.kind in _REVERSE:
            steps[_REVERSE[c.kind]].pop(c.package, None)
        elif c.kind == "revoke":
            keys = set(steps["revoke"].get(c.package, ())) | set(c.detail.get("keys", ()))
            steps["revoke"][c.package] = sorted(keys)
        elif c.kind in ("uninstall", "uninstall_keep"):
            steps["uninstall"][c.package] = True
        elif c.kind in steps:
            steps[c.kind][c.package] = True
    here = {a.package for a in s.apps}
    steps["uninstall"] = {p: True for p in [*steps["uninstall"], *s.removed_system] if p not in here}
    return {"format": 1, "made": datetime.now().isoformat(timespec="seconds"), "from": s.model,
            **{k: sorted(steps[k]) for k in RECIPE_KINDS if k != "revoke"}, "revoke": steps["revoke"]}


def read_recipe(path: str) -> dict:
    """Recipes may come from someone else: accept only known actions on well-formed names."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data["format"] != 1:
            raise ValueError
        out = {k: [p for p in data.get(k, []) if isinstance(p, str) and valid_package(p)]
               for k in RECIPE_KINDS if k != "revoke"}
        out["revoke"] = {p: [k for k in keys if k in BY_KEY] for p, keys in data.get("revoke", {}).items()
                         if valid_package(p)}
        out["from"] = str(data.get("from", ""))[:80]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError("This is not a recipe saved by Trimleaf.") from e
    return out


@dataclass
class Step:
    target: Target
    phone_name: str
    kind: str
    app: App
    keys: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        what = LABELS[self.kind]
        if self.keys:
            what += " (" + ", ".join(BY_KEY[k].label for k in self.keys) + ")"
        return f"{self.phone_name}: {what}: {friendly_name(self.app.package)} ({self.app.package})"


def plan_recipe(recipe: dict, s: Snapshot, target: Target) -> list[Step]:
    """Only what still needs doing on this phone. Protected apps are left out."""
    apps = {a.package: a for a in s.apps if not a.protected}
    steps, going = [], set()

    def add(kind, package, keys=()):
        steps.append(Step(target, s.model, kind, apps[package], tuple(keys)))
    for package in recipe["uninstall"]:
        if package in apps:
            add("uninstall", package)
            going.add(package)
    apps = {n: a for n, a in apps.items() if n not in going}
    for kind, needed in (("disable", lambda a: a.enabled), ("limit", lambda a: not a.background_restricted),
                         ("silence", lambda a: a.notifications_on is True),
                         ("unexempt", lambda a: a.battery_exempt), ("datacut", lambda a: not a.data_blocked)):
        for package in recipe[kind]:
            if package in apps and needed(apps[package]):
                add(kind, package)
    for package, keys in recipe["revoke"].items():
        held = [k for k in keys if package in apps and k in apps[package].access and k != "admin"]
        if held:
            add("revoke", package, held)
    return steps
