"""Videos, text in screenshots, own categories, more like this, and the clean-up choices around them."""
import time

import numpy as np
import pytest
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication

from trimleaf import clips, looks, reader, scenes, vision, words
from trimleaf.media import Item, Library, encode

QAPP = QApplication.instance() or QApplication([])
ROOT = "/storage/emulated/0/"
CHAT = ROOT + "Android/media/com.whatsapp/WhatsApp/Media/"


def item(n, path="DCIM/Camera/{}.jpg", **kw):
    path = path.format(n)
    return Item(n, kw.pop("video", False), path if path.startswith("/") else ROOT + path, kw.pop("size", 1000 + n), kw.pop("taken", 1.7e9 + n),
                400, 300, mime=kw.pop("mime", "image/jpeg"), **kw)


def seen(*parts):
    v = np.zeros(scenes.SIZE, np.float32)
    v[99] = .3
    for n, share in parts:
        v[n] = share
    return np.round(v / np.abs(v).max() * 127).astype(np.int8)


def direction(n, share=1.0):
    v = np.zeros(scenes.SIZE, np.float32)
    v[n] = share
    return v


def until(test):
    for _ in range(400):
        QAPP.processEvents()
        if test():
            return True
        time.sleep(.01)


@pytest.fixture
def lib(tmp_path):
    library = Library(None, 0, tmp_path / "media" / "phone")
    yield library
    library.close()


def fill(library, items):
    library.items, library.by_path = items, {i.path: i for i in items}
    image = QImage(256, 192, QImage.Format.Format_RGB32)
    image.fill(QColor("#884422"))
    library.store({i: encode(image) for i in items})


@pytest.fixture
def page(lib, monkeypatch, tmp_path):
    from trimleaf.ui import gallery
    from trimleaf.ui.window import Window

    class NoPhone:
        def devices(self):
            return []
    monkeypatch.setattr(gallery, "MEDIA_ROOT", tmp_path / "media")
    monkeypatch.setattr(scenes, "installed", lambda: True)
    monkeypatch.setattr(scenes, "meaning", lambda text: direction(5, .12) if text == "car" else direction(300, .01))
    w = Window(NoPhone())
    w.timer.stop()
    w.media.library = lib
    yield w.media
    w.close()


def test_nothing_secret_is_kept():
    kept = reader.keep("Bank\nYour verification code is 482913.\nBK-771 ok\nDo not share it")
    assert kept.label == reader.CODE and not any(c.isdigit() for c in kept.text) and "Do not share it" in kept.text
    assert "mango" not in reader.keep("Cafe wifi\nPassword:\nmango-tree-88").text + reader.keep("Password: mango-tree-88").text
    card = reader.keep("Card 4111 1111 1111 1111\nValid 12/29 CVV 123\nTotal 5499 Rs")
    assert card.label == reader.CARD and "4111" not in card.text and "123" not in card.text
    paper = reader.keep("National Identity Card\n35202-1234567-1\nTest Person")
    assert paper.label == reader.IDENTITY and "35202" not in paper.text and "Test Person" in paper.text
    plain = reader.keep("Blue shoes, size 42\nTotal Rs. 5,499")
    assert plain == ("Blue shoes, size 42\nTotal Rs. 5,499", "", b"")


def test_more_numbers_that_stay_out():
    split = reader.keep("BANK\n4111\n1111\n1111\n1112\nA B CUSTOMER")      # a photo of a card, one digit misread
    assert split.label == reader.CARD and "1111" not in split.text and "CUSTOMER" in split.text
    assert "4532" not in reader.keep("GOOD THRU 09/28\n4532 77").text
    assert "0123" not in reader.keep("Pay to PK36 SCBL 0000 0011 2345 6702\nThank you\nAccount no: 0123456789").text
    kept = reader.keep("Call 0300 1234567\nOrder 40718822913\nTracking 1Z999AA10123456784")
    assert kept.label == "" and all(n in kept.text for n in ("0300 1234567", "40718822913", "1Z999AA10123456784"))


