"""Everything that changes the phone. Each function handles one app or file."""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from .access import BACKGROUND_OP, BY_KEY, NOTIFY
from .adb import HOME, Phone, Result
from .models import App
from .parsers import parse_components, valid_package

BACKUPS = HOME / "backups"
HISTORY = HOME / "history.jsonl"

_FRIENDLY = [
    ("DELETE_FAILED_DEVICE_POLICY_MANAGER", "It is a device admin. Turn that off on the phone first "
                                            "(Settings > Security > Device admin apps)."),
    ("DELETE_FAILED_USER_RESTRICTED", "The phone's owner or work policy blocks removal."),
    ("DELETE_FAILED_INTERNAL_ERROR", "Android refused to remove it."),
    ("not installed for", "It is not installed any more."),
    ("SecurityException", "The phone blocked this. On Xiaomi, Oppo or Vivo, also turn on "
                          "“USB debugging (Security settings)” in Developer options."),
    ("device offline", "The phone disconnected."), ("not found", "The phone disconnected, or the item is gone."),
]


def explain(output: str) -> str:
    text = output.strip()
    return next((msg for key, msg in _FRIENDLY if key in text), text.splitlines()[-1][:200] if text else "No answer")


def _pkg(name: str) -> str:
    if name != "android" and not valid_package(name):
        raise ValueError(f"Unexpected package name: {name!r}")
    return name


def _simple(phone: Phone, command: str, timeout: float = 30) -> Result:
    r = phone.shell(command, timeout)
    bad = re.search(r"\b(Exception|Error|Failure|Failed)\b", r.output)
    return Result(True, "Done") if r.ok and not bad else Result(False, explain(r.output))


def _needs_success(phone: Phone, command: str, timeout: float = 60) -> Result:
    r = phone.shell(command, timeout)
    return Result(True, "Done") if "Success" in r.output else Result(False, explain(r.output))


def uninstall(phone: Phone, app: App, user: int, keep_data: bool = False) -> Result:
    if app.protected:
        return Result(False, f"Skipped: {app.protected}.")
    return _needs_success(phone, f"pm uninstall {'-k ' if keep_data else ''}--user {user} {_pkg(app.package)}")


def clear_data(phone: Phone, app: App, user: int) -> Result:
    if app.protected:
        return Result(False, f"Skipped: {app.protected}.")
    return _needs_success(phone, f"pm clear --user {user} {_pkg(app.package)}")


def force_stop(phone: Phone, app: App, user: int) -> Result:
    if app.protected:
        return Result(False, f"Skipped: {app.protected}.")
    return _simple(phone, f"am force-stop --user {user} {_pkg(app.package)}")


def set_enabled(phone: Phone, app: App, user: int, enabled: bool) -> Result:
    if app.protected and not enabled:
        return Result(False, f"Skipped: {app.protected}.")
    verb = "enable" if enabled else "disable-user"
    r = phone.shell(f"pm {verb} --user {user} {_pkg(app.package)}")
    return Result(True, "Done") if "new state" in r.output else Result(False, explain(r.output))


def limit_background(phone: Phone, app: App, user: int, limit: bool) -> Result:
    """Same switch as Settings > Battery > Restricted, plus dropping any battery exemption."""
    if app.protected and limit:
        return Result(False, f"Skipped: {app.protected}.")
    name = _pkg(app.package)
    r = _simple(phone, f"cmd appops set --user {user} {name} {BACKGROUND_OP} {'ignore' if limit else 'allow'}")
    if r.ok and limit and app.battery_exempt:
        return _simple(phone, f"dumpsys deviceidle whitelist -{name}")
    return r


def end_exemption(phone: Phone, app: App) -> Result:
    if app.protected:
        return Result(False, f"Skipped: {app.protected}.")
    return _simple(phone, f"dumpsys deviceidle whitelist -{_pkg(app.package)}")


def set_background_data(phone: Phone, app: App, block: bool) -> Result:
    if block and (app.protected or app.shared_uid > 1):
        return Result(False, f"Skipped: {app.protected or 'it shares its data limit with other apps'}.")
    return _simple(phone, f"cmd netpolicy {'add' if block else 'remove'} restrict-background-blacklist {int(app.uid)}")


