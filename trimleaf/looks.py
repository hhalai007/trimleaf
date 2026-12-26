"""Find similar, blurry and dark photos from their previews."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Callable

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage

from .media import THUMB, WORK, Item, Library, encode
from .onphone import HelperError, Look, Looker

BLURRY, DARK, FLAT = 20.0, 22.0, 6.0


def _bits(m: np.ndarray) -> int:
    # Signed, because SQLite integers are.
    return int(np.packbits(m).view(">i8")[0])


def look(image: QImage) -> Look:
    """The same measures as helper/Looker.java, for phones where that cannot run."""
    if max(image.width(), image.height()) > WORK:
        image = image.scaled(WORK, WORK, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    h, w = image.height(), image.width()
    rgb = np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8)
    rgb = rgb.reshape(h, image.bytesPerLine())[:, :w * 4].reshape(h, w, 4)[:, :, :3].astype(np.int16)  # B, G, R
    g = (rgb[:, :, 2] * 11 + rgb[:, :, 1] * 16 + rgb[:, :, 0] * 5) >> 5
    span = rgb.max(axis=2) - rgb.min(axis=2)

    small = np.array([[g[y * h // 9:max(y * h // 9 + 1, (y + 1) * h // 9),
                         x * w // 9:max(x * w // 9 + 1, (x + 1) * w // 9)].mean() for x in range(9)] for y in range(9)])
    h1 = _bits((small[:8, 1:] > small[:8, :-1]).ravel())
    h2 = _bits((small[1:, :8] > small[:-1, :8]).ravel())
    sharp = 99.0
    if min(w, h) >= 24:
        edges = np.abs(4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:])
        # Judge the sharpest part: a portrait with a soft background is not a blurry photo.
        tiles = [np.percentile(t, 98) for row in np.array_split(edges, 4) for t in np.array_split(row, 4, axis=1)]
        sharp = float(np.sort(tiles)[-3])
    same = (g[:-1, :-1] == g[:-1, 1:]) & (g[:-1, :-1] == g[1:, :-1]) if min(w, h) > 1 else np.ones(1, bool)
    paper = text = 0.0
    bh, bw = h // 16, w // 16
    if bh and bw:
        def blocks(m):
            return m[:bh * 16, :bw * 16].reshape(bh, 16, bw, 16).swapaxes(1, 2).reshape(-1, 256)
        gb, white = blocks(g), blocks((g >= 140) & (span <= 38))
        bright = white.sum(axis=1)
        level = (gb * white).sum(axis=1) / np.maximum(bright, 1) - 35
        ink = (gb < level[:, None]).sum(axis=1)
        is_paper = bright >= 128
        paper, text = float(is_paper.mean()), float((is_paper & (ink >= 8) & (ink <= 115)).mean())
    return Look(h1, h2, sharp, float(g.mean()), float(g.std()), paper, text, float(same.mean()), float(span.mean()))


def analyze(library: Library, items: list[Item], progress: Callable[[int, int], None],
            stopped: Callable[[], bool]) -> tuple[int, int]:
    """Look at photos not seen before. Saves as it goes, so stopping loses nothing.

    Returns how many were looked at, and how many of those could not be read.
    """
    seen = library.looks()
    todo = [i for i in items if not i.video and (i.path, i.size) not in seen]
    progress(0, len(todo))
    if not todo:
        return 0, 0
    looker = library.looker()
    return _on_phone(library, looker, todo, progress, stopped) if looker else _here(library, todo, progress, stopped)


def _on_phone(library, looker, todo, progress, stopped) -> tuple[int, int]:
    left = dict.fromkeys(todo)
    unread, idle_breaks, thumbs, found = 0, 0, {}, {}

    def save():
        library.store(thumbs, found)
        thumbs.clear()
        found.clear()
        progress(len(todo) - len(left), len(todo))
    try:
        while left and not stopped():
            before = len(left)
            try:
                looker = looker or Looker(library.phone, THUMB)
                for i, jpg, seen in looker.run(list(left), stopped):
                    del left[i]
                    if seen:
                        thumbs[i], found[i] = jpg, seen
                    else:
                        unread += 1
                    if len(thumbs) >= 60:
                        save()
            except HelperError as e:
                if looker:
                    looker.close()
                looker = None
                if e.stuck:  # one of the oldest unanswered files hangs the decoder: leave those out
                    for i in list(left)[:8]:
                        del left[i]
                        unread += 1
                idle_breaks = idle_breaks + 1 if len(left) == before else 0
                if idle_breaks >= 4:
                    raise RuntimeError("The phone stopped answering. Check the connection; what was done is kept.") from e
    finally:
        save()
        if looker:
            looker.close()
    return len(todo) - len(left), unread


def _here(library, todo, progress, stopped) -> tuple[int, int]:
    """The slower way: fetch pictures and measure them on this computer."""
    # The phone's ready-made previews first: most results in the least time.
    todo = sorted(todo, key=lambda i: library.cost(i) > 100_000)
    done, failures, unread = 0, 0, 0

    def work(batch):
        images = library.fetch_all(batch)
        return len(batch), {i: encode(m) for i, m in images.items()}, {i: look(m) for i, m in images.items()}
    queue = iter(library.batches(todo))
    with ThreadPoolExecutor(4) as pool:
        running = {pool.submit(work, b) for b in (next(queue, None) for _ in range(6)) if b}
        while running:
            finished, running = wait(running, return_when=FIRST_COMPLETED)
            for f in finished:
                size, thumbs, looks = f.result()
                library.store(thumbs, looks)
                done += size
                unread += size - len(looks)
                failures = 0 if looks else failures + 1
                if failures >= 6:
                    raise RuntimeError("The phone stopped sending photos. Check the connection; what was done is kept.")
                batch = None if stopped() else next(queue, None)
                if batch:
                    running.add(pool.submit(work, batch))
            progress(done, len(todo))
    return done, unread


def _taken_here(i: Item, v: Look) -> bool:
    return bool(v.camera) or "/dcim/camera" in i.path.lower()


def documents(items: list[Item], looks: dict) -> list[Item]:
    """Photos of paper: receipts, forms, pages, whiteboards."""
    return [i for i in items if not i.video and not i.screenshot and (v := looks.get((i.path, i.size)))
            and v.text >= 0.28 and v.paper >= 0.5]


def graphics(items: list[Item], looks: dict) -> list[Item]:
    """Drawn or designed, not photographed: memes, posters, cards, forwarded screenshots."""
    paper = set(documents(items, looks))
    return [i for i in items if not i.video and not i.screenshot and (v := looks.get((i.path, i.size)))
            and v.flat >= 0.3 and v.contrast >= FLAT and not _taken_here(i, v) and i not in paper]


def blurry(items: list[Item], looks: dict) -> list[Item]:
    """Blurriest first. Dark and plain pictures have no edges to judge, so they are left out."""
    found = [(v[2], i) for i in items if not i.video and not i.screenshot
             and (v := looks.get((i.path, i.size))) and v[2] < BLURRY and v[3] >= DARK and v[4] >= FLAT]
    return [i for _, i in sorted(found, key=lambda x: x[0])]


def dark(items: list[Item], looks: dict) -> list[Item]:
    return [i for i in items if not i.video and (v := looks.get((i.path, i.size))) and (v[3] < DARK or v[4] < FLAT)]


def similar(items: list[Item], looks: dict, distance: int = 9, faces: dict | None = None) -> list[list[Item]]:
    """Groups of near-identical photos, best one first; most space to win first.

    Every member is compared with the group's first photo, so groups cannot drift from A to B to C.
    """
    use = [(i, v) for i in items if not i.video and not i.screenshot  # chats all look alike
           and (v := looks.get((i.path, i.size))) and v[4] >= FLAT]
    if len(use) < 2:
        return []
    h1 = np.array([v[0] for _, v in use], np.int64).view(np.uint64)
    h2 = np.array([v[1] for _, v in use], np.int64).view(np.uint64)
    # Turned photos: the library may list the size before turning, so compare the longer side to the shorter.
    shape = np.array([(max(i.width, i.height) / min(i.width, i.height) if i.width and i.height else 0) for i, _ in use])
    free, groups = np.ones(len(use), bool), []
    for n in range(len(use) - 1):
        if not free[n]:
            continue
        near = np.bitwise_count(h1[n + 1:] ^ h1[n]) + np.bitwise_count(h2[n + 1:] ^ h2[n]) <= distance
        near &= free[n + 1:]
        if not near.any():
            continue
        if shape[n]:
            near &= (shape[n + 1:] == 0) | (np.abs(shape[n + 1:] - shape[n]) < 0.05)
        hits = np.flatnonzero(near) + n + 1
        if len(hits):
            free[hits] = False
            members = [use[n], *(use[k] for k in hits)]
            # Best = not blurry, then most visible faces, then most pixels, then sharpest, then the larger file.
            # Pixels only count when known for all, or a photo not indexed yet would lose unfairly.
            known = all(m[0].width and m[0].height for m in members)
            members.sort(key=lambda m: (m[1][2] < BLURRY, -(faces or {}).get((m[0].path, m[0].size), 0), -(m[0].width * m[0].height) if known else 0,
                                        -round(m[1][2] / 4), -m[0].size))
            groups.append([i for i, _ in members])
    return sorted(groups, key=lambda g: -sum(i.size for i in g[1:]))


KEEP = {"best": "Trimleaf's suggestion", "old": "The oldest", "new": "The newest", "big": "The largest file",
        "camera": "The one in the camera folder", "chat": "The one outside WhatsApp"}


def keep_first(group: list[Item], rule: str) -> list[Item]:
    """The same photos, with the one that the rule keeps in front."""
    order = {"old": lambda i: i.taken, "new": lambda i: -i.taken, "big": lambda i: -i.size, "camera": lambda i: not i.camera,
             "chat": lambda i: i.whatsapp}.get(rule)
    return sorted(group, key=order) if order else group
