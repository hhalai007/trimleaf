"""Talks to the helper (helper/*.java) running on the phone.

Shrinking and measuring photos on the phone means only about 10 KB per photo crosses the cable or
Wi-Fi, instead of the whole file. Nothing is installed: one small file sits in the phone's temporary
folder, and the helper ends when the connection closes.
"""
from __future__ import annotations

import hashlib
import os
import socket
import threading
from pathlib import Path
from typing import Callable, Iterator, NamedTuple

from .adb import Phone

DEX = Path(__file__).with_name("looker.dex")
CROP = 192  # pixels: one cut-out face


class Look(NamedTuple):
    h1: int             # two 64-bit fingerprints
    h2: int
    sharp: float
    light: float
    contrast: float
    paper: float = 0    # share of the picture that looks like white paper
    text: float = 0     # share that looks like print on paper
    flat: float = 0     # share of perfectly even areas: drawn, not photographed
    colour: float = 0
    camera: int = 0     # 1 = the file names the camera that took it
    width: int = 0
    height: int = 0


class HelperError(RuntimeError):
    stuck = False  # True: it still runs, but one file is taking forever


def _open(serial: str, command: str) -> socket.socket:
    """A raw two-way stream to a command. `adb shell` on Windows would alter binary data."""
    s = socket.create_connection(("127.0.0.1", int(os.environ.get("ANDROID_ADB_SERVER_PORT", 5037))), 10)
    try:
        for message in (f"host:transport:{serial}", f"exec:{command}"):
            raw = message.encode()
            s.sendall(b"%04x" % len(raw) + raw)
            answer = b""
            while len(answer) < 4 and (part := s.recv(4 - len(answer))):
                answer += part
            if answer != b"OKAY":
                raise HelperError(f"adb refused: {s.recv(200).decode('utf-8', 'replace')}")
    except BaseException:
        s.close()
        raise
    return s


_push_lock = threading.Lock()


def _put(phone: Phone) -> str:
    """Make sure the helper is on the phone, and say where."""
    data = DEX.read_bytes()
    target = f"/data/local/tmp/ao-looker-{hashlib.sha256(data).hexdigest()[:10]}.dex"
    with _push_lock:
        if phone.shell(f"stat -c %s {target} 2>/dev/null", 15).output.strip() != str(len(data)):
            phone.shell("rm -f /data/local/tmp/ao-looker-*.dex", 15)
            r = phone.run("push", str(DEX), target, timeout=30)
            if not r.ok:
                raise HelperError(r.output.strip())
    return target


class Senses:
    """Live sensor readings. `lines` blocks, so give it a thread; `close` from elsewhere ends it."""

    def __init__(self, phone: Phone, handles: list[str], every: int = 200):
        wanted = " ".join(f"{int(h, 16):x}" for h in handles)
        try:
            self.socket = _open(phone.serial, f"CLASSPATH={_put(phone)} app_process / Senses {int(every)} {wanted} 2>/dev/null")
        except OSError as e:
            raise HelperError(str(e)) from e
        self.socket.settimeout(12)  # it writes all the time, so silence means trouble
        self.closed = False

    def lines(self) -> Iterator[dict[int, list[float]]]:
        rest = b""
        try:
            while part := self.socket.recv(1 << 16):
                *whole, rest = (rest + part).split(b"\n")
                if whole:  # when we fall behind, only the newest counts
                    yield {int(h, 16): [float(x) for x in v.split(",")] for h, _, v in
                           (one.partition(":") for one in whole[-1].decode("ascii").split(";") if one)}
        except (OSError, ValueError) as e:
            if not self.closed:
                raise HelperError("The live readings stopped.") from e
        if not self.closed:
            raise HelperError("This phone does not allow live readings.")

    def close(self) -> None:
        self.closed = True
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()


class Looker:
    """One running helper. Not shared between threads."""

    def __init__(self, phone: Phone, thumb: int = 256):
        target = _put(phone)
        try:
            self.socket = _open(phone.serial, f"CLASSPATH={target} app_process / Looker {thumb} 2>/dev/null")
        except OSError as e:
            raise HelperError(str(e)) from e
        self.file = self.socket.makefile("rb", 1 << 16)

    def close(self) -> None:
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.file.close()
        self.socket.close()

    def run(self, items: list, stopped: Callable[[], bool] = lambda: False,
            patience: float = 25, kinds: dict | None = None) -> Iterator[tuple[object, bytes, Look | None]]:
        """Answers arrive in any order; (item, b"", None) means unreadable.

        Raises HelperError if the connection breaks. A file that hangs its decoder is given up on
        after `patience` seconds without any answer. `kinds` asks for something else than a preview.
        """
        waiting = {}
        for n, i in enumerate(items):
            if "\n" in i.path or "\t" in i.path:
                yield i, b"", None
            else:
                waiting[n] = i
        lines = [f"{n}\t{kinds[i] if kinds else 'v' if i.video else 'i'}\t{i.path}\n" for n, i in waiting.items()]
        self.socket.settimeout(patience)

        def send():
            try:
                for k in range(0, len(lines), 50):
                    self.socket.sendall("".join(lines[k:k + 50]).encode())
            except OSError:
                pass  # the reader notices
        writer = threading.Thread(target=send, daemon=True)
        writer.start()
        while waiting and not stopped():
            try:
                head = self.file.readline().split()
                size = int(head[1])
                body = self.file.read(size)
                if len(head) != 14 or len(body) != size:
                    raise ValueError
                item = waiting.pop(int(head[0]))
            except TimeoutError as e:
                error = HelperError("The phone took too long over one file.")
                error.stuck = True
                raise error from e
            except (OSError, ValueError, IndexError, KeyError) as e:
                raise HelperError("The connection to the phone broke.") from e
            yield item, body, Look(int(head[2]), int(head[3]), *map(float, head[4:11]),
                                   *map(int, head[11:])) if size else None