BUCKETS = {10: "active", 20: "working_set", 30: "frequent", 40: "rare", 45: "restricted"}


def set_bucket(phone: Phone, app: App, user: int, bucket: int) -> Result:
    if app.protected:
        return Result(False, f"Skipped: {app.protected}.")
    return _simple(phone, f"am set-standby-bucket --user {user} {_pkg(app.package)} {BUCKETS.get(bucket, 'active')}")


def set_wake(phone: Phone, app: App, user: int, block: bool) -> Result:
    if app.protected and block:
        return Result(False, f"Skipped: {app.protected}.")
    return _simple(phone, f"cmd appops set --user {user} {_pkg(app.package)} WAKE_LOCK {'ignore' if block else 'default'}")


def put_setting(phone: Phone, key: str, value: str) -> Result:
    if not re.fullmatch(r"(system|global|secure) \w+", key) or not re.fullmatch(r"[\w.\-]+", value):
        raise ValueError(key)
    r = _simple(phone, f"settings delete {key}" if value == "null" else f"settings put {key} {value}")
    if r.ok and phone.shell(f"settings get {key}").output.strip() != value:
        return Result(False, "The phone did not accept this setting.")
    return r


def exempt_from_limits(phone: Phone, package: str) -> Result:
    return _simple(phone, f"dumpsys deviceidle whitelist +{_pkg(package)}")


def revoke(phone: Phone, app: App, user: int, keys: set[str]) -> Result:
    if app.protected:
        return Result(False, f"Skipped: {app.protected}.")
    name, problems, done = _pkg(app.package), [], []
    for key in BY_KEY:
        if key not in keys or key not in app.access:
            continue
        item, results = BY_KEY[key], []
        if key == "admin":
            results.append(Result(False, "turn off in Settings > Security on the phone"))
        elif key == "accessibility":
            results.append(_drop_accessibility(phone, name, user))
        elif key == "notifications":
            results += [_simple(phone, f"cmd notification disallow_listener {shlex.quote(c)} {user}")
                        for c in app.components.get(key, [])]
        elif item.op:
            # The grant may sit on the package or on its uid; clear both.
            results.append(_simple(phone, f"cmd appops set --user {user} {name} {item.op} deny && "
                                          f"cmd appops set --user {user} --uid {name} {item.op} deny"))
        else:
            results += [_simple(phone, f"pm revoke --user {user} {name} {perm}")
                        for perm in item.permissions if perm in app.permissions]
        failed = [r.output for r in results if not r.ok]
        if failed:
            problems.append(f"{item.label}: {failed[0]}")
        else:
            done.append(key)
    detail = {"keys": done, "components": {k: app.components[k] for k in done if k in app.components},
              "permissions": sorted(x for k in done for x in BY_KEY[k].permissions if x in app.permissions)}
    if problems:
        return Result(False, "; ".join(problems), detail)
    return Result(True, f"Removed {len(done)}" if done else "Nothing to remove", detail)


def give_back(phone: Phone, package: str, user: int, detail: dict) -> Result:
    """Undo of revoke()."""
    name, problems = _pkg(package), []
    todo = [f"pm grant --user {user} {name} {x}" for x in detail.get("permissions", ())
            if re.fullmatch(r"[\w.]+", x)]
    for key in detail.get("keys", ()):
        op = BY_KEY[key].op if key in BY_KEY else ""
        if op:
            todo.append(f"cmd appops set --user {user} --uid {name} {op} default && "
                        f"cmd appops set --user {user} {name} {op} allow")
    parts = detail.get("components", {})
    todo += [f"cmd notification allow_listener {shlex.quote(c)} {user}" for c in parts.get("notifications", ())]
    for command in todo:
        r = _simple(phone, command)
        if not r.ok:
            problems.append(r.output)
    if parts.get("accessibility"):
        get = phone.shell(f"settings get --user {user} secure enabled_accessibility_services")
        now = [c for items in parse_components(get.output).values() for c in items]
        want = shlex.quote(":".join([*now, *(c for c in parts["accessibility"] if c not in now)]))
        r = _simple(phone, f"settings put --user {user} secure enabled_accessibility_services {want} && "
                           f"settings put --user {user} secure accessibility_enabled 1")
        if not r.ok:
            problems.append(r.output)
    return Result(False, "; ".join(dict.fromkeys(problems))) if problems else Result(True, "Access given back")


