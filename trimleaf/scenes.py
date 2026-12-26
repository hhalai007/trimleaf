"""Finds photos by what they show: "car", "phone on a table", "beach". Everything runs on this computer.

CLIP turns pictures and words into numbers that are close together when they fit. Each photo is measured once, from the
small preview that already exists; a search then compares numbers, which takes a fraction of a second.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import numpy as np

from . import vision
from .media import Item, Library

_HUB = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/6b7c523703/"
MODELS = {  # file: (address, sha256)
    "clip-tokens.json": (_HUB + "tokenizer.json", "f7f3b7af117d467b58374797691a6438d3e6b9e9cef800dfd5dced7f697a90cd"),
    "clip-text.onnx": (_HUB + "onnx/text_model_quantized.onnx", "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a"),
    "clip-vision.onnx": (_HUB + "onnx/vision_model_quantized.onnx",
                         "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299")}
# Reads searches in about 50 languages and answers in the same numbers, so nothing has to be learned again.
_MANY = "https://huggingface.co/sentence-transformers/clip-ViT-B-32-multilingual-v1/resolve/58edf8cada/"
LANGUAGES = {
    "many-tokens.json": (_MANY + "tokenizer.json", "5b4e1a8171c81dfd666ae40265b9530c6e0b3d53923fe8ac493dcc84229adf81"),
    "many-last.safetensors": (_MANY + "2_Dense/model.safetensors", "d12568dc7300970a4d3dbb49068ad16cd89b99840b74b026f8e48071e9414f74"),
    "many-text.onnx": (_MANY + "onnx/model_qint8_arm64.onnx", "3bed77e83926519660b5c0833cb3321cfde952331edec4f7d501c7d384b8a8a7")}
SIZE = 512              # numbers per view
_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32) * 255
_SPREAD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32) * 255

THINGS = {  # shown as tiles: what the user reads -> what is searched
    "Food": "food on a plate", "Cakes": "cake", "Drinks": "drink in a glass", "Fruit": "fruit", "Restaurants": "restaurant",
    "Cars": "car", "Motorcycles": "motorcycle", "Bicycles": "bicycle", "Buses and trucks": "bus or truck", "Trains": "train",
    "Airplanes": "airplane", "Boats": "boat", "Streets": "city street with buildings", "Phones": "mobile phone", "Laptops": "laptop computer",
    "TVs and screens": "television screen", "Books": "book", "Watches": "wrist watch", "Shoes": "shoes", "Clothes": "clothes",
    "Bags": "bag", "Cats": "cat", "Dogs": "dog", "Birds": "bird", "Farm animals": "cow, sheep or goat", "Flowers": "flowers",
    "Trees": "trees in a forest", "Mountains": "mountains", "Beach and sea": "beach and sea", "Rivers and lakes": "river or lake",
    "Snow": "snow", "Sunsets": "sunset sky", "Night": "city lights at night", "Sports": "people playing sports", "Weddings": "wedding ceremony",
    "Birthdays": "birthday party with balloons", "Babies": "baby", "Groups of people": "large group of people posing",
    "Mosques": "mosque", "Kitchens": "kitchen", "Living rooms": "living room with a sofa", "Offices": "office desk", "Shops": "inside a shop",
    "Money": "banknotes and money", "ID cards": "identity card", "Medicine": "medicine pills", "Maps": "map", "Tools": "tools"}
_PROMPTS = ("a photo of a {}", "a photo of the {}", "a picture with a {} in it", "{}")
# Measured on 1,000 labelled photos: above the first line about two in three fit, between the lines about one in five.
LIKELY, MAYBE = 0.09, 0.07


def installed() -> bool:
    return vision.installed(MODELS)


def download(progress: Callable[[int], None] = lambda done: None) -> None:
    vision.download(MODELS, progress)


# --- words -----------------------------------------------------------------------------

class Words:
    """CLIP's own way of cutting text into pieces."""

    def __init__(self):
        model = json.loads((vision.FOLDER / "clip-tokens.json").read_text(encoding="utf-8"))["model"]
        self.ids = model["vocab"]
        self.order = {tuple(m.split(" ") if isinstance(m, str) else m): n for n, m in enumerate(model["merges"])}
        plain = [*range(33, 127), *range(161, 173), *range(174, 256)]
        rest = [b for b in range(256) if b not in plain]
        self.letters = {b: chr(b) for b in plain} | {b: chr(256 + n) for n, b in enumerate(rest)}

    def __call__(self, text: str, length: int = 77) -> list[int]:
        out = [49406]
        for word in re.findall(r"'(?:s|t|re|ve|m|ll|d)|[^\W\d_]+|\d|(?:[^\s\w]|_)+", text.lower()):
            parts = [self.letters[b] for b in word.encode()]
            parts[-1] += "</w>"
            while len(parts) > 1:
                best = min(range(len(parts) - 1), key=lambda i: self.order.get((parts[i], parts[i + 1]), 1e9))
                if (parts[best], parts[best + 1]) not in self.order:
                    break
                parts[best:best + 2] = [parts[best] + parts[best + 1]]
            out += [self.ids[p] for p in parts]
        out = out[:length - 1]
        return out + [49407] * (length - len(out))


