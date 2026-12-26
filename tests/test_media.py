import random

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from trimleaf import actions, looks, media
from trimleaf.adb import Result
from trimleaf.media import Item, Library
from trimleaf.onphone import HelperError, Look

QAPP = QApplication.instance() or QApplication([])


def scene(seed, shift=0, size=800):
    r = random.Random(seed)
    image = QImage(size, size * 3 // 4, QImage.Format.Format_RGB32)
    image.fill(QColor.fromHsv(r.randrange(360), 120, 180))
    p = QPainter(image)
    for _ in range(50):
        p.setBrush(QColor.fromHsv(r.randrange(360), r.randrange(80, 255), r.randrange(60, 255)))
        p.drawEllipse(r.randrange(size) + shift, r.randrange(size), r.randrange(20, 200), r.randrange(20, 200))
    p.end()
    return image


def blur(image, to=90):
    smooth = Qt.TransformationMode.SmoothTransformation
    w, h = image.width(), image.height()
    return image.scaled(to, to * h // w, transformMode=smooth).scaled(w, h, transformMode=smooth)


def item(n, path="/storage/emulated/0/DCIM/Camera/{}.jpg", **kw):
    return Item(n, kw.pop("video", False), path.format(n), kw.pop("size", 1000 + n), mime="image/jpeg", **kw)


def test_listing():
    text = ("Row: 0 _id=7, _size=123, datetaken=1700000000000, date_modified=5, width=40, height=30, "
            "mime_type=image/jpeg, _data=/storage/emulated/0/DCIM/a, b=c.jpg\n"
            "Row: 1 _id=8, _size=NULL, datetaken=NULL, date_modified=1600000000, width=NULL, height=NULL, "
            "duration=61500, mime_type=video/mp4, _data=/storage/emulated/0/x/v.mp4\n")
    a, b = media.parse_listing(text, False)
    assert (a.path, a.size, a.taken, a.folder) == ("/storage/emulated/0/DCIM/a, b=c.jpg", 123, 1700000000, "DCIM")
    assert (b.size, b.taken, b.seconds) == (0, 1600000000, 61.5)


def test_frames_survive_a_cut_connection():
    assert media.parse_frames(b"1 3\nabc2 0\n5 4\n1 2\n9 10\nshort") == {1: b"abc", 5: b"1 2\n"}
    assert media.parse_frames(b"error text") == {}


def test_looks_and_groups():
    pictures = {1: scene(1), 2: scene(1, shift=4), 3: scene(2), 4: blur(scene(3)), 5: QImage(400, 300, QImage.Format.Format_RGB32)}
    pictures[5].fill(QColor(5, 5, 5))
    items = [item(n, width=4000 if n == 2 else 800, height=3000 if n == 2 else 600) for n in pictures]
    seen = {(i.path, i.size): looks.look(pictures[i.id]) for i in items}
    assert [[i.id for i in g] for g in looks.similar(items, seen)] == [[2, 1]]  # the more detailed one first
    assert [i.id for i in looks.blurry(items, seen)] == [4]
    assert [i.id for i in looks.dark(items, seen)] == [5]


def test_soft_background_is_not_blurry():
    sharp = scene(4)
    mixed = blur(sharp)
    p = QPainter(mixed)
    p.drawImage(250, 150, sharp.copy(250, 150, 420, 320))
    p.end()
    assert looks.look(mixed)[2] > looks.BLURRY > looks.look(blur(sharp))[2]


def test_cache_and_batches(tmp_path):
    lib = Library(None, 0, tmp_path)
    a, b = item(1), item(2, size=20 * 2 ** 20)
    lib.items, lib.by_path = [a, b], {a.path: a, b.path: b}
    lib.store({a: b"jpg"}, {a: Look(1, -2, 3.0, 4.0, 5.0)})
    assert lib.cached([a, b]) == {a: b"jpg"} and lib.looks() == {(a.path, a.size): Look(1, -2, 3.0, 4.0, 5.0)}
    assert lib.cost(b) < 100_000  # too large to pull: the phone makes a preview
    assert [len(x) for x in lib.batches([item(n, size=3 * 2 ** 20) for n in range(5)])] == [2, 2, 1]
    lib.forget([a.path])
    assert lib.items == [b] and not lib.cached([a]) and not lib.looks()
    lib.close()


class Shell:
    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def shell(self, command, timeout=30):
        self.sent.append(command)
        return Result(True, self.answer)


def test_delete_files_reports_what_is_left():
    root = "/storage/emulated/0/"
    phone = Shell(f"LEFT {root}a b.jpg\nEND\n")
    assert actions.delete_files(phone, [root + "a b.jpg", root + "c.jpg", root + "../x", "/data/y"], 0) == \
        [root + "../x", "/data/y", root + "a b.jpg"]
    assert "/data/y" not in phone.sent[0]
    assert actions.delete_files(Shell("Timed out"), [root + "c.jpg"], 0) == [root + "c.jpg"]


@pytest.fixture
def grid():
    from trimleaf.ui.gallery import Grid
    g = Grid()
    g.resize(700, 500)
    g.show()
    QAPP.processEvents()
    yield g
    g.close()


def test_grid_scales_and_picks(grid):
    items = [item(n) for n in range(50000)]
    grid.show_items([("", items)])
    assert len(list(grid._tiles())) < 60
    opened = []
    grid.opened.connect(opened.append)
    tile = grid.tile + grid.GAP
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(tile + 20, 60))
    assert opened == [1] and not grid.ticks
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(grid.tile - 20, 20))
    assert grid.ticks == {items[0]}
    QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, QPoint(2 * tile + 20, 60))
    assert grid.ticks == set(items[:3])
    bar = grid.verticalScrollBar()
    bar.setValue(bar.maximum())
    assert max(i for i, _ in grid._tiles()) == 49999