def set_notifications(phone: Phone, app: App, user: int, on: bool) -> Result:
    if app.protected and not on:
        return Result(False, f"Skipped: {app.protected}.")
    if app.notifications_on is None:
        return Result(False, "This needs Android 13 or newer. Use the phone's notification settings.")
    return _simple(phone, f"pm {'grant' if on else 'revoke'} --user {user} {_pkg(app.package)} {NOTIFY}")


def _drop_accessibility(phone: Phone, name: str, user: int) -> Result:
    # Re-read first: other services in this shared setting must survive.
    r = phone.shell(f"settings get --user {user} secure enabled_accessibility_services")
    if not r.ok:
        return Result(False, explain(r.output))
    keep = [c for pkg, items in parse_components(r.output).items() if pkg != name for c in items]
    return _simple(phone, f"settings put --user {user} secure enabled_accessibility_services "
                          f"{shlex.quote(':'.join(keep))}")


def backup_apk(phone: Phone, app: App, user: int, root: Path = BACKUPS) -> Result:
    r = phone.shell(f"pm path --user {user} {_pkg(app.package)}")
    paths = re.findall(r"^package:(/\S+\.apk)$", r.output, re.M)
    if not paths:
        return Result(False, "Could not find its APK: " + explain(r.output))
    version = re.sub(r"[^\w.\-]", "_", app.version)[:40] or "unknown"
    folder = root / f"{app.package}-{version}"
    folder.mkdir(parents=True, exist_ok=True)
    for path in paths:
        target = folder / path.rsplit("/", 1)[1]
        pulled = phone.run("pull", path, str(target), timeout=600)
        if not pulled.ok or not target.is_file() or not target.stat().st_size:
            return Result(False, "Backup failed: " + explain(pulled.output))
    return Result(True, str(folder))


def restore_system(phone: Phone, package: str, user: int) -> Result:
    r = phone.shell(f"cmd package install-existing --user {user} {_pkg(package)}", 60)
    return Result(True, "Done") if "installed for user" in r.output else Result(False, explain(r.output))


def install_apks(phone: Phone, files: list[str]) -> Result:
    r = phone.run("install-multiple" if len(files) > 1 else "install", "-r", *files, timeout=900)
    return Result(True, "Installed") if "Success" in r.output else Result(False, explain(r.output))


def open_app_info(phone: Phone, app: App) -> Result:
    return _simple(phone, "am start -a android.settings.APPLICATION_DETAILS_SETTINGS "
                          f"-d package:{_pkg(app.package)}")


# --- storage -----------------------------------------------------------------

def trim_caches(phone: Phone) -> Result:
    # `pm clear --cache-only` hangs on Android 15; this is the dependable way.
    return _simple(phone, "pm trim-caches 999999999999999", 180)


@dataclass(frozen=True)
class PhoneFile:
    path: str
    size: int
    modified: datetime | None = None


def storage_root(user: int) -> str:
    return f"/storage/emulated/{user}"


def find_large_files(phone: Phone, user: int, min_mb: int) -> list[PhoneFile]:
    r = phone.shell(f"find {storage_root(user)} -type f -size +{int(min_mb) * 1024}k "
                    "-exec stat -c '%s|%Y|%n' {} + 2>/dev/null", 180)
    if r.output.startswith("Timed out"):
        raise RuntimeError(r.output)
    files = [PhoneFile(m[3], int(m[1]), datetime.fromtimestamp(int(m[2])))
             for m in re.finditer(r"^(\d+)\|(\d+)\|(/.+)$", r.output, re.M)]
    return sorted(files, key=lambda f: -f.size)


MEDIA = ("jpg", "jpeg", "png", "gif", "webp", "heic", "mp4", "mov", "mkv", "3gp", "webm", "mp3", "m4a", "opus",
         "ogg", "aac", "wav", "pdf")


@dataclass(frozen=True)
class Duplicate(PhoneFile):
    keep: str = ""  # the identical file that stays


