"""Takes pictures out of a video file, quickly and in order.

Uses the FFmpeg libraries that come with Qt (LGPL), so nothing has to be added to the app. Qt's own player cannot be used
for this: it plays, and skips pictures when it is late. The places inside FFmpeg's structures used below are fixed within
one major version, so the versions are checked first and anything else is refused.
"""
from __future__ import annotations

import ctypes as c
import os
import sys
from ctypes import POINTER, byref, c_char_p, c_int, c_int32, c_int64, c_void_p
from pathlib import Path
from typing import Callable, Iterator, NamedTuple

import numpy as np

VERSIONS = {"avutil": 59, "swresample": 5, "avcodec": 61, "avformat": 61, "swscale": 8}  # FFmpeg 7; in loading order
_VIDEO, _RGB, _GRAY, _BILINEAR, _AREA = 0, 2, 8, 2, 0x20
_BACK = 1                   # look for a place to start before, not after, the wanted time
_NOTHING = -(2 ** 63)
_AGAIN = -11 if sys.platform != "darwin" else -35
_TURN = 5                   # the note in a file that says how the phone was held
LONGEST = 1920              # pixels; larger pictures are made smaller while they are taken out
_libs: dict | None = None


class FilmError(RuntimeError):
    pass


class Shot(NamedTuple):
    ms: int
    small: np.ndarray                       # 32 × 18 greys, to see whether anything changed
    picture: Callable[[], np.ndarray]       # height × width × red, green, blue. Only until the next shot is asked for.


def _open(path: str) -> c.CDLL:
    if sys.platform != "linux":
        return c.CDLL(path)
    # Python asks for every function at once. Some, for encrypted streams, are only there when Qt itself loads the library.
    dlopen = c.CDLL(None).dlopen
    dlopen.restype, dlopen.argtypes = c_void_p, [c_char_p, c_int]
    handle = dlopen(os.fsencode(path), os.RTLD_LAZY)
    if not handle:
        raise OSError(path)
    return c.CDLL(path, handle=handle)


def _load() -> dict:
    global _libs
    if _libs is None:
        import PyQt6
        root = Path(PyQt6.__file__).parent / "Qt6"
        names = {"win32": "bin/{}-{}.dll", "darwin": "lib/lib{}.{}.dylib"}.get(sys.platform, "lib/lib{}.so.{}")
        try:
            libs = {n: _open(str(root / names.format(n, v))) for n, v in VERSIONS.items()}
        except OSError as e:
            raise FilmError("This version of Qt cannot be used to look into videos. PyQt6 6.8 to 6.11 is needed.") from e
        for n, v in VERSIONS.items():
            if getattr(libs[n], n + "_version")() >> 16 != v:
                raise FilmError("Unexpected version of the video libraries.")
        p, i, q = c_void_p, c_int, c_int64
        for lib, name, result, *arguments in (
                ("avutil", "av_frame_alloc", p), ("avutil", "av_frame_free", None, p), ("avutil", "av_frame_unref", None, p),
                ("avutil", "av_strerror", i, i, c_char_p, c.c_size_t), ("avutil", "av_opt_set", i, p, c_char_p, c_char_p, i),
                ("avutil", "av_display_rotation_get", c.c_double, p), ("avutil", "av_log_set_level", None, i),
                ("avutil", "av_dict_set", i, p, c_char_p, c_char_p, i), ("avutil", "av_dict_free", None, p),
                ("avcodec", "av_packet_alloc", p), ("avcodec", "av_packet_free", None, p), ("avcodec", "av_packet_unref", None, p),
                ("avcodec", "avcodec_alloc_context3", p, p), ("avcodec", "avcodec_free_context", None, p),
                ("avcodec", "avcodec_parameters_to_context", i, p, p), ("avcodec", "avcodec_open2", i, p, p, p),
                ("avcodec", "avcodec_send_packet", i, p, p), ("avcodec", "avcodec_receive_frame", i, p, p),
                ("avcodec", "avcodec_flush_buffers", None, p), ("avcodec", "av_packet_side_data_get", p, p, i, i),
                ("avformat", "avformat_open_input", i, p, c_char_p, p, p), ("avformat", "avformat_close_input", None, p),
                ("avformat", "avformat_find_stream_info", i, p, p), ("avformat", "av_find_best_stream", i, p, i, i, i, p, i),
                ("avformat", "av_read_frame", i, p, p), ("avformat", "av_seek_frame", i, p, i, q, i),
                ("swscale", "sws_getCachedContext", p, p, i, i, i, i, i, i, i, p, p, p),
                ("swscale", "sws_freeContext", None, p), ("swscale", "sws_scale", i, p, p, p, i, i, p, p)):
            f = getattr(libs[lib], name)
            f.restype, f.argtypes = result, arguments
        libs["avutil"].av_log_set_level(8)  # only what is fatal
        _libs = libs
    return _libs


