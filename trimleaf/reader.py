"""Reads the text in photos and screenshots, so that they can be found by their words. Everything runs on this computer.

PP-OCRv6 (Apache 2.0) finds the lines first, at any angle, then reads each one. Lines it is unsure about are also shown to
PP-OCRv5's reader of Arabic letters, for Urdu. Codes, passwords, card and identity numbers are taken
out before anything is saved.
"""
from __future__ import annotations

import math
import re
from typing import Callable, NamedTuple

import numpy as np
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QImage, QPainter, QTransform

from . import vision
from .media import Item, Library
from .onphone import HelperError, Looker
from .paths import ASSETS

_HUB = "https://huggingface.co/PaddlePaddle/"
MODELS = {  # file: (address, sha256)
    "read-find-6.onnx": (_HUB + "PP-OCRv6_small_det_onnx/resolve/28fe5895c24fd108c19eb3e8479f4ab385fbfc62/inference.onnx",
                         "d73e0058b7a8086bbd57f3d10b8bcd4ff95363f67e06e2762b5e814fe9c9410e"),
    "read-text-6.onnx": (_HUB + "PP-OCRv6_small_rec_onnx/resolve/b8f84f0b80c529de40b4fbb3544b84fa7233a513/inference.onnx",
                         "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634"),
    "read-urdu.onnx": (_HUB + "arabic_PP-OCRv5_mobile_rec_onnx/resolve/14aaedcd75825982689ecf5cd64ab33ee083215a/inference.onnx",
                       "799113ebf267fbe742deb99eb36e8d42c9ddc5291ceacf92add41b4d52a59110")}
SIZE, SHOT = 1600, 2400     # pixels: photos and screenshots are read in this size; what is long and narrow stays larger
# The longer side when looking for lines, first and then properly. More finds less: this model misses faint letters then.
QUICK, LONG = 640, 1280
MOST = 160                  # lines in one picture
SURE = (.2, .45, 1.4)       # a pixel, a whole patch, and how much larger the box is: as the makers advise
LATIN, ARABIC = "letters.txt", "letters-urdu.txt"
_LONE = re.compile("[\u3040-\u30ff\u3400-\u9fff]")
_ARABIC = re.compile("[\u0600-\u06ff]")
_letters: dict[str, list[str]] = {}


class Line(NamedTuple):
    text: str
    place: tuple[int, ...]  # its four corners, x and y in 1/10000 of the picture, from where the text begins


def installed() -> bool:
    return vision.installed(MODELS)


def read(image: QImage, long: int = LONG) -> list[Line]:
    """Every line of text, at any angle, roughly from top to bottom."""
    wide, high = image.width(), image.height()
    if min(wide, high) < 24:
        return []
    # Very tall or wide pictures are read in pieces, because small letters would vanish.
    piece, out = max(24, int(min(wide, high) * 2.4)), []
    for start in range(0, max(wide, high), piece):
        x, y, w, h = (0, start, wide, min(piece, high - start)) if high >= wide else (start, 0, min(piece, wide - start), high)
        if min(w, h) < 24:
            break
        part = image if (w, h) == (wide, high) else image.copy(x, y, w, h)
        if long > QUICK and not find(part, QUICK):  # most photos hold no text: a small look tells
            continue
        for box in find(part, long)[:MOST]:
            text, corners = line(part, box)
            text = " ".join(text.split())
            if text and not (len(text) == 1 and _LONE.match(text)):  # a single Chinese letter is mostly a drawing or a stain
                out.append(Line(text, tuple(
                    int(min(max(v, 0), 1) * 10000) for px, py in corners for v in ((px + x) / wide, (py + y) / high))))
    return in_order(out)


def in_order(lines: list[Line]) -> list[Line]:
    """As one would read them: what stands side by side is one row."""
    rows: list[list] = []
    for n in sorted(lines, key=lambda n: sum(n.place[1::2])):
        ys = n.place[1::2]
        middle = sum(ys) / 4
        if rows and rows[-1][0] <= middle <= rows[-1][1]:
            rows[-1][2].append(n)
        else:
            quarter = (max(ys) - min(ys)) / 4
            rows.append([min(ys) + quarter, max(ys) - quarter, [n]])
    return [n for row in rows for n in sorted(row[2], key=lambda n: min(n.place[::2]))]


