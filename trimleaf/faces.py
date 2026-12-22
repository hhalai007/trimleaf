"""Finds faces in photos and groups them into people. Everything runs on this computer.

1. Look for faces in the small previews the analyzer already saved (a few milliseconds each).
2. Only for photos with faces, ask the phone for the faces themselves, cut out and in detail.
3. Turn each face into 128 numbers that are close together for the same person, and group those.

Models: YuNet (MIT) finds faces, SFace (Apache 2.0) tells them apart. Both come from OpenCV's model zoo.
"""
from __future__ import annotations

import hashlib
import os
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, NamedTuple

import numpy as np

from .media import Item, Library, encode
from .onphone import CROP, HelperError, Looker
from .paths import HOME

FOLDER = HOME / "models"
_ZOO = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
MODELS = {  # file: (address, sha256)
    "yunet.onnx": (_ZOO + "face_detection_yunet/face_detection_yunet_2023mar.onnx",
                   "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "sface.onnx": (_ZOO + "face_recognition_sface/face_recognition_sface_2021dec.onnx",
                   "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79")}

FIRST, SURE = 0.6, 0.8  # how certain the detector must be: in the preview, then in the detailed cut-out
MOST = 24               # faces per photo; crowds beyond that are strangers
CLEAR = 40              # pixels; smaller faces may join a person but never start or connect one
SAME = 0.45             # average likeness needed to be one person
JOIN = 0.47             # likeness needed to join a person that exists
EDGE = 2048             # largest size a photo is decoded at to cut faces out
THREADS = max(2, min(8, (os.cpu_count() or 4) - 2))


class Face(NamedTuple):
    x: float            # box, as shares of the upright photo
    y: float
    w: float
    h: float
    size: float         # width in real pixels
    print: np.ndarray   # 128 numbers, length 1
    jpg: bytes          # the cut-out


def installed() -> bool:
    return all((FOLDER / name).is_file() for name in MODELS)


