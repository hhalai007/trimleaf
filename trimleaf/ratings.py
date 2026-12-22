"""Removal ratings for system apps, from the UAD-ng project (GPL-3.0).

The list is downloaded on request into data/, not shipped with this code.
https://github.com/Universal-Debloater-Alliance/universal-android-debloater-next-generation
"""
from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .adb import HOME

URL = ("https://raw.githubusercontent.com/Universal-Debloater-Alliance/"
       "universal-android-debloater-next-generation/main/resources/assets/uad_lists.json")
PATH = HOME / "data" / "uad_lists.json"
LEVELS = {"Recommended": "safe", "Advanced": "some risk", "Expert": "high risk", "Unsafe": "keep"}


@dataclass(frozen=True)
class Rating:
    level: str
    about: str = ""
    needed_by: tuple[str, ...] = ()


def parse(raw: bytes) -> dict[str, Rating]:
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("The ratings list has an unexpected format.")
    out = {}
    for name, x in data.items():
        if isinstance(x, dict) and x.get("removal") in LEVELS:  # unknown levels stay unrated
            out[name] = Rating(LEVELS[x["removal"]], str(x.get("description") or "").strip(),
                               tuple(map(str, x.get("neededBy") or ())))
    if not out:
        raise ValueError("The ratings list is empty or has an unexpected format.")
    return out


def load(path: Path | None = None) -> dict[str, Rating]:
    try:
        return parse((path or PATH).read_bytes())
    except (OSError, ValueError):
        return {}


def download(path: Path | None = None) -> dict[str, Rating]:
    path = path or PATH
    with urllib.request.urlopen(URL, timeout=30) as r:
        raw = r.read(20_000_000)
    ratings = parse(raw)  # check before replacing a good copy
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(raw)
    os.replace(temp, path)
    return ratings


def apply(apps, ratings: dict[str, Rating]) -> None:
    for a in apps:
        r = ratings.get(a.package)
        a.rating, a.about, a.needed_by = (r.level, r.about, r.needed_by) if r else ("", "", ())
