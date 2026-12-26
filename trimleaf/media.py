"""Photos and videos on the phone: listing, small previews, and a local cache of both.

Libraries can hold 50,000+ files over Wi-Fi, so nothing here copies originals unless it must.
"""
from __future__ import annotations

import re
import shlex
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PyQt6.QtGui import QImage, QImageReader

from .adb import Phone
from .onphone import HelperError, Look, Looker

THUMB = 256             # stored on this computer
WORK = 512              # what the analyzer looks at
MAX_PULL = 12 * 2 ** 20  # larger pictures use the phone's own preview
IMAGES = {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "bmp"}
VIDEOS = {"mp4", "mov", "mkv", "3gp", "webm", "avi", "m4v"}
_READABLE = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif", "image/bmp", "image/x-ms-bmp"}


@dataclass(slots=True, frozen=True)
class Item:
    id: int             # MediaStore id; negative when the file is not in it
    video: bool
    path: str
    size: int
    taken: float = 0    # seconds
    width: int = 0
    height: int = 0
    seconds: float = 0
    mime: str = ""

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[1]

    @property
    def folder(self) -> str:
        return self.path.rsplit("/", 2)[-2]

    @property
    def when(self) -> datetime | None:
        try:
            return datetime.fromtimestamp(self.taken) if self.taken else None
        except (OSError, ValueError, OverflowError):
            return None

    @property
    def screenshot(self) -> bool:
        return "screenshot" in self.path.lower() or "screen_record" in self.path.lower()

    @property
    def whatsapp(self) -> bool:
        return "whatsapp" in self.path.lower()

    @property
    def part(self) -> str:
        """What this is within WhatsApp, by its own folders."""
        p = self.path.lower()
        return "stickers" if "stickers" in p else "gifs" if "animated gifs" in p or self.mime == "image/gif" else "sent" if "/sent/" in p else ""

    @property
    def camera(self) -> bool:
        return "/dcim/" in self.path.lower() and not self.screenshot


class Person(NamedTuple):
    id: int
    name: str
    hidden: int
    photos: int
    jpg: bytes


class Kind(NamedTuple):
    """An own category: a name and examples of what belongs in it, and what does not."""
    id: int
    name: str
    good: list[tuple[str, int]]
    bad: set[tuple[str, int]]


def extension(path: str) -> str:
    return path.rsplit("/", 1)[-1].rpartition(".")[2].lower()


def from_path(path: str, size: int, taken: float = 0) -> Item | None:
    """For files Android's media library does not know."""
    ext = extension(path)
    if ext not in IMAGES | VIDEOS:
        return None
    mime = "" if ext in VIDEOS else "image/" + {"jpg": "jpeg"}.get(ext, ext)
    return Item(-1 - (hash(path) & 0xFFFFFFFFFF), ext in VIDEOS, path, size, taken, mime=mime)


# The path comes last because it may contain commas.
_ROW = re.compile(r"^Row: \d+ _id=(\d+), _size=(\w+), datetaken=(-?\w+), date_modified=(\w+), width=(\w+), "
                  r"height=(\w+), (?:duration=(\w+), )?mime_type=([^,]*), _data=(/.*)$", re.M)


def parse_listing(text: str, video: bool) -> list[Item]:
    def n(x):
        return int(x) if x and x.lstrip("-").isdigit() else 0
    out = []
    for m in _ROW.finditer(text):
        taken = n(m[3]) / 1000 if n(m[3]) > 0 else n(m[4])
        out.append(Item(int(m[1]), video, m[9], n(m[2]), taken, n(m[5]), n(m[6]), n(m[7]) / 1000, m[8]))
    return out


