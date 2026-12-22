"""Fetch adb from Google when the computer does not have it.

It is not shipped with Trimleaf, because Google's licence for it does not allow that.
"""
from __future__ import annotations

import io
import os
import sys
import urllib.request
import zipfile
from pathlib import Path

from .paths import HOME

_SYSTEM = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
URL = f"https://dl.google.com/android/repository/platform-tools-latest-{_SYSTEM}.zip"
TERMS = "https://developer.android.com/studio/releases/platform-tools"
FILES = {"adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "adb", "NOTICE.txt"}


def unpack(raw: bytes, folder: Path) -> Path:
    """Take only adb and what it needs, by plain file name, so nothing can land elsewhere."""
    folder.mkdir(parents=True, exist_ok=True)
    adb = None
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for info in z.infolist():
            parts = info.filename.split("/")
            if len(parts) == 2 and parts[0] == "platform-tools" and parts[1] in FILES:
                target = folder / parts[1]
                target.write_bytes(z.read(info))
                if parts[1] in ("adb", "adb.exe"):
                    adb = target
    if adb is None:
        raise RuntimeError("The download did not contain adb.")
    if os.name != "nt":
        adb.chmod(0o755)
    return adb


def download(folder: Path | None = None) -> Path:
    with urllib.request.urlopen(URL, timeout=60) as r:
        raw = r.read(100_000_000)
    return unpack(raw, folder or HOME / "platform-tools")
