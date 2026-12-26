"""Video analyzer: reading a real (tiny) video, and everything that does not need the models."""
import csv
import struct
import threading
from pathlib import Path

import numpy as np
import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from trimleaf import film, scenes, videos
from trimleaf.ui import video as page
from trimleaf.ui.timeline import HEAD, NAMES, ROW, Row, Timeline, clock
from trimleaf.videos import BODY, HEAD as HEADS, WHOLE, Found, Seen, Store, Video

QAPP = QApplication.instance() or QApplication([])
CLIP = Path(__file__).parent / "clip.mp4"   # 8 seconds, 320 × 192, ten pictures a second: red, then blue with a dark part; a white corner top left


def person(n: int, turn: float = 0) -> np.ndarray:
    v = np.zeros(128, np.float32)
    v[n] = 1
    v[100 + n] = turn
    return v / np.linalg.norm(v)


def face(n, x=.1, pixels=80.0, turn=0.0, looks=()):
    return Found((x, .1, .1, .2), pixels, person(n, turn), b"jpg%d" % n, list(looks))


def look(*places) -> np.ndarray:
    v = np.zeros(scenes.SIZE, np.int8)
    for p in places:
        v[p] = 100
    return v


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(videos, "HOME", tmp_path)
    s = Store(tmp_path / "v.db")
    yield s
    s.close()


# --- pictures out of a video ---

def test_reads_pictures_in_order():
    with film.Film(str(CLIP)) as f:
        assert abs(f.duration - 8000) < 150 and f.turn == 0
        shots = [(s.ms, s.small.shape, s.picture()) for s in f.shots(500)]
    times = [s[0] for s in shots]
    assert len(times) == 16 and all(450 <= b - a <= 550 for a, b in zip(times, times[1:]))
    red, blue = shots[2][2], shots[12][2]
    assert red.shape == (192, 320, 3) and shots[0][1] == (18, 32)
    assert red[150, 200].argmax() == 0 and red[150, 200, 0] > 150
    assert blue[150, 200].argmax() == 2 and blue[10, 10].min() > 200


@pytest.mark.parametrize("skip", [False, True])
def test_continues_from_the_middle(skip):
    with film.Film(str(CLIP)) as f:
        times = [s.ms for s in f.shots(1000, 5000, skip)]
    assert times[0] >= 5000 and times == sorted(set(times)) and times[-1] <= 8000