def test_grid_sections(grid):
    items = [item(n) for n in range(9)]
    grid.show_items([("one", items[:2]), ("none", []), ("two", items[2:])])
    assert [i for i, _ in grid._tiles()] == list(range(len(list(grid._tiles()))))
    assert sorted(grid.titles.values()) == ["one", "two"] and grid.flat == items


def test_a_blurry_copy_is_never_the_best():
    sharp, soft = scene(1), blur(scene(1))
    for size in ({"width": 9000, "height": 6750}, {}):
        a, b = item(1, width=800, height=600), item(2, size=10 ** 7, **size)
        seen = {(a.path, a.size): looks.look(sharp), (b.path, b.size): looks.look(soft)}
        assert [[i.id for i in g] for g in looks.similar([b, a], seen)] == [[1, 2]]


def test_a_cut_batch_is_retried_and_losses_are_counted(tmp_path, monkeypatch):
    lib = Library(None, 0, tmp_path)
    lib.helper_works = False
    items = [item(n) for n in range(4)]

    def fetch(batch, limit=512, whole=False):
        if len(batch) > 1:
            return {batch[0]: scene(0)}  # the rest was lost on the way
        return {} if batch[0].id == 3 else {batch[0]: scene(batch[0].id)}
    monkeypatch.setattr(lib, "fetch", fetch)
    assert looks.analyze(lib, items, lambda *_: None, lambda: False) == (4, 1)
    assert len(lib.looks()) == 3
    clip = item(9, video=True)
    assert [clip] in lib.batches([items[0], clip, items[1]])
    lib.close()


def receipt():
    image = QImage(600, 1000, QImage.Format.Format_RGB32)
    image.fill(QColor(236, 234, 228))
    p = QPainter(image)
    p.setPen(QColor(40, 40, 45))
    f = p.font()
    f.setPixelSize(22)
    p.setFont(f)
    for y in range(40, 980, 32):
        for x in range(30, 560, 14):  # strokes stand in for letters: no font is needed offscreen
            p.fillRect(x, y, 3, 16, QColor(40, 40, 45))
            p.fillRect(x, y + 7, 9, 3, QColor(40, 40, 45))
    p.end()
    return image


