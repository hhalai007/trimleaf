"""Finds pictures by the text in them, forgiving small mistakes of the reader and of whoever types."""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from typing import Iterable, NamedTuple

import numpy as np

STRONG = .8     # from here on, a word was really found; below, something similar
_WORD = re.compile(r"[^\W_]+")
_GAP = r"[\W_]*"
_WIDE = re.compile("[\u3040-\u30ff\u3400-\u9fff]")  # Chinese and Japanese are written without spaces
_SMALL = set("the of and in on at to for my is it with from by or an a as be".split())
# Letters that look or sound the same are one letter here: Urdu and Arabic keyboards, and the reader, mix them.
_SAME = str.maketrans("كيىےۓهةۃھۂەں۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "کیییی" + "ہ" * 6 + "ن" + "0123456789" * 2)


class Hit(NamedTuple):
    key: object
    score: float
    strong: bool    # every word was found, and not just something similar


def fold(text: str) -> str:
    """Small letters without accents."""
    text = unicodedata.normalize("NFKD", text.casefold()).translate(_SAME)
    return "".join(c for c in text if not unicodedata.combining(c)) if not text.isascii() else text


def asked(query: str) -> tuple[list[str], list[str]]:
    """The words of a search, and the phrases in quotes, which must be found exactly."""
    query = re.sub("[“”„«»]", '"', query)
    phrases = [p for p in (" ".join(_WORD.findall(fold(q))) for q in re.findall(r'"([^"]+)"', query)) if p]
    found = list(dict.fromkeys(_WORD.findall(fold(re.sub(r'"[^"]*"', " ", query)))))
    found = [w for w in found if len(w) > 1 or not w.isascii()]
    return ([w for w in found if w not in _SMALL] or ([] if phrases else found))[:10], phrases[:4]


def slips(word: str) -> int:
    """How many wrong letters are forgiven. None in numbers and short words: too much would look alike."""
    return 0 if len(word) < 5 or any(c.isdigit() for c in word) else 1 if len(word) < 8 else 2


class Texts:
    """All texts, in memory: a list of words, and where each one stands."""

    def __init__(self, rows: Iterable[tuple[object, str]]):
        self.keys, self.texts, self.at = [], [], {}
        for key, body in rows:
            text = fold(body)
            for w in set(_WORD.findall(text)):
                self.at.setdefault(w, []).append(len(self.keys))
            self.keys.append(key)
            self.texts.append(text)
        self.known = list(self.at)
        self.long = np.array([len(w) for w in self.known], np.int32)
        # Without spaces, to find words the reader split or ran together.
        joined = [re.sub(r"[\W_]+", "", t) for t in self.texts]
        self.starts = np.concatenate(([0], np.cumsum([len(j) + 1 for j in joined], dtype=np.int64))).tolist()
        self.joined = "\n".join(joined)

    def __len__(self):
        return len(self.keys)

    def _similar(self, word: str, most: int) -> list[tuple[str, int]]:
        """Known words with at most so many letters wrong, missing, added or swapped."""
        n = len(word)
        near = np.nonzero((self.long >= n - most) & (self.long <= n + most))[0]
        some = [w for w in (self.known[k] for k in near) if not w.isdigit()]
        if not some:
            return []
        wide = n + most
        table = np.zeros((len(some), wide), np.uint32)
        for j in range(wide):
            table[:, j] = [ord(w[j]) if j < len(w) else 0 for w in some]
        older = old = np.tile(np.arange(wide + 1, dtype=np.int16), (len(some), 1))
        for i, c in enumerate(word, 1):
            new = np.empty_like(old)
            new[:, 0] = i
            for j in range(1, wide + 1):
                least = np.minimum(np.minimum(old[:, j], new[:, j - 1]) + 1, old[:, j - 1] + (table[:, j - 1] != ord(c)))
                if i > 1 and j > 1:
                    swapped = (table[:, j - 2] == ord(c)) & (table[:, j - 1] == ord(word[i - 2]))
                    least = np.where(swapped, np.minimum(least, older[:, j - 2] + 1), least)
                new[:, j] = least
            older, old = old, new
        wrong = old[np.arange(len(some)), [len(w) for w in some]]
        return [(some[k], int(wrong[k])) for k in np.nonzero(wrong <= most)[0]]

    def word(self, word: str) -> dict[int, float]:
        """Where a word stands, and how surely: 1 is the word itself."""
        out: dict[int, float] = {}

        def add(places, score):
            for n in places:
                if out.get(n, 0) < score:
                    out[n] = score
        number, wide = word.isdigit(), bool(_WIDE.search(word))
        add(self.at.get(word, ()), 1.0)
        whole = len(word) < 3 and not wide
        if not whole:
            for w in self.known:
                if word in w and w != word:
                    if w.startswith(word):
                        add(self.at[w], .9 if len(word) > 3 or wide else .6)
                    elif len(word) > 4 or wide or number and len(word) > 3:
                        add(self.at[w], .8)
        if len(word) > 4 or wide:
            # 0300 1234567 is also written +92 300 1234567.
            for form in [word] + ([word[1:]] if number and len(word) > 8 and word[0] == "0" else []):
                spread = _GAP.join(map(re.escape, form))
                spread = re.compile(spread if number or wide else rf"(?<![^\W_]){spread}(?![^\W_])")
                at = self.joined.find(form)
                while at >= 0:
                    n = bisect_right(self.starts, at) - 1
                    if out.get(n, 0) < .85 and spread.search(self.texts[n]):
                        out[n] = .85
                    at = self.joined.find(form, self.starts[n + 1])  # one is enough: on to the next text
        if most := slips(word):
            for w, wrong in self._similar(word, most):
                if wrong:
                    add(self.at[w], .7 if wrong == 1 else .5)
        return out

    def _phrase(self, phrase: str, among: Iterable[int]) -> set[int]:
        look = re.compile(r"(?<![^\W_])" + r"[\W_]+".join(map(re.escape, phrase.split())))
        return {n for n in among if look.search(self.texts[n])}

    def search(self, query: str) -> list[Hit]:
        """Best first; among equals in the order they were given."""
        words, phrases = asked(query)
        exact = None
        for p in phrases:
            exact = self._phrase(p, range(len(self.texts)) if exact is None else exact)
        found = [self.word(w) for w in words]
        if exact is None and not found:
            return []
        least = len(words) if len(words) < 3 else -(-len(words) * 2 // 3)  # one of three words may be missing
        out = []
        for n in exact if exact is not None else set().union(*found):
            scores = [f[n] for f in found if n in f]
            if len(scores) >= least:
                out.append((sum(scores) / max(1, len(words)) if words else 1.0, n, len(scores) == len(words) and all(s >= STRONG for s in scores)))
        if len(words) > 1:  # words that stand together come first
            together = self._phrase(" ".join(words), [n for s, n, strong in out if strong])
            out = [(s + .1 * (n in together), n, strong) for s, n, strong in out]
        return [Hit(self.keys[n], s, strong) for s, n, strong in sorted(out, key=lambda o: (not o[2], -round(o[0], 2), o[1]))]


def lines(query: str, body: str) -> list[int]:
    """The lines of a text that a search is about. Similar words count only if the word itself is nowhere."""
    rows = body.split("\n")
    texts, out = Texts(enumerate(rows)), set()
    words, phrases = asked(query)
    for p in phrases:
        out |= texts._phrase(p, range(len(rows))) or {k for w in p.split() for k, s in texts.word(w).items() if s >= STRONG}
    for w in words:
        found = texts.word(w)
        sure = {n for n, s in found.items() if s >= STRONG}
        out |= sure or set(found)
    return sorted(out)
