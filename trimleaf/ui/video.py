"""Video analyzer page: a player with a timeline of who is visible when, and a search inside the video."""
from __future__ import annotations

import csv
import os
import re
import time
from pathlib import Path

from PyQt6.QtCore import QRectF, QSize, Qt, QUrl
from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QMenu, QMessageBox, QProgressBar,
                             QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from .. import faces, scenes, videos
from ..adb import Phone
from ..media import VIDEOS, Item, Person
from ..stream import Streamer
from ..videos import BODY, HEAD, WHOLE, Moment, Someone, Video
from . import theme
from .common import Task, human_size
from .people import FacesDialog, PeopleList, PickPerson, ScenesDialog, ask_name
from .timeline import Row, Timeline, clock
from .tools import ToolTab
from .widgets import FlowLayout, button, card, count, label, wrapping

FEW, BRIEF = 12, 3000   # people always listed; others who are visible for less than this are folded away


def lasting(ms: int) -> str:
    s = round(ms / 1000)
    return f"{s} s" if s < 60 else f"{s // 60}:{s % 60:02}" if s < 3600 else f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}"


class VideoPage(ToolTab):
    MODES = (("smart", "Smart", "Compares three pictures a second, and looks closely where something changes and after every cut. Good for most videos."),
             ("fast", "Fast", "One picture every three seconds. Misses short moments."),
             ("thorough", "Thorough", "Looks closely three times a second, always. Takes two to three times as long."))

    def __init__(self, window, store: videos.Store | None = None):
        super().__init__(window)
        self._store = store
        self.source: tuple[str, str] | None = None  # key and name of the video shown
        self.item: tuple[Phone, Item] | None = None # when it is on a phone
        self.path = ""                              # when it is on this computer
        self.video: Video | None = None
        self.people: list[Someone] = []
        self.things: list = []
        self.found: list[Moment] = []
        self.index: videos.Index | None = None
        self.running = ""                           # key of the video being analyzed
        self.stop = self.loading = self.again = self.every_one = False
        self.person = 0
        self.tour: list[tuple[int, int]] = []       # parts played one after another
        self.began = (0.0, 0)
        self.streams: dict[str, Streamer] = {}
        self.start_at = 0
        self.player = None
        self.faces: dict[int, QPixmap] = {}
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        top = QWidget()
        row = wrapping(top, FlowLayout(top, 9, 36))
        self.recent = QComboBox()
        self.recent.setFixedWidth(230)
        self.recent.setPlaceholderText("Analyzed videos")
        self.recent.activated.connect(lambda _: self.reopen(self.recent.currentData()))
        self.mode = QComboBox()
        for n, (key, name, tip) in enumerate(self.MODES):
            self.mode.addItem(name, key)
            self.mode.setItemData(n, tip, Qt.ItemDataRole.ToolTipRole)
        self.mode.setCurrentIndex(max(0, self.mode.findData(theme.load_settings().get("video_mode", "smart"))))
        self.mode.setToolTip("\n".join(f"{name}: {tip}" for _, name, tip in self.MODES))
        self.mode.currentIndexChanged.connect(lambda _: (theme.save_settings(video_mode=self.mode.currentData()), self._buttons()))
        self.go = button("Analyze", self.toggle, "primary", "Finds faces and things in this video. Runs on this computer; nothing is uploaded.")
        self.bar = QProgressBar()
        self.bar.setFixedWidth(120)
        self.bar.setTextVisible(False)
        self.bar.hide()
        self.info, self.meanwhile = label("", "muted"), label("", "h3")
        self.meanwhile.hide()
        self.drop = button("Delete results…", self.forget, "link", "Deletes what was found in this video, with its faces and names. The video stays.")
        for w in (button("Open a video…", self.browse, "", "A video on this computer. For one on the phone, open it under "
                         "“Photos and videos” and click “Analyze video”."), self.recent, self.mode, self.go, self.bar, self.info, self.meanwhile, self.drop):
            row.addWidget(w)
        self.box.addWidget(top)

        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        self.box.addWidget(split, 1)
        upper = QWidget()
        both = QHBoxLayout(upper)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(12)
        frame, inner = card(margins=(10, 10, 10, 8))
        self.stack = QStackedWidget()
        self.stack.setMinimumHeight(150)
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.hello = label("Open a video, or drop one here.\n\nTrimleaf then shows who is in it and when, and finds moments such as "
                           "“sunglasses”, “red jacket” or “riding a bike”.", "muted", True)
        self.hello.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self.hello)
        inner.addWidget(self.stack, 1)
        row = QHBoxLayout()
        self.play = button("Play", self._toggle)
        self.play.setFixedWidth(80)
        self.clock = label("", "muted")
        self.title = label("", "h3")
        self.sound = button("Mute", self._mute, "link")
        self.closer, self.wider = button("+", lambda: self.timeline.set_zoom(self.timeline.zoom * 1.6), "", "Show less time, larger. Ctrl and the mouse wheel do the same."), \
            button("−", lambda: self.timeline.set_zoom(self.timeline.zoom / 1.6), "", "Show more time")
        for b in (self.closer, self.wider):
            b.setFixedWidth(38)
        for w in (self.play, self.clock, self.sound):
            row.addWidget(w)
        row.addWidget(self.title, 1)
        row.addWidget(label("Timeline", "muted"))
        row.addWidget(self.wider)
        row.addWidget(self.closer)
        inner.addLayout(row)
        both.addWidget(frame, 1)

        frame, inner = card(margins=(12, 12, 8, 8))
        self.side = frame
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Find: sunglasses, red jacket…")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.returnPressed.connect(self.search)
        self.search_box.textChanged.connect(lambda t: self._show_found([]) if not t else None)
        inner.addWidget(self.search_box)
        row = QHBoxLayout()
        self.part = QComboBox()
        for name, key in (("Look at: what fits", None), ("Look at: whole picture", WHOLE), ("Look at: heads", HEAD), ("Look at: clothes, upper body", BODY)):
            self.part.addItem(name, key)
        self.part.setToolTip("Sunglasses and hats are searched on heads, jackets and shirts on upper bodies, everything else in the whole picture.")
        self.part.currentIndexChanged.connect(lambda _: self.search() if self.search_box.text() else None)
        self.back, self.next = button("‹", lambda: self.step(-1), "", "Previous moment"), button("›", lambda: self.step(1), "", "Next moment")
        for b in (self.back, self.next):
            b.setFixedWidth(34)
        row.addWidget(self.part, 1)
        row.addWidget(self.back)
        row.addWidget(self.next)
        inner.addLayout(row)
        self.verdict = label("", "muted", True)
        inner.addWidget(self.verdict)
        self.results = QListWidget(objectName="flush")
        self.results.setIconSize(QSize(112, 64))
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.results.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.results.setCursor(Qt.CursorShape.PointingHandCursor)
        self.results.itemClicked.connect(lambda i: self.jump(max(0, i.data(Qt.ItemDataRole.UserRole) - 1000)))
        self.results.itemActivated.connect(lambda i: self.jump(max(0, i.data(Qt.ItemDataRole.UserRole) - 1000)))
        inner.addWidget(self.results, 1)
        self.save = button("Save list…", self.export, "link", "The moments as a table for Excel")
        inner.addWidget(self.save, 0, Qt.AlignmentFlag.AlignLeft)
        both.addWidget(frame)
        split.addWidget(upper)

        frame, inner = card(margins=(10, 8, 6, 6))
        self.who = QWidget()
        row = QHBoxLayout(self.who)
        row.setContentsMargins(4, 0, 4, 0)
        self.called = label("", "h3")
        self.edits = [button("Name…", self.name_person, "", "Trimleaf recognizes named people in other videos"),
                      button("Same person as…", self.merge_person), button("Hide", self.hide_person)]
        row.addWidget(self.called)
        for b in self.edits:
            row.addWidget(b)
        row.addStretch()
        row.addWidget(button("Everyone", lambda: self.choose(0), "link"))
        inner.addWidget(self.who)
        self.timeline = Timeline()
        self.timeline.picture = self._still
        self.timeline.jumped.connect(self._jumped)
        self.timeline.chosen.connect(self._row_clicked)
        self.timeline.asked.connect(self._menu)
        inner.addWidget(self.timeline, 1)
        self.more = button("", self._toggle_everyone, "link")
        inner.addWidget(self.more, 0, Qt.AlignmentFlag.AlignLeft)
        split.addWidget(frame)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([420, 260])
        self._show_found([])
        self._list()
        self._buttons()

    @property
    def store(self) -> videos.Store:
        if self._store is None:
            self._store = videos.Store()
        return self._store

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.side.setFixedWidth(306 if self.width() > 860 else 236)
        self.title.setVisible(self.width() > 860)

    # --- opening ---
    def ensure(self):
        """The page is shown."""
        self._recent()

    def _recent(self):
        self.recent.clear()
        for v in self.store.videos():
            self.recent.addItem(v.name + ("" if v.whole else "  (not finished)"), v.key)
        self.recent.setCurrentIndex(self.recent.findData(self.source[0]) if self.source else -1)
        self.recent.setVisible(self.recent.count() > 0)

    def browse(self):
        kinds = " ".join(f"*.{x}" for x in sorted(VIDEOS))
        path, _ = QFileDialog.getOpenFileName(self, "Open a video", theme.load_settings().get("video_folder", ""), f"Videos ({kinds});;All files (*)")
        if path:
            theme.save_settings(video_folder=str(Path(path).parent))
            self.open_file(path)

    def open_file(self, path: str):
        path = os.path.abspath(path)
        try:
            about = os.stat(path)
        except OSError as e:
            QMessageBox.warning(self, "That did not work", str(e))
            return
        self.item, self.path = None, path
        self._opened(f"file:{about.st_size}:{int(about.st_mtime)}:{path}", os.path.basename(path))

    def open_item(self, phone: Phone, item: Item):
        self.item, self.path = (phone, item), ""
        self._opened(f"phone:{phone.serial}:{item.size}:{item.path}", item.name)

    def reopen(self, key: str):
        """A video from the list. It may be gone, or on a phone that is not connected: then only the results are shown."""
        if m := re.fullmatch(r"file:(\d+):(-?\d+):(.*)", key or "", re.S):
            self.item, self.path = None, m[3] if os.path.isfile(m[3]) else ""
            self._opened(key, os.path.basename(m[3]))
        elif m := re.fullmatch(r"phone:(.+?):(\d+):(/.*)", key or "", re.S):
            phone, self.path = self.window_.phone, ""
            here = phone and phone.serial == m[1]
            self.item = (phone, Item(0, True, m[3], int(m[2]), 0)) if here else None
            self._opened(key, m[3].rsplit("/", 1)[-1])

    def _opened(self, key: str, name: str):
        self.source, self.video, self.person, self.tour = (key, name), None, 0, []
        self.people, self.things, self.index, self.every_one = [], [], None, False
        self.faces.clear()
        self.search_box.clear()
        self._show_found([])
        self.title.setText(self.title.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 360))
        self.title.setToolTip(self.path or (self.item[1].path if self.item else name))
        self.info.setText("")
        if v := self.store.video(key):
            self.store.touch(v.id)
            self.mode.setCurrentIndex(self.mode.findData(v.mode))
        self._load_player()
        self._recent()
        self._list()
        self._buttons()
        self.reload()

    def _address(self, use: str) -> str:
        """Where to read the video. The player and the analyzer each get their own way to the phone."""
        if self.path:
            return self.path
        if not self.item:
            return ""
        phone, i = self.item
        if use not in self.streams:
            self.streams[use] = Streamer()
        return self.streams[use].url(phone, i.path, i.size, i.mime)

    def _load_player(self):
        address = self._address("play")
        if not address:
            if self.player:
                self.player.setSource(QUrl())
            self.hello.setText("This video is not here any more. The results can still be looked at."
                               if self.source[0].startswith("file") else "Connect the phone with this video to play it. The results can still be looked at.")
            self.stack.setCurrentIndex(0)
            return
        if not self.player:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
            from PyQt6.QtMultimediaWidgets import QVideoWidget
            self.screen = QVideoWidget()
            self.stack.addWidget(self.screen)
            self.audio, self.player = QAudioOutput(self), QMediaPlayer(self)
            self.player.setAudioOutput(self.audio)
            self.player.setVideoOutput(self.screen)
            self.playing = QMediaPlayer.PlaybackState.PlayingState
            ready = (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia)
            self.player.mediaStatusChanged.connect(lambda s: self._start() if s in ready else None)
            self.player.positionChanged.connect(self._moved)
            self.player.durationChanged.connect(lambda _: self._list())
            self.player.playbackStateChanged.connect(lambda s: self.play.setText("Pause" if s == self.playing else "Play"))
            self.player.errorOccurred.connect(lambda _, text: self.info.setText(f"Cannot play this here ({text})."))
        self.stack.setCurrentWidget(self.screen)
        self.start_at = 0
        self.player.setSource(QUrl(address) if address.startswith("http") else QUrl.fromLocalFile(address))
        self.player.pause()     # shows the first picture

    def dragEnterEvent(self, e):
        if any(u.toLocalFile().rsplit(".", 1)[-1].lower() in VIDEOS for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls():
            if u.toLocalFile().rsplit(".", 1)[-1].lower() in VIDEOS:
                self.open_file(u.toLocalFile())
                return

    def shut(self):
        """The window closes, or the page is left."""
        self.stop = True
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl())
        for s in self.streams.values():
            s.close()
        self.streams.clear()

    def hideEvent(self, e):
        if self.player:
            self.player.pause()
        super().hideEvent(e)

    # --- analyzing ---
    def _buttons(self):
        here = bool(self.source and self.running == self.source[0])
        v = self.video
        self.go.setText("Stop" if here else "Analyze" if not v or not v.done else
                        "Continue" if not v.whole and v.mode == self.mode.currentData() else "Analyze again")
        self.go.setEnabled(not self.stop if here else bool(self.path or self.item) and not self.running)
        self.mode.setEnabled(not here)
        self.drop.setVisible(bool(v) and not here)
        for b in self.edits:
            b.setEnabled(not here)
            b.setToolTip("Possible when the analysis is finished" if here else "")
        self.bar.setVisible(bool(self.running))
        self.search_box.setEnabled(bool(v and v.done))

    def _ready(self) -> bool:
        if not faces.installed() and not FacesDialog(self.window_).exec():
            return False
        if not scenes.installed() and not ScenesDialog(self.window_).exec():
            return False
        if not theme.load_settings().get("video_note"):
            if QMessageBox.information(
                    self, "Before you analyze videos", "Everything stays on this computer. Trimleaf saves small pictures, faces and the names you "
                    "give, not encrypted, until you click “Delete results”.\n\nFaces of other people are personal data. Use this for your own "
                    "videos, not to identify or follow strangers.\n\nResults are guesses. Check the video before you rely on them.",
                    QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Ok:
                return False
            theme.save_settings(video_note=True)
        return True

    def toggle(self):
        if self.running:
            self.stop = True
            self.info.setText("Stopping…")
            self._buttons()
            return
        if not self.source or not self._ready():
            return
        v, mode = self.video, self.mode.currentData()
        if v and (v.whole or v.mode != mode) and v.done and QMessageBox.question(
                self, "Analyze again", "The results of this video are replaced. Names you gave are recognized again; hidden and joined "
                "people have to be corrected again.") != QMessageBox.StandardButton.Yes:
            return
        (key, name), address, store = self.source, self._address("read"), self.store
        self.running, self.stop, self.began = key, False, (time.monotonic(), v.done if v and not v.whole and v.mode == mode else 0)
        self.bar.setRange(0, 0)
        self.info.setText("Opening the video…")
        self._buttons()
        Task(lambda emit: videos.analyze(store, address, key, name, mode, emit, lambda: self.stop),
             lambda v: self._ended("" if v.whole else "Stopped. “Continue” goes on from here."), self._ended, self._progress).start()

    def _progress(self, v: Video):
        from .gallery import patience
        self.bar.setRange(0, max(1, v.ms))
        self.bar.setValue(v.done)
        spent, since = time.monotonic() - self.began[0], v.done - self.began[1]
        left = (v.ms - v.done) * spent / since / 60 if since > 0 and spent > 5 else 0
        if not self.stop:
            self.info.setText(f"{clock(v.done)} of {clock(v.ms)}" + (f", about {count(max(1, round(left)), 'minute')} left" if left else "")
                              + ("" if self.source and self.source[0] == self.running else f" ({v.name})"))
        text = patience(left, self.meanwhile.text())
        self.meanwhile.setText(text)
        self.meanwhile.setVisible(bool(text))
        if self.source and self.source[0] == v.key:
            self.reload()

    def _ended(self, text: str):
        mine = self.source and self.source[0] == self.running
        self.running, self.stop = "", False
        self.meanwhile.hide()
        if s := self.streams.pop("read", None):
            s.close()
        self.info.setText(text)
        self._recent()
        self._buttons()
        if mine:
            self.reload()

    def reload(self):
        """Read the results again, in the background."""
        if not self.source:
            return
        if self.loading:
            self.again = True
            return
        self.loading, self.again = True, False
        key, store = self.source[0], self.store
        busy = self.running == key

        def work(_):
            v = store.video(key)
            if not v:
                return key, None, [], [], None
            index = videos.Index(store, v)
            return key, v, store.people(v), index.things() if scenes.installed() and not (busy and v.done < 60_000) else [], index

        def done(got):
            self.loading = False
            if self.source and got[0] == self.source[0]:
                _, self.video, self.people, self.things, self.index = got
                self._list()
                self._buttons()
                if self.search_box.text() and not self.running:
                    self.search()
            if self.again:
                self.reload()

        def failed(text):
            self.loading = False
            self.info.setText(text)
        Task(work, done, failed).start()

    def forget(self):
        v = self.video
        if v and not self.running and self.window_.confirm("Delete results", "Delete what was found in this video, with its faces and names? "
                                                           "The video itself is not touched.", [f"{v.name}, {human_size(self.store.size(v.id))}"], "Delete results"):
            self.store.forget(v.id)
            self.video, self.people, self.things, self.index, self.person, self.tour = None, [], [], None, 0, []
            self.search_box.clear()
            self._show_found([])
            self._recent()
            self._list()
            self._buttons()

    # --- the rows ---
    def _list(self):
        v = self.video
        length = v.ms if v else max(0, self.player.duration()) if self.player and self.source else 0
        rows = []
        if self.found:
            rows.append(Row("found", 0, self.search_box.text(), [], None, str(len(self.found)), hits=[m.ms for m in self.found]))
        listed = [p for n, p in enumerate(p for p in self.people if not p.hidden) if n < FEW and (n < 4 or p.shown >= BRIEF or p.name) or p.name
                  or p.id == self.person]
        rest = [p for p in self.people if p not in listed]
        numbers = {p.id: n + 1 for n, p in enumerate(self.people)}
        for p in listed + (rest if self.every_one else []):
            if p.id not in self.faces:
                self.faces[p.id] = PeopleList.round(p.jpg, 28, self.devicePixelRatioF())
            rows.append(Row("person", p.id, p.name or f"Person {numbers[p.id]}", p.spans, self.faces[p.id], lasting(p.shown), p.hidden))
        rows += [Row("thing", n, name, there, None, lasting(sum(b - a for a, b in there))) for n, (name, there) in enumerate(self.things)]
        self.more.setVisible(bool(rest))
        hidden = sum(p.hidden for p in rest)
        self.more.setText("Show fewer people" if self.every_one else
                          f"Show {len(rest)} more, briefly visible" + (" or hidden" if hidden else "") if len(rest) > hidden else f"Show {hidden} hidden")
        self.timeline.empty = ("" if not self.source else "Looking for faces…" if self.running == self.source[0] else
                               "Click “Analyze” to see who is in this video, and when." if not v else "No faces were found in this video. You can still search.")
        self.timeline.selected = ("person", self.person) if self.person else None
        self.timeline.show_rows(rows, length, v.done if v else length)
        p = next((p for p in self.people if p.id == self.person), None)
        self.who.setVisible(p is not None)
        if p:
            self.called.setText(f"{p.name or f'Person {numbers[p.id]}'}   ·   visible for {lasting(p.shown)}, {count(len(p.spans), 'time')}")
            self.edits[2].setText("Show again" if p.hidden else "Hide")

    def _toggle_everyone(self):
        self.every_one = not self.every_one
        self._list()

    def _still(self, ms: int) -> bytes | None:
        got = self.store.still(self.video.id, ms) if self.video else None
        return got[1] if got and abs(got[0] - ms) < 20_000 else None

    def _row_clicked(self, n: int):
        row = self.timeline.rows[n]
        if row.kind == "person":
            self.choose(0 if self.person == row.id else row.id)
        elif row.kind == "thing":
            self.tour = list(row.spans)
            self._begin_tour()

    def _menu(self, n: int, at):
        row = self.timeline.rows[n]
        if row.kind != "person":
            return
        self.choose(row.id, play=False)
        menu = QMenu(self)
        menu.addAction("Play only these moments", lambda: self.choose(row.id))
        for b in self.edits:
            menu.addAction(b.text(), b.click).setEnabled(b.isEnabled())
        menu.exec(at)

    def choose(self, person: int, play=True):
        """Show one person: their moments are played one after another, and searches stay with them."""
        self.person, self.tour = person, []
        p = next((p for p in self.people if p.id == person), None)
        if p and play:
            self.tour = list(p.spans)
            self._begin_tour()
        self._list()
        if self.search_box.text():
            self.search()

    def _begin_tour(self):
        if self.tour:
            self._go(max(0, self.tour[0][0] - 300))

    def name_person(self):
        p = next((p for p in self.people if p.id == self.person), None)
        if not p:
            return
        names = [n for n, _ in self.store.known()] + [q.name for q in self.people if q.name]
        name = ask_name(self, Person(p.id, p.name, 0, len(p.spans), p.jpg), names)
        if name is None:
            return
        same = next((q for q in self.people if q.name == name and q.id != p.id), None) if name else None
        self.store.name(self.video.id, p.id, name)
        if same:
            self.store.merge(self.video.id, same.id, p.id)
            self.person = same.id
        self.faces.clear()
        self.reload()

    def merge_person(self):
        others = [Person(q.id, q.name or "?", 0, len(q.spans), q.jpg) for q in self.people if q.id != self.person]
        pick = PickPerson(others, self)
        if self.person and pick.exec() and pick.chosen:
            self.store.merge(self.video.id, pick.chosen, self.person)
            self.person = pick.chosen
            self.faces.clear()
            self.reload()

    def hide_person(self):
        p = next((p for p in self.people if p.id == self.person), None)
        if p:
            self.store.hide(p.id, not p.hidden)
            self.person, self.tour = 0, []
            self.reload()

    # --- searching ---
    def search(self):
        text = self.search_box.text().strip()
        if not text or not self.index:
            self._show_found([])
            return
        person, words = self.person, text
        for p in self.people:   # "Ali sunglasses" looks at Ali only
            if p.name and re.search(rf"(?<!\w){re.escape(p.name)}(?!\w)", words, re.I):
                person, words = p.id, " ".join(re.sub(rf"(?<!\w){re.escape(p.name)}(?!\w)", " ", words, flags=re.I).split())
                break
        if not words:
            self.search_box.clear()
            self.choose(person)
            return
        index, part = self.index, self.part.currentData()
        self.verdict.setText("Searching…")

        def done(found):
            if text == self.search_box.text().strip():
                self._show_found(found, person)
        Task(lambda _: index.search(words, person, part), done, self.verdict.setText).start()

    def _show_found(self, found: list[Moment], person: int = 0):
        self.found = found
        self.results.clear()
        who = {p.id: p.name for p in self.people}
        for m in found:
            i = QListWidgetItem(self._icon(m), clock(m.ms) + (f"\n{who[m.person]}" if who.get(m.person) else ""))
            i.setData(Qt.ItemDataRole.UserRole, m.ms)
            self.results.addItem(i)
        text = self.search_box.text().strip()
        only = f" with {who[person]}" if who.get(person) else " with this person" if person else ""
        self.verdict.setText(f"{count(len(found), 'moment')}{only}, best first. These are guesses: click one to check." if found else
                             f"Nothing fits “{text}”{only}." if text and self.index else
                             "People whose face is never visible are not found by clothes or headwear." if self.video else "")
        for b in (self.back, self.next, self.save):
            b.setEnabled(bool(found))
        self._list()

    def _icon(self, m: Moment) -> QIcon:
        """The moment, with a frame around the head it is about."""
        pix = QPixmap(224, 128)
        pix.fill(theme.color("track"))
        got = self.store.still(self.video.id, m.ms) if self.video else None
        image = QImage.fromData(got[1]) if got else QImage()
        if not image.isNull():
            scale = min(224 / image.width(), 128 / image.height())
            w, h = image.width() * scale, image.height() * scale
            area = QRectF((224 - w) / 2, (128 - h) / 2, w, h)
            p = QPainter(pix)
            p.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)
            p.drawImage(area, image)
            if m.kind != WHOLE and abs(got[0] - m.ms) < 100:
                p.setPen(QPen(QColor("#ffc52e"), 3))
                x, y, bw, bh = m.box
                p.drawRoundedRect(QRectF(area.x() + x * w, area.y() + y * h, bw * w, bh * h).intersected(area.adjusted(2, 2, -2, -2)), 4, 4)
            p.end()
        return QIcon(pix)

    def step(self, by: int):
        """The next or previous moment in time."""
        now = self.timeline.at + 1000   # moments are shown from one second before
        times = sorted(m.ms for m in self.found)
        there = [t for t in times if t > now + 300] if by > 0 else [t for t in times if t < now - 1500]
        if there:
            self.jump(max(0, (there[0] if by > 0 else there[-1]) - 1000))

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save the list", f"{Path(self.source[1]).stem} moments.csv", "Table (*.csv)")
        if not path:
            return
        who = {p.id: p.name for p in self.people}
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                table = csv.writer(f)
                table.writerow(["Video", "Search", "Time", "Seconds", "Person"])
                for m in self.found:
                    table.writerow([self.source[1], self.search_box.text(), clock(m.ms), round(m.ms / 1000, 1), who.get(m.person, "")])
        except OSError as e:
            QMessageBox.warning(self, "That did not work", str(e))

    # --- playing ---
    def _start(self):
        """A position can only be set once the player knows the video."""
        at, self.start_at = self.start_at, 0
        if at:
            self.player.setPosition(at)

    def _go(self, ms: int):
        self.timeline.set_time(ms)
        if self.player and self.stack.currentIndex():
            if self.player.duration() > 0:
                self.player.setPosition(ms)
            else:
                self.start_at = ms
            self.player.play()

    def jump(self, ms: int):
        self.tour = []
        self._go(ms)

    def _jumped(self, ms: int, row: int):
        self.jump(ms)

    def _moved(self, at: int):
        self.timeline.set_time(at)
        self.clock.setText(f"{clock(at)} / {clock(self.player.duration())}")
        if self.tour and self.player.playbackState() == self.playing:
            if at < self.tour[0][0] - 1500:
                return      # still on its way there
            if at > self.tour[0][1] + 200:
                self.tour = [s for s in self.tour[1:] if s[1] > at]
                if self.tour and self.tour[0][0] - 300 > at:
                    self._go(self.tour[0][0] - 300)
                elif not self.tour:
                    self.player.pause()

    def _toggle(self):
        if self.player and self.stack.currentIndex():
            self.player.pause() if self.player.playbackState() == self.playing else self.player.play()

    def _mute(self):
        if self.player:
            self.audio.setMuted(not self.audio.isMuted())
            self.sound.setText("Sound on" if self.audio.isMuted() else "Mute")

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Space:
            self._toggle()
        elif e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right) and self.source:
            self.jump(max(0, self.timeline.at + (5000 if e.key() == Qt.Key.Key_Right else -5000)))
        else:
            super().keyPressEvent(e)