def list_media(phone: Phone, user: int = 0) -> list[Item]:
    """Newest first."""
    def query(kind):
        extra = "duration:" if kind == "video" else ""
        r = phone.shell(f"content query --user {user} --uri content://media/external/{kind}/media --projection "
                        f"_id:_size:datetaken:date_modified:width:height:{extra}mime_type:_data", 120)
        if not r.ok or "Error while" in r.output[:300]:
            raise RuntimeError("Could not read the phone's photo library: " + r.output.strip()[:200])
        return parse_listing(r.output, kind == "video")
    with ThreadPoolExecutor(2) as pool:
        items = [i for part in pool.map(query, ("images", "video")) for i in part]
    missing = [i for i in items if not i.size]  # not indexed yet
    if missing:
        sizes = {}
        for k in range(0, len(missing), 80):
            out = phone.shell("stat -c '%s|%Y|%n' " + " ".join(shlex.quote(i.path) for i in missing[k:k + 80])
                              + " 2>/dev/null", 60).output
            sizes |= {m[3]: (int(m[1]), int(m[2])) for m in re.finditer(r"^(\d+)\|(\d+)\|(/.*)$", out, re.M)}
        items = [i if i.size else Item(i.id, i.video, i.path, sizes[i.path][0], i.taken or sizes[i.path][1], i.width,
                                       i.height, i.seconds, i.mime)
                 for i in items if i.size or i.path in sizes]
    return sorted(items, key=lambda i: -i.taken)


# --- previews ----------------------------------------------------------------------