def _keep_first(f: PhoneFile):
    """Which copy to keep: the camera's own, then other albums, then the oldest."""
    p = f.path.lower()
    place = 0 if "/dcim/" in p else 1 if "/pictures/" in p else 3 if "whatsapp" in p or "/download" in p else 2
    return place, f.modified or datetime.max, len(p), p


def find_duplicates(phone: Phone, user: int, min_kb: int = 100, progress: Callable[[str], None] = lambda _: None,
                    cancelled: Callable[[], bool] = lambda: False) -> list[Duplicate]:
    """Byte-for-byte identical media. Sizes first, so only possible matches are read."""
    root = storage_root(user)
    names = " -o ".join(f"-iname '*.{x}'" for x in MEDIA)
    r = phone.shell(f"find {root} -type f -size +{int(min_kb)}k \\( {names} \\) "
                    "-exec stat -c '%s|%Y|%n' {} + 2>/dev/null", 180)
    if r.output.startswith("Timed out"):
        raise RuntimeError(r.output)
    by_size: dict[int, list[PhoneFile]] = {}
    for m in re.finditer(r"^(\d+)\|(\d+)\|(/.+)$", r.output, re.M):
        if "/." not in m[3] and not m[3].startswith(f"{root}/Android/data/"):  # hidden and private app folders
            by_size.setdefault(int(m[1]), []).append(PhoneFile(m[3], int(m[1]), datetime.fromtimestamp(int(m[2]))))
    found = []
    for group in identical(phone, by_size, progress, cancelled):
        first, *rest = sorted(group, key=_keep_first)
        found += [Duplicate(x.path, x.size, x.modified, first.path) for x in rest]
    return sorted(found, key=lambda f: -f.size)


def identical(phone: Phone, by_size: dict[int, list], progress: Callable[[str], None] = lambda _: None,
              cancelled: Callable[[], bool] = lambda: False) -> list[list]:
    """Groups of files with the same content, from files grouped by size. Needs .path and .size."""
    todo = [f for group in by_size.values() if len(group) > 1 for f in group]
    groups: dict[tuple[int, str], list] = {}
    batch: list = []
    for i, f in enumerate(todo):
        batch.append(f)
        # Small batches keep the command short and Stop responsive.
        if len(batch) < 40 and sum(x.size for x in batch) < 500 * 2 ** 20 and i < len(todo) - 1:
            continue
        if cancelled():
            raise RuntimeError("Stopped.")
        progress(f"Comparing files… {i + 1} of {len(todo)}")
        out = phone.shell("md5sum " + " ".join(shlex.quote(x.path) for x in batch) + " 2>/dev/null", 600).output
        sums = {m[2]: m[1] for m in re.finditer(r"^([0-9a-f]{32})\s+(/.+)$", out, re.M)}
        for x in batch:
            if x.path in sums:
                groups.setdefault((x.size, sums[x.path]), []).append(x)
        batch = []
    return [g for g in groups.values() if len(g) > 1]


def delete_duplicate(phone: Phone, f: Duplicate, user: int) -> Result:
    """Compare once more right before deleting, so the last copy can never go."""
    if f.keep == f.path or not f.keep.startswith(storage_root(user) + "/"):
        return Result(False, "Refused: no other copy to keep.")
    r = phone.shell(f"cmp -s {shlex.quote(f.keep)} {shlex.quote(f.path)} && echo SAME", 300)
    if r.output.strip() != "SAME":
        return Result(False, "Not deleted: the other copy is gone or has changed.")
    return delete_path(phone, f.path, user)


def find_leftovers(phone: Phone, user: int, known: set[str]) -> list[PhoneFile]:
    """Folders under Android/ whose app is gone. Apps removed with 'keep data' are still known."""
    root = f"{storage_root(user)}/Android"
    r = phone.shell(f"for d in data media obb; do du -sk {root}/$d/* 2>/dev/null; done", 120)
    if r.output.startswith("Timed out"):
        raise RuntimeError(r.output)
    found = [PhoneFile(m[2], int(m[1]) * 1024) for m in re.finditer(r"^(\d+)\s+(/.+)$", r.output, re.M)
             if valid_package(m[2].rsplit("/", 1)[1]) and m[2].rsplit("/", 1)[1] not in known]
    return sorted(found, key=lambda f: -f.size)


