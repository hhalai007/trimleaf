"""Finds videos, and the moment in them, by what they show. Uses the same model and numbers as the photo search.

The helper on the phone takes a few small frames out of each video, so the video itself is never copied.
"""
from __future__ import annotations

import math
from typing import Callable

import numpy as np

from . import scenes, vision
from .media import Item, Library, parse_frames
from .onphone import HelperError, Looker

MOST = 240              # frames of one video


def index(library: Library, items: list[Item], progress: Callable[[str, int, int], None], stopped: Callable[[], bool]) -> int:
    """Look at videos not seen before. Saves as it goes. Returns how many could not be read."""
    seen = library.clips()
    left = {i: f"c{MOST}" for i in items if i.video and (i.path, i.size) not in seen}
    total, unread, breaks, looker = len(left), 0, 0, None
    name = "Looking into videos:"
    progress(name, 0, total)
    try:
        while left and not stopped():
            before = len(left)
            try:
                looker = looker or Looker(library.phone)
                part = list(left)[:40]
                for i, raw, _ in looker.run(part, stopped, 100, left):
                    del left[i]
                    frames = parse_frames(raw)
                    found = [(ms, jpg, v) for ms, jpg in frames.items() if (v := scenes.glance(jpg)) is not None]
                    unread += not found
                    library.add_clip(i, found)
                    progress(name, total - len(left), total)
            except HelperError as e:
                if looker:
                    looker.close()
                looker = None
                if e.stuck:  # one of the two being read hangs the decoder: do not try them again
                    for i in list(left)[:2]:
                        del left[i]
                        library.add_clip(i, [])
                        unread += 1
                breaks = breaks + 1 if len(left) == before else 0
                if breaks >= 4:
                    raise RuntimeError("The phone stopped answering while looking into videos. What was done is kept.") from e
    finally:
        if looker:
            looker.close()
        vision.release("clip-vision.onnx")
    return unread


class Clips:
    """All frames of the videos looked at, in memory: half a KB each."""

    def __init__(self, library: Library):
        rows = library.frame_rows()
        self.keys = [(path, size) for path, size, _, _ in rows]
        self.ms = [r[2] for r in rows]
        self.seen = np.frombuffer(b"".join(r[3] for r in rows), np.int8).reshape(len(rows), scenes.SIZE)

    def search(self, text: str) -> dict[tuple[str, int], tuple[float, list[int]]]:
        """For each video: how well it fits, and its best moments, the best first."""
        if not self.keys:
            return {}
        s = scenes.Index._likeness(self.seen, scenes.meaning(text)[:, None])[:, 0].tolist()
        by: dict[tuple[str, int], list[tuple[int, float]]] = {}
        for key, ms, fits in zip(self.keys, self.ms, s):
            by.setdefault(key, []).append((ms, fits))
        return {k: (fair(max(x[1] for x in f), len(f)), moments(f, scenes.MAYBE)) for k, f in by.items()}


def fair(best: float, frames: int) -> float:
    """Many frames mean many chances for a lucky hit, so long videos must do a little better."""
    return best - .004 * math.sqrt(2 * math.log(max(1, frames)))


def moments(frames: list[tuple[int, float]], least: float) -> list[int]:
    """At most three, the best first. Frames next to each other are one moment."""
    out: list[int] = []
    for ms, fits in sorted(frames, key=lambda f: -f[1]):
        if len(out) == 3 or out and fits < least:
            break
        if all(abs(ms - o) >= 15_000 for o in out):
            out.append(ms)
    return out