def test_upright_when_the_phone_was_held_sideways(tmp_path):
    raw = CLIP.read_bytes()
    straight = struct.pack(">9i", 65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
    assert straight in raw
    at = raw.index(straight, raw.index(b"tkhd"))
    turned = tmp_path / "t.mp4"
    turned.write_bytes(raw[:at] + struct.pack(">9i", 0, 65536, 0, -65536, 0, 0, 192 << 16, 0, 1 << 30) + raw[at + 36:])
    with film.Film(str(turned)) as f:
        picture = next(iter(f.shots(1000))).picture()
    assert picture.shape == (320, 192, 3)
    assert picture[10, 180].min() > 200 and picture[10, 10].min() < 100    # top left turned to top right


def test_refuses_what_is_not_a_video(tmp_path):
    (tmp_path / "x.mp4").write_bytes(b"not a video" * 100)
    for name in ("x.mp4", "missing.mp4"):
        with pytest.raises(film.FilmError):
            film.Film(str(tmp_path / name))


# --- analyzing ---

def fake(monkeypatch, people=lambda ms: [face(0)] if ms < 4000 else []):
    seen = []

    def examine(ms, picture, closely):
        seen.append((ms, closely))
        return Seen(ms, look(1 if ms < 4000 else 2), people(ms), b"still" if closely else b"")
    monkeypatch.setattr(videos, "examine", examine)
    return seen


def test_modes_and_people(store, monkeypatch):
    seen = fake(monkeypatch)
    v = videos.analyze(store, str(CLIP), "k", "clip", "thorough", lambda v: None, lambda: False)
    every = len(seen)
    assert v.whole and v.done == v.ms and every == 24
    assert all(b - a >= 990 for (a, x), (b, y) in zip([s for s in sorted(seen) if s[1]], [s for s in sorted(seen) if s[1]][1:]))
    one, = store.people(v)
    assert one.spans[0][0] == 0 and 3600 < one.spans[0][1] < 4400 and one.jpg == b"jpg0"
    seen.clear()
    v = videos.analyze(store, str(CLIP), "k", "clip", "smart", lambda v: None, lambda: False)
    assert 3 <= len(seen) <= 6 and any(abs(ms - 4000) < 400 for ms, _ in seen)     # the change is not missed
    assert len(store.videos()) == 1 and len(store.people(v)) == 1


def test_stop_and_continue(store, monkeypatch):
    seen = fake(monkeypatch)
    stop = threading.Event()
    real = videos.examine

    def examine(ms, *a):
        if ms > 2500:
            stop.set()
        return real(ms, *a)
    monkeypatch.setattr(videos, "examine", examine)
    v = videos.analyze(store, str(CLIP), "k", "clip", "thorough", lambda v: None, stop.is_set)
    assert not v.whole and 2000 < v.done < 8000
    before = {ms for ms, _ in seen}
    seen.clear()
    stop.clear()
    monkeypatch.setattr(videos, "examine", real)
    v = videos.analyze(store, str(CLIP), "k", "clip", "thorough", lambda v: None, lambda: False)
    after = {ms for ms, _ in seen}
    assert v.whole and not before & after and 24 <= len(before | after) <= 25


def test_a_broken_video_leaves_the_old_results(store, monkeypatch, tmp_path):
    fake(monkeypatch)
    videos.analyze(store, str(CLIP), "k", "clip", "thorough", lambda v: None, lambda: False)
    with pytest.raises(film.FilmError):
        videos.analyze(store, str(tmp_path / "gone.mp4"), "k", "clip", "smart", lambda v: None, lambda: False)
    assert store.video("k").whole and store.people(store.video("k"))


# --- people ---

def fill(store, seen, mode="thorough", ms=60_000, key="k") -> Video:
    v = store.begin(key, key, ms, mode)
    store.add(v.id, seen, ms)
    videos.arrange(store, v.id)
    store.finish(v.id)
    return store.video(key)


def test_two_people_who_come_back(store):
    def at(ms):
        there = [face(0, .1)] if ms < 5000 or 20_000 <= ms < 25_000 else []
        return there + ([face(1, .6)] if ms < 9000 else [])
    v = fill(store, [Seen(ms, look(1), at(ms), b"") for ms in range(0, 30_000, 333)])
    a, b = store.people(v)
    assert [len(p.spans) for p in (a, b)] == [2, 1] and {a.jpg, b.jpg} == {b"jpg0", b"jpg1"}


def test_faces_seen_together_are_never_one_person(store):
    v = fill(store, [Seen(ms, look(1), [face(0, .1), face(0, .6)], b"") for ms in range(0, 6000, 333)])
    assert len(store.people(v)) == 2


def test_names_are_known_in_the_next_video(store):
    v = fill(store, [Seen(ms, look(1), [face(0), face(1, .6)], b"") for ms in range(0, 6000, 333)])
    ali = next(p for p in store.people(v) if p.jpg == b"jpg0")
    store.name(v.id, ali.id, "Ali")
    w = fill(store, [Seen(ms, look(1), [face(0, .5, turn=.5), face(2, .1)], b"") for ms in range(0, 6000, 333)], key="other")
    assert sorted(p.name for p in store.people(w)) == ["", "Ali"]
    store.name(v.id, ali.id, "")
    assert not store.known()
    store.name(v.id, ali.id, "Ali")
    store.forget(v.id)      # also what was learned from it
    assert not store.known() and [x.key for x in store.videos()] == ["other"]


def test_join_and_hide(store):
    v = fill(store, [Seen(ms, look(1), [face(0 if ms < 5000 else 1)], b"") for ms in range(0, 10_000, 333)])
    a, b = store.people(v)
    store.name(v.id, b.id, "Sara")
    store.merge(v.id, a.id, b.id)
    one, = store.people(v)
    assert one.name == "Sara" and one.id == a.id and [n for n, _ in store.known()] == ["Sara"]
    store.hide(a.id, True)
    assert store.people(v)[0].hidden


def test_spans():
    assert videos.spans([], 1000, 300) == []
    assert videos.spans([0, 300, 600, 5000], 1000, 300) == [(0, 900), (5000, 5300)]


# --- searching ---

@pytest.mark.parametrize("text, part", [
    ("sunglasses", HEADS), ("a man with a beard", HEADS), ("red jacket", BODY), ("person in a blue shirt", BODY), ("car", WHOLE),
    ("riding a bike", WHOLE), ("hatch", WHOLE), ("helmet", HEADS), ("Christmas tree", WHOLE)])
def test_where_a_search_looks(text, part):
    kind, others = videos.aim(text)
    assert kind == part and (part == WHOLE) == (not others) and text.lower() not in others


def meaning(text):
    """Numbers for a few words: each has its own place."""
    v = np.zeros(scenes.SIZE, np.float32)
    places = {"sunglasses": 5, "clear": 6, "goggles": 7, "bare": 8, "without": 8, "car": 1, "red": 11, "blue": 12}
    for word, place in places.items():
        if word in text:
            v[place] = .3
    return v


def test_search_finds_moments(store, monkeypatch):
    monkeypatch.setattr(scenes, "meaning", meaning)
    box = (.1, .1, .2, .3)

    def seen(ms):
        dark = 10_000 <= ms < 12_000
        return Seen(ms, look(1 if ms >= 30_000 else 3), [
            face(0, looks=[(HEADS, box, look(5 if dark else 8)), (BODY, box, look(11))]),
            face(1, .6, looks=[(HEADS, box, look(6)), (BODY, box, look(12))])], b"")
    v = fill(store, [seen(ms) for ms in range(0, 40_000, 1000)])
    people = {p.jpg: p.id for p in store.people(v)}
    index = videos.Index(store, v)
    one, = index.search("sunglasses")
    assert one.ms in (10_000, 11_000) and one.person == people[b"jpg0"] and one.kind == HEADS and one.box == box
    assert not index.search("sunglasses", people[b"jpg1"])
    assert {m.person for m in index.search("blue shirt")} == {people[b"jpg1"]}
    cars = index.search("car")
    assert cars and all(m.ms >= 30_000 and m.kind == WHOLE for m in cars)
    assert all(abs(a.ms - b.ms) > 4000 for a in cars for b in cars if a != b)
    assert index.search("") == [] and index.search("car", part=HEADS) == []


# --- the page ---

class Host:
    phone = None

    def confirm(self, *a, **k):
        return True


def settle(p):
    from PyQt6.QtTest import QTest
    for _ in range(600):
        if not p.loading and not p.running:
            break
        QTest.qWait(10)
    assert not p.loading and not p.running


@pytest.fixture
def shown(store, monkeypatch):
    monkeypatch.setattr(page.VideoPage, "_load_player", lambda self: None)     # no sound card on test machines
    monkeypatch.setattr(page.scenes, "installed", lambda: False)
    monkeypatch.setattr(page.VideoPage, "_ready", lambda self: True)
    p = page.VideoPage(Host(), store)
    p.resize(1000, 700)
    yield p
    p.shut()


def test_page_analyzes_names_and_forgets(shown, store, monkeypatch, tmp_path):
    p = shown
    assert not p.go.isEnabled()
    fake(monkeypatch, lambda ms: [face(0), face(1, .6)] if ms < 4000 else [face(1, .6)])
    p.open_file(str(CLIP))
    settle(p)
    assert p.go.isEnabled() and p.go.text() == "Analyze"
    p.toggle()
    assert p.go.text() == "Stop"
    settle(p)
    assert p.video.whole and p.go.text() == "Analyze again" and p.recent.count() == 1
    assert [r.kind for r in p.timeline.rows] == ["person", "person"] and p.timeline.length == p.video.ms
    first = p.people[0].id
    monkeypatch.setattr(page, "ask_name", lambda *a: "Ali")
    p.choose(first)
    p.name_person()
    settle(p)
    assert p.timeline.rows[0].name == "Ali" and "Ali" in p.called.text()
    p.hide_person()
    settle(p)
    assert [r.name for r in p.timeline.rows] == ["Person 2"] and p.person == 0
    p.found = [videos.Moment(1500, .1, WHOLE, first, (0, 0, 1, 1))]
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "m.csv"), ""))
    p.export()
    rows = list(csv.reader(open(tmp_path / "m.csv", encoding="utf-8-sig")))
    assert rows[1][0] == "clip.mp4" and rows[1][2:] == ["0:01", "1.5", "Ali"]
    p.forget()
    assert store.videos() == [] and p.timeline.rows == [] and p.recent.count() == 0