def delete_path(phone: Phone, path: str, user: int, folder: bool = False) -> Result:
    root = storage_root(user) + "/"
    parts = path[len(root):].split("/")
    if not path.startswith(root) or any(x in ("", ".", "..") for x in parts) or "\n" in path:
        return Result(False, "Refused: outside shared storage.")
    if folder and not (len(parts) == 3 and parts[0] == "Android" and parts[1] in ("data", "media", "obb")
                       and valid_package(parts[2])):
        return Result(False, "Refused: not an app's leftover folder.")
    q = shlex.quote(path)
    r = phone.shell(f"rm {'-rf' if folder else '-f'} -- {q}; [ -e {q} ] && echo STILL_THERE", 120)
    if r.output.strip():
        return Result(False, explain(r.output.replace("STILL_THERE", "The phone would not delete it")))
    return Result(True, "Deleted")


def delete_files(phone: Phone, paths: list[str], user: int) -> list[str]:
    """Delete many files in few round trips. Returns those still there, or refused."""
    root, safe = storage_root(user) + "/", []
    for path in paths:
        parts = path[len(root):].split("/")
        if path.startswith(root) and "\n" not in path and not any(x in ("", ".", "..") for x in parts):
            safe.append(path)
    left = [p for p in paths if p not in safe]
    for k in range(0, len(safe), 40):
        part = safe[k:k + 40]
        names = " ".join(map(shlex.quote, part))
        r = phone.shell(f"rm -f -- {names}; for f in {names}; do [ -e \"$f\" ] && echo \"LEFT $f\"; done; echo END", 120)
        # Without the END marker nothing is certain, so report the whole part as not deleted.
        left += re.findall(r"^LEFT (.+)$", r.output, re.M) if r.output.rstrip().endswith("END") else part
    return left


def save_copy(phone: Phone, path: str, size: int, folder: Path) -> Result:
    """Copy one file, never overwriting, and check that it arrived whole."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", path.rsplit("/", 1)[1])
    target, stem, n = folder / name, Path(name), 1
    while target.exists():
        n += 1
        target = folder / f"{stem.stem} ({n}){stem.suffix}"
    r = phone.run("pull", "-a", path, str(target), timeout=1800)
    if r.ok and target.is_file() and target.stat().st_size == size:
        return Result(True, str(target))
    target.unlink(missing_ok=True)
    return Result(False, "the copy is incomplete" if r.ok else explain(r.output))


# --- phone -------------------------------------------------------------------

def set_animation_scale(phone: Phone, scale: str) -> Result:
    if scale not in ("0", "0.5", "1"):
        raise ValueError(scale)
    return _simple(phone, " && ".join(f"settings put global {k} {scale}" for k in (
        "window_animation_scale", "transition_animation_scale", "animator_duration_scale")))


def screenshot(phone: Phone, target: str) -> Result:
    remote = "/data/local/tmp/trimleaf-shot.png"
    r = phone.shell(f"screencap -p {remote}")
    if r.ok:
        r = phone.run("pull", remote, target, timeout=60)
        phone.shell(f"rm -f {remote}")
    return Result(True, target) if r.ok else Result(False, explain(r.output))


# --- bulk --------------------------------------------------------------------

def log(serial: str, action: str, item: str, result: Result, path: Path | None = None) -> None:
    row = {"time": datetime.now().isoformat(timespec="seconds"), "device": serial, "action": action,
           "item": item, "ok": result.ok, "message": result.output}
    with open(path or HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def run_bulk(items: list, work: Callable[[object], Result], title: Callable[[object], str], serial: str,
             action: str, progress: Callable[[int, int, str], None] = lambda *_: None,
             cancelled: Callable[[], bool] = lambda: False) -> list[tuple[str, Result]]:
    """One at a time, so cancelling is clean. One failure never stops the rest."""
    results = []
    for i, item in enumerate(items):
        if cancelled():
            break
        progress(i, len(items), title(item))
        try:
            r = work(item)
        except Exception as e:  # noqa: BLE001 - report it against this item and go on
            r = Result(False, str(e))
        log(serial, action, title(item), r)
        results.append((title(item), r))
    return results
