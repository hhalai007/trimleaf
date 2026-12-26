"""The video analyzer: who is in a video and when, and finding moments by what they show. Everything runs on this computer.

1. Take pictures out of the video: a few a second, or one every few seconds.
2. In each picture find the faces, and look at three things: the whole picture, each head, and each upper body.
3. Follow each face from picture to picture, and sort these appearances into people.

The models are the ones for photos. Looking at a head by itself is what makes "sunglasses" work: in the whole picture they are
too small to matter. The video is never copied or changed.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, NamedTuple

import numpy as np
from PyQt6.QtGui import QImage

from . import faces, film, scenes, vision
from .media import encode
from .onphone import CROP
from .paths import HOME

FILE = HOME / "data" / "videos" / "videos.db"
MODES = {"smart": 1000 / 3, "fast": 3000, "thorough": 1000 / 3}     # milliseconds between pictures
STILL = 3000            # an unchanged picture is looked at again after this long
MOVED, CUT = .02, .4    # share of the picture that changed: something moved; another scene
MOST, NEAR = 12, 5     # faces in one picture, largest first; how many of them are looked at closely
SMALLEST = 24           # pixels; smaller faces are not used
WHOLE, HEAD, BODY = 0, 1, 2
SAME, JOIN = .45, .47   # likeness of two appearances of one person; of an appearance and a person that exists


class Video(NamedTuple):
    id: int
    key: str
    name: str
    ms: int             # length
    mode: str
    done: int           # looked at up to here
    whole: bool         # finished


class Someone(NamedTuple):
    id: int
    name: str
    hidden: bool
    jpg: bytes
    spans: list[tuple[int, int]]

    @property
    def shown(self) -> int:
        return sum(b - a for a, b in self.spans)


class Moment(NamedTuple):
    ms: int
    fits: float
    kind: int           # WHOLE, HEAD or BODY
    person: int
    box: tuple[float, float, float, float]


class Store:
    """What is known about analyzed videos."""

    def __init__(self, file: Path | None = None):
        file = file or FILE
        file.parent.mkdir(parents=True, exist_ok=True)
        self.file, self.lock = file, threading.Lock()
        self.db = sqlite3.connect(file, check_same_thread=False)
        self.db.executescript("""
            PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS video (id INTEGER PRIMARY KEY, key TEXT UNIQUE, name TEXT, ms INTEGER, mode TEXT,
                                              done INTEGER DEFAULT 0, whole INTEGER DEFAULT 0, used REAL);
            CREATE TABLE IF NOT EXISTS look (video INTEGER, ms INTEGER, kind INTEGER, face INTEGER, x REAL, y REAL, w REAL, h REAL,
                                             seen BLOB);
            CREATE INDEX IF NOT EXISTS look_video ON look (video, kind);
            CREATE TABLE IF NOT EXISTS face (id INTEGER PRIMARY KEY, video INTEGER, ms INTEGER, x REAL, y REAL, w REAL, h REAL,
                                             pixels REAL, print BLOB, jpg BLOB, person INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS face_video ON face (video, ms);
            CREATE TABLE IF NOT EXISTS person (id INTEGER PRIMARY KEY, video INTEGER, name TEXT DEFAULT '', hidden INTEGER DEFAULT 0,
                                               cover INTEGER);
            CREATE TABLE IF NOT EXISTS still (video INTEGER, ms INTEGER, jpg BLOB, PRIMARY KEY (video, ms)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS known (name TEXT, video INTEGER, print BLOB, PRIMARY KEY (name, video)) WITHOUT ROWID;""")
        self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()

    def _all(self, text: str, *values) -> list[tuple]:
        with self.lock:
            return self.db.execute(text, values).fetchall()

    def _do(self, *steps: tuple) -> None:
        with self.lock:
            for text, values in steps:
                self.db.execute(text, values)
            self.db.commit()

    # --- videos ---
    def videos(self) -> list[Video]:
        """Last used first."""
        return [Video(*r[:6], bool(r[6])) for r in self._all("SELECT id, key, name, ms, mode, done, whole FROM video ORDER BY used DESC")]

    def video(self, key: str) -> Video | None:
        return next((v for v in self.videos() if v.key == key), None)

    def touch(self, video: int) -> None:
        self._do(("UPDATE video SET used=? WHERE id=?", (time.time(), video)))

    def begin(self, key: str, name: str, ms: int, mode: str) -> Video:
        """Go on where an unfinished analysis stopped, or start afresh."""
        v = self.video(key)
        if v and v.mode == mode and not v.whole:
            return v
        if v:
            self._wipe(v.id)
            self._do(("UPDATE video SET ms=?, mode=?, done=0, whole=0, used=? WHERE id=?", (ms, mode, time.time(), v.id)))
        else:
            self._do(("INSERT INTO video (key, name, ms, mode, used) VALUES (?,?,?,?,?)", (key, name, ms, mode, time.time())))
        return self.video(key)

    def _wipe(self, video: int) -> None:
        self._do(*((f"DELETE FROM {t} WHERE video=?", (video,)) for t in ("look", "face", "person", "still")))

    def forget(self, video: int) -> None:
        """Everything about this video, also the faces of people named in it."""
        self._wipe(video)
        self._do(("DELETE FROM known WHERE video=?", (video,)), ("DELETE FROM video WHERE id=?", (video,)))
        with self.lock:
            self.db.execute("VACUUM")

    def add(self, video: int, seen: list["Seen"], done: int) -> None:
        with self.lock:
            for s in seen:
                looks = [(video, s.ms, WHOLE, 0, 0, 0, 1, 1, s.whole.tobytes())]
                for f in s.faces:
                    n = self.db.execute("INSERT INTO face (video, ms, x, y, w, h, pixels, print, jpg) VALUES (?,?,?,?,?,?,?,?,?)",
                                        (video, s.ms, *f.box, f.pixels, f.print.tobytes(), f.jpg)).lastrowid
                    looks += [(video, s.ms, kind, n, *box, v.tobytes()) for kind, box, v in f.looks]
                self.db.executemany("INSERT INTO look VALUES (?,?,?,?,?,?,?,?,?)", looks)
                if s.still:
                    self.db.execute("INSERT OR REPLACE INTO still VALUES (?,?,?)", (video, s.ms, s.still))
            self.db.execute("UPDATE video SET done=? WHERE id=?", (done, video))
            self.db.commit()

    def finish(self, video: int) -> None:
        self._do(("UPDATE video SET whole=1, done=ms WHERE id=?", (video,)))

    def still(self, video: int, ms: int) -> tuple[int, bytes] | None:
        """The small picture nearest to a time."""
        found = self._all("SELECT * FROM (SELECT ms, jpg FROM still WHERE video=? AND ms<=? ORDER BY ms DESC LIMIT 1) UNION ALL "
                          "SELECT * FROM (SELECT ms, jpg FROM still WHERE video=? AND ms>? ORDER BY ms LIMIT 1)", video, ms, video, ms)
        return min(found, key=lambda r: abs(r[0] - ms), default=None)

    # --- people ---
    def people(self, video: Video) -> list[Someone]:
        """Longest seen first."""
        gap, step = gaps(video)
        times: dict[int, list[int]] = {}
        for person, ms in self._all("SELECT person, ms FROM face WHERE video=? AND person>0 ORDER BY ms", video.id):
            times.setdefault(person, []).append(ms)
        out = [Someone(n, name, bool(hidden), jpg or b"", spans(times.get(n, []), gap, step)) for n, name, hidden, jpg in self._all(
            "SELECT p.id, p.name, p.hidden, (SELECT jpg FROM face WHERE id=p.cover) FROM person p WHERE p.video=?", video.id)]
        return sorted((p for p in out if p.spans), key=lambda p: -p.shown)

    def set_people(self, video: int, groups: list[tuple[str, list[int], int]]) -> None:
        """(name, faces, cover) of each person."""
        with self.lock:
            self.db.execute("DELETE FROM person WHERE video=?", (video,))
            self.db.execute("UPDATE face SET person=0 WHERE video=?", (video,))
            for name, members, cover in groups:
                n = self.db.execute("INSERT INTO person (video, name, cover) VALUES (?,?,?)", (video, name, cover)).lastrowid
                self.db.executemany("UPDATE face SET person=? WHERE id=?", [(n, m) for m in members])
            self.db.commit()

    def name(self, video: int, person: int, name: str) -> None:
        """Remembered, so that this person is recognized in other videos too."""
        old = self._all("SELECT name FROM person WHERE id=?", person)
        self._do(("UPDATE person SET name=? WHERE id=?", (name, person)))
        for n in {name, *(r[0] for r in old)} - {""}:
            rows = self._all("SELECT f.print FROM face f JOIN person p ON p.id=f.person WHERE p.video=? AND p.name=?", video, n)
            if rows:
                mean = _unit(np.frombuffer(b"".join(r[0] for r in rows), np.float32).reshape(len(rows), -1).mean(0))
                self._do(("INSERT OR REPLACE INTO known VALUES (?,?,?)", (n, video, mean.astype(np.float32).tobytes())))
            else:
                self._do(("DELETE FROM known WHERE name=? AND video=?", (n, video)))

    def merge(self, video: int, keep: int, other: int) -> None:
        self._do(("UPDATE face SET person=? WHERE person=?", (keep, other)),
                 ("UPDATE person SET name=(SELECT name FROM person WHERE id=?) WHERE id=? AND name=''", (other, keep)),
                 ("DELETE FROM person WHERE id=?", (other,)))
        for (name,) in self._all("SELECT name FROM person WHERE id=?", keep):
            self.name(video, keep, name)

    def hide(self, person: int, hidden: bool) -> None:
        self._do(("UPDATE person SET hidden=? WHERE id=?", (int(hidden), person)))

    def known(self) -> list[tuple[str, np.ndarray]]:
        """People with a name: from other videos, and from the photos of any phone."""
        out = [(n, np.frombuffer(b, np.float32)) for n, b in self._all("SELECT name, print FROM known")]
        for file in (HOME / "data" / "media").glob("*/media.db"):
            try:
                db = sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=5)
                try:
                    by: dict[str, list[bytes]] = {}
                    for name, raw in db.execute("SELECT p.name, f.print FROM face f JOIN person p ON p.id=f.person "
                                                "WHERE p.name<>'' AND p.hidden=0"):
                        by.setdefault(name, []).append(raw)
                finally:
                    db.close()
            except sqlite3.Error:
                continue
            out += [(n, _unit(np.frombuffer(b"".join(r), np.float32).reshape(len(r), -1).mean(0))) for n, r in by.items()]
        return out

    def size(self, video: int) -> int:
        """About how many bytes are kept about it."""
        return sum(self._all(q, video)[0][0] or 0 for q in (
            "SELECT SUM(LENGTH(jpg)) FROM still WHERE video=?", "SELECT SUM(LENGTH(jpg)+LENGTH(print)+100) FROM face WHERE video=?",
            "SELECT SUM(LENGTH(seen)+60) FROM look WHERE video=?"))


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(1e-9, np.linalg.norm(v, axis=-1, keepdims=True))


def every(mode: str, length: int) -> float:
    """Short videos get more pictures: a minute has only twenty times three seconds."""
    return MODES[mode] if mode != "fast" else min(MODES["fast"], max(500, length / 60))


def gaps(v: Video) -> tuple[int, int]:
    """How long someone may be missing and still count as there, and how long one picture stands for."""
    step = every(v.mode, v.ms)
    return round({"smart": STILL * 1.2, "fast": step * 1.7, "thorough": 1500}[v.mode]), 700 if v.mode == "smart" else round(min(step, 1000))


def spans(times: list[int], gap: int, step: int) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for t in times:
        if out and t - out[-1][1] <= gap:
            out[-1][1] = t
        else:
            out.append([t, t])
    return [(a, b + step) for a, b in out]


# --- looking at pictures ---------------------------------------------------------------

class Found(NamedTuple):
    box: tuple[float, float, float, float]      # shares of the picture
    pixels: float
    print: np.ndarray
    jpg: bytes
    looks: list[tuple[int, tuple[float, float, float, float], np.ndarray]]


class Seen(NamedTuple):
    ms: int
    whole: np.ndarray
    faces: list[Found]
    still: bytes


def examine(ms: int, picture: np.ndarray, closely: bool) -> Seen:
    """Everything about one picture. `closely`: also heads, upper bodies and a small picture to show."""
    height, width = picture.shape[:2]
    image = QImage(picture.data, width, height, width * 3, QImage.Format.Format_RGB888)
    scale = faces.SIDE / max(width, height)
    wide, tall = max(1, round(width * scale)), max(1, round(height * scale))
    canvas = np.zeros((faces.SIDE, faces.SIDE, 3), np.uint8)
    canvas[:tall, :wide] = vision.part(image, 0, 0, width, height, wide, tall)

    def look(x, y, w, h):
        return (x / width, y / height, w / width, h / height), scenes._see(vision.part(image, x, y, w, h, 224, 224))
    boxes = [b for b in (f[:4] / scale for f in faces.find(canvas, faces.FIRST)) if min(b[2:]) >= SMALLEST]
    boxes = sorted(boxes, key=lambda b: -b[2] * b[3])[:MOST]
    crops = []
    for x, y, w, h in boxes:
        side = round(1.8 * max(w, h))
        crops.append(vision.part(image, round(x + w / 2 - side / 2), round(y + h / 2 - side / 2), side, side, CROP, CROP))
    out = []
    for n, ((x, y, w, h), crop, got) in enumerate(zip(boxes, crops, faces.study(crops) if crops else [])):
        if not got:
            continue
        looks, jpg = [], b""
        if closely:
            jpg = encode(QImage(crop.data, CROP, CROP, CROP * 3, QImage.Format.Format_RGB888), 112, 75)
        if closely and n < NEAR:
            side = round(1.7 * max(w, h))
            looks.append((HEAD, *look(round(x + w / 2 - side / 2), round(y + h / 2 - side / 2), side, side)))
        if closely and n < NEAR and (n == 0 or (ms // 1000 + n) % 2):    # clothes do not change every second
            side = round(4.4 * h)   # from just above the head to about the hips
            top, left = max(0, round(y - .6 * h)), max(0, round(x + w / 2 - side * .4))
            looks.append((BODY, *look(left, top, min(round(side * .8), width - left), min(side, height - top))))
        out.append(Found((x / width, y / height, w / width, h / height), float(w), got[0], jpg, looks))
    return Seen(ms, look(0, 0, width, height)[1], out, encode(image, 224, 65) if closely else b"")


def changed(a: np.ndarray, b: np.ndarray) -> float:
    """The share of the picture that is clearly different. Changes of light everywhere at once do not count."""
    d = a.astype(np.int16) - b
    return float((np.abs(d - np.median(d)) > 14).mean())


def analyze(store: Store, source: str, key: str, name: str, mode: str, progress: Callable[[Video], None],
            stopped: Callable[[], bool]) -> Video:
    """Look through a video. Saves as it goes; after a stop, the same mode goes on from there."""
    threads = max(2, vision.workers() // 2)
    try:
        with film.Film(source, threads) as f:
            v = store.begin(key, name, f.duration, mode)
            step = every(mode, f.duration)
            if v.done and not stopped():
                start = v.done + step / 2
            else:
                start = 0
            waiting: deque = deque()
            ready: list[Seen] = []
            last = None                 # the last picture looked at: its time and small greys
            close, told, saved, sorted_at, pause = -1e9, 0.0, time.monotonic(), time.monotonic(), 6.0

            def collect(all_of_them: bool):
                nonlocal told, saved, sorted_at, pause
                while waiting and (all_of_them or waiting[0].done() or len(waiting) > 2 * threads + 4):
                    ready.append(waiting.popleft().result())
                now = time.monotonic()
                if ready and (all_of_them or now - saved > 2):
                    store.add(v.id, ready, ready[-1].ms)
                    saved = now
                    if now - sorted_at > pause and not all_of_them:     # the people so far, less often as they take longer
                        arrange(store, v.id)
                        sorted_at = time.monotonic()
                        pause = max(pause, 20 * (sorted_at - now)) * 1.2
                    if all_of_them or now - told > 1:
                        told = now
                        progress(v._replace(done=ready[-1].ms))
                    ready.clear()
            with vision.pool() as pool:
                for shot in f.shots(step, start, mode == "fast"):
                    if stopped():
                        break
                    if shot.small.max() < 24:
                        continue        # black
                    if mode == "smart" and last:
                        # Every third of a second is compared, but looked at only once a second, or at once after a cut.
                        new, wait = changed(shot.small, last[1]), shot.ms - last[0]
                        if wait < STILL - 50 and new < CUT and (wait < 990 or new < MOVED):
                            continue
                        close = -1e9
                    last = shot.ms, shot.small
                    closely = shot.ms - close >= 990
                    if closely:
                        close = shot.ms
                    waiting.append(pool.submit(examine, shot.ms, shot.picture(), closely))
                    collect(False)
                collect(True)
        arrange(store, v.id)
        if not stopped():
            store.finish(v.id)
    finally:
        vision.release("clip-vision.onnx")
    return store.video(key)


# --- people ----------------------------------------------------------------------------

def follow(times: np.ndarray, boxes: np.ndarray, prints: np.ndarray) -> list[list[int]]:
    """Joins faces at the same place in neighbouring pictures. This keeps someone who turns away for a moment."""
    done: list[list[int]] = []
    open_: list[list[int]] = []
    order = np.argsort(times, kind="stable")
    cuts = np.flatnonzero(np.diff(times[order])) + 1
    before = None
    steps = np.diff(np.unique(times))
    usual = float(np.median(steps)) if len(steps) else 0
    for now in np.split(order, cuts):
        t = times[now[0]]
        if before is not None and t - before > max(3 * usual, 1100):
            done += open_
            open_ = []
        before = t
        still = [o for o in open_ if t - times[o[-1]] <= max(3 * usual, 1100)]
        done += [o for o in open_ if o not in still]
        pairs = []
        for n, o in enumerate(still):
            a, b = boxes[o[-1]], boxes[now]
            shared = np.prod(np.clip(np.minimum(a[:2] + a[2:], b[:, :2] + b[:, 2:]) - np.maximum(a[:2], b[:, :2]), 0, None), axis=1)
            over = shared / np.maximum(1e-9, a[2] * a[3] + b[:, 2] * b[:, 3] - shared)
            like = prints[now] @ prints[o[-1]]
            pairs += [(float(over[k] + like[k]), n, k) for k in range(len(now)) if over[k] > .2 and like[k] > .3 or like[k] > .6]
        used, taken = set(), set()
        for _, n, k in sorted(pairs, reverse=True):
            if n not in used and k not in taken:
                used.add(n)
                taken.add(k)
                still[n].append(int(now[k]))
        open_ = still + [[int(now[k])] for k in range(len(now)) if k not in taken]
    return done + open_


def arrange(store: Store, video: int) -> None:
    """Sort all faces of a video into people, and give them the names already known."""
    rows = store._all("SELECT id, ms, x, y, w, h, pixels, print, LENGTH(jpg) FROM face WHERE video=? ORDER BY ms, id", video)
    if not rows:
        store.set_people(video, [])
        return
    times, boxes = np.array([r[1] for r in rows]), np.array([r[2:6] for r in rows])
    prints = np.frombuffer(b"".join(r[7] for r in rows), np.float32).reshape(len(rows), -1)
    pixels = np.array([r[6] for r in rows])
    tracks = follow(times, boxes, prints)
    # Larger faces say more about who it is.
    mean = np.stack([_unit((prints[t] * np.minimum(pixels[t], 120)[:, None]).sum(0)) for t in tracks])
    clear = np.array([pixels[t].max() >= faces.CLEAR for t in tracks])
    when = [{int(times[k]) for k in t} for t in tracks]
    group = np.full(len(tracks), -1)
    strong = np.flatnonzero(clear)
    if len(strong):
        group[strong] = strong[faces.group(mean[strong], [when[k] for k in strong], np.ones(len(strong), bool), SAME, JOIN)]
    people: dict[int, list[int]] = {}
    for k, g in enumerate(group.tolist()):
        if g >= 0:
            people.setdefault(g, []).append(k)
    centres = {g: _unit(mean[t].sum(0)) for g, t in people.items()}
    for k in np.flatnonzero(~clear).tolist():  # small faces only join someone who is already there
        ranked = sorted(((float(mean[k] @ c), g) for g, c in centres.items()), reverse=True)[:2]
        if ranked and ranked[0][0] >= JOIN and (len(ranked) < 2 or ranked[0][0] - ranked[1][0] >= .05):
            if not any(when[k] & when[t] for t in people[ranked[0][1]]):
                people[ranked[0][1]].append(k)
    names = _names(store.known(), centres)
    by_name: dict[str, int] = {}
    for g in sorted(people, key=lambda g: -sum(len(tracks[t]) for t in people[g])):
        first = by_name.setdefault(names[g], g) if names.get(g) else g
        if first != g:
            if any(when[a] & when[b] for a in people[first] for b in people[g]):
                names[g] = ""       # both are visible at once, so one of them is someone else
            else:
                people[first] += people.pop(g)
    out = []
    for g, members in people.items():
        own = [k for t in members for k in tracks[t]]
        with_picture = [k for k in own if rows[k][8]]
        if not with_picture or len(own) < 2 and pixels[own].max() < 60:
            continue    # one glimpse of a small face is as likely a mistake
        cover = max(with_picture, key=lambda k: float(prints[k] @ centres[g]) + min(pixels[k], 200) / 400)
        out.append((names.get(g, ""), [rows[k][0] for k in own], rows[cover][0]))
    store.set_people(video, out)


def _names(known: list[tuple[str, np.ndarray]], centres: dict[int, np.ndarray]) -> dict[int, str]:
    out = {}
    for g, centre in centres.items():
        best: dict[str, float] = {}
        for name, v in known:
            best[name] = max(best.get(name, -1), float(v @ centre))
        ranked = sorted(((s, n) for n, s in best.items()), reverse=True)[:2]
        if ranked and ranked[0][0] >= JOIN and (len(ranked) < 2 or ranked[0][0] - ranked[1][0] >= .05):
            out[g] = ranked[0][1]
    return out


# --- searching -------------------------------------------------------------------------

# What a head can look like. A search for one of these must fit better than its opposites, or every face would fit a little.
_HEADS = (
    (r"sun ?glass(es)?|shades", ("a person wearing clear glasses", "a person without glasses", "a face with bare eyes",
                                 "a person wearing ski goggles")),
    (r"(eye)?glasses|spectacles", ("a person wearing sunglasses", "a person without glasses", "a face with bare eyes")),
    (r"goggles", ("a person wearing sunglasses", "a person without glasses")),
    (r"helmet", ("a person with a bare head", "a person wearing a cap", "a person wearing a headscarf")),
    (r"hat|cap|beanie|turban|hood", ("a person with a bare head", "a person with hair", "a person wearing a helmet")),
    (r"hijab|head ?scarf|veil|niqab", ("a person with a bare head", "a person with hair", "a person wearing a hat")),
    (r"beard(ed)?|mou?stache", ("a clean shaven face", "a woman's face")),
    (r"(face )?mask", ("a face without a mask", "a face with a visible mouth")),
    (r"headphones?|ear ?(phones?|buds?)", ("a person without headphones", "a person with visible ears")),
    (r"smil(e|es|ing)|laugh(s|ing)?", ("a serious face", "a sad face", "a neutral face")),
    (r"cry(ing)?|tears", ("a smiling face", "a neutral face")),
    (r"bald", ("a person with hair",)),
    (r"hair|blond|blonde|ponytail", ("a person's face", "a bald person")),
    (r"baby|child|kid|boy|girl|(old|young) (man|woman|person)|man|woman", ()))
_CLOTHES = (r"(t-?)?shirt|jacket|coat|dress|suit|tie|hoodie|sweater|jumper|uniform|vest|scarf|jeans|trousers|pants|shorts|skirt|sari|saree|"
            r"kurta|shalwar|kameez|apron|backpack|blouse|robe|jersey|clothes|clothing|outfit")
_COLOURS = ("red", "blue", "green", "yellow", "orange", "pink", "purple", "black", "white", "grey", "brown")


def aim(text: str) -> tuple[int, list[str]]:
    """Which part of the pictures a search is about, and what it must not be confused with."""
    text = text.lower()
    others = []
    if colour := re.search(rf"\b({'|'.join(_COLOURS)}|gray)\b", text):
        others = [text.replace(colour[0], c) for c in _COLOURS if c != colour[0].replace("gray", "grey")]
    if re.search(rf"\b({_CLOTHES})s?\b", text):
        return BODY, others or ["a person", "a person in other clothes"]
    for words, opposites in _HEADS:
        if re.search(rf"\b({words})\b", text):
            return HEAD, [*opposites, *(others if "hair" not in text or colour else [])]
    return WHOLE, []


class Index:
    """All looks of one video, in memory: half a KB each."""

    def __init__(self, store: Store, video: Video):
        self.video, self.parts = video, {}
        for kind in (WHOLE, HEAD, BODY):
            rows = store._all("SELECT l.ms, l.x, l.y, l.w, l.h, l.seen, COALESCE(f.person, 0) FROM look l LEFT JOIN face f ON f.id=l.face "
                              "WHERE l.video=? AND l.kind=? ORDER BY l.ms", video.id, kind)
            self.parts[kind] = (rows, np.frombuffer(b"".join(r[5] for r in rows), np.int8).reshape(len(rows), scenes.SIZE))

    def search(self, text: str, person: int = 0, part: int | None = None, most: int = 60) -> list[Moment]:
        """Moments that fit, best first. With a person, only where that person is."""
        text = " ".join(text.split())
        kind, others = aim(text)
        if part is not None and part != kind:
            kind, others = part, []
        elif person and kind == WHOLE:  # what someone does or holds is seen best around them
            kind = BODY
        rows, seen = self.parts[kind]
        if not rows or not text:
            return []
        words = f"a person wearing {text}" if kind != WHOLE and len(text.split()) == 1 and others else text
        fits = scenes.Index._likeness(seen, np.stack([scenes.meaning(t) for t in (words, *others)], 1))
        own = fits[:, 0]
        score = own - fits[:, 1:].max(1) if others else own - (scenes.MAYBE if kind == WHOLE else np.median(own) + .02)
        found = [Moment(rows[k][0], float(score[k]), kind, rows[k][6], rows[k][1:5]) for k in np.argsort(-score)[:4000]
                 if score[k] > 0 and own[k] > .02 and (not person or rows[k][6] == person)]
        out: list[Moment] = []
        for m in found:  # neighbouring pictures of the same person are one moment
            if all(abs(m.ms - o.ms) > 4000 or kind != WHOLE and m.person != o.person for o in out):
                out.append(m)
                if len(out) == most:
                    break
        return out

    def things(self, most: int = 6) -> list[tuple[str, list[tuple[int, int]]]]:
        """Everyday things that are clearly visible, the longest first."""
        rows, seen = self.parts[WHOLE]
        if not rows:
            return []
        with ThreadPoolExecutor(max(2, vision.CORES // 2)) as pool:
            scenes.meaning("")  # once, before the others need it
            words = list(pool.map(scenes.meaning, scenes.THINGS.values()))
        fits = scenes.Index._likeness(seen, np.stack(words, 1))
        gap, step = gaps(self.video)
        out = []
        for n, name in enumerate(scenes.THINGS):
            there = spans([rows[k][0] for k in np.flatnonzero(fits[:, n] >= scenes.LIKELY)], gap, step)
            if there:
                out.append((name, there))
        return sorted(out, key=lambda x: -sum(b - a for a, b in x[1]))[:most]