def _at(address: int, offset: int, kind):
    return kind.from_address(address + offset).value


class Film:
    """One opened video. Used by one thread at a time; close it, or use `with`."""

    def __init__(self, source: str, threads: int = 0):
        self.lib = _load()
        self.box, self.codec, self.scaler, self.tiny = c_void_p(), c_void_p(), c_void_p(), c_void_p()
        self.packet = c_void_p(self.lib["avcodec"].av_packet_alloc())
        self.frame = c_void_p(self.lib["avutil"].av_frame_alloc())
        try:
            self._open(source, threads)
        except BaseException:
            self.close()
            raise

    def _open(self, source, threads):
        av, codec = self.lib["avformat"], self.lib["avcodec"]
        options = c_void_p()
        if source.startswith("http"):
            self.lib["avutil"].av_dict_set(byref(options), b"rw_timeout", b"30000000", 0)
        got = av.avformat_open_input(byref(self.box), source.encode(), None, byref(options))
        self.lib["avutil"].av_dict_free(byref(options))
        self._check(got, "This video could not be opened")
        self._check(av.avformat_find_stream_info(self.box, None), "This video could not be read")
        decoder = c_void_p()
        self.index = av.av_find_best_stream(self.box, _VIDEO, -1, -1, byref(decoder), 0)
        self._check(self.index, "There is no video in this file")
        box = self.box.value
        stream = _at(_at(box, 48, c_void_p), 8 * self.index, c_void_p)
        about = _at(stream, 16, c_void_p)
        over, under = _at(stream, 32, c_int), _at(stream, 36, c_int)
        self.unit = 1000 * over / under     # milliseconds in one tick
        first = _at(stream, 40, c_int64)
        self.first = 0 if first == _NOTHING else first
        length = _at(stream, 48, c_int64)
        whole = _at(box, 104, c_int64)
        self.duration = int(length * self.unit) if length > 0 else max(0, whole // 1000) if whole != _NOTHING else 0
        note = codec.av_packet_side_data_get(_at(about, 32, c_void_p), _at(about, 40, c_int), _TURN)
        angle = self.lib["avutil"].av_display_rotation_get(_at(note, 0, c_void_p)) if note else 0
        self.turn = round(angle / 90) % 4 if angle == angle else 0  # quarter turns to the left
        self.codec = c_void_p(codec.avcodec_alloc_context3(decoder))
        self._check(codec.avcodec_parameters_to_context(self.codec, about), "This video could not be read")
        self.lib["avutil"].av_opt_set(self.codec, b"threads", str(threads).encode(), 0)
        self._check(codec.avcodec_open2(self.codec, decoder, None), "This kind of video cannot be read")

    def _check(self, code: int, text: str):
        if code < 0:
            why = c.create_string_buffer(200)
            self.lib["avutil"].av_strerror(code, why, 200)
            raise FilmError(f"{text} ({why.value.decode(errors='replace')}).")

    def close(self):
        lib = self.lib
        for scaler in (self.scaler, self.tiny):
            lib["swscale"].sws_freeContext(scaler)
        lib["avutil"].av_frame_free(byref(self.frame))
        lib["avcodec"].av_packet_free(byref(self.packet))
        lib["avcodec"].avcodec_free_context(byref(self.codec))
        lib["avformat"].avformat_close_input(byref(self.box))
        self.scaler = self.tiny = c_void_p()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # --- pictures ---
    def _next(self) -> int | None:
        """Decode the next picture and return its time, or None at the end."""
        codec = self.lib["avcodec"]
        while True:
            got = codec.avcodec_receive_frame(self.codec, self.frame)
            if got == 0:
                stamp = _at(self.frame.value, 136, c_int64)
                if stamp == _NOTHING:
                    stamp = _at(self.frame.value, 144, c_int64)
                if stamp == _NOTHING:
                    continue
                return max(0, round((stamp - self.first) * self.unit))
            if got != _AGAIN:
                return None
            while True:
                if self.lib["avformat"].av_read_frame(self.box, self.packet) < 0:
                    codec.avcodec_send_packet(self.codec, None)  # hand over what is still inside
                    break
                ours = _at(self.packet.value, 36, c_int) == self.index
                if ours:
                    codec.avcodec_send_packet(self.codec, self.packet)  # damaged pieces are skipped
                codec.av_packet_unref(self.packet)
                if ours:
                    break

    def seek(self, ms: float) -> None:
        """To the last place at or before this time where decoding can begin."""
        self.lib["avformat"].av_seek_frame(self.box, self.index, int(ms / self.unit) + self.first, _BACK)
        self.lib["avcodec"].avcodec_flush_buffers(self.codec)

    def _scale(self, tool: str, width: int, height: int, kind: int, how: int) -> np.ndarray:
        f, sws = self.frame.value, self.lib["swscale"]
        w, h, form = (_at(f, o, c_int) for o in (104, 108, 116))
        context = c_void_p(sws.sws_getCachedContext(getattr(self, tool), w, h, form, width, height, kind, how, None, None, None))
        setattr(self, tool, context)
        if not context:
            raise FilmError("The pictures of this video have an unknown format.")
        depth = 3 if kind == _RGB else 1
        row = (width * depth + 63) // 64 * 64
        out = np.empty((height, row), np.uint8)
        planes, rows = (c_void_p * 4)(out.ctypes.data), (c_int * 4)(row)
        sws.sws_scale(context, f, f + 64, 0, h, planes, rows)
        out = out[:, :width * depth]
        return out.reshape(height, width, depth) if depth == 3 else out

    def _picture(self) -> np.ndarray:
        w, h = (_at(self.frame.value, o, c_int) for o in (104, 108))
        shrink = min(1, LONGEST / max(w, h, 1))
        out = self._scale("scaler", max(2, round(w * shrink)), max(2, round(h * shrink)), _RGB, _BILINEAR)
        return np.ascontiguousarray(np.rot90(out, self.turn) if self.turn else out)

    def shots(self, every: float, start: float = 0, skip: bool = False) -> Iterator[Shot]:
        """A picture about every so many milliseconds, from `start` on. With `skip`, jumps ahead instead of reading all."""
        if start:
            self.seek(start)
        due, last, jumped, vain = float(start), None, False, 0
        while (ms := self._next()) is not None:
            if jumped:  # landing where we already were means places to begin are far apart: then reading on is faster
                vain, jumped = vain + 1 if ms <= last else 0, False
            if last is not None and ms <= last or ms < start:
                continue
            # When jumping, the place where decoding begins is good enough, unless it is far from the wanted time.
            if ms < due - (every / 2 if skip else 1):
                continue
            last = ms
            yield Shot(ms, self._scale("tiny", 32, 18, _GRAY, _AREA), self._picture)
            due = max(due + every, ms + every / 2)
            if skip and vain < 2:
                self.seek(due)
                jumped = True


def picture_at(source: str, ms: float) -> np.ndarray | None:
    """The picture nearest to a time."""
    with Film(source, 2) as film:
        film.seek(ms)
        shot = None
        while (at := film._next()) is not None:
            if at >= ms - 20:
                shot = film._picture()
                break
        return shot