class Pieces:
    """How the language pack cuts text: words and signs first, then the longest known pieces."""

    def __init__(self):
        self.ids = json.loads((vision.FOLDER / "many-tokens.json").read_text(encoding="utf-8"))["model"]["vocab"]

    def __call__(self, text: str, length: int = 128) -> list[int]:
        out = [101]
        for word in self._split(text):
            found, start = [], 0
            while start < len(word) <= 100:
                end = next((e for e in range(len(word), start, -1) if ("##" if start else "") + word[start:e] in self.ids), 0)
                if not end:
                    break
                found.append(self.ids[("##" if start else "") + word[start:end]])
                start = end
            out += found if start == len(word) else [100]
        return out[:length - 1] + [102]

    @staticmethod
    def _split(text: str) -> list[str]:
        out = []
        for c in text:
            kind, n = unicodedata.category(c), ord(c)
            if c.isspace() or kind == "Zs":
                out.append(" ")
            elif kind in ("Cc", "Cf") or n in (0, 0xFFFD):
                continue
            elif kind[0] == "P" or 33 <= n <= 126 and not c.isalnum() or 0x3400 <= n <= 0x4DBF or 0x4E00 <= n <= 0x9FFF \
                    or 0xF900 <= n <= 0xFAFF or 0x20000 <= n <= 0x2FA1F:
                out.append(f" {c} ")
            else:
                out.append(c)
        return "".join(out).split()


_words: Words | None = None
_many: tuple[Pieces, np.ndarray] | None = None
_known: dict[str, np.ndarray] = {}


def forget_words() -> None:
    """After the language pack came or went: its numbers for a search differ a little."""
    global _many
    _many = None
    _known.clear()
    vision.release("clip-text.onnx", "many-text.onnx")


def _read(text: str) -> np.ndarray:
    global _words, _many
    if not vision.installed(LANGUAGES):
        _words = _words or Words()
        return vision.run("clip-text.onnx", np.array([_words(text)], np.int64), ["text_embeds"])[0][0]
    if _many is None:
        raw = (vision.FOLDER / "many-last.safetensors").read_bytes()
        _many = Pieces(), np.frombuffer(raw, "<f4", SIZE * 768, 8 + int.from_bytes(raw[:8], "little")).reshape(SIZE, 768)
    ids = np.array([_many[0](text)], np.int64)
    return _many[1] @ vision.run("many-text.onnx", {"input_ids": ids, "attention_mask": np.ones_like(ids)})[0][0].mean(0)


def _unit(v: np.ndarray) -> np.ndarray:
    return v / np.maximum(1e-9, np.linalg.norm(v, axis=-1, keepdims=True))


def _meaning(text: str, prompts=_PROMPTS) -> np.ndarray:
    rows = [_read(p.format(text)) for p in prompts]
    return _unit(_unit(np.stack(rows)).mean(0))


def meaning(text: str) -> np.ndarray:
    """The numbers for a search. Without what fits every picture a little, or that would drown the difference."""
    text = " ".join(text.split())[:200]
    if "" not in _known:
        _known[""] = _unit(np.stack([_meaning(t, ("{}",)) for t in THINGS.values()]).mean(0))
    if text not in _known:
        if len(_known) > 300:
            _known.pop(next(k for k in _known if k))
        _known[text] = (_meaning(text) - .8 * _known[""]).astype(np.float32)
    return _known[text]


# --- pictures --------------------------------------------------------------------------

def _see(view: np.ndarray) -> np.ndarray:
    data = ((view - _MEAN) / _SPREAD).transpose(2, 0, 1)[None].astype(np.float32)
    v = _unit(vision.run("clip-vision.onnx", data, ["image_embeds"])[0][0])
    return np.round(v / np.abs(v).max() * 127).astype(np.int8)