def download(progress: Callable[[int], None] = lambda done: None) -> None:
    """Fetch the models (39 MB). Only a file with the expected fingerprint is kept."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    done = 0
    for name, (address, wanted) in MODELS.items():
        if (FOLDER / name).is_file():
            continue
        parts = []
        with urllib.request.urlopen(address, timeout=60) as r:
            while part := r.read(1 << 18):
                parts.append(part)
                done += len(part)
                progress(done)
                if done > 60_000_000:
                    raise RuntimeError("The download is larger than expected.")
        data = b"".join(parts)
        if hashlib.sha256(data).hexdigest() != wanted:
            raise RuntimeError("The download was damaged or changed. Nothing was saved; please try again.")
        temporary = FOLDER / (name + ".part")
        temporary.write_bytes(data)
        temporary.replace(FOLDER / name)


class Nets:
    """The two models, one copy per thread: they are not safe to share."""
    _own = threading.local()

    def __init__(self):
        os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
        try:
            import cv2
        except ImportError as e:
            raise RuntimeError("Face search needs OpenCV: pip install opencv-python-headless") from e
        self.cv2 = cv2
        cv2.setNumThreads(1)  # we already use one thread per core
        self.finder = cv2.FaceDetectorYN.create(str(FOLDER / "yunet.onnx"), "", (256, 256), FIRST, 0.3, 500)
        self.reader = cv2.FaceRecognizerSF.create(str(FOLDER / "sface.onnx"), "")

    @classmethod
    def here(cls) -> "Nets":
        if getattr(cls._own, "folder", None) != FOLDER:
            cls._own.nets, cls._own.folder = cls(), FOLDER
        return cls._own.nets

    def picture(self, raw: bytes):
        return self.cv2.imdecode(np.frombuffer(raw, np.uint8), self.cv2.IMREAD_COLOR)

    def find(self, image, sure: float) -> np.ndarray:
        self.finder.setInputSize((image.shape[1], image.shape[0]))
        self.finder.setScoreThreshold(sure)
        found = self.finder.detect(image)[1]
        return found if found is not None else np.zeros((0, 15), np.float32)

    def spots(self, preview: bytes) -> tuple[list[tuple[float, float, float, float]], int]:
        """Boxes of likely faces in a small preview, as shares of its size, largest first.

        Also the photo size (longer edge) at which even the smallest of them fills its cut-out.
        """
        image = self.picture(preview)
        if image is None:
            return [], 0
        h, w = image.shape[:2]
        # Doubling the preview finds 95% of faces 10 pixels wide, instead of 10%.
        found = self.find(self.cv2.resize(image, (w * 2, h * 2), interpolation=self.cv2.INTER_LINEAR), FIRST)
        boxes = [(float(f[0]) / w / 2, float(f[1]) / h / 2, float(f[2]) / w / 2, float(f[3]) / h / 2)
                 for f in found if max(f[2], f[3]) >= 16]
        boxes = sorted(boxes, key=lambda b: -b[2] * b[3])[:MOST]
        share = min((max(b[2] * w, b[3] * h) / max(w, h) for b in boxes), default=1)
        return boxes, int(min(EDGE, max(256, CROP / 1.8 / share)))

    def study(self, crop: np.ndarray):
        """The face in the middle of a cut-out: its numbers, and its width as a share of the cut-out."""
        found = self.find(crop, SURE)
        side = crop.shape[0]
        middle = [f for f in found if abs(f[0] + f[2] / 2 - side / 2) < side * .2
                  and abs(f[1] + f[3] / 2 - side / 2) < side * .2]
        if not middle:
            return None
        f = max(middle, key=lambda f: f[2] * f[3])
        v = self.reader.feature(self.reader.alignCrop(crop, f))[0].astype(np.float32)
        return v / max(1e-9, float(np.linalg.norm(v))), float(f[2]) / side


# --- grouping ------------------------------------------------------------------------

def group(prints: np.ndarray, photos: np.ndarray, clear: np.ndarray, same: float = SAME, join: float = JOIN) -> np.ndarray:
    """A group number per face, or -1 for faces that fit nobody.

    Joins the most alike first, and two groups only when their faces are alike on average, so one
    chance resemblance cannot chain two people together. Two faces in one photo are never one person.
    """
    n = len(prints)
    out = np.full(n, -1, np.int64)
    strong = np.flatnonzero(clear)
    if not len(strong):
        return out
    x = prints[strong].astype(np.float32)
    pairs = []
    for at in range(0, len(x), 2048):
        likeness = x[at:at + 2048] @ x[at:].T
        rows, cols = np.nonzero(likeness >= same)
        keep = cols > rows
        rows, cols = rows[keep], cols[keep]
        value = likeness[rows, cols]
        # The 40 best links of a face say all that is needed about it, even for someone in 10,000 photos.
        order = np.lexsort((-value, rows))
        rows, cols, value = rows[order], cols[order], value[order]
        first = np.searchsorted(rows, rows)
        keep = np.arange(len(rows)) - first < 40
        pairs.append(np.column_stack((value[keep], rows[keep] + at, cols[keep] + at)))
    pairs = np.concatenate(pairs)
    pairs = pairs[np.argsort(-pairs[:, 0], kind="stable")]
    parent = list(range(len(x)))
    total, size = list(x), [1] * len(x)
    seen = [{p} for p in photos[strong].tolist()]

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    refused = {}
    for a, b in pairs[:, 1:].astype(np.int64).tolist():
        a, b = root(a), root(b)
        if a == b:
            continue
        key = (a, b) if a < b else (b, a)
        state = (size[a], size[b]) if a < b else (size[b], size[a])
        if refused.get(key) == state:
            continue
        if float(total[a] @ total[b]) < same * size[a] * size[b] or not seen[a].isdisjoint(seen[b]):
            refused[key] = state
            continue
        if size[a] < size[b]:
            a, b = b, a
        parent[b] = a
        total[a] = total[a] + total[b]
        size[a] += size[b]
        seen[a] |= seen[b]
        seen[b] = None
    out[strong] = [root(i) for i in range(len(x))]
    # Small and unclear faces only join someone who is already there.
    weak = np.flatnonzero(~clear)
    ids = np.array([i for i in range(len(x)) if parent[i] == i and size[i] >= 2], np.int64)
    if len(weak) and len(ids):
        centres = np.stack([total[i] for i in ids])
        centres /= np.linalg.norm(centres, axis=1, keepdims=True)
        out[weak] = attach(prints[weak], photos[weak], centres, ids, {int(i): seen[i] for i in ids}, join)
    return out


def attach(prints, photos, centres, ids, seen: dict[int, set], join: float = JOIN) -> np.ndarray:
    """The person each face belongs to, or -1. Unsure between two people counts as nobody."""
    out = np.full(len(prints), -1, np.int64)
    if not len(prints) or not len(ids):
        return out
    best = []
    for at in range(0, len(prints), 4096):
        likeness = prints[at:at + 4096] @ centres.T
        top = likeness.argmax(1)
        value = likeness[np.arange(len(top)), top]
        likeness[np.arange(len(top)), top] = -1
        second = likeness.max(1)
        best += [(float(v), at + k, int(ids[t])) for k, (t, v, s) in enumerate(zip(top, value, second))
                 if v >= join and v - s >= 0.05]
    for _, k, person in sorted(best, reverse=True):
        if photos[k] not in seen[person]:
            seen[person].add(photos[k])
            out[k] = person
    return out


# --- searching photos ----------------------------------------------------------------

def scan(library: Library, items: list[Item], progress: Callable[[int, int], None], stopped: Callable[[], bool]) -> tuple[int, int]:
    """Find the faces in photos that have a preview and were not searched yet. Saves as it goes.

    Returns how many photos were searched, and how many could not be read.
    """
    known, seen = library.searched(), library.looks()
    todo = [i for i in items if not i.video and not i.screenshot and (i.path, i.size) in seen
            and (i.path, i.size) not in known]
    done = unread = breaks = 0
    looker = library.looker() if todo else None
    progress(0, len(todo))

    def look(pair):
        return pair[0], Nets.here().spots(pair[1])

    def study(item, boxes, strip, width, height):
        nets = Nets.here()
        image = nets.picture(strip)
        out = []
        if image is None or image.shape[0] < CROP * len(boxes):
            return item, None
        for n, (x, y, w, h) in enumerate(boxes):
            crop = image[n * CROP:(n + 1) * CROP].copy()
            got = nets.study(crop)
            if got:
                real = got[1] * 1.8 * max(w * width, h * height) * min(1, EDGE / max(width, height, 1))
                jpg = nets.cv2.imencode(".jpg", crop, [nets.cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
                out.append(Face(x, y, w, h, real, got[0], jpg))
        return item, out
    try:
        with ThreadPoolExecutor(THREADS) as pool:
            for at in range(0, len(todo), 400):
                if stopped():
                    break
                part = todo[at:at + 400]
                previews = library.cached(part)
                spots = {i: s for i, s in pool.map(look, previews.items())}
                results = {i: [] for i, (boxes, _) in spots.items() if not boxes}
                left = {i: s for i, s in spots.items() if s[0]}
                unread += len(part) - len(previews)
                jobs = []

                def collect():
                    nonlocal unread
                    for job in jobs:
                        i, faces = job.result()
                        if faces is None:
                            unread += 1
                        else:
                            results[i] = faces
                    jobs.clear()
                    library.add_faces(results)
                    results.clear()
                while left and not stopped():
                    before = len(left)
                    if not library.helper_works:
                        for i in list(left):
                            if stopped():
                                break
                            boxes, edge = left.pop(i)
                            strip, width, height = _cut_here(library, i, boxes, edge)
                            if strip:
                                jobs.append(pool.submit(study, i, boxes, strip, width, height))
                            else:
                                unread += 1
                        break
                    try:
                        looker = looker or Looker(library.phone)
                        kinds = {i: f"f{edge}:" + ";".join(",".join(str(round(v * 10000)) for v in b) for b in boxes)
                                 for i, (boxes, edge) in left.items()}
                        for i, strip, info in looker.run(list(left), stopped, kinds=kinds):
                            boxes, _ = left.pop(i)
                            if info:
                                jobs.append(pool.submit(study, i, boxes, strip, info.width, info.height))
                            else:
                                unread += 1
                    except HelperError as e:
                        if looker:
                            looker.close()
                        looker = None
                        if e.stuck:
                            for i in list(left)[:8]:
                                del left[i]
                                unread += 1
                        breaks = breaks + 1 if len(left) == before else 0
                        if breaks >= 4:
                            raise RuntimeError("The phone stopped answering. Check the connection; what was done is "
                                               "kept.") from e
                    finally:
                        collect()
                collect()
                done += len(part) - len(left)
                progress(done, len(todo))
    finally:
        if looker:
            looker.close()
    return done, unread


def _cut_here(library: Library, item: Item, boxes, edge: int):
    """What the helper does, for phones that do not allow it."""
    image = library.fetch([item], edge).get(item)
    if image is None:
        return b"", 0, 0
    cv2 = Nets.here().cv2
    full = Nets.here().picture(encode(image, edge, 92))
    height, width = full.shape[:2]
    strip = []
    for x, y, w, h in boxes:
        side = max(4, 1.8 * max(w * width, h * height))
        centre = ((x + w / 2) * width, (y + h / 2) * height)
        crop = cv2.getRectSubPix(full, (round(side), round(side)), centre)
        strip.append(cv2.resize(crop, (CROP, CROP), interpolation=cv2.INTER_AREA if side > CROP else cv2.INTER_LINEAR))
    return cv2.imencode(".jpg", np.vstack(strip), [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes(), width, height


# --- people --------------------------------------------------------------------------

def arrange(library: Library) -> None:
    """Sort all faces into people. People the user named or corrected keep their faces and only gain new ones."""
    rows, kept, apart = library.face_rows()
    if not rows:
        library.set_people({}, [])
        return
    ids = np.array([r[0] for r in rows])
    names: dict = {}
    photos = np.array([names.setdefault(r[1], len(names)) for r in rows])
    clear = np.array([r[2] >= CLEAR for r in rows])
    known = set(kept)
    person = np.array([r[3] if r[3] in known else -1 for r in rows], np.int64)
    prints = np.frombuffer(b"".join(r[4] for r in rows), np.float32).reshape(len(rows), -1)
    if kept:
        there = [p for p in kept if (person == p).any()]
        if there:
            centres = np.stack([prints[person == p].mean(0) for p in there])
            centres /= np.linalg.norm(centres, axis=1, keepdims=True)
            free = np.flatnonzero(person < 0)
            got = attach(prints[free], photos[free], centres, there, {p: set(photos[person == p].tolist()) for p in there})
            for k, p in zip(free, got):
                if p >= 0 and (int(ids[k]), int(p)) not in apart:
                    person[k] = p
    free = np.flatnonzero(person < 0)
    groups = group(prints[free], photos[free], clear[free])
    fresh: dict[int, list[int]] = {}
    for k, g in zip(free.tolist(), groups.tolist()):
        if g >= 0:
            fresh.setdefault(g, []).append(k)
    covers = {}
    new = []
    for members in fresh.values():
        if len(members) >= 2:
            new.append(([int(ids[k]) for k in members], _cover(members, prints, rows)))
    for p in set(person[person >= 0].tolist()):
        members = np.flatnonzero(person == p).tolist()
        covers[int(p)] = ([int(ids[k]) for k in members], _cover(members, prints, rows))
    library.set_people(covers, new)


def _cover(members: list[int], prints, rows) -> int:
    """The most typical of the clearer faces."""
    centre = prints[members].mean(0)
    return rows[max(members, key=lambda k: float(prints[k] @ centre) + min(rows[k][2], 160) / 400)][0]
