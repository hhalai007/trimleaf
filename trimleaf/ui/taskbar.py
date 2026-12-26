"""Shows our own icon in the Windows taskbar when started with Python.

Python from the Microsoft Store has its own identity, and Windows then shows its icon whatever the program asks for. A
window can still say who it belongs to, and which icon and command stand for it.
"""
from __future__ import annotations

import ctypes
import sys
import uuid
from pathlib import Path

from ..paths import ASSETS, PACKAGE

NAME = "Trimleaf.Trimleaf"


class _Key(ctypes.Structure):
    _fields_ = [("group", ctypes.c_byte * 16), ("number", ctypes.c_uint32)]


class _Value(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_uint16), ("empty", ctypes.c_uint16 * 3), ("text", ctypes.c_wchar_p), ("more", ctypes.c_void_p)]


def _guid(text: str):
    return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def claim_process() -> None:
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(NAME)


def claim_window(handle: int) -> bool:
    """Best before the window is shown. False when Windows does not take it, which only costs the icon."""
    if sys.platform != "win32" or getattr(sys, "frozen", False):  # the packaged program has the right icon anyway
        return False
    python = Path(sys.executable).with_name("pythonw.exe")
    script = PACKAGE.parent / "packaging/launch.py"
    start = f'"{script}"' if script.is_file() else "-m trimleaf"  # Windows refuses more than about 250 letters
    values = {5: NAME, 2: f'"{python if python.exists() else sys.executable}" {start}',  # used when it is pinned
              4: "Trimleaf", 3: f"{ASSETS / 'trimleaf.ico'},0"}
    store = ctypes.c_void_p()
    find = ctypes.windll.shell32.SHGetPropertyStoreForWindow
    find.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    if find(handle, _guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), ctypes.byref(store)) or not store:
        return False
    methods = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    write = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_Key), ctypes.POINTER(_Value))(methods[6])
    group, ok = _guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), True
    for number, text in values.items():
        ok &= write(store, ctypes.byref(_Key(group, number)), ctypes.byref(_Value(31, (0, 0, 0), text))) == 0  # 31: text
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(methods[2])(store)
    return ok
