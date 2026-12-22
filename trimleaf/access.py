"""Catalogue of sensitive access an app can hold."""
from __future__ import annotations

from dataclasses import dataclass

P = "android.permission."


@dataclass(frozen=True)
class Access:
    key: str
    label: str
    critical: bool
    permissions: tuple[str, ...] = ()  # runtime permissions
    op: str = ""                       # app-op behind a "special access" screen
    why: str = ""


CATALOGUE = [
    Access("accessibility", "Accessibility service", True, why="can read the screen and tap for you"),
    Access("admin", "Device admin", True, why="can lock the phone and block its own removal"),
    Access("notifications", "Reads notifications", True, why="sees messages and one-time codes"),
    Access("sms", "SMS", True, tuple(P + x for x in (
        "READ_SMS", "RECEIVE_SMS", "SEND_SMS", "RECEIVE_MMS", "RECEIVE_WAP_PUSH")),
        why="can read or send texts, including one-time codes"),
    Access("calllog", "Call log", True, tuple(P + x for x in (
        "READ_CALL_LOG", "WRITE_CALL_LOG", "PROCESS_OUTGOING_CALLS")), why="sees who you call"),
    Access("bglocation", "Location in background", True, (P + "ACCESS_BACKGROUND_LOCATION",),
           why="can track you while closed"),
    Access("overlay", "Draws over other apps", True, op="SYSTEM_ALERT_WINDOW", why="can cover or fake screens"),
    Access("allfiles", "All files", True, op="MANAGE_EXTERNAL_STORAGE", why="can read every file in storage"),
    Access("install", "Installs other apps", True, op="REQUEST_INSTALL_PACKAGES", why="can prompt to add APKs"),
    Access("usage", "Usage access", False, op="GET_USAGE_STATS", why="sees which apps you use"),
    Access("settings", "Changes settings", False, op="WRITE_SETTINGS", why="can change system settings"),
    Access("mic", "Microphone", False, (P + "RECORD_AUDIO",)),
    Access("camera", "Camera", False, (P + "CAMERA",)),
    Access("location", "Location", False, (P + "ACCESS_FINE_LOCATION", P + "ACCESS_COARSE_LOCATION")),
    Access("contacts", "Contacts", False, (P + "READ_CONTACTS", P + "WRITE_CONTACTS", P + "GET_ACCOUNTS")),
    Access("calendar", "Calendar", False, (P + "READ_CALENDAR", P + "WRITE_CALENDAR")),
    Access("phone", "Phone calls", False, tuple(P + x for x in (
        "CALL_PHONE", "READ_PHONE_STATE", "READ_PHONE_NUMBERS", "ANSWER_PHONE_CALLS"))),
    Access("files", "Photos and files", False, tuple(P + x for x in (
        "READ_EXTERNAL_STORAGE", "WRITE_EXTERNAL_STORAGE", "READ_MEDIA_IMAGES", "READ_MEDIA_VIDEO",
        "READ_MEDIA_AUDIO", "READ_MEDIA_VISUAL_USER_SELECTED"))),
    Access("sensors", "Body sensors", False, (P + "BODY_SENSORS", P + "BODY_SENSORS_BACKGROUND")),
]
BY_KEY = {a.key: a for a in CATALOGUE}
OPS = {a.op: a.key for a in CATALOGUE if a.op}
# App-ops whose "last used" record is dependable enough to call an access unused.
USE_OPS = {"READ_SMS": "sms", "RECEIVE_SMS": "sms", "SEND_SMS": "sms", "RECEIVE_MMS": "sms",
           "RECEIVE_WAP_PUSH": "sms", "READ_CALL_LOG": "calllog", "WRITE_CALL_LOG": "calllog",
           "PROCESS_OUTGOING_CALLS": "calllog", "COARSE_LOCATION": "location", "FINE_LOCATION": "location",
           "CAMERA": "camera", "RECORD_AUDIO": "mic", "READ_CONTACTS": "contacts", "WRITE_CONTACTS": "contacts",
           "READ_CALENDAR": "calendar", "WRITE_CALENDAR": "calendar", "SYSTEM_ALERT_WINDOW": "overlay",
           "GET_USAGE_STATS": "usage"}
TRACKED = {*USE_OPS.values(), "bglocation"}
NOTIFY = P + "POST_NOTIFICATIONS"
BACKGROUND_OP = "RUN_ANY_IN_BACKGROUND"


def keys_for_permissions(granted: set[str]) -> set[str]:
    return {a.key for a in CATALOGUE if granted.intersection(a.permissions)}