def test_page_asks_before_replacing(shown, monkeypatch):
    p = shown
    seen = fake(monkeypatch)
    p.open_file(str(CLIP))
    p.toggle()
    settle(p)
    seen.clear()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.No)
    p.toggle()
    assert not p.running and not seen and p.video.whole


def test_results_stay_when_the_video_is_gone(shown, store):
    v = fill(store, [Seen(ms, look(1), [face(0)], b"") for ms in range(0, 6000, 333)], key="file:5:6:C:/gone/party.mp4")
    shown.ensure()
    shown.reopen(v.key)
    settle(shown)
    assert len(shown.timeline.rows) == 1 and not shown.go.isEnabled()


# --- the timeline ---

def click(t, x, y, button=Qt.MouseButton.LeftButton):
    at = QPointF(x, y)
    QApplication.sendEvent(t.viewport(), QMouseEvent(QEvent.Type.MouseButtonPress, at, at, button, button, Qt.KeyboardModifier.NoModifier))


def test_timeline_clicks_and_zoom():
    t = Timeline()
    t.resize(NAMES + 1012 + 20, 300)
    t.show()
    t.show_rows([Row("found", 0, "car", [], hits=[50_000]), Row("person", 7, "Ali", [(10_000, 40_000)])], 100_000, 100_000)
    jumps, names = [], []
    t.jumped.connect(lambda ms, n: jumps.append((ms, n)))
    t.chosen.connect(names.append)
    row = HEAD + ROW + 10
    click(t, 30, row)
    assert names == [1]
    click(t, t.x(10_000) + 1, row)          # the beginning of a bar: a little before it
    click(t, t.x(30_000), row)              # its middle: right there
    click(t, t.x(50_000) + 3, HEAD + 10)    # a mark
    click(t, t.x(80_000), row)              # nothing there
    assert jumps[0] == (9000, 1) and abs(jumps[1][0] - 30_000) < 200 and jumps[2] == (49_000, 0)
    assert abs(jumps[3][0] - 80_000) < 200 and jumps[3][1] == -1
    where = t.x(30_000)
    t.set_zoom(4, where)
    assert abs(t.x(30_000) - where) < 3 and t.horizontalScrollBar().maximum() > 0
    t.set_zoom(1000)
    assert t.zoom == 5                      # not closer than about 20 seconds
    t.set_zoom(0)
    assert t.zoom == 1 and t.horizontalScrollBar().maximum() == 0
    t.grab()
    t.close()


def test_clock():
    assert [clock(x) for x in (0, 61_000, 3_725_000)] == ["0:00", "1:01", "1:02:05"]
