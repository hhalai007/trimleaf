"""Thin, timeout-safe wrapper around the adb executable."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .paths import HOME

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_HOST_PORT = re.compile(r"^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9][A-Za-z0-9.\-]*):(\d{1,5})$")


class AdbError(RuntimeError):
    pass


@dataclass
class Result:
    ok: bool
    output: str
    detail: dict = field(default_factory=dict)  # what is needed to undo it


@dataclass(frozen=True)
class Device:
    serial: str
    state: str  # device, unauthorized, offline...
    model: str = ""

    @property
    def ready(self) -> bool:
        return self.state == "device"

    @property
    def wireless(self) -> bool:
        return ":" in self.serial or "._adb" in self.serial

    @property
    def label(self) -> str:
        name = self.model.replace("_", " ") or self.serial
        how = "Wi-Fi" if self.wireless else "USB"
        if self.serial.startswith("emulator-"):
            how = "emulator"
        text = f"{name} ({how})"
        hints = {"unauthorized": "accept the prompt on the phone", "offline": "offline"}
        return text if self.ready else f"{text}: {hints.get(self.state, self.state)}"


def find_adb() -> str | None:
    exe = "adb.exe" if os.name == "nt" else "adb"
    candidates = [os.environ.get("ADB"), str(HOME / "platform-tools" / exe), shutil.which("adb")]
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(var):
            candidates.append(str(Path(os.environ[var]) / "platform-tools" / exe))
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(str(Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk/platform-tools" / exe))
    candidates += [str(Path.home() / "Library/Android/sdk/platform-tools" / exe),
                   str(Path.home() / "Android/Sdk/platform-tools" / exe)]
    return next((c for c in candidates if c and Path(c).is_file()), None)


def valid_host_port(address: str) -> bool:
    m = _HOST_PORT.match(address)
    return bool(m and 0 < int(m.group(2)) < 65536)


def parse_devices(text: str) -> list[Device]:
    devices = []
    for line in text.splitlines():
        m = re.match(r"^(\S+)\s+(device|unauthorized|offline|recovery|sideload|authorizing|"
                     r"connecting|no permissions|bootloader)\b(.*)$", line)
        if m:
            model = re.search(r"model:(\S+)", m.group(3))
            devices.append(Device(m.group(1), m.group(2), model.group(1) if model else ""))
    return devices


def parse_mdns(text: str) -> list[tuple[str, str, str]]:
    """(name, kind, address) where kind is 'pairing' or 'connect'."""
    found = []
    for line in text.splitlines():
        m = re.match(r"^(\S+)\s+_adb(-tls-pairing|-tls-connect)?\._tcp\.?\s+(\S+:\d+)", line)
        if m:
            row = (m.group(1), "pairing" if m.group(2) == "-tls-pairing" else "connect", m.group(3))
            if row not in found:
                found.append(row)
    return found


class Adb:
    def __init__(self, path: str | None = None):
        self.path = path or find_adb()
        if not self.path:
            raise AdbError("adb was not found. Install Android platform-tools, or set the ADB "
                           "environment variable to the full path of adb.")

    def run(self, *args: str, timeout: float = 30, serial: str | None = None) -> Result:
        cmd = [self.path, *(["-s", serial] if serial else []), *args]
        try:
            p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout, creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired:
            return Result(False, f"Timed out after {timeout:g} seconds")
        except OSError as e:
            return Result(False, f"Could not run adb: {e}")
        return Result(p.returncode == 0, p.stdout.decode("utf-8", "replace").replace("\r\n", "\n"))

    def devices(self) -> list[Device]:
        r = self.run("devices", "-l", timeout=20)
        if not r.ok:
            raise AdbError(r.output.strip())
        return parse_devices(r.output)

    # adb exits 0 even when connect/pair fails, so the text decides.
    def connect(self, address: str) -> Result:
        if not valid_host_port(address):
            return Result(False, "Enter the address as IP:port, for example 192.168.1.20:5555")
        r = self.run("connect", address, timeout=20)
        return Result(r.ok and "connected to" in r.output and "cannot" not in r.output, r.output.strip())

    def pair(self, address: str, code: str) -> Result:
        if not valid_host_port(address):
            return Result(False, "Enter the pairing address as IP:port, as shown on the phone")
        if not re.fullmatch(r"\d{6}", code):
            return Result(False, "The pairing code is the 6 digits shown on the phone")
        r = self.run("pair", address, code, timeout=30)
        return Result(r.ok and "Successfully paired" in r.output, r.output.strip())

    def disconnect(self, serial: str) -> Result:
        return self.run("disconnect", serial)

    def discover(self) -> list[tuple[str, str, str]]:
        return parse_mdns(self.run("mdns", "services", timeout=10).output)

    def switch_to_wifi(self, serial: str) -> Result:
        """Move a USB-connected phone to Wi-Fi (until it restarts)."""
        r = self.run("shell", "ip -f inet addr show wlan0", serial=serial)
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", r.output)
        if not m:
            return Result(False, "The phone does not seem to be on Wi-Fi (no wlan0 address).")
        r = self.run("tcpip", "5555", serial=serial)
        if not r.ok:
            return r
        self.run("wait-for-device", serial=serial, timeout=15)
        return self.connect(f"{m.group(1)}:5555")


class Phone:
    """An Adb bound to one device."""

    def __init__(self, adb: Adb, serial: str):
        self.adb, self.serial = adb, serial

    def shell(self, command: str, timeout: float = 30) -> Result:
        return self.adb.run("shell", command, serial=self.serial, timeout=timeout)

    def read_bytes(self, command: str, timeout: float = 60) -> bytes:
        """Raw output of a shell command; empty if it failed."""
        try:
            return subprocess.run([self.adb.path, "-s", self.serial, "exec-out", command], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
                                  creationflags=_NO_WINDOW).stdout
        except (subprocess.TimeoutExpired, OSError):
            return b""

    def run(self, *args: str, timeout: float = 30) -> Result:
        return self.adb.run(*args, serial=self.serial, timeout=timeout)
