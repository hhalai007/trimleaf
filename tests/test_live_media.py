"""Media features on a real emulator. LIVE_MEDIA is a folder with IMG_*.jpg files to use."""
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from trimleaf import actions as act, looks
from trimleaf.adb import Adb, Phone
from trimleaf.media import Library
from trimleaf.stream import Streamer

SERIAL, SOURCE = os.environ.get("LIVE_EMULATOR", ""), os.environ.get("LIVE_MEDIA", "")
pytestmark = pytest.mark.skipif(not (SERIAL.startswith("emulator-") and SOURCE), reason="no emulator given")
FOLDER = "/storage/emulated/0/Pictures/live test"


@pytest.fixture
def lib(tmp_path):
    p = Phone(Adb(), SERIAL)
    p.shell(f"rm -rf '{FOLDER}'; mkdir -p '{FOLDER}'")
    for name, to in (("IMG_1.jpg", "it's $one.jpg"), ("IMG_2.jpg", "two, three=4.jpg")):
        assert p.run("push", str(Path(SOURCE) / name), f"{FOLDER}/{to}").ok
    # Something has to move, or the recording is a single frame.
    p.shell(f"am start -a android.settings.SETTINGS >/dev/null; (for i in 1 2 3 4; do input swipe 500 1500 500 500 300; "
            f"input swipe 500 500 500 1500 300; done) & "
            f"screenrecord --time-limit 4 --size 320x640 /data/local/tmp/lt.mp4; "
            f"cp /data/local/tmp/lt.mp4 '{FOLDER}/clip.mp4'; rm /data/local/tmp/lt.mp4", 30)
    library = Library(p, 0, tmp_path / "db").load()
    yield library
    library.close()
    p.shell(f"rm -rf '{FOLDER}'")


def test_browse_analyze_stream_copy_delete(lib, tmp_path):
    mine = {i.name: i for i in lib.items if i.path.startswith(FOLDER)}
    assert set(mine) == {"it's $one.jpg", "two, three=4.jpg", "clip.mp4"} and all(i.size for i in mine.values())
    got = lib.fetch(list(mine.values()))
    assert set(got) == set(mine.values()) and max(got[mine["it's $one.jpg"]].width(), 0) == 512
    assert looks.analyze(lib, list(mine.values()), lambda *_: None, lambda: False) == (2, 0)
    assert looks.analyze(lib, list(mine.values()), lambda *_: None, lambda: False) == (0, 0)  # nothing twice
    clip, phone, streamer = mine["clip.mp4"], lib.phone, Streamer()
    whole = phone.read_bytes(f"cat '{clip.path}'")
    url = streamer.url(phone, clip.path, clip.size)
    assert urllib.request.urlopen(url).read() == whole and len(whole) == clip.size
    for ask, want in (("bytes=300-999", whole[300:1000]), ("bytes=-50", whole[-50:]), (f"bytes={clip.size - 9}-", whole[-9:])):
        r = urllib.request.urlopen(urllib.request.Request(url, headers={"Range": ask}))
        assert r.status == 206 and r.read() == want
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(url.replace(url.split("/")[3], "guess"))
    streamer.close()
    one = mine["it's $one.jpg"]
    assert act.save_copy(phone, one.path, one.size, tmp_path).ok
    second = act.save_copy(phone, one.path, one.size, tmp_path)
    assert second.ok and second.output.endswith("(2).jpg")
    assert not act.save_copy(phone, one.path, one.size + 1, tmp_path).ok
    assert act.delete_files(phone, [i.path for i in mine.values()], 0) == []
    lib.load()
    assert not [i for i in lib.items if i.path.startswith(FOLDER)]


def test_damaged_and_missing_files_do_not_spoil_the_rest(lib):
    p = lib.phone
    p.shell(f"echo junk > '{FOLDER}/broken.mp4'; echo junk > '{FOLDER}/broken.jpg'")
    lib.load()
    mine = [i for i in lib.items if i.path.startswith(FOLDER)]
    p.shell(f"rm '{FOLDER}/two, three=4.jpg'")
    got = {i.name for b in lib.batches(mine) for i in lib.fetch_all(b)}
    assert got == {"it's $one.jpg", "clip.mp4"}


def test_viewer_plays_from_the_phone(lib):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from trimleaf.ui.gallery import Viewer
    items = [i for i in lib.items if i.path.startswith(FOLDER)]
    v = Viewer(lib, Streamer(), items, next(n for n, i in enumerate(items) if i.video), set())
    v.audio.setMuted(True)
    seen, end = 0, time.time() + 15
    while seen < 200 and time.time() < end:
        app.processEvents()
        time.sleep(.01)
        seen = max(seen, v.player.position())
    assert seen >= 200, v.note.text()
    v.index = next(n for n, i in enumerate(items) if not i.video)
    v.show_current()
    end = time.time() + 10
    while v.picture.pix.width() < 1600 and time.time() < end:
        app.processEvents()
        time.sleep(.01)
    assert v.picture.pix.width() == 1600
    v.done(0)


def test_phone_and_computer_measure_alike(lib):
    from trimleaf.media import WORK
    from trimleaf.onphone import Looker
    mine = [i for i in lib.items if i.path.startswith(FOLDER)]
    looker = Looker(lib.phone)
    there = {i: look for i, jpg, look in looker.run(mine) if look}
    looker.close()
    assert set(there) == set(mine)  # the video too
    for i in mine:
        if i.video:
            continue
        here, seen = looks.look(lib.fetch([i], WORK)[i]), there[i]
        assert sum(bin((a ^ b) & (2 ** 64 - 1)).count("1") for a, b in zip(here[:2], seen[:2])) <= 6
        assert abs(here.light - seen.light) < 6 and abs(here.paper - seen.paper) < .1 and abs(here.text - seen.text) < .1
        assert (seen.width, seen.height) == (1600, 1200)
    time.sleep(1)
    assert lib.phone.shell("ps -A | grep -c app_process").output.strip() == "0"


def test_documents(lib):
    from trimleaf import docs
    p, root = lib.phone, "/storage/emulated/0/Download/live docs"
    p.shell(f"mkdir -p '{root}/.hidden'; cd '{root}'; echo same > a.pdf; cp a.pdf 'a (1).pdf'; echo diff > b.pdf; "
            "touch empty.txt; echo x > .hidden/c.pdf; echo x > photo.jpg")
    try:
        mine = [i for i in docs.list_documents(p) if i.path.startswith(root)]
        assert {i.name for i in mine} == {"a.pdf", "a (1).pdf", "b.pdf", "empty.txt"}
        assert [{i.name for i in g} for g in act.identical(p, docs.by_size(mine))] == [{"a.pdf", "a (1).pdf"}]
    finally:
        p.shell(f"rm -rf '{root}'")
