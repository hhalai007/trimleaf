"""Runs small neural networks on this computer: fetching the model files, and the picture handling around them."""
from __future__ import annotations

import contextlib
import hashlib
import os
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import numpy as np
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QImage

from .paths import HOME

FOLDER = HOME / "models"
OWN = "https://github.com/hhalai007/trimleaf/releases/download/models-1/"
CORES = os.cpu_count() or 4
SPEEDS = {"quiet": max(1, CORES // 4), "normal": max(1, min(8, CORES // 2)), "fast": max(2, min(14, CORES - 2))}
speed = "normal"    # how much of the processor learning may use; can change while it runs
# Measured: this one is fastest spread over the cores, the others as many single passes side by side.
_WIDE = {"yunet.onnx": threading.Semaphore(2)}
_sessions: dict = {}
_lock = threading.Lock()


def workers() -> int:
    return SPEEDS.get(speed, SPEEDS["normal"])


def _step_back() -> None:
    """Everything else on this computer goes first."""
    if sys.platform == "win32":
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentThread.restype = ctypes.c_void_p
        k.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        k.SetThreadPriority(k.GetCurrentThread(), -2)


def pool() -> ThreadPoolExecutor:
    """Threads for learning."""
    return ThreadPoolExecutor(workers(), initializer=_step_back)


def installed(models: dict) -> bool:
    return all((FOLDER / name).is_file() for name in models)


def remove(models: dict) -> None:
    release(*models)
    for name in models:
        (FOLDER / name).unlink(missing_ok=True)


def download(models: dict[str, tuple[str, str]], progress: Callable[[int], None] = lambda done: None) -> None:
    """Fetch {file: (address, sha256)}. Only a file with the expected fingerprint is kept.

    Our own copy is tried first, then the maker's address. A download that broke off goes on where it stopped.
    """
    FOLDER.mkdir(parents=True, exist_ok=True)
    done = 0
    for name, (address, wanted) in models.items():
        if (FOLDER / name).is_file():
            continue
        try:
            done += _fetch(OWN + name, name, wanted, lambda size, before=done: progress(before + size))
        except (OSError, RuntimeError):  # also when our copy is not there
            done += _fetch(address, name, wanted, lambda size, before=done: progress(before + size))


def _fetch(address: str, name: str, wanted: str, progress: Callable[[int], None]) -> int:
    part = FOLDER / (name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    ask = urllib.request.Request(address, headers={"Range": f"bytes={have}-"} if have else {})
    try:
        answer = urllib.request.urlopen(ask, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code != 416:  # nothing left to fetch: check what is here
            raise
        answer = None
    if answer:
        with answer as r, open(part, "ab" if r.status == 206 else "wb") as f:
            size, expected = f.tell(), f.tell() + int(r.headers.get("Content-Length") or 0)
            while block := r.read(1 << 18):
                f.write(block)
                size += len(block)
                progress(size)
                if size > 200_000_000:
                    break
        if size > 200_000_000:
            part.unlink()
            raise RuntimeError("The download is larger than expected.")
        if size < expected:
            raise OSError("The download broke off. Try again: it goes on where it stopped.")
    with open(part, "rb") as f:
        good = hashlib.file_digest(f, "sha256").hexdigest() == wanted
    if not good:
        part.unlink()
        raise RuntimeError("The download was damaged or changed. Nothing was saved; please try again.")
    size = part.stat().st_size
    part.replace(FOLDER / name)
    return size


def run(name: str, data: np.ndarray | dict[str, np.ndarray], outputs: list[str] | None = None) -> list[np.ndarray]:
    """One pass through a model. Safe from several threads at once. `data` by name when there is more than one input."""
    path = FOLDER / name
    session = _sessions.get(path)
    if session is None:
        with _lock:
            session = _sessions.get(path)
            if session is None:
                try:
                    import onnxruntime
                except ImportError as e:
                    raise RuntimeError("This needs ONNX Runtime: pip install onnxruntime") from e
                options = onnxruntime.SessionOptions()
                options.intra_op_num_threads = min(8, workers()) if name in _WIDE else 1
                options.inter_op_num_threads = 1
                options.add_session_config_entry("session.intra_op.allow_spinning", "0")
                options.log_severity_level = 3
                session = _sessions[path] = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    with _WIDE.get(name) or contextlib.nullcontext():
        return session.run(outputs, data if isinstance(data, dict) else {session.get_inputs()[0].name: data})


def release(*names: str) -> None:
    """Give back the memory of models that are not needed for now."""
    for name in names:
        _sessions.pop(FOLDER / name, None)


def picture(raw: bytes) -> QImage | None:
    image = QImage.fromData(raw)
    return None if image.isNull() else image.convertToFormat(QImage.Format.Format_RGB888)


def pixels(image: QImage) -> np.ndarray:
    """height × width × red, green, blue."""
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    # A copy: the picture's own memory is gone as soon as `image` is.
    raw = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
    return raw.reshape(image.height(), image.bytesPerLine())[:, :image.width() * 3].reshape(image.height(), image.width(), 3)


def part(image: QImage, x: int, y: int, w: int, h: int, width: int, height: int) -> np.ndarray:
    """A piece of the picture, scaled. Outside the picture is black."""
    return pixels(image.copy(QRect(x, y, w, h)).scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                                                       Qt.TransformationMode.SmoothTransformation))
