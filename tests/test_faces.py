import hashlib

import numpy as np
import pytest
from PyQt6.QtCore import QPointF, QRectF
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication

from trimleaf import faces, vision
from trimleaf.faces import Face
from trimleaf.media import Item, Library, encode

QAPP = QApplication.instance() or QApplication([])


def who(n, noise=0.0, seed=0):
    """A made-up face print: same n = same person."""
    v = np.random.default_rng(n).normal(size=128)
    v = v / np.linalg.norm(v) + np.random.default_rng(1000 + seed).normal(size=128) * noise
    return (v / np.linalg.norm(v)).astype(np.float32)


def item(n):
    return Item(n, False, f"/storage/emulated/0/DCIM/Camera/{n}.jpg", 1000 + n, 1.7e9 + n, 400, 300, mime="image/jpeg")


def face(person, seed, x=.1, size=90.0):
    image = QImage(192, 192, QImage.Format.Format_RGB32)
    image.fill(QColor.fromHsv(person * 40 % 360, 150, 200))
    return Face(x, .2, .2, .3, size, who(person, .03, seed), encode(image))


@pytest.fixture
def lib(tmp_path):
    library = Library(None, 0, tmp_path)
    library.items = [item(n) for n in range(1, 9)]
    library.by_path = {i.path: i for i in library.items}
    i = library.items
    # Persons 1 and 2 are together in the first three photos; 3 appears once.
    library.add_faces({i[0]: [face(1, 1), face(2, 2, .6)], i[1]: [face(1, 3), face(2, 4, .6)], i[2]: [face(1, 5), face(2, 6, .6)],
                       i[3]: [face(1, 7)], i[4]: [face(3, 8)], i[5]: []})
    faces.arrange(library)
    yield library
    library.close()


def test_grouping_keeps_people_apart():
    prints = np.stack([who(p, .03, s) for s, p in enumerate((1, 1, 1, 2, 2, 3))])
    g = faces.group(prints, np.arange(6), np.ones(6, bool))
    assert g[0] == g[1] == g[2] != g[3] == g[4] and len(set(g)) == 3
    # One photo cannot hold the same person twice, however alike the faces are.
    g = faces.group(prints[:2], np.array([7, 7]), np.ones(2, bool))
    assert g[0] != g[1]
    # An unclear face joins a person, but two unclear ones do not make one.
    g = faces.group(prints[:3], np.arange(3), np.array([True, True, False]))
    assert g[0] == g[1] == g[2]
    assert set(faces.group(prints[:3], np.arange(3), np.zeros(3, bool))) == {-1}


def test_people_are_kept_and_corrected(lib):
    people = lib.people()
    assert [p.photos for p in people] == [4, 3]
    one, two = people
    assert lib.paths_of(one.id) == {item(n).path for n in (1, 2, 3, 4)}
    assert len(lib.faces_in(lib.items[0])) == 2 and len(lib.searched()) == 6
    lib.name_person(two.id, "Sam")
    lib.not_person(two.id, [item(3).path])
    lib.add_faces({lib.items[6]: [face(2, 9)]})
    faces.arrange(lib)
    sam = lib.people()[0]
    assert (sam.id, sam.name) == (two.id, "Sam")  # named people come first and keep their number
    assert lib.paths_of(sam.id) == {item(n).path for n in (1, 2, 7)}  # gained one, and the wrong one stays out
    other = next(p for p in lib.people() if not p.name)
    lib.merge_people(other.id, sam.id)
    assert [(p.id, p.name) for p in lib.people()] == [(other.id, "Sam")]
    lib.forget([item(1).path])
    assert item(1).path not in lib.paths_of(other.id)
    lib.clear_faces()
    assert not lib.people() and not lib.searched()


def test_models_come_from_our_copy_first_and_downloads_continue(tmp_path, monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    body, asked = b"model" * 100, []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            asked.append((self.path, self.headers.get("Range")))
            if self.path == "/own/b.onnx" or self.path == "/own/c.onnx":
                self.send_error(404)
                return
            start = int(self.headers["Range"][6:-1]) if self.headers.get("Range") else 0
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            self.wfile.write(body[start:200] if self.path == "/maker/c" and not start else body[start:])
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}/"
    monkeypatch.setattr(vision, "FOLDER", tmp_path)
    monkeypatch.setattr(vision, "OWN", root + "own/")
    good = hashlib.sha256(body).hexdigest()
    try:
        vision.download({"a.onnx": (root + "maker/a", good), "b.onnx": (root + "maker/b", good)})
        assert [p for p, _ in asked] == ["/own/a.onnx", "/own/b.onnx", "/maker/b"]
        with pytest.raises(RuntimeError, match="damaged"):
            vision.download({"bad.onnx": (root + "maker/bad", "0" * 64)})
        assert sorted(p.name for p in tmp_path.iterdir()) == ["a.onnx", "b.onnx"]
        with pytest.raises(OSError):  # the connection breaks after 200 of 500 bytes
            vision.download({"c.onnx": (root + "maker/c", good)})
        assert (tmp_path / "c.onnx.part").stat().st_size == 200
        seen = []
        vision.download({"c.onnx": (root + "maker/c", good)}, seen.append)
        assert asked[-1] == ("/maker/c", "bytes=200-") and seen[-1] == 500
        assert (tmp_path / "c.onnx").read_bytes() == body and vision.installed({"c.onnx": None})
    finally:
        server.shutdown()
        server.server_close()


def test_page_shows_one_person(lib, monkeypatch):
    from trimleaf.ui import gallery
    from trimleaf.ui.window import Window

    class NoPhone:
        def devices(self):
            return []
    w = Window(NoPhone())
    w.timer.stop()
    page = w.media
    page.library, page.people = lib, lib.people()
    page.choose("people")
    assert page.people_list.count() == 2 and page.grid.isHidden() and not page.people_list.isHidden()
    one = page.people[0]
    page.show_person(one.id)
    assert {i.id for i in page.grid.flat} == {1, 2, 3, 4} and not page.who.isHidden()
    monkeypatch.setattr(gallery, "ask_name", lambda *a: "Ada")
    page.name_person()
    assert page.person.name == "Ada" and page.called.text() == "Ada"
    page.grid.tick([lib.items[3]], True)
    page.not_person()
    assert {i.id for i in page.grid.flat} == {1, 2, 3} and not page.grid.ticks
    page.hide_person()
    assert page.person is None and page.people_list.count() == 1
    page.choose("all")
    page.show_person(one.id)  # as when a face is clicked in the viewer
    assert page.view == "people" and page.person.name == "Ada"


def test_faces_can_be_clicked_in_a_picture():
    from trimleaf.ui.gallery import Picture
    p = Picture()
    p.resize(400, 300)
    image = QImage(800, 600, QImage.Format.Format_RGB32)
    p.show_image(image)
    p.faces = [(.1, .2, .2, .3, 5, "Ada"), (.6, .2, .2, .3, None, "")]
    assert p.boxes(p.area())[0] == QRectF(40, 60, 80, 90)
    assert p.person_at(QPointF(80, 100)) == 5 and p.person_at(QPointF(280, 100)) is None and p.person_at(QPointF(5, 5)) is None