def test_photos_are_sorted_by_what_they_show():
    flat = QImage(800, 800, QImage.Format.Format_RGB32)
    flat.fill(QColor(220, 30, 60))
    p = QPainter(flat)
    p.fillRect(100, 100, 400, 200, QColor(20, 40, 200))
    p.end()
    grainy, r = blur(scene(1), 300), random.Random(1)  # a real photo always has some noise
    for y in range(grainy.height()):
        for x in range(grainy.width()):
            c, n = grainy.pixelColor(x, y), r.randrange(-6, 7)
            grainy.setPixelColor(x, y, QColor(*(min(255, max(0, v + n)) for v in (c.red(), c.green(), c.blue()))))
    wa = "/storage/emulated/0/WhatsApp Images/{}.jpg"
    paper, meme, photo, shot = item(1, wa), item(2, wa), item(3, wa), item(4, "/x/Screenshots/{}.jpg")
    taken = item(5)  # flat, but from the camera folder
    seen = {(i.path, i.size): looks.look(m) for i, m in (
        (paper, receipt()), (meme, flat), (photo, grainy), (shot, receipt()), (taken, flat))}
    items = [paper, meme, photo, shot, taken]
    assert looks.documents(items, seen) == [paper] and looks.graphics(items, seen) == [meme]


class FakeLooker:
    """Answers all but `bad`; the first time it meets `bad`, it hangs."""

    def __init__(self, bad):
        self.bad, self.closed = bad, 0

    def run(self, items, stopped=None, patience=0):
        for i in items:
            if i.id == self.bad:
                e = HelperError("slow")
                e.stuck = True
                raise e
            yield i, b"jpg", Look(1, 2, 3, 4, 5)

    def close(self):
        self.closed += 1


def test_analysis_gets_past_a_file_that_hangs(tmp_path, monkeypatch):
    lib = Library(None, 0, tmp_path)
    fake = FakeLooker(30)
    monkeypatch.setattr(lib, "looker", lambda: fake)
    monkeypatch.setattr(looks, "Looker", lambda *_: fake)
    items = [item(n) for n in range(100)]
    done, unread = looks.analyze(lib, items, lambda *_: None, lambda: False)
    assert done == 100 and unread == 8 and len(lib.looks()) == 92
    lib.close()


def test_date_filter():
    from datetime import datetime

    from PyQt6.QtCore import QDate

    from trimleaf.ui.filework import DateFilter
    d, now = DateFilter(), datetime(2026, 12, 22, 15)

    def at(*day):
        return item(1, taken=datetime(*day).timestamp())
    d.set_years([2024, 2026, 2024])
    texts = [d.pick.itemText(n) for n in range(d.pick.count())]
    assert texts[-3:] == ["2026", "2024", "Choose dates…"] and d.filter([at(1999, 1, 1)])
    d.pick.setCurrentIndex(texts.index("Last 7 days"))
    lo, hi = d.bounds(now)
    assert lo == datetime(2026, 12, 16).timestamp() and hi == float("inf")
    d.pick.setCurrentIndex(texts.index("Older than 1 year"))
    lo, hi = d.bounds(now)
    assert not lo <= item(1).taken < hi and lo <= at(2025, 12, 1).taken < hi  # undated is not old
    d.pick.setCurrentIndex(texts.index("2024"))
    assert d.filter([at(2024, 12, 31, 23), at(2025, 1, 1), at(2023, 12, 31)]) == [at(2024, 12, 31, 23)]
    d.pick.setCurrentIndex(len(texts) - 1)
    d.start.setDate(QDate(2025, 3, 9))
    d.end.setDate(QDate(2025, 3, 5))  # the wrong way round is understood
    assert len(d.filter([at(2025, 3, 5), at(2025, 3, 9, 23), at(2025, 3, 10), at(2025, 3, 4, 23)])) == 2


def test_document_versions():
    from trimleaf import docs
    names = ["Report.pdf", "report (2).pdf", "Report_v3.pdf", "Report 2024.pdf", "Report.docx", "(1).pdf"]
    items = [Item(-n, False, f"/storage/emulated/0/Download/{x}", 10, n) for n, x in enumerate(names, 1)]
    assert [[i.name for i in g] for g in docs.versions(items)] == [["Report_v3.pdf", "report (2).pdf", "Report.pdf"]]
    assert [docs.kind(i) for i in items[3:5]] == ["PDF", "Word"]