def test_lines_and_their_places_stay_together():
    rows = [reader.Line(t, (n,) * 8) for n, t in enumerate(("Wifi", "Password:", "mango-88", "Blue shoes"))]
    kept = reader.page(rows)
    assert kept.text == "Wifi\nPassword\nBlue shoes"
    assert np.frombuffer(kept.places, np.int16).reshape(-1, 8)[:, 0].tolist() == [0, 1, 3]
    assert reader.page([]) == ("", "", b"")


def test_patches_of_text_are_found():
    sure = np.zeros((40, 60), np.float32)
    sure[5:10, 3:30] = .9
    sure[20:24, 10:15] = sure[22:30, 14:40] = .8     # one shape, joined at a corner
    sure[35:37, 50:52] = .9                          # too small
    sure[12:16, 40:55] = .1                          # not sure enough
    boxes = sorted((b.min(0).round().tolist(), b.max(0).round().tolist()) for b in reader.spots(sure))
    assert len(boxes) == 2 and boxes[0] == ([0, 2], [33, 13])  # a little larger than the patch
    assert reader.spots(np.zeros((8, 8), np.float32)) == []


def test_a_turned_line_is_laid_straight():
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QColor, QImage, QPainter
    image = QImage(400, 400, QImage.Format.Format_RGB888)
    image.fill(0)
    p = QPainter(image)
    p.translate(200, 200)
    p.rotate(30)
    p.fillRect(QRectF(-120, -20, 120, 40), QColor("red"))
    p.fillRect(QRectF(0, -20, 120, 40), QColor("blue"))
    p.end()
    sure = (vision.pixels(image).max(2) > 128).astype(np.float32)
    box, = reader.spots(sure)
    w, h = np.linalg.norm(box[1] - box[0]), np.linalg.norm(box[3] - box[0])
    strip = vision.pixels(reader.cut(image, box, w, h))
    assert strip.shape[0] == 48 and w > 3 * h
    left, right = strip[24, strip.shape[1] // 4], strip[24, strip.shape[1] * 3 // 4]
    assert left[0] > 200 > 50 > left[2] and right[2] > 200 > 50 > right[0]
    assert strip[1].max() < 60  # the edge is outside the red and blue


def test_reading_order_and_urdu():
    def at(x, y, text):
        return reader.Line(text, (x, y, x + 900, y, x + 900, y + 400, x, y + 400))
    rows = [at(5000, 1050, "right"), at(100, 3000, "below"), at(100, 1000, "left")]
    assert [r.text for r in reader.in_order(rows)] == ["left", "right", "below"]
    assert reader.straight("0021 ىلجب") == "بجلى 0021"


def test_words_are_found_forgivingly():
    known = words.Texts([("a", "Order confirmed\nBlue running shoes, Rs. 5,499"), ("b", "Meeting. 100% done_deal\nCall +92 300-1234567"),
                         ("c", "City pharrnacy\nopen dai ly"), ("d", "my homewifipassword"), ("e", "شناختى كارڈ"), ("f", "Café Zürich 東京駅")])

    def strong(q):
        return [h.key for h in known.search(q) if h.strong]
    assert strong("blue SHOE") == ["a"] and strong("shoes blue order") == ["a"]
    assert strong("hoes") == [] and known.search("a !") == [] == known.search("")
    assert strong("deal") == ["b"] and strong("wifipassword") == ["d"]
    assert strong("03001234567") == ["b"] == strong("0300 1234567")[:1] or strong("3001234567") == ["b"]
    assert strong("شناختی کارڈ") == ["e"] and strong("cafe zurich") == ["f"] == strong("東京")
    assert strong("daily") == ["c"]                                     # split by the reader
    assert [h.key for h in known.search("pharmacy")] == ["c"] and strong("pharmacy") == []     # rn for m
    assert [h.key for h in known.search("confrimed")] == ["a"]          # two letters swapped
    assert known.search("5498") == []                                   # numbers are never guessed
    assert strong('"running shoes"') == ["a"] and known.search('"shoes running"') == []
    assert known.search("blue running elephants")[0].strong is False    # two of three
    assert known.search("blue elephants") == []


def test_order_of_what_was_found():
    known = words.Texts([(0, "red bus and a car"), (1, "red carpet"), (2, "a red car"), (3, "care")])
    assert [(h.key, h.strong) for h in known.search("red car")] == [(2, True), (0, True), (1, False)]


def test_lines_a_search_is_about():
    body = "Total 540\nThank you\ntotals\nTotl"
    assert words.lines("total", body) == [0, 2] and words.lines("thnak", body) == [1] and words.lines('"thank you"', body) == [1]


def test_text_is_stored_with_places(lib):
    a, b = item(1, "Pictures/Screenshots/{}.png"), item(2)
    fill(lib, [a, b])
    lib.add_pages({a: reader.Kept("Blue shoes", "", b"12345678" * 2), b: reader.Kept("Meeting", "code")})
    assert lib.page_of(a) == ("Blue shoes", b"12345678" * 2) and lib.page_of(item(9)) == ("", b"")
    assert lib.pages() == {(a.path, a.size): "", (b.path, b.size): "code"}
    lib.forget([a.path])
    assert lib.text_rows() == [((b.path, b.size), "Meeting")]
    lib.clear_pages()
    assert lib.pages() == {} and b"Meeting" not in lib.file.read_bytes()


def test_all_pictures_are_read_screenshots_first(lib, monkeypatch):
    from PyQt6.QtGui import QImage
    photo, shot, film, bad = item(1), item(2, "Pictures/Screenshots/{}.png"), item(3, "DCIM/{}.mp4", video=True), item(4)
    fill(lib, [photo, shot, film, bad])
    lib.helper_works, asked = False, []
    lib.phone = type("Phone", (), {"shell": lambda self, *a: type("R", (), {"ok": True})()})()

    def fetch(items, limit, whole):
        asked.append((items, whole))
        return {i: QImage(50, 50, QImage.Format.Format_RGB888) for i in items if i != bad}
    monkeypatch.setattr(lib, "fetch_all", fetch)
    monkeypatch.setattr(reader, "read", lambda image: [reader.Line("Hello", (1,) * 8)])
    assert reader.index(lib, lib.items, lambda *_: None, lambda: False) == 1
    assert asked[0][0][0] == shot and asked[0][1] and set(lib.pages()) == {(i.path, i.size) for i in (photo, shot)}


def test_moments():
    frames = [(1000, .2), (9000, .19), (30000, .1), (60000, .08), (90000, .15), (120000, .05)]
    assert clips.moments(frames, .07) == [1000, 90000, 30000]
    assert clips.moments([(5, .01), (90000, .005)], .07) == [5]  # always at least one
    assert clips.fair(.1, 1) == .1 and clips.fair(.1, 200) < .1


def test_videos_are_looked_at_once(lib, monkeypatch):
    films = [item(n, "DCIM/Camera/{}.mp4", video=True, mime="video/mp4") for n in (1, 2)]
    fill(lib, [*films, item(3)])
    asked = []

    class Looker:
        def __init__(self, phone):
            pass

        def run(self, items, stopped, patience, kinds):
            asked.extend(kinds[i] for i in items)
            for i in items:
                yield i, b"1000 3\nabc5000 2\nde" if i.id == 1 else b"", None

        def close(self):
            pass
    monkeypatch.setattr(clips, "Looker", Looker)
    monkeypatch.setattr(scenes, "glance", lambda jpg: seen((len(jpg), 1)))
    assert clips.index(lib, lib.items, lambda *a: None, lambda: False) == 1
    assert clips.index(lib, lib.items, lambda *a: None, lambda: False) == 0 and asked == ["c240"] * 2
    assert lib.frame(films[0], 5000) == b"de" and lib.frame(films[1], 1000) is None
    monkeypatch.setattr(scenes, "meaning", lambda text: direction(2, .12))
    (key, (fits, best)), = clips.Clips(lib).search("x").items()
    assert key == (films[0].path, films[0].size) and fits > scenes.LIKELY and best == [5000]
    lib.clear_clips()
    assert lib.clips() == set() and clips.Clips(lib).search("x") == {}


def test_alike(lib):
    photos = [item(n) for n in range(40)]
    fill(lib, photos)
    lib.add_scenes({i: seen((99, 3), (5 if n < 8 else 20 + n, 2), (100 + n, .4)) for n, i in enumerate(photos)}, 1)
    index = scenes.Index(lib)
    keys = [(i.path, i.size) for i in photos]
    for examples in (keys[:1], keys[:4]):
        assert {k for k, s in index.alike(examples).items() if s >= scenes.LIKELY} == set(keys[:8])
    assert index.alike([("gone", 1)]) == {}


def test_rules_for_what_stays():
    a = item(1, CHAT + "WhatsApp Images/{}.jpg", size=900, taken=50)
    b, c = item(2, size=100, taken=70), item(3, "Pictures/{}.jpg", size=500, taken=60)
    first = {rule: looks.keep_first([a, b, c], rule)[0] for rule in looks.KEEP}
    assert first == {"best": a, "old": a, "new": b, "big": a, "camera": b, "chat": b}
    assert item(4, CHAT + "WhatsApp Images/Sent/{}.jpg").part == "sent" and item(5, CHAT + "WhatsApp Stickers/{}.webp").part == "stickers"
    assert item(6, CHAT + "WhatsApp Animated Gifs/{}.mp4", video=True).part == "gifs" and a.part == ""


def test_more_visible_faces_come_first():
    from trimleaf.onphone import Look
    a, b = item(1, size=5000), item(2, size=100)
    same = {(i.path, i.size): Look(7, 7, 90, 100, 50) for i in (a, b)}
    assert looks.similar([a, b], same) == [[a, b]]
    assert looks.similar([a, b], same, faces={(b.path, b.size): 2, (a.path, a.size): 1}) == [[b, a]]


def test_search_joins_photos_videos_and_text(lib, page):
    car, film, shot = item(1), item(2, "DCIM/Camera/{}.mp4", video=True, seconds=60), item(3, "Pictures/Screenshots/{}.png")
    fill(lib, [car, film, shot])
    lib.add_scenes({car: seen((5, 1)), shot: seen((8, 1))}, 1)
    lib.add_clip(film, [(1000, b"", seen((9, 1))), (31000, b"", seen((5, 3)))])
    lib.add_pages({shot: reader.Kept("Car insurance", "")})
    page.pages = lib.pages()
    page.search("car")
    assert until(lambda: page.grid.flat)
    titles = [t for t, _ in page.grid.sections]
    assert titles == ["Text in the picture for “car”", "Best matches for “car”"]
    assert page.grid.sections[0][1] == [shot] and set(page.grid.sections[1][1]) == {car, film}
    assert page.moments[film][0] == 31000 and page.grid.moments == {film: 31000}
    page.search_box.clear()
    assert page.view == "all" and page.grid.moments == {}


def test_like_and_back(lib, page):
    photos = [item(n) for n in range(30)]
    fill(lib, photos)
    lib.add_scenes({i: seen((99, 3), (5 if n < 6 else 20 + n, 2)) for n, i in enumerate(photos)}, 1)
    page.search("car")
    assert until(lambda: page.results)
    page.show_like(photos[0])
    assert until(lambda: page.results and page.view == "like")
    assert set(page.grid.sections[0][1]) == set(photos[1:6]) and not page.topic.isHidden() and page.kind_edits[0].isHidden()
    page.show_like(photos[1])
    page.go_back()
    assert page.like == photos[0]
    page.go_back()
    assert page.view == "search" and page.query == "car" and page.grid.flat and page.topic.isHidden()


def test_own_category(lib, page, monkeypatch):
    from trimleaf.ui import gallery
    photos = [item(n) for n in range(30)]
    fill(lib, photos)
    lib.add_scenes({i: seen((99, 3), (5 if n < 8 else 20 + n, 2)) for n, i in enumerate(photos)}, 1)
    monkeypatch.setattr(gallery.QInputDialog, "getItem", lambda *a, **k: ("  My  cars ", True))
    page.choose("all")
    page.grid.tick(photos[:3], True)
    page.new_kind()
    assert until(lambda: page.view == "kind")
    assert page.kind.name == "My cars" and set(page.grid.flat) == set(photos[:8]) and set(page.grid.flat[:3]) == set(photos[:3])
    assert not page.grid.ticks and not page.kind_edits[0].isHidden()
    page.grid.tick([photos[7]], True)
    page.teach(False)
    assert until(lambda: photos[7] not in page.grid.flat) and len(page.grid.flat) == 7
    page.grid.tick(photos[:3], True)
    page.teach(False)  # one example must stay
    assert len(page.kind.good) == 3
    page.go_back()
    assert page.view == "things" and page.things_list.item(0).text() == "My cars\n7"
    page.things_list.opened.emit(-page.kinds[0].id)
    monkeypatch.setattr(page.window_, "confirm", lambda *a, **k: True)
    page.drop_kind()
    assert until(lambda: page.view == "things") and lib.kinds() == []


def test_people_filter_and_person_search(lib, page):
    photos = [item(n) for n in range(1, 5)]
    fill(lib, photos)
    lib.add_scenes({i: seen((5, 1)) for i in photos}, 1)
    page.faced = {(photos[0].path, photos[0].size): 2, (photos[1].path, photos[1].size): 0}
    page.choose("all")
    page.crowd.setCurrentIndex(1)
    assert page.grid.flat == [photos[0]]
    page.crowd.setCurrentIndex(2)
    assert page.grid.flat == [photos[1]]  # the others were never looked at
    page.crowd.setCurrentIndex(0)
    from trimleaf.media import Person
    page.view, page.person, page.theirs = "people", Person(1, "Anna", 0, 1, b""), {photos[2].path}
    page.search("car")
    assert until(lambda: page.grid.flat)
    assert page.grid.sections == [("Best matches for “car” with Anna", [photos[2]])]


def test_whatsapp_parts_and_copies(lib, page, monkeypatch):
    from trimleaf.ui import gallery
    sent, copy, twin = item(1, CHAT + "WhatsApp Images/Sent/{}.jpg"), item(2, CHAT + "WhatsApp Images/{}.jpg", size=77), item(3, size=77)
    alone = [item(n, CHAT + "WhatsApp Images/{}.jpg", size=88) for n in (4, 5)]
    fill(lib, [sent, copy, twin, *alone])
    asked = []
    monkeypatch.setattr(gallery.actions, "identical", lambda phone, sizes, say: asked.append(sizes) or list(sizes.values()))
    page.choose("whatsapp")
    page.chat.setCurrentIndex(page.chat.findData("sent"))
    assert page.grid.flat == [sent]
    page.chat.setCurrentIndex(page.chat.findData("copies"))
    assert until(lambda: page.groups) and page.groups == [[twin, copy]] and asked == [{77: [copy, twin]}]
    page.tick_spares()
    calls = []
    monkeypatch.setattr(gallery, "delete_files", lambda w, items, finished, keep: calls.append((items, keep)) or finished(items))
    page.remove()
    assert calls == [([copy], {copy: twin})] and page.groups == [] and not page.grid.ticks
    page.choose("camera")
    assert page.chat.isHidden() and page.grid.flat == [twin]


def test_changing_the_rule_clears_old_ticks(lib, page):
    a, b = item(1, size=900, taken=50), item(2, size=100, taken=70)
    fill(lib, [a, b])
    page.looks, page.found = {1: 1}, {"similar": [[a, b]]}
    page.keep.setCurrentIndex(0)
    page.choose("similar")
    page.tick_spares()
    assert page.grid.ticks == {b}
    page.keep.setCurrentIndex(page.keep.findData("new"))
    assert not page.grid.ticks and page.groups == [[b, a]]


def test_old_codes_have_their_own_view(lib, page):
    old, fresh = item(1, "Pictures/Screenshots/{}.png"), item(2, "Pictures/Screenshots/{}.png", taken=time.time() - 60)
    fill(lib, [old, fresh])
    page.choose("all")
    assert page.chips["codes"].isHidden()
    page.pages = {(i.path, i.size): reader.CODE for i in (old, fresh)}
    page.choose("codes")
    assert page.grid.flat == [old] and not page.chips["codes"].isHidden()


def test_extras_turn_on_and_off(lib, page, tmp_path, monkeypatch):
    from trimleaf.ui.extras import ExtrasDialog, on
    monkeypatch.setattr(vision, "FOLDER", tmp_path / "models")
    (tmp_path / "models").mkdir()

    def fetch(models, progress):
        for name in models:
            (vision.FOLDER / name).write_bytes(b"x")
    monkeypatch.setattr(vision, "download", fetch)
    film = item(2, "DCIM/Camera/{}.mp4", video=True)
    fill(lib, [film])
    lib.add_clip(film, [(1000, b"", seen((9, 1)))])
    monkeypatch.setattr(vision, "CORES", 4)
    assert not on("closer")  # slower computers start without it
    monkeypatch.setattr(vision, "CORES", 8)
    d = ExtrasDialog(tmp_path / "media")
    assert [b.text() for b in d.buttons.values()] == ["Turn off", "Turn on", "Download (139 MB)", "Download (39 MB)"] and not on("films")
    for key in list(d.buttons)[1:]:
        d.buttons[key].click()
        assert until(lambda: not d.busy) and d.active(key)
    assert [b.text() for b in d.buttons.values()] == ["Turn off", "Turn off", "Remove", "Remove"] and d.changed and d.learn
    assert len(lib.clips()) == 1
    for key in d.buttons:
        d.buttons[key].click()
        assert until(lambda: not d.busy) and not d.active(key)
    assert lib.clips() == set() and list(vision.FOLDER.iterdir()) == []


def test_language_pack_cuts_words_like_the_original(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(vision, "FOLDER", tmp_path)
    vocab = {w: n for n, w in enumerate(("a", "car", "##s", "گا", "##ڑی", ",", "中"), 1)}
    (tmp_path / "many-tokens.json").write_text(json.dumps({"model": {"vocab": vocab}}))
    p = scenes.Pieces()
    assert p("a cars, گاڑی\u200c xyz 中中") == [101, 1, 2, 3, 6, 4, 5, 100, 7, 7, 102]
    assert len(p("a " * 300)) == 128


def test_learning_leaves_room_and_can_change_speed(lib, page, monkeypatch):
    from trimleaf.media import Look
    from trimleaf.ui import theme
    assert vision.SPEEDS["quiet"] <= vision.SPEEDS["normal"] <= vision.SPEEDS["fast"] and vision.speed == "normal"
    page.pace.setCurrentIndex(page.pace.findData("quiet"))
    assert vision.workers() == vision.SPEEDS["quiet"] and theme.load_settings()["pace"] == "quiet"
    photos = [item(n) for n in range(5)]
    fill(lib, photos)
    lib.store({}, {i: Look(0, 0, 9, 99, 99) for i in photos})
    monkeypatch.setattr(scenes, "whole", lambda raw: seen((1, 1)))
    monkeypatch.setattr(scenes, "closer", lambda raw: np.stack([seen((1, 1))] * 4))
    scenes.index(lib, photos, lambda *a: None, lambda: False, (1,))
    assert set(lib.scene_levels().values()) == {1}
    scenes.index(lib, photos, lambda *a: None, lambda: False, (2,))
    assert set(lib.scene_levels().values()) == {2}
    import sys
    if sys.platform == "win32":
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentThread.restype, k.GetThreadPriority.argtypes = ctypes.c_void_p, [ctypes.c_void_p]
        with vision.pool() as pool:
            assert pool.submit(lambda: k.GetThreadPriority(k.GetCurrentThread())).result() == -2
    page.pace.setCurrentIndex(page.pace.findData("normal"))


def test_search_settings_are_always_at_hand(lib, page, monkeypatch):
    from trimleaf.ui import gallery
    fill(lib, [item(1)])
    for view in ("all", "camera", "things", "similar"):
        page.choose(view)
        assert not page.extras.isHidden() and page.extras.isEnabled() and page.extras.text() == "Search settings"
    page.analyzing = True
    page.refresh()
    assert not page.extras.isEnabled()  # what is learned must not change meanwhile
    page.analyzing = False

    class Dialog:
        changed = learn = True

        def __init__(self, *_):
            pass

        def exec(self):
            pass
    monkeypatch.setattr(gallery, "ExtrasDialog", Dialog)
    page.choose("camera")
    page.show_extras()
    assert page.view == "camera" and not page.learn.isHidden()
    page.choose("people")
    page.show_extras()
    assert page.view == "things" and not page.learn.isHidden()


def test_each_kind_of_work_has_its_button(lib, page, monkeypatch):
    fill(lib, [item(1)])
    page.stop = False

    def shown():
        return {b.text(): (b.isEnabled(), b.objectName()) for b, _ in page.jobs.values() if not b.isHidden()}
    page.choose("all")
    assert shown() == {"Analyze photos": (True, "primary"), "Learn my photos": (True, "")}
    page.choose("things")
    assert shown() == {"Analyze photos": (True, ""), "Learn my photos": (True, "primary")}
    page.choose("people")
    assert shown() == {"Find faces": (True, "primary")}
    page.analyzing = "learn"  # seen from every view, and only one thing at a time
    page.refresh()
    assert shown() == {"Find faces": (False, ""), "Stop": (True, "primary")}
    page.choose("all")
    assert shown() == {"Analyze photos": (False, ""), "Stop": (True, "primary")}
    page.learn.click()
    assert page.stop and shown()["Stop"][0] is False
    page.analyzing, page.stop = "", False
    page.refresh()
    done = []
    monkeypatch.setattr(looks, "analyze", lambda *a: (done.append("look"), 0))
    monkeypatch.setattr(scenes, "index", lambda *a, **k: done.append("learn"))
    monkeypatch.setattr(vision, "CORES", 4)
    page.look.click()
    assert until(lambda: not page.analyzing) and done == ["look"]
    page.learn.click()  # from any view
    assert until(lambda: not page.analyzing) and done == ["look", "look", "learn"]


def test_what_to_do_while_waiting(lib, page, monkeypatch):
    from trimleaf.ui import gallery
    coffee, lunch, sleep = (text for _, text in gallery.PATIENCE)
    assert [gallery.patience(m) for m in (0, 2, 3, 29, 30, 119, 120, 900)] == ["", "", coffee, coffee, lunch, lunch, sleep, sleep]
    assert gallery.patience(100, sleep) == sleep and gallery.patience(90, sleep) == lunch and gallery.patience(100, coffee) == lunch
    fill(lib, [item(n) for n in range(300)])
    go = []
    monkeypatch.setattr(gallery, "on", lambda name: name == "reading")
    monkeypatch.setitem(gallery.COST, "reading", 10)  # 300 pictures: 50 minutes, known from the start
    monkeypatch.setattr(looks, "analyze", lambda library, items, progress, stopped: progress(1, 300) or (0, 0))

    def learn(*_):
        while not go:
            time.sleep(.01)
    monkeypatch.setattr(scenes, "index", learn)
    monkeypatch.setattr(reader, "index", lambda *a: 0)
    page.choose("all")
    page.learn.click()
    assert until(lambda: page.meanwhile.text()) and page.meanwhile.text() == lunch and not page.meanwhile.isHidden()
    go.append(1)
    assert until(lambda: not page.analyzing) and page.meanwhile.isHidden()
