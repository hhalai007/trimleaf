"""App records and the filters applied to them."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .access import BY_KEY

STORES = {"com.android.vending", "com.sec.android.app.samsungapps", "com.amazon.venezia",
          "com.huawei.appmarket", "com.xiaomi.mipicks", "com.xiaomi.market", "com.heytap.market",
          "com.oppo.market", "com.bbk.appstore", "com.vivo.appstore", "org.fdroid.fdroid"}

# Removing or disabling these can stop a phone from starting or being usable.
PROTECTED = {
    "android", "com.android.systemui", "com.android.settings", "com.android.shell", "com.android.phone",
    "com.android.server.telecom", "com.android.bluetooth", "com.android.nfc", "com.android.keychain",
    "com.android.packageinstaller", "com.google.android.packageinstaller", "com.android.permissioncontroller",
    "com.google.android.permissioncontroller", "com.android.vending", "com.google.android.gms",
    "com.google.android.gsf", "com.google.android.webview", "com.android.webview",
    "com.google.android.trichromelibrary", "com.android.networkstack", "com.google.android.networkstack",
    "com.android.networkstack.tethering", "com.google.android.networkstack.tethering",
    "com.android.externalstorage", "com.android.documentsui", "com.google.android.documentsui",
    "com.android.inputdevices", "com.android.certinstaller", "com.android.se", "com.android.location.fused",
    "com.google.android.ext.services", "com.google.android.modulemetadata", "com.android.mtp",
    "com.samsung.android.app.telephonyui", "com.sec.imsservice", "com.miui.securitycenter",
    "com.miui.home", "com.sec.android.app.launcher",
}

# Friendlier names for packages whose id says little. adb cannot read app labels.
NAMES = {
    "com.whatsapp": "WhatsApp", "com.whatsapp.w4b": "WhatsApp Business", "com.facebook.katana": "Facebook",
    "com.facebook.orca": "Messenger", "com.facebook.lite": "Facebook Lite", "com.instagram.android": "Instagram",
    "com.zhiliaoapp.musically": "TikTok", "com.ss.android.ugc.trill": "TikTok", "com.twitter.android": "X (Twitter)",
    "com.snapchat.android": "Snapchat", "org.telegram.messenger": "Telegram", "com.linkedin.android": "LinkedIn",
    "com.google.android.youtube": "YouTube", "com.google.android.apps.youtube.music": "YouTube Music",
    "com.google.android.gm": "Gmail", "com.google.android.apps.maps": "Google Maps",
    "com.google.android.apps.photos": "Google Photos", "com.google.android.apps.docs": "Google Drive",
    "com.google.android.googlequicksearchbox": "Google", "com.google.android.gms": "Google Play services",
    "com.android.vending": "Google Play Store", "com.android.chrome": "Chrome", "com.spotify.music": "Spotify",
    "com.netflix.mediaclient": "Netflix", "com.ubercab": "Uber", "com.amazon.mShop.android.shopping": "Amazon",
    "com.google.android.apps.messaging": "Google Messages", "com.google.android.dialer": "Google Phone",
    "com.google.android.apps.tachyon": "Google Meet", "com.google.android.inputmethod.latin": "Gboard",
    "com.microsoft.office.outlook": "Outlook", "com.microsoft.teams": "Microsoft Teams",
    "us.zoom.videomeetings": "Zoom", "com.truecaller": "Truecaller", "com.discord": "Discord",
}
_GENERIC = {"com", "org", "net", "io", "co", "app", "apps", "android", "mobile", "google", "client", "main",
            "sec", "samsung", "miui", "lite", "free", "pro", "release", "prod", "global"}


def friendly_name(package: str) -> str:
    if package in NAMES:
        return NAMES[package]
    parts = [p for p in package.split(".")[1:] if p.lower() not in _GENERIC] or package.split(".")[-1:]
    return parts[-1].replace("_", " ").strip().capitalize() or package


@dataclass
class App:
    package: str
    system: bool = False
    uid: int = -1
    version: str = ""
    target_sdk: int = 0
    installer: str = ""
    code_path: str = ""
    first_install: datetime | None = None
    enabled: bool = True
    suspended: bool = False
    last_opened: datetime | None = None
    last_active: datetime | None = None
    days_unused: int | None = None      # None = unknown
    never_opened: bool = False          # no record: days_unused is then a minimum
    battery_mah: float | None = None
    battery_pct: float | None = None    # share of all battery used in the period
    background_mah: float | None = None
    shared_uid: int = 1                 # how many packages share the battery figure
    size: int | None = None
    cache: int | None = None
    apk_size_only: bool = False
    access: set[str] = field(default_factory=set)
    permissions: set[str] = field(default_factory=set)
    components: dict[str, list[str]] = field(default_factory=dict)
    battery_exempt: bool = False
    bucket: int | None = None           # Android standby bucket: 10 active ... 45 restricted
    data_blocked: bool = False          # no mobile data in the background
    wake_blocked: bool = False          # may not keep the phone awake
    background_restricted: bool = False
    roles: set[str] = field(default_factory=set)  # keyboard, home screen...
    rating: str = ""                    # safe, some risk, high risk, keep; empty = unrated
    about: str = ""
    access_used: dict[str, datetime] = field(default_factory=dict)  # access key -> last real use
    idle_access: set[str] = field(default_factory=set)              # held, but unused for a long time
    interruptions: int | None = None                                # notifications in the last 24 hours
    notifications_on: bool | None = None                            # None: this Android cannot say
    needed_by: tuple[str, ...] = ()

    @property
    def name(self) -> str:
        return friendly_name(self.package)

    @property
    def critical(self) -> list[str]:
        return [k for k in BY_KEY if k in self.access and BY_KEY[k].critical]

    @property
    def sideloaded(self) -> bool:
        return not self.system and self.installer not in STORES

    @property
    def protected(self) -> str:
        """Why this app must not be removed or disabled; empty if it may be."""
        if self.package in PROTECTED or self.package.startswith("com.android.providers."):
            return "Android needs it to work"
        if self.system and 0 <= self.uid % 100000 < 10000:
            return "part of the Android core"
        if "home screen" in self.roles:
            return "it is your home screen"
        if "keyboard" in self.roles:
            return "it is your keyboard"
        if self.system and self.rating == "keep":
            return "rated unsafe to remove"
        return ""

    @property
    def removal(self) -> str:
        """Removal advice. Only system apps need it; your own apps are always removable."""
        if not self.system:
            return ""
        return "Keep" if self.protected else (self.rating or "unrated").capitalize()

    @property
    def status(self) -> str:
        bits = []
        if not self.enabled:
            bits.append("Disabled")
        if self.suspended:
            bits.append("Suspended")
        if self.background_restricted:
            bits.append("Background limited")
        if self.data_blocked:
            bits.append("No background data")
        if self.wake_blocked:
            bits.append("Cannot keep awake")
        if self.notifications_on is False and self.interruptions:
            bits.append("Silenced")
        bits += sorted(f"Your {r}" for r in self.roles)
        return ", ".join(bits)


@dataclass
class Snapshot:
    apps: list[App]
    user: int = 0
    now: datetime | None = None
    removed_system: list[str] = field(default_factory=list)
    known_packages: set[str] = field(default_factory=set)
    capacity: int | None = None
    battery_level: str = ""
    battery_temp: str = ""
    storage_total: int = 0
    storage_free: int = 0
    android: str = ""
    sdk: int = 0
    model: str = ""
    history_start: datetime | None = None
    warnings: list[str] = field(default_factory=list)
    device_id: str = ""
    stats_start: datetime | None = None  # battery counters: since when, and for how long
    battery_hours: float | None = None
    screen_hours: float | None = None
    battery_used: float | None = None    # mAh in the period
    consumers: list = field(default_factory=list)      # battery.Consumer, biggest first
    settings: dict[str, str] = field(default_factory=dict)
    details: object = None              # vitals.Details
    activity: object = None             # vitals.Activity, None when the phone keeps no record
    storage_parts: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class Criteria:
    text: str = ""
    kind: str = "user"          # user, system, all
    min_unused: int = 0
    min_battery_pct: float = 0
    min_size_mb: int = 0
    access: str = ""            # key, "critical" or ""


def matches(app: App, c: Criteria) -> bool:
    """Unknown values never match a threshold, so missing data cannot select an app."""
    if c.kind != "all" and app.system != (c.kind == "system"):
        return False
    if c.text and not all(w in f"{app.name} {app.package}".lower() for w in c.text.lower().split()):
        return False
    if c.min_unused and (app.days_unused is None or app.days_unused < c.min_unused):
        return False
    if c.min_battery_pct and (app.battery_pct is None or app.battery_pct < c.min_battery_pct):
        return False
    if c.min_size_mb and (app.size is None or app.size < c.min_size_mb * 1024 * 1024):
        return False
    if c.access == "critical":
        return bool(app.critical)
    return not c.access or c.access in app.access


@dataclass(frozen=True)
class Preset:
    label: str
    test: Callable[[App], bool]
    tip: str = ""
    kind: str = ""  # which apps it is about, when that is not the user's choice


def _unused(app: App, days: int) -> bool:
    return app.days_unused is not None and app.days_unused >= days and not app.roles


PRESETS = [
    Preset("All apps", lambda a: True),
    Preset("Cleanup candidates", lambda a: _unused(a, 30) and bool(a.critical),
           "Not opened for 30+ days, yet holding critical access"),
    Preset("Unused 30+ days", lambda a: _unused(a, 30)),
    Preset("Unused 90+ days", lambda a: _unused(a, 90)),
    Preset("Never opened", lambda a: a.never_opened and not a.roles, "No launch in the phone's usage history"),
    Preset("Battery drainers", lambda a: (a.battery_pct or 0) >= 1 and a.shared_uid == 1,
           "Caused 1% or more of all battery use"),
    Preset("Drains in background", lambda a: (a.battery_pct or 0) >= 0.3 and a.shared_uid == 1 and a.background_mah is not None
           and a.background_mah > (a.battery_mah or 0) / 2, "Most of its battery use is in the background"),
    Preset("No battery limits", lambda a: a.battery_exempt, "Exempt from Android's battery optimisation"),
    Preset("Critical access", lambda a: bool(a.critical)),
    Preset("Access it does not use", lambda a: bool(a.idle_access),
           "Holds sensitive access with no recorded use in the last 90 days"),
    Preset("Noisy (10+ alerts a day)", lambda a: (a.interruptions or 0) >= 10,
           "Interrupted you 10 or more times in the last 24 hours"),
    Preset("Camera or microphone", lambda a: bool(a.access & {"camera", "mic"})),
    Preset("Location", lambda a: bool(a.access & {"location", "bglocation"})),
    Preset("Not from an app store", lambda a: a.sideloaded, "Installed from an APK or an unknown source"),
    Preset("Built for old Android", lambda a: 0 < a.target_sdk < 29, "Targets Android 9 or older: weaker privacy rules"),
    Preset("Large (500 MB+)", lambda a: (a.size or 0) >= 500 * 1024 * 1024),
    Preset("Disabled", lambda a: not a.enabled),
    Preset("System: safe to remove", lambda a: a.removal == "Safe",
           "Preinstalled apps the UAD-ng community rates as safe to remove", "system"),
]
