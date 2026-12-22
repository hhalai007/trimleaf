"""Finds faces in photos and groups them into people. Everything runs on this computer.

1. Look for faces in the small previews the analyzer already saved (a few milliseconds each).
2. Only for photos with faces, ask the phone for the faces themselves, cut out and in detail.
3. Turn each face into 128 numbers that are close together for the same person, and group those.

Models: YuNet (MIT) finds faces, SFace (Apache 2.0) tells them apart. Both come from OpenCV's model zoo.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, NamedTuple

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter, QTransform

from . import vision
from .media import Item, Library, encode
from .onphone import CROP, HelperError, Looker
from .vision import THREADS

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


class Face(NamedTuple):
    x: float            # box, as shares of the upright photo
    y: float
    w: float
    h: float
    size: float         # width in real pixels
    print: np.ndarray   # 128 numbers, length 1
    jpg: bytes          # the cut-out


SIDE = 640                  # the finder's fixed picture size
PER_ROW = 3                 # cut-outs searched together in one such picture
# Where the eyes, nose and mouth corners belong in the picture that the reader expects.
_FACE = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]])


def installed() -> bool:
    return vision.installed(MODELS)


def download(progress: Callable[[int], None] = lambda done: None) -> None:
    vision.download(MODELS, progress)


def find(image: np.ndarray, sure: float) -> np.ndarray:
    """Faces in a 640 × 640 picture, most certain first: x, y, w, h, five points, certainty."""
    names = [f"{kind}_{step}" for step in (8, 16, 32) for kind in ("cls", "obj", "bbox", "kps")]
    out = vision.run("yunet.onnx", image[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32), names)
    found = []
    for n, step in enumerate((8, 16, 32)):
        kind, there, box, points = (x[0] for x in out[n * 4:n * 4 + 4])
        score = np.sqrt(np.clip(kind[:, 0], 0, 1) * np.clip(there[:, 0], 0, 1))
        keep = np.flatnonzero(score >= sure)
        row, column = np.divmod(keep, SIDE // step)
        middle = np.column_stack((column, row))
        size = np.exp(box[keep, 2:]) * step
        corner = (middle + box[keep, :2]) * step - size / 2
        marks = (points[keep] + np.tile(middle, 5)) * step
        found.append(np.column_stack((corner, size, marks, score[keep])))
    f = np.concatenate(found)
    f = f[np.argsort(-f[:, 14])]
    out = []
    while len(f):  # keep the most certain of overlapping boxes
        best, f = f[0], f[1:]
        out.append(best)
        low, high = np.maximum(f[:, :2], best[:2]), np.minimum(f[:, :2] + f[:, 2:4], best[:2] + best[2:4])
        shared = np.prod(np.clip(high - low, 0, None), axis=1)
        f = f[shared <= 0.3 * (f[:, 2] * f[:, 3] + best[2] * best[3] - shared)]
    return np.array(out).reshape(-1, 15)


def read(image: np.ndarray, face: np.ndarray) -> np.ndarray:
    """The 128 numbers of a face, after turning and scaling it into the expected position."""
    points = face[4:14].reshape(5, 2)
    here, there = points.mean(0), _FACE.mean(0)
    a, b = points - here, _FACE - there
    u, d, v = np.linalg.svd(b.T @ a / 5)
    flip = np.diag([1.0, np.sign(np.linalg.det(u) * np.linalg.det(v))])
    turn, scale = u @ flip @ v, (d * np.diag(flip)).sum() / a.var(0).sum()
    m = scale * turn
    move = there - m @ here
    h, w = image.shape[:2]
    raw = np.ascontiguousarray(image)
    whole = QImage(raw.data, w, h, w * 3, QImage.Format.Format_RGB888)
    face = QImage(112, 112, QImage.Format.Format_RGB888)
    face.fill(0)
    p = QPainter(face)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    # Qt counts from the corner of a pixel, the models from its middle.
    p.setTransform(QTransform.fromTranslate(-.5, -.5) * QTransform(m[0, 0], m[1, 0], m[0, 1], m[1, 1], move[0], move[1])
                   * QTransform.fromTranslate(.5, .5))
    p.drawImage(0, 0, whole)
    p.end()
    total = vision.pixels(face).astype(np.float32)
    v = vision.run("sface.onnx", total.transpose(2, 0, 1)[None])[0][0].astype(np.float32)
    return v / max(1e-9, float(np.linalg.norm(v)))


def spots(preview: bytes) -> tuple[list[tuple[float, float, float, float]], int]:
    """Boxes of likely faces in a small preview, as shares of its size, largest first.

    Also the photo size (longer edge) at which even the smallest of them fills its cut-out.
    """
    image = vision.picture(preview)
    if image is None:
        return [], 0
    w, h = image.width(), image.height()
    scale = SIDE / max(w, h)  # enlarging the preview finds far more small faces
    wide, tall = max(1, round(w * scale)), max(1, round(h * scale))
    canvas = np.zeros((SIDE, SIDE, 3), np.uint8)
    canvas[:tall, :wide] = vision.part(image, 0, 0, w, h, wide, tall)
    boxes = [(float(f[0]) / wide, float(f[1]) / tall, float(f[2]) / wide, float(f[3]) / tall)
             for f in find(canvas, FIRST) if max(f[2], f[3]) >= 8 * scale]
    boxes = sorted(boxes, key=lambda b: -b[2] * b[3])[:MOST]
    share = min((max(b[2] * w, b[3] * h) / max(w, h) for b in boxes), default=1)
    return boxes, int(min(EDGE, max(256, CROP / 1.8 / share)))


def study(crops: list[np.ndarray]) -> list[tuple[np.ndarray, float] | None]:
    """For each square cut-out the face in its middle: its numbers, and its width as a share of the cut-out."""
    out: list = [None] * len(crops)
    gap = CROP + 16
    for at in range(0, len(crops), PER_ROW ** 2):
        canvas = np.zeros((SIDE, SIDE, 3), np.uint8)
        group = crops[at:at + PER_ROW ** 2]
        for n, crop in enumerate(group):
            y, x = n // PER_ROW * gap, n % PER_ROW * gap
            canvas[y:y + CROP, x:x + CROP] = crop
        found = find(canvas, SURE)
        for n, crop in enumerate(group):
            corner = np.array([n % PER_ROW * gap, n // PER_ROW * gap])
            middle = [f for f in found if (np.abs(f[:2] + f[2:4] / 2 - corner - CROP / 2) < CROP * .2).all()]
            if middle:
                f = max(middle, key=lambda f: f[2] * f[3]).copy()
                f[4:14] -= np.tile(corner, 5)
                out[at + n] = read(crop, f), float(f[2]) / CROP
    return out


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
        return pair[0], spots(pair[1])

    def examine(item, boxes, strip, width, height):
        image = vision.picture(strip)
        out = []
        if image is None or image.height() < CROP * len(boxes):
            return item, None
        whole = vision.pixels(image)
        for n, got in enumerate(study([whole[n * CROP:(n + 1) * CROP] for n in range(len(boxes))])):
            if got:
                x, y, w, h = boxes[n]
                real = got[1] * 1.8 * max(w * width, h * height) * min(1, EDGE / max(width, height, 1))
                jpg = encode(image.copy(0, n * CROP, CROP, CROP), CROP, 85)
                out.append(Face(x, y, w, h, real, got[0], jpg))
        return item, out
    try:
        with ThreadPoolExecutor(THREADS) as pool:
            for at in range(0, len(todo), 400):
                if stopped():
                    break
                part = todo[at:at + 400]
                previews = library.cached(part)
                seen_there = dict(pool.map(look, previews.items()))
                results = {i: [] for i, (boxes, _) in seen_there.items() if not boxes}
                left = {i: s for i, s in seen_there.items() if s[0]}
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
                                jobs.append(pool.submit(examine, i, boxes, strip, width, height))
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
                                jobs.append(pool.submit(examine, i, boxes, strip, info.width, info.height))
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
    width, height = image.width(), image.height()
    strip = QImage(CROP, CROP * len(boxes), QImage.Format.Format_RGB888)
    p = QPainter(strip)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    for n, (x, y, w, h) in enumerate(boxes):
        side = max(4, round(1.8 * max(w * width, h * height)))
        cut = image.copy(round((x + w / 2) * width - side / 2), round((y + h / 2) * height - side / 2), side, side)
        p.drawImage(0, n * CROP, cut.scaled(CROP, CROP, transformMode=Qt.TransformationMode.SmoothTransformation))
    p.end()
    return encode(strip, CROP * len(boxes), 90), width, height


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