def whole(preview: bytes) -> np.ndarray | None:
    """The middle square of a photo."""
    image = vision.picture(preview)
    if image is None:
        return None
    w, h = image.width(), image.height()
    side = min(w, h)
    return _see(vision.part(image, (w - side) // 2, (h - side) // 2, side, side, 224, 224))


def glance(frame: bytes) -> np.ndarray | None:
    """A whole frame of a video in one look."""
    image = vision.picture(frame)
    return None if image is None else _see(vision.part(image, 0, 0, image.width(), image.height(), 224, 224))


def closer(preview: bytes) -> np.ndarray | None:
    """The four corners, larger: finds small things, and what the middle square cuts off."""
    image = vision.picture(preview)
    if image is None:
        return None
    w, h = image.width(), image.height()
    side = round(max(w, h) * .6)
    wide, tall = min(side, w), min(side, h)
    return np.stack([_see(vision.part(image, x, y, wide, tall, 224, 224)) for y in (0, h - tall) for x in (0, w - wide)])


def index(library: Library, items: list[Item], progress: Callable[[str, int, int], None], stopped: Callable[[], bool],
          steps: tuple[int, ...] = (1, 2)) -> None:
    """Measure photos that have a preview. First all of them quickly, so searching works soon, then a closer look.

    The closer look is four fifths of the work and adds little: in a test with 500 photos and 32 things, the average
    precision went from 0.62 to 0.65. So it comes last and can be left out.
    """
    seen = library.looks()
    wanted = [i for i in items if not i.video and (i.path, i.size) in seen]
    for step, name, work in ((1, "Learning what is in", whole), (2, "Taking a closer look at", closer)):
        if step not in steps:
            continue
        levels = library.scene_levels()
        todo = [i for i in wanted if levels.get((i.path, i.size), 0) < step]
        done, shown = 0, 0.0
        progress(name, 0, len(todo))
        size = 200 if step == 1 else 60
        for at in range(0, len(todo), size):
            if stopped():
                return
            part = todo[at:at + size]
            previews = library.cached(part)
            with vision.pool() as pool:  # a new one each time, so that another speed works at once
                found = {i: v for i, v in zip(previews, pool.map(work, previews.values())) if v is not None}
            library.add_scenes(found, step)
            done += len(part)
            if time.monotonic() - shown > .3 or done == len(todo):
                shown = time.monotonic()
                progress(name, done, len(todo))
    vision.release("clip-vision.onnx")


class Index:
    """All measured photos, in memory. About 2.5 KB each."""

    def __init__(self, library: Library):
        self.keys, middles, corners = [], [], []
        self.close = []
        for path, size, middle, corner in library.scene_rows():
            self.keys.append((path, size))
            middles.append(middle)
            corners.append(corner or bytes(4 * SIZE))
            self.close.append(bool(corner))
        n = len(self.keys)
        self.close = np.array(self.close, bool)
        self.middle = np.frombuffer(b"".join(middles), np.int8).reshape(n, SIZE)
        self.corner = np.frombuffer(b"".join(corners), np.int8).reshape(n * 4, SIZE)

    def __len__(self):
        return len(self.keys)

    @staticmethod
    def _likeness(rows: np.ndarray, words: np.ndarray) -> np.ndarray:
        out = np.empty((len(rows), words.shape[1]), np.float32)
        for at in range(0, len(rows), 16384):  # in parts: as floats, everything at once would take four times the memory
            x = rows[at:at + 16384].astype(np.float32)
            out[at:at + 16384] = x @ words / np.maximum(1e-6, np.linalg.norm(x, axis=1))[:, None]
        return out

    def scores(self, words: list[np.ndarray]) -> np.ndarray:
        """How well each photo fits each search: photos × searches."""
        if not self.keys:
            return np.zeros((0, len(words)), np.float32)
        w = np.stack(words, 1)
        middle = self._likeness(self.middle, w)
        mixed = (middle + self._likeness(self.corner, w).reshape(len(self), 4, -1).max(1)) / 2
        if self.close.any():
            # Photos without the closer look yet get the usual difference, so they compete fairly.
            usual = (mixed[self.close] - middle[self.close]).mean(0)
            return np.where(self.close[:, None], mixed, middle + usual)
        return middle

    def search(self, text: str) -> list[tuple[tuple[str, int], float]]:
        """(photo, how well it fits), best first."""
        s = self.scores([meaning(text)])[:, 0]
        return [(self.keys[k], float(s[k])) for k in np.argsort(-s)]

    def alike(self, examples: list[tuple[str, int]]) -> dict[tuple[str, int], float]:
        """How well each photo fits a few examples. LIKELY and MAYBE mean the same as for words."""
        at = {k: n for n, k in enumerate(self.keys)}
        rows = [at[k] for k in examples if k in at][:200]
        if not rows:
            return {}
        seen = _unit(self.middle[rows].astype(np.float32))
        # What all pictures have in common is taken away first.
        common = _unit(self.middle[::max(1, len(self) // 2000)].astype(np.float32)).mean(0)
        total = seen.sum(0)
        wanted = _unit(total) - common
        if len(seen) == 1:
            least = .45 * float(seen[0] @ wanted)
        else:  # each example is judged by the others, which shows how alike this kind of photo is
            own = sorted(float(v @ (_unit(total - v) - common)) for v in seen)
            least = .9 * own[len(own) // 2]
        s = self._likeness(self.middle, wanted[:, None])[:, 0] * LIKELY / max(.05, least)
        return dict(zip(self.keys, s.tolist()))

    def things(self) -> dict[str, list[tuple[str, int]]]:
        """Photos that clearly show one of the everyday things, best first."""
        with ThreadPoolExecutor(max(2, vision.CORES // 2)) as pool:
            meaning("")  # once, before the others need it
            words = list(pool.map(meaning, THINGS.values()))
        s = self.scores(words)
        return {name: [self.keys[k] for k in np.argsort(-s[:, n]) if s[k, n] >= LIKELY] for n, name in enumerate(THINGS)}