def find(image: QImage, long: int) -> list[np.ndarray]:
    """Where lines of text are: four corners each, the long side first."""
    wide, high = image.width(), image.height()
    scale = min(1.0, long / max(wide, high))
    w, h = max(32, round(wide * scale / 32) * 32), max(32, round(high * scale / 32) * 32)
    x = vision.part(image, 0, 0, wide, high, w, h)[:, :, ::-1] / np.float32(255)  # blue first, as this model was taught
    x = (x - np.array([.485, .456, .406], np.float32)) / np.array([.229, .224, .225], np.float32)
    sure = vision.run("read-find-6.onnx", x.transpose(2, 0, 1)[None].astype(np.float32), ["fetch_name_0"])[0].reshape(h, w)
    return [box * (wide / w, high / h) for box in spots(sure)]


def spots(sure: np.ndarray) -> list[np.ndarray]:
    """Patches that are surely text, as the smallest turned rectangles around them, a little larger than the patch."""
    on = np.zeros((sure.shape[0], sure.shape[1] + 2), np.int8)
    on[:, 1:-1] = sure > SURE[0]
    row, edge = np.nonzero(np.diff(on, axis=1))
    rows, starts, ends = row[::2].tolist(), edge[::2].tolist(), edge[1::2].tolist()
    sums = np.concatenate((np.zeros((len(sure), 1)), np.cumsum(sure, axis=1, dtype=np.float64)), axis=1)
    parent = list(range(len(rows)))

    def root(n):
        while parent[n] != n:
            parent[n] = n = parent[parent[n]]
        return n
    above, now = [], []
    for n, y in enumerate(rows):  # joins the runs of touching pixels, row by row
        if n and y != rows[n - 1]:
            above, now = (now if y == rows[n - 1] + 1 else []), []
        for a in above:
            if starts[a] < ends[n] and starts[n] < ends[a]:
                parent[root(a)] = root(n)
        now.append(n)
    found: dict[int, list[int]] = {}
    for n in range(len(rows)):
        found.setdefault(root(n), []).append(n)
    out = []
    for runs in found.values():
        size = sum(ends[n] - starts[n] for n in runs)
        if size >= 10 and sum(sums[rows[n], ends[n]] - sums[rows[n], starts[n]] for n in runs) / size >= SURE[1]:
            out.append(around(np.array([(x, y) for n in runs for x in (starts[n], ends[n]) for y in (rows[n], rows[n] + 1)], np.float64)))
    return out


def around(points: np.ndarray) -> np.ndarray:
    def fits(angles):
        turn = np.radians(angles)
        a, b = points @ np.array([np.cos(turn), np.sin(turn)]), points @ np.array([-np.sin(turn), np.cos(turn)])
        return a.min(0), a.max(0), b.min(0), b.max(0)
    angles = np.arange(0, 90, 2.0)
    for step in (.4, .1):
        a0, a1, b0, b1 = fits(angles)
        best = angles[((a1 - a0) * (b1 - b0)).argmin()]
        angles = best + step * np.arange(-5, 6)
    a0, a1, b0, b1 = fits(angles)
    n = ((a1 - a0) * (b1 - b0)).argmin()
    a0, a1, b0, b1, turn = a0[n], a1[n], b0[n], b1[n], math.radians(angles[n])
    grow = (a1 - a0) * (b1 - b0) * SURE[2] / (2 * (a1 - a0 + b1 - b0))
    a0, a1, b0, b1 = a0 - grow, a1 + grow, b0 - grow, b1 + grow
    box = np.array([(a0, b0), (a1, b0), (a1, b1), (a0, b1)]) @ np.array([[math.cos(turn), math.sin(turn)], [-math.sin(turn), math.cos(turn)]])
    return np.roll(box, -int(box.sum(1).argmin()), 0)  # from the corner nearest to the top left, clockwise


