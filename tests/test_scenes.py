import json
import time

import numpy as np
import pytest
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication

from trimleaf import scenes, vision
from trimleaf.media import Item, Library, encode

QAPP = QApplication.instance() or QApplication([])


def item(n):
    return Item(n, False, f"/storage/emulated/0/DCIM/Camera/{n}.jpg", 1000 + n, 1.7e9 + n, 400, 300, mime="image/jpeg")


def direction(n):
    v = np.zeros(scenes.SIZE, np.float32)
    v[n] = 1
    return v


def seen(*parts):
    """Made-up measurements: how much of each direction a photo shows."""
    v = sum(direction(n) * share for n, share in parts) + direction(99) * .3
    return np.round(v / np.abs(v).max() * 127).astype(np.int8)


@pytest.fixture
def lib(tmp_path):
    library = Library(None, 0, tmp_path)
    library.items = [item(n) for n in range(1, 7)]
    library.by_path = {i.path: i for i in library.items}
    image = QImage(256, 192, QImage.Format.Format_RGB32)
    image.fill(QColor("#884422"))
    library.store({i: encode(image) for i in library.items})
    yield library
    library.close()


def test_a_closer_look_finds_small_things(lib):
    a, b, c, *_ = lib.items
    lib.add_scenes({a: seen((5, 1)), b: seen((7, 1)), c: seen((7, 1))}, 1)
    lib.add_scenes({b: np.stack([seen((7, 1)), seen((5, 2)), seen((7, 1)), seen((7, 1))])}, 2)
    assert lib.scene_levels() == {(a.path, a.size): 1, (b.path, b.size): 2, (c.path, c.size): 1}
    index = scenes.Index(lib)
    s = dict(zip((k[0] for k in index.keys), index.scores([direction(5)])[:, 0]))
    assert s[b.path] > .4  # only one corner shows it
    lib.forget([a.path])
    assert len(scenes.Index(lib)) == 2
    lib.clear_cache()
    assert len(scenes.Index(lib)) == 0 and scenes.Index(lib).scores([direction(1)]).shape == (0, 1)


def test_indexing_is_resumed_not_repeated(lib, monkeypatch):
    calls = []
    monkeypatch.setattr(scenes, "whole", lambda raw: calls.append(1) or seen((1, 1)))
    monkeypatch.setattr(scenes, "closer", lambda raw: calls.append(4) or np.stack([seen((1, 1))] * 4))
    from trimleaf.media import Look
    lib.store({}, {i: Look(0, 0, 9, 99, 99) for i in lib.items[:4]})  # two photos were never analyzed
    stop = iter([False, True])
    scenes.index(lib, lib.items, lambda *a: None, lambda: next(stop))
    assert calls == [1] * 4
    scenes.index(lib, lib.items, lambda *a: None, lambda: False)
    assert calls == [1] * 4 + [4] * 4
    scenes.index(lib, lib.items, lambda *a: None, lambda: False)
    assert len(calls) == 8


def test_words_are_cut_like_clip_does(tmp_path, monkeypatch):
    monkeypatch.setattr(vision, "FOLDER", tmp_path)
    vocab = {"a</w>": 320, "c": 66, "at</w>": 536, "cat</w>": 2368, "a": 64, "t</w>": 339, "s</w>": 338}
    (tmp_path / "clip-tokens.json").write_text(json.dumps({"model": {"vocab": vocab, "merges": ["a t</w>", "c at</w>"]}}))
    words = scenes.Words()
    assert words("A  cat")[:4] == [49406, 320, 2368, 49407] and len(words("a " * 200)) == 77 and words("a " * 200)[-1] == 49407


@pytest.mark.skipif(not (vision.FOLDER / "clip-tokens.json").is_file(), reason="model not downloaded")
def test_real_words():
    assert scenes.Words()("a photo of a cat")[:7] == [49406, 320, 1125, 539, 320, 2368, 49407]  # as published by OpenAI
    assert scenes.Words()("گاڑی, café & 2 cars!")[-1] == 49407


def test_searching_on_the_page(lib, monkeypatch):
    from trimleaf.ui.window import Window

    class NoPhone:
        def devices(self):
            return []

    def until(test):
        for _ in range(300):
            QAPP.processEvents()
            if test():
                return True
            time.sleep(.01)
    car = direction(5) * .12
    names = list(scenes.THINGS.values())
    monkeypatch.setattr(scenes, "installed", lambda: True)
    monkeypatch.setattr(scenes, "meaning", lambda text: car if text in ("car", "red car") else direction(200 + len(text)) * .01)
    assert "car" in names
    a, b, c, d, e, f = lib.items
    lib.add_scenes({i: seen((5, 3)) for i in (a, b, c)} | {d: seen((5, .22)), e: seen((8, 3)), f: seen((8, 3))}, 1)
    w = Window(NoPhone())
    w.timer.stop()
    page = w.media
    page.library = lib
    page.choose("things")
    assert until(lambda: page.things_list.count())
    assert page.things_list.count() == 1 and page.things_list.item(0).text() == "Cars\n3" and page.grid.isHidden()
    page.things_list.opened.emit(list(scenes.THINGS).index("Cars"))
    assert until(lambda: page.grid.flat) and page.view == "search"
    assert set(page.grid.flat[:3]) == {a, b, c} and page.grid.flat[3:] == [d]  # the weaker one in its own section
    page.MOST_WEAK = 2  # the heading says when some are left out
    page.results = [((i.path, i.size), .08) for i in lib.items]
    assert page._found_sections({(i.path, i.size): i for i in lib.items})[0] == [
        ("Could also fit for “Cars”, the first 2 of 6", lib.items[:2])]
    page.search("zebra crossing")
    assert until(lambda: page.results and page.grid.flat)
    assert "Nothing clearly shows" in page._found_sections({(i.path, i.size): i for i in lib.items})[0][0][0]
    page.search_box.clear()
    assert page.view == "all"
