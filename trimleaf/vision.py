"""Runs small neural networks on this computer: fetching the model files, and the picture handling around them."""
from __future__ import annotations

import contextlib
import hashlib
import os
import threading
import urllib.request
from typing import Callable

import numpy as np
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QImage

from .paths import HOME

FOLDER = HOME / "models"
THREADS = max(2, min(14, (os.cpu_count() or 4) - 2))
# Measured: this one is fastest spread over the cores, the others as many single passes side by side.
_WIDE = {"yunet.onnx": threading.Semaphore(2)}
_sessions: dict = {}
_lock = threading.Lock()


def installed(models: dict) -> bool:
    return all((FOLDER / name).is_file() for name in models)


def download(models: dict[str, tuple[str, str]], progress: Callable[[int], None] = lambda done: None) -> None:
    """Fetch {file: (address, sha256)}. Only a file with the expected fingerprint is kept."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    done = 0
    for name, (address, wanted) in models.items():
        if (FOLDER / name).is_file():
            continue
        temporary, seen, size = FOLDER / (name + ".part"), hashlib.sha256(), 0
        try:
            with urllib.request.urlopen(address, timeout=60) as r, open(temporary, "wb") as f:
                while part := r.read(1 << 18):
                    f.write(part)
                    seen.update(part)
                    size += len(part)
                    done += len(part)
                    progress(done)
                    if size > 200_000_000:
                        raise RuntimeError("The download is larger than expected.")
            if seen.hexdigest() != wanted:
                raise RuntimeError("The download was damaged or changed. Nothing was saved; please try again.")
            temporary.replace(FOLDER / name)
        finally:
            temporary.unlink(missing_ok=True)


def run(name: str, data: np.ndarray, outputs: list[str] | None = None) -> list[np.ndarray]:
    """One pass through a model. Safe from several threads at once."""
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
                options.intra_op_num_threads = min(8, THREADS) if name in _WIDE else 1
                options.inter_op_num_threads = 1
                options.add_session_config_entry("session.intra_op.allow_spinning", "0")
                options.log_severity_level = 3
                session = _sessions[path] = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    with _WIDE.get(name) or contextlib.nullcontext():
        return session.run(outputs, {session.get_inputs()[0].name: data})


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