def cut(image: QImage, box: np.ndarray, w: float, h: float) -> QImage:
    """The turned rectangle laid straight, 48 pixels high."""
    wide = min(2400, max(32, round(48 * w / h)))
    left, top = np.floor(box.min(0)).astype(int) - 1
    right, bottom = np.ceil(box.max(0)).astype(int) + 1
    part, box = image.copy(QRect(left, top, right - left, bottom - top)), box - (left, top)
    if h > 72:  # shrink first: large letters would get jagged edges
        s = 60 / h
        small = part.scaled(max(1, round(part.width() * s)), max(1, round(part.height() * s)), Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        box = box * (small.width() / part.width(), small.height() / part.height())
        part = small
    (ox, oy), (ax, ay), (bx, by) = box[0], (box[1] - box[0]) / wide, (box[3] - box[0]) / 48
    back, able = QTransform(ax, ay, bx, by, ox, oy).inverted()
    out = QImage(wide, 48, QImage.Format.Format_RGB888)
    out.fill(0)
    if able:
        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setTransform(back)
        painter.drawImage(0, 0, part)
        painter.end()
    return out


def line(image: QImage, box: np.ndarray) -> tuple[str, np.ndarray]:
    """What stands in the box, and the box from the corner where the text begins."""
    w, h = float(np.linalg.norm(box[1] - box[0])), float(np.linalg.norm(box[3] - box[0]))
    if min(w, h) < 6:
        return "", box
    turns = (0,) if h <= w * 1.5 else (1, 3)
    tries = [(*letters(cut(image, b, *((h, w) if t % 2 else (w, h)))), b) for t in turns for b in (np.roll(box, t, 0),)]
    best = max(tries, key=lambda t: t[1])
    if best[1] < .9 and turns == (0,):  # it may stand on its head
        turned = np.roll(box, 2, 0)
        best = max(best, (*letters(cut(image, turned, w, h)), turned), key=lambda t: t[1])
    return (best[0] if best[1] >= .6 else ""), best[2]


def letters(strip: QImage) -> tuple[str, float]:
    """The text in a strip, and how sure that is."""
    x = vision.pixels(strip)[:, :, ::-1] / np.float32(127.5) - 1
    x = x.transpose(2, 0, 1)[None].astype(np.float32)
    text, sure = decode("read-text-6.onnx", LATIN, x)
    if sure < .9:
        other, surer = decode("read-urdu.onnx", ARABIC, x)
        if surer > sure and _ARABIC.search(other):
            return straight(other), surer
    return text, sure


def straight(text: str) -> str:
    """Arabic letters come from left to right, as they are seen. Turns them round, but not the numbers and Latin words between."""
    return re.sub(r"[0-9A-Za-z]+(?:[.,:/-][0-9A-Za-z]+)*", lambda m: m[0][::-1], text[::-1])


def decode(model: str, alphabet: str, x: np.ndarray) -> tuple[str, float]:
    if alphabet not in _letters:
        _letters[alphabet] = (ASSETS / alphabet).read_text(encoding="utf-8").split("\n")
    known = _letters[alphabet]
    v = vision.run(model, x, ["fetch_name_0"])[0][0]
    best = v.argmax(1)
    new = (best != 0) & (best != np.concatenate(([0], best[:-1])))
    if not new.any():
        return "", 0
    return "".join(known[k - 1] if k <= len(known) else " " for k in best[new]), float(v.max(1)[new].mean())


# --- what may be remembered --------------------------------------------------------------

CODE, CARD, IDENTITY = "code", "card", "identity"
_LONG = re.compile(r"\d[\d \-./]{11,}\d")
_GROUPS = re.compile(r"\b\d{4}([ \-.]?)\d{4}\1\d{4}\1\d{4}\b")  # like a card, even when a digit was misread
_DIGITS = re.compile(r"(?<![^\W_])(?=(?:[^\W_]|-)*\d)(?:[^\W_]|-){4,}")
_ONCE = re.compile(r"\b(otp|one[- ]?time (pin|password|code|passcode)|verification code|security code|login code|confirmation code"
                   r"|passcode|your code|code is|is your\b.{0,30}\bcode)\b", re.I)
_SECRET = re.compile(r"\b(password|passcode|passwort|contraseña|pin|cvv|cvc|recovery (key|phrase)|seed phrase|secret)\b.*", re.I)
_PAPERS = re.compile(r"\b(national identity|identity card|cnic|nicop|passport (no|number)|driving licen[cs]e|social security)\b"
                     r"|ناخت[یيى]\s*[کك]ارڈ", re.I)
_CNIC = re.compile(r"\b\d{5}[- ]?\d{7}[- ]?\d\b")
_CARD_WORDS = re.compile(r"\b(valid (thru|till|until)|good thru|month ?/ ?year|debit card|credit card)\b", re.I)
_ACCOUNT = re.compile(r"\b[A-Z]{2}\d{2}[ ]?[A-Z]{4}[ ]?(?:[\dA-Z]{4}[ ]?){2,6}[\dA-Z]{0,4}|\b(?:account|a/c|acct|iban)\b[^\d\n]{0,20}[\d][\d \-]{5,}", re.I)


class Kept(NamedTuple):
    text: str
    label: str
    places: bytes = b""     # for each line its four corners, as eight numbers of two bytes


def _card(digits: str) -> bool:
    if not 13 <= len(digits) <= 19 or len(set(digits)) < 2:
        return False
    return sum(d if n % 2 == 0 else sum(divmod(d * 2, 10)) for n, d in enumerate(map(int, reversed(digits)))) % 10 == 0


def keep(raw: str) -> Kept:
    """The text without anything secret, and what it is about. Every line stays in its place, if need be empty."""
    flat = re.sub(r"(?<=\d)\s*\n\s*(?=\d)", " ", raw)  # in a photo of a card, every group of digits is a line
    card = bool(any(_card(re.sub(r"\D", "", m[0])) for m in _LONG.finditer(raw)) or _GROUPS.search(flat) or
                _CARD_WORDS.search(raw) and re.search(r"\d{4}", raw))
    papers, once = bool(_PAPERS.search(raw) or _CNIC.search(raw)), bool(_ONCE.search(raw))
    rows, out = raw.split("\n"), []
    for n, text in enumerate(rows):
        # The secret often stands on the line below its name.
        if n and len(rows[n - 1]) < 40 and _SECRET.search(rows[n - 1]):
            text = ""
        text = _ACCOUNT.sub(" ", _SECRET.sub(lambda m: m[1], text))
        if once or card or papers:
            text = re.sub(r"\d{3,}", " ", _DIGITS.sub(" ", text))
        out.append(" ".join(text.split()))
    return Kept("\n".join(out), IDENTITY if papers else CARD if card else CODE if once else "")


def page(lines: list[Line]) -> Kept:
    kept, room, rows = keep("\n".join(n.text for n in lines)), 12_000, []
    for text, n in zip(kept.text.split("\n"), lines):
        room -= len(text) + 1
        if text and room > 0:
            rows.append((text, n.place))
    return Kept("\n".join(t for t, _ in rows), kept.label, np.array([p for _, p in rows], np.int16).tobytes())


def index(library: Library, items: list[Item], progress: Callable[[str, int, int], None], stopped: Callable[[], bool]) -> int:
    """Read pictures not read before, screenshots first. Returns how many could not be opened."""
    seen = library.pages()
    todo = sorted((i for i in items if not i.video and i.part != "stickers" and (i.path, i.size) not in seen), key=lambda i: not i.screenshot)
    left, name = {i: f"t{SHOT if i.screenshot else SIZE}" for i in todo}, "Reading the text in"
    total, unread, breaks, looker = len(left), 0, 0, None
    progress(name, 0, total)

    def study(raw):
        image = QImage.fromData(raw)
        return None if image.isNull() else page(read(image))

    def save(found):
        nonlocal unread
        library.add_pages({i: k for i, k in found.items() if k})
        unread += sum(k is None for k in found.values())
        for i in found:
            del left[i]
        progress(name, total - len(left), total)
    try:
        while left and not stopped():
            before, helper, work = len(left), library.helper_works, {}
            part = list(left)[:12 * vision.workers()]
            with vision.pool() as pool:  # a new one each time, so that another speed works at once
                try:
                    if not helper:
                        raise HelperError("not on this phone")
                    looker = looker or Looker(library.phone)
                    for i, raw, _ in looker.run(part, stopped, 60, left):
                        work[i] = pool.submit(study, raw)
                        ready = {k: f.result() for k, f in work.items() if f.done()}
                        if len(ready) >= 8:
                            save(ready)
                            work = {k: f for k, f in work.items() if k not in ready}
                    save({k: f.result() for k, f in work.items()})
                except HelperError as e:
                    if looker:
                        looker.close()
                    looker = None
                    save({k: f.result() for k, f in work.items() if k in left})
                    breaks = breaks + 1 if len(left) == before else 0
                    if not helper or breaks >= 2:  # the slow way: whole files
                        for few in library.batches(part, 8, 24 * 2 ** 20):
                            if stopped():
                                break
                            few = [i for i in few if i in left]
                            got = library.fetch_all(few, 4000, True)
                            if got or library.phone.shell("echo ok", 15).ok:
                                save(dict.fromkeys(few) | dict(zip(got, pool.map(lambda image: page(read(image)), got.values()))))
                    if len(left) == before and breaks >= 4:
                        raise RuntimeError("The phone stopped sending pictures. Check the connection; what was done is kept.") from e
    finally:
        if looker:
            looker.close()
        vision.release(*MODELS)
    return unread