def decode(raw: bytes, limit: int) -> QImage | None:
    """Decode straight to a small size: JPEG can skip most of the work."""
    buffer = QBuffer()
    buffer.setData(QByteArray(raw))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > limit:
        reader.setScaledSize(size.scaled(QSize(limit, limit), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    return None if image.isNull() else image


def encode(image: QImage, limit: int = THUMB, quality: int = 78) -> bytes:
    if max(image.width(), image.height()) > limit:
        image = image.scaled(limit, limit, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.convertToFormat(QImage.Format.Format_RGB32).save(buffer, "JPG", quality)
    return bytes(data)


def parse_frames(raw: bytes) -> dict[int, bytes]:
    """'<id> <length>\\n<bytes>' repeated."""
    out, at = {}, 0
    while at < len(raw):
        end = raw.find(b"\n", at)
        head = raw[at:end].split() if end > 0 else []
        if len(head) != 2 or not head[1].isdigit():
            break
        size = int(head[1])
        body = raw[end + 1:end + 1 + size]
        if len(body) < size:
            break  # cut off: keep what arrived whole
        if size:
            out[int(head[0])] = body
        at = end + 1 + size
    return out


# Long names on purpose: Android's shell already has an `r`.
_SEND = ('ao_get(){ s=$(stat -c %s "$2" 2>/dev/null || echo 0); echo "$1 $s"; [ "$s" -gt 0 ] && cat "$2"; }; '
         'ao_make(){ t=/data/local/tmp/ao-$1; timeout 12 content read --user $3 --uri "content://media/external/$2/media/$1/thumbnail" '
         '>$t 2>/dev/null; ao_get $1 $t; rm -f $t; }; ')


class Library:
    """One phone's media, with previews and analysis results kept in data/media/ on this computer."""

    def __init__(self, phone: Phone, user: int, folder: Path):
        self.phone, self.user = phone, user
        folder.mkdir(parents=True, exist_ok=True)
        self.file = folder / "media.db"
        self.items: list[Item] = []
        self.by_path: dict[str, Item] = {}
        self.ready: set[tuple[bool, int]] = set()  # previews the phone already has
        self.lock = threading.Lock()
        self.helper_works = True  # until the phone proves otherwise
        self.db = sqlite3.connect(self.file, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        # The size is part of the key, so an edited photo is looked at again.
        self.db.execute("CREATE TABLE IF NOT EXISTS thumb (path TEXT, size INTEGER, jpg BLOB, PRIMARY KEY (path, size)) "
                        "WITHOUT ROWID")
        self.db.execute("DROP TABLE IF EXISTS look")  # measured differently by an earlier version
        self.db.execute(f"CREATE TABLE IF NOT EXISTS look2 (path TEXT, size INTEGER, {', '.join(Look._fields)}, "
                        "PRIMARY KEY (path, size)) WITHOUT ROWID")
        if "places" not in {r[1] for r in self.db.execute("PRAGMA table_info(page)")}:
            self.db.execute("DROP TABLE IF EXISTS page")  # read by a test version, screenshots only and without places
        # Faces. "searched" also remembers photos without any; "apart" the faces the user took out of a person.
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS searched (path TEXT, size INTEGER, PRIMARY KEY (path, size)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS scene (path TEXT, size INTEGER, middle BLOB, corners BLOB, PRIMARY KEY (path, size));
            CREATE TABLE IF NOT EXISTS face (id INTEGER PRIMARY KEY, path TEXT, size INTEGER, x REAL, y REAL, w REAL, h REAL,
                                             pixels REAL, print BLOB, jpg BLOB, person INTEGER);
            CREATE INDEX IF NOT EXISTS face_path ON face (path);
            CREATE INDEX IF NOT EXISTS face_person ON face (person);
            CREATE TABLE IF NOT EXISTS person (id INTEGER PRIMARY KEY, name TEXT DEFAULT '', kept INTEGER DEFAULT 0,
                                               hidden INTEGER DEFAULT 0, cover INTEGER);
            CREATE TABLE IF NOT EXISTS apart (face INTEGER, person INTEGER, PRIMARY KEY (face, person)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS clip (path TEXT, size INTEGER, PRIMARY KEY (path, size)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS frame (path TEXT, size INTEGER, ms INTEGER, seen BLOB, jpg BLOB);
            CREATE INDEX IF NOT EXISTS frame_path ON frame (path);
            CREATE TABLE IF NOT EXISTS page (path TEXT, size INTEGER, label TEXT, body TEXT, places BLOB, PRIMARY KEY (path, size));
            CREATE TABLE IF NOT EXISTS kind (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE IF NOT EXISTS example (kind INTEGER, path TEXT, size INTEGER, good INTEGER,
                                                PRIMARY KEY (kind, path)) WITHOUT ROWID;""")
        self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()

    def load(self) -> "Library":
        root = f"/storage/emulated/{self.user}"
        with ThreadPoolExecutor(2) as pool:
            listing = pool.submit(list_media, self.phone, self.user)
            names = pool.submit(self.phone.shell, f"ls {root}/Pictures/.thumbnails 2>/dev/null; echo @; "
                                                  f"ls {root}/Movies/.thumbnails 2>/dev/null", 60)
            self.items = listing.result()
            pictures, _, movies = names.result().output.partition("@")
        self.by_path = {i.path: i for i in self.items}
        self.ready = {(video, int(n)) for video, text in ((False, pictures), (True, movies))
                      for n in re.findall(r"^(\d+)\.jpg$", text, re.M)}
        return self

    def item(self, path: str, size: int, taken: float = 0) -> Item | None:
        return self.by_path.get(path) or from_path(path, size, taken)

    # --- cache ---
    def cached(self, items: list[Item]) -> dict[Item, bytes]:
        out = {}
        with self.lock:
            for i in items:
                row = self.db.execute("SELECT jpg FROM thumb WHERE path=? AND size=?", (i.path, i.size)).fetchone()
                if row:
                    out[i] = row[0]
        return out

    def store(self, thumbs: dict[Item, bytes], looks: dict[Item, Look] | None = None) -> None:
        with self.lock:
            self.db.executemany("INSERT OR REPLACE INTO thumb VALUES (?,?,?)",
                                [(i.path, i.size, b) for i, b in thumbs.items()])
            self.db.executemany(f"INSERT OR REPLACE INTO look2 VALUES (?,?{',?' * len(Look._fields)})",
                                [(i.path, i.size, *v) for i, v in (looks or {}).items()])
            self.db.commit()

    def looks(self) -> dict[tuple[str, int], Look]:
        with self.lock:
            return {(r[0], r[1]): Look(*r[2:]) for r in self.db.execute("SELECT * FROM look2")}

    def forget(self, paths: list[str]) -> None:
        gone = set(paths)
        self.items = [i for i in self.items if i.path not in gone]
        for p in gone:
            self.by_path.pop(p, None)
        with self.lock:
            for table in ("thumb", "look2", "searched", "face", "scene", "clip", "frame", "page", "example"):
                self.db.executemany(f"DELETE FROM {table} WHERE path=?", [(p,) for p in gone])
            self.db.commit()

    def clear_cache(self) -> None:
        with self.lock:
            for table in ("thumb", "look2", "scene", "clip", "frame", "page"):
                self.db.execute(f"DELETE FROM {table}")
            self.db.commit()
            self.db.execute("VACUUM")

    # --- what photos show ---
    def scene_levels(self) -> dict[tuple[str, int], int]:
        with self.lock:
            return {(p, s): 2 if done else 1 for p, s, done in self.db.execute("SELECT path, size, corners IS NOT NULL FROM scene")}

    def add_scenes(self, found: dict[Item, object], step: int) -> None:
        with self.lock:
            if step == 1:
                self.db.executemany("INSERT OR REPLACE INTO scene (path, size, middle) VALUES (?,?,?)",
                                    [(i.path, i.size, v.tobytes()) for i, v in found.items()])
            else:
                self.db.executemany("UPDATE scene SET corners=? WHERE path=? AND size=?",
                                    [(v.tobytes(), i.path, i.size) for i, v in found.items()])
            self.db.commit()

    def scene_rows(self) -> list[tuple[str, int, bytes, bytes | None]]:
        with self.lock:
            return self.db.execute("SELECT path, size, middle, corners FROM scene").fetchall()

    # --- videos ---
    def clips(self) -> set[tuple[str, int]]:
        with self.lock:
            return set(self.db.execute("SELECT path, size FROM clip"))

    def add_clip(self, i: Item, frames: list[tuple[int, bytes, object]]) -> None:
        """(milliseconds, small picture, numbers) of each frame. None at all: could not be read, and is not tried again."""
        with self.lock:
            self.db.execute("DELETE FROM frame WHERE path=?", (i.path,))
            self.db.execute("INSERT OR REPLACE INTO clip VALUES (?,?)", (i.path, i.size))
            self.db.executemany("INSERT INTO frame VALUES (?,?,?,?,?)", [(i.path, i.size, ms, v.tobytes(), jpg) for ms, jpg, v in frames])
            self.db.commit()

    def frame_rows(self) -> list[tuple[str, int, int, bytes]]:
        with self.lock:
            return self.db.execute("SELECT path, size, ms, seen FROM frame ORDER BY path, ms").fetchall()

    def frame(self, i: Item, ms: int) -> bytes | None:
        with self.lock:
            row = self.db.execute("SELECT jpg FROM frame WHERE path=? AND size=? AND ms=?", (i.path, i.size, ms)).fetchone()
        return row and row[0]

    def clear_clips(self) -> None:
        self._empty("clip", "frame")

    # --- text in pictures ---
    def pages(self) -> dict[tuple[str, int], str]:
        """What each picture that was read is about: "code", "card", "identity" or nothing."""
        with self.lock:
            return {(p, s): label for p, s, label in self.db.execute("SELECT path, size, label FROM page")}

    def add_pages(self, found: dict[Item, tuple[str, str, bytes]]) -> None:
        with self.lock:
            self.db.executemany("INSERT OR REPLACE INTO page VALUES (?,?,?,?,?)",
                                [(i.path, i.size, label, text, places) for i, (text, label, places) in found.items()])
            self.db.commit()

    def text_rows(self) -> list[tuple[tuple[str, int], str]]:
        with self.lock:
            return [((p, s), body) for p, s, body in self.db.execute("SELECT path, size, body FROM page WHERE body != ''")]

    def page_of(self, i: Item) -> tuple[str, bytes]:
        """The text of a picture, and for each line its four corners in 1/10000 of the picture."""
        with self.lock:
            row = self.db.execute("SELECT body, places FROM page WHERE path=? AND size=?", (i.path, i.size)).fetchone()
        return row or ("", b"")

    def clear_pages(self) -> None:
        self._empty("page")

    def _empty(self, *tables: str) -> None:
        with self.lock:
            for table in tables:
                self.db.execute(f"DELETE FROM {table}")
            self.db.commit()
            self.db.execute("VACUUM")
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # --- own categories ---
    def kinds(self) -> list[Kind]:
        with self.lock:
            rows = self.db.execute("SELECT id, name FROM kind ORDER BY name COLLATE NOCASE").fetchall()
            told = self.db.execute("SELECT kind, path, size, good FROM example").fetchall()
        return [Kind(n, name, [(p, s) for k, p, s, good in told if k == n and good],
                     {(p, s) for k, p, s, good in told if k == n and not good}) for n, name in rows]

    def add_kind(self, name: str) -> int:
        with self.lock:
            n = self.db.execute("INSERT INTO kind (name) VALUES (?)", (name,)).lastrowid
            self.db.commit()
        return n

    def teach(self, kind: int, items: list[Item], good: bool) -> None:
        """What is said later replaces what was said before."""
        with self.lock:
            self.db.executemany("INSERT OR REPLACE INTO example VALUES (?,?,?,?)", [(kind, i.path, i.size, int(good)) for i in items])
            self.db.commit()

    def rename_kind(self, kind: int, name: str) -> None:
        with self.lock:
            self.db.execute("UPDATE kind SET name=? WHERE id=?", (name, kind))
            self.db.commit()

    def drop_kind(self, kind: int) -> None:
        with self.lock:
            self.db.execute("DELETE FROM kind WHERE id=?", (kind,))
            self.db.execute("DELETE FROM example WHERE kind=?", (kind,))
            self.db.commit()

    # --- faces ---
    def faced(self) -> dict[tuple[str, int], int]:
        """How many faces each photo has. Photos where nobody looked for faces are missing."""
        with self.lock:
            return {(p, s): n for p, s, n in self.db.execute(
                "SELECT path, size, (SELECT COUNT(*) FROM face f WHERE f.path=s.path AND f.size=s.size) FROM searched s")}

    def searched(self) -> set[tuple[str, int]]:
        with self.lock:
            return set(self.db.execute("SELECT path, size FROM searched"))

    def add_faces(self, found: dict[Item, list]) -> None:
        if not found:
            return
        with self.lock:
            for i, faces in found.items():
                self.db.execute("DELETE FROM face WHERE path=?", (i.path,))
                self.db.execute("INSERT OR REPLACE INTO searched VALUES (?,?)", (i.path, i.size))
                self.db.executemany("INSERT INTO face (path, size, x, y, w, h, pixels, print, jpg) VALUES (?,?,?,?,?,?,?,?,?)",
                                    [(i.path, i.size, f.x, f.y, f.w, f.h, f.size, f.print.tobytes(), f.jpg) for f in faces])
            self.db.commit()

    def face_rows(self) -> tuple[list[tuple], list[int], set[tuple[int, int]]]:
        """(id, path, pixels, person, print) of every face; people to keep; faces taken out of a person."""
        with self.lock:
            return (self.db.execute("SELECT id, path, pixels, person, print FROM face ORDER BY id").fetchall(),
                    [r[0] for r in self.db.execute("SELECT id FROM person WHERE kept=1")],
                    set(self.db.execute("SELECT face, person FROM apart")))

    def set_people(self, kept: dict[int, tuple[list[int], int]], new: list[tuple[list[int], int]]) -> None:
        with self.lock:
            self.db.execute("UPDATE face SET person=NULL")
            self.db.execute("DELETE FROM person WHERE kept=0")
            for person, (faces, cover) in kept.items():
                self.db.executemany("UPDATE face SET person=? WHERE id=?", [(person, f) for f in faces])
                self.db.execute("UPDATE person SET cover=? WHERE id=?", (cover, person))
            for faces, cover in new:
                person = self.db.execute("INSERT INTO person (cover) VALUES (?)", (cover,)).lastrowid
                self.db.executemany("UPDATE face SET person=? WHERE id=?", [(person, f) for f in faces])
            self.db.commit()

    def people(self) -> list[Person]:
        """Most photos first. Named people always come before others."""
        with self.lock:
            rows = self.db.execute(
                "SELECT p.id, p.name, p.hidden, COUNT(DISTINCT f.path), COALESCE((SELECT jpg FROM face WHERE id=p.cover "
                "AND person=p.id), MAX(f.jpg)) FROM person p JOIN face f ON f.person=p.id GROUP BY p.id").fetchall()
        return sorted((Person(*r) for r in rows), key=lambda p: (not p.name, -p.photos, p.id))

    def paths_of(self, person: int) -> set[str]:
        with self.lock:
            return {r[0] for r in self.db.execute("SELECT path FROM face WHERE person=?", (person,))}

    def faces_in(self, item: Item) -> list[tuple]:
        """(x, y, w, h, person or None, name) of the faces in one photo."""
        with self.lock:
            return self.db.execute("SELECT x, y, w, h, p.id, COALESCE(p.name, '') FROM face f LEFT JOIN person p ON p.id=f.person "
                                   "WHERE f.path=? AND f.size=?", (item.path, item.size)).fetchall()

    def name_person(self, person: int, name: str) -> None:
        with self.lock:
            self.db.execute("UPDATE person SET name=?, kept=1 WHERE id=?", (name, person))
            self.db.commit()

    def hide_person(self, person: int, hidden: bool) -> None:
        with self.lock:
            self.db.execute("UPDATE person SET hidden=?, kept=1 WHERE id=?", (int(hidden), person))
            self.db.commit()

    def merge_people(self, keep: int, other: int) -> None:
        with self.lock:
            self.db.execute("UPDATE person SET kept=1, name=CASE WHEN name='' THEN (SELECT name FROM person WHERE id=?) ELSE "
                            "name END WHERE id=?", (other, keep))
            self.db.execute("UPDATE face SET person=? WHERE person=?", (keep, other))
            self.db.execute("DELETE FROM apart WHERE person=?", (other,))
            self.db.execute("DELETE FROM person WHERE id=?", (other,))
            self.db.commit()

    def not_person(self, person: int, paths: list[str]) -> None:
        with self.lock:
            for p in paths:
                self.db.execute("INSERT OR IGNORE INTO apart SELECT id, person FROM face WHERE person=? AND path=?", (person, p))
                self.db.execute("UPDATE face SET person=NULL WHERE person=? AND path=?", (person, p))
            self.db.execute("UPDATE person SET kept=1 WHERE id=?", (person,))
            self.db.commit()

    def clear_faces(self) -> None:
        with self.lock:
            for table in ("face", "person", "apart", "searched"):
                self.db.execute(f"DELETE FROM {table}")
            self.db.commit()
            self.db.execute("VACUUM")

    # --- transfer ---
    def looker(self) -> Looker | None:
        """The fast way: a helper on the phone. None if this phone does not allow it."""
        if not self.helper_works:
            return None
        try:
            return Looker(self.phone, THUMB)
        except (HelperError, OSError):
            self.helper_works = False
            return None

    def cost(self, i: Item) -> int:
        """Bytes to expect over the cable or Wi-Fi."""
        return 60_000 if (i.video, i.id) in self.ready or not self._direct(i) else i.size

    @staticmethod
    def _direct(i: Item) -> bool:
        return not i.video and i.mime in _READABLE and i.size <= MAX_PULL

    def batches(self, items: list[Item], count: int = 16, total: int = 6 * 2 ** 20) -> list[list[Item]]:
        # Previews the phone must make are slow and may hang on a damaged file: keep them apart.
        slow = [i for i in items if (i.video, i.id) not in self.ready and not self._direct(i)]
        apart = set(slow)
        out, size = [], 0
        for i in items:
            if i in apart:
                continue
            c = self.cost(i)
            if not out or len(out[-1]) >= count or size + c > total:
                out.append([])
                size = 0
            out[-1].append(i)
            size += c
        return out + [slow[k:k + 2] for k in range(0, len(slow), 2)]

    def fetch_all(self, items: list[Item], limit: int = WORK, whole: bool = False) -> dict[Item, QImage]:
        """Like fetch, but one damaged or vanished file cannot take its neighbours down."""
        got = self.fetch(items, limit, whole)
        if len(items) > 1:
            for i in items:
                if i not in got:
                    got |= self.fetch([i], limit, whole)
        return got

    def fetch(self, items: list[Item], limit: int = WORK, whole: bool = False) -> dict[Item, QImage]:
        """Get decoded previews in one round trip. `whole`: never the small ones the phone keeps, if there is a choice."""
        root, lines = f"/storage/emulated/{self.user}", []
        for n, i in enumerate(items):
            if (i.video, i.id) in self.ready and not (whole and self._direct(i)):
                lines.append(f"ao_get {n} {root}/{'Movies' if i.video else 'Pictures'}/.thumbnails/{i.id}.jpg")
            elif self._direct(i):
                lines.append(f"ao_get {n} {shlex.quote(i.path)}")
            elif i.id > 0:  # videos and formats Qt cannot read: the phone makes the preview
                lines.append(f"ao_make {i.id} {'video' if i.video else 'images'} {self.user}")
        if not lines:
            return {}
        frames = parse_frames(self.phone.read_bytes(_SEND + "; ".join(lines), 90))
        by_id, out = {i.id: i for i in items if i.id > 0 and not self._direct(i)}, {}
        for key, raw in frames.items():
            i = items[key] if key < len(items) else by_id.get(key)
            image = decode(raw, limit) if i else None
            if image:
                out[i] = image
        return out
