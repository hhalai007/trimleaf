"""Media page: a fast thumbnail grid, a photo and video viewer, and the photo analyzer."""
from __future__ import annotations

import bisect
import re
import shlex
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

from PyQt6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (QAbstractScrollArea, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QProgressBar,
                             QSlider, QStackedWidget, QVBoxLayout, QWidget)

from .. import actions, faces, looks, media, scenes
from ..adb import HOME, Result
from ..media import Item, Library, Person
from ..memory import PhoneMemory
from ..onphone import HelperError
from ..stream import Streamer
from . import theme
from .common import Task, human_size
from .filework import DateFilter, copy_files, delete_files, years_of
from .people import FacesDialog, PeopleList, PickPerson, ScenesDialog, ThingsList, ask_name
from .tools import ToolTab
from .widgets import FlowLayout, button, card, count, label, wrapping

MEDIA_ROOT = HOME / "data" / "media"


def length(seconds: float) -> str:
    m, s = divmod(round(seconds), 60)
    return f"{m // 60}:{m % 60:02}:{s:02}" if m >= 60 else f"{m}:{s:02}"


class Previews(QObject):
    """Loads previews in the background, always for what is on screen right now."""
    arrived = pyqtSignal()

    def __init__(self, library: Library):
        super().__init__()
        self.library = library
        self.images: OrderedDict[Item, QImage] = OrderedDict()
        self.failed: set[Item] = set()
        self.wanted: list[Item] = []
        self.busy: set[Item] = set()
        self.wake = threading.Condition()
        self.running = True
        for _ in range(3):
            threading.Thread(target=self._loop, daemon=True).start()

    def get(self, item: Item) -> QImage | None:
        with self.wake:
            image = self.images.get(item)
            if image is not None:
                self.images.move_to_end(item)
            return image

    def want(self, items: list[Item]) -> None:
        """Replaces the queue, so scrolled-past pictures cost nothing."""
        with self.wake:
            self.wanted = [i for i in items if i not in self.images and i not in self.failed and i not in self.busy]
            if self.wanted:
                self.wake.notify_all()

    def stop(self):
        with self.wake:
            self.running = False
            self.wake.notify_all()

    def _loop(self):
        looker = None
        try:
            while True:
                with self.wake:
                    while self.running and not self.wanted:
                        if not self.wake.wait(60) and looker:  # idle: leave nothing running on the phone
                            looker.close()
                            looker = None
                    if not self.running:
                        return
                    batch = self.wanted[:10] if self.library.helper_works else \
                        self.library.batches(self.wanted, 8, 2 * 2 ** 20)[0]
                    taken = set(batch)
                    self.wanted = [i for i in self.wanted if i not in taken]
                    self.busy.update(batch)
                try:
                    looker = self._load(batch, looker)
                except Exception:  # noqa: BLE001 - e.g. closed while loading; shown as "no preview"
                    pass
                with self.wake:
                    self.busy.difference_update(batch)
                    self.failed.update(i for i in batch if i not in self.images)
                    if not self.running:
                        return
                self.arrived.emit()
        finally:
            if looker:
                looker.close()

    def _load(self, batch, looker):
        for i, raw in self.library.cached(batch).items():
            self._keep(i, QImage.fromData(raw))
        rest = [i for i in batch if i not in self.images]
        if not rest:
            return looker
        looker = looker or self.library.looker()
        if looker is None:
            fresh = self.library.fetch_all(rest, media.THUMB)
            self.library.store({i: media.encode(m) for i, m in fresh.items()})
            for i, m in fresh.items():
                self._keep(i, m)
            return None
        thumbs, seen = {}, {}
        try:
            for i, jpg, look in looker.run(rest, lambda: not self.running, 12):
                if look:
                    thumbs[i] = jpg
                    if not i.video:
                        seen[i] = look  # looked at once, never again
                    self._keep(i, QImage.fromData(jpg))
                    self.arrived.emit()
        except HelperError:
            looker.close()  # the next batch starts a new one
            looker = None
        self.library.store(thumbs, seen)
        return looker

    def _keep(self, item, image):
        if not image.isNull():
            with self.wake:
                self.images[item] = image
                while len(self.images) > 1200:
                    self.images.popitem(last=False)


class Grid(QAbstractScrollArea):
    """Paints only the visible tiles, so 50,000 photos scroll like 50."""
    opened = pyqtSignal(int)
    ticked = pyqtSignal()
    GAP, HEAD = 8, 40

    def __init__(self):
        super().__init__()
        self.sections: list[tuple[str, list[Item]]] = []
        self.flat: list[Item] = []
        self.ticks: set[Item] = set()
        self.previews: Previews | None = None
        self.empty = ""
        self.hover = self.last = -1
        self.focus = 0
        self.rows: list[tuple[int, int, int]] = []   # top, first index, number of tiles; -1 = heading
        self.setFrameShape(self.Shape.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.verticalScrollBar().setSingleStep(60)
        self.verticalScrollBar().valueChanged.connect(lambda _: self._soon.start())
        self._soon = QTimer(self, singleShot=True, interval=60)  # skip loading while flinging past
        self._soon.timeout.connect(self._request)

    def show_items(self, sections, empty="Nothing here."):
        self.sections = [s for s in sections if s[1]]
        self.flat = [i for _, items in self.sections for i in items]
        self.empty, self.focus, self.last, self.hover = empty, 0, -1, -1
        self._layout()
        self.verticalScrollBar().setValue(0)
        self._request()

    def _layout(self):
        width = max(120, self.viewport().width())
        self.columns = max(2, (width + self.GAP) // (160 + self.GAP))
        self.tile = (width - self.GAP * (self.columns - 1)) // self.columns
        self.rows, y, index = [], 0, 0
        for title, items in self.sections:
            if title:
                self.rows.append((y, -1, len(self.rows)))
                y += self.HEAD
            for k in range(0, len(items), self.columns):
                self.rows.append((y, index + k, min(self.columns, len(items) - k)))
                y += self.tile + self.GAP
            index += len(items)
        self.titles = {}
        heads = iter([t for t, _ in self.sections if t])
        for r, (_, first, _) in enumerate(self.rows):
            if first < 0:
                self.titles[r] = next(heads)
        self.verticalScrollBar().setRange(0, max(0, y - self.viewport().height()))
        self.verticalScrollBar().setPageStep(self.viewport().height())
        self.viewport().update()

    def resizeEvent(self, _):
        bar = self.verticalScrollBar()
        share = bar.value() / bar.maximum() if bar.maximum() else 0
        self._layout()
        bar.setValue(round(share * bar.maximum()))
        self._soon.start()

    def _visible(self):
        top = self.verticalScrollBar().value()
        r = max(0, bisect.bisect_right(self.rows, (top, 10 ** 9, 0)) - 1)
        while r < len(self.rows) and self.rows[r][0] < top + self.viewport().height():
            yield r, self.rows[r][0] - top, self.rows[r][1], self.rows[r][2]
            r += 1

    def _tiles(self):
        for _, y, first, n in self._visible():
            if first >= 0:
                for c in range(n):
                    yield first + c, QRect(c * (self.tile + self.GAP), y, self.tile, self.tile)

    def _request(self):
        if self.previews:
            shown = [i for i, _ in self._tiles()]
            ahead = range(shown[-1] + 1, min(len(self.flat), shown[-1] + 1 + 3 * self.columns)) if shown else ()
            self.previews.want([self.flat[i] for i in (*shown, *ahead)])

    def at(self, pos) -> tuple[int, QRect]:
        return next(((i, r) for i, r in self._tiles() if r.contains(pos)), (-1, QRect()))

    def paintEvent(self, _):
        p = QPainter(self.viewport())
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if not self.flat:
            p.setPen(theme.color("ink2"))
            p.drawText(self.viewport().rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty)
            return
        for r, y, first, _ in self._visible():
            if first < 0:
                font = QFont(self.font())
                font.setWeight(QFont.Weight.DemiBold)
                p.setFont(font)
                p.setPen(theme.color("ink"))
                p.drawText(QRect(2, y + 8, self.viewport().width(), self.HEAD - 10), Qt.AlignmentFlag.AlignVCenter,
                           self.titles[r])
        p.setFont(self.font())
        for i, rect in self._tiles():
            self._tile(p, i, rect)

    def _tile(self, p, i, rect):
        item = self.flat[i]
        p.save()
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), 9, 9)
        p.setClipPath(path)
        p.fillRect(rect, theme.color("track"))
        image = self.previews.get(item) if self.previews else None
        if image is not None:
            side = min(image.width(), image.height())
            crop = QRect((image.width() - side) // 2, (image.height() - side) // 2, side, side)
            p.drawImage(rect, image, crop)
        elif self.previews and item in self.previews.failed:
            p.setPen(theme.color("ink2"))
            p.drawText(rect.adjusted(8, 8, -8, -8), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                       "No preview\n" + item.name[:40])
        if item.video:
            text = length(item.seconds) if item.seconds else "Video"
            box = QRect(rect.x() + 7, rect.bottom() - 28, p.fontMetrics().horizontalAdvance(text) + 28, 21)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 165))
            p.drawRoundedRect(box, 10, 10)
            p.setBrush(QColor("#ffffff"))
            x, y = box.x() + 9, box.center().y() + .5
            p.drawPolygon(QPolygonF([QPointF(x, y - 4), QPointF(x, y + 4), QPointF(x + 7, y)]))
            p.setPen(QColor("#ffffff"))
            p.drawText(box.adjusted(20, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, text)
        on = item in self.ticks
        if on:
            p.fillRect(rect, QColor(35, 112, 205, 70))
        if on or i == self.hover:
            c = self._circle(rect)
            p.setPen(QPen(QColor("#ffffff"), 1.6))
            p.setBrush(theme.color("accent") if on else QColor(0, 0, 0, 90))
            p.drawEllipse(c)
            if on:
                x, y = c.x(), c.y()
                p.setPen(QPen(QColor("#ffffff"), 2, cap=Qt.PenCapStyle.RoundCap))
                p.drawPolyline(QPolygonF([QPointF(x + 6, y + 12), QPointF(x + 10, y + 16), QPointF(x + 17, y + 7)]))
        p.setClipping(False)
        if on or i == self.focus and self.hasFocus():
            p.setPen(QPen(theme.color("mark"), 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(rect).adjusted(1, 1, -1, -1), 9, 9)
        p.restore()

    @staticmethod
    def _circle(rect: QRect) -> QRect:
        return QRect(rect.right() - 31, rect.y() + 8, 23, 23)

    def tick(self, items, on: bool):
        (self.ticks.update if on else self.ticks.difference_update)(items)
        self.viewport().update()
        self.ticked.emit()

    def mouseMoveEvent(self, e):
        i, _ = self.at(e.position().toPoint())
        if i != self.hover:
            self.hover = i
            self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if i >= 0 else Qt.CursorShape.ArrowCursor)
            if i >= 0:
                item = self.flat[i]
                when = f"{item.when:%d %b %Y, %H:%M}" if item.when else "date unknown"
                self.viewport().setToolTip(f"{item.name}\n{item.folder}\n{when}   {human_size(item.size)}")
            else:
                self.viewport().setToolTip("")
            self.viewport().update()

    def leaveEvent(self, _):
        self.hover = -1
        self.viewport().update()

    def mousePressEvent(self, e):
        i, rect = self.at(e.position().toPoint())
        if i < 0 or e.button() != Qt.MouseButton.LeftButton:
            return
        self.focus = i
        shift = e.modifiers() & Qt.KeyboardModifier.ShiftModifier
        if shift and self.last >= 0:
            a, b = sorted((self.last, i))
            self.tick(self.flat[a:b + 1], True)
        elif self._circle(rect).adjusted(-8, -8, 8, 8).contains(e.position().toPoint()) or \
                e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.tick([self.flat[i]], self.flat[i] not in self.ticks)
        else:
            self.opened.emit(i)
        self.last = i

    def keyPressEvent(self, e):
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -self.columns,
                Qt.Key.Key_Down: self.columns}.get(e.key())
        if not self.flat:
            return
        if step:
            self.focus = min(len(self.flat) - 1, max(0, self.focus + step))
            y = next(t for t, first, n in self.rows if first >= 0 and first <= self.focus < first + n)
            bar = self.verticalScrollBar()
            if y < bar.value():
                bar.setValue(y)
            elif y + self.tile > bar.value() + self.viewport().height():
                bar.setValue(y + self.tile - self.viewport().height())
            self.viewport().update()
        elif e.key() == Qt.Key.Key_Space:
            self.tick([self.flat[self.focus]], self.flat[self.focus] not in self.ticks)
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.opened.emit(self.focus)
        else:
            super().keyPressEvent(e)


class Picture(QWidget):
    """Fits the picture; the wheel zooms, dragging moves. Faces can be marked and clicked."""
    face = pyqtSignal(int)  # a person's id

    def __init__(self):
        super().__init__()
        self.faces: list[tuple] = []  # x, y, w, h as shares of the picture, person, name
        self.pressed_at = QPointF()
        self.setMouseTracking(True)
        self.pix, self.zoom, self.shift, self.grab_at = QPixmap(), 1.0, QPointF(), None

    def show_image(self, image: QImage | None, keep_view=False):
        self.pix = QPixmap.fromImage(image) if image else QPixmap()
        if not keep_view:
            self.zoom, self.shift = 1.0, QPointF()
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b0b0b"))
        if self.pix.isNull():
            return
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        area = self.area()
        p.drawPixmap(area, self.pix, QRectF(self.pix.rect()))
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for box, (*_, person, name) in zip(self.boxes(area), self.faces):
            p.setPen(QPen(QColor(0, 0, 0, 120), 4))
            p.drawRoundedRect(box, 8, 8)
            p.setPen(QPen(QColor("#ffffff" if person else "#a0a0a0"), 2))
            p.drawRoundedRect(box, 8, 8)
            if name:
                wide = p.fontMetrics().horizontalAdvance(name) + 14
                tag = QRectF(box.center().x() - wide / 2, box.bottom() + 5, wide, 22)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(0, 0, 0, 170))
                p.drawRoundedRect(tag, 6, 6)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QColor("#ffffff"))
                p.drawText(tag, Qt.AlignmentFlag.AlignCenter, name)

    def area(self) -> QRectF:
        size = QSize(self.pix.size()).scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        w, h = size.width() * self.zoom, size.height() * self.zoom
        return QRectF((self.width() - w) / 2 + self.shift.x(), (self.height() - h) / 2 + self.shift.y(), w, h)

    def boxes(self, area: QRectF) -> list[QRectF]:
        return [QRectF(area.x() + x * area.width(), area.y() + y * area.height(), w * area.width(), h * area.height())
                for x, y, w, h, *_ in self.faces]

    def person_at(self, at: QPointF) -> int | None:
        hits = [(b.width(), f[4]) for b, f in zip(self.boxes(self.area()), self.faces) if b.contains(at) and f[4]]
        return min(hits)[1] if hits and not self.pix.isNull() else None

    def wheelEvent(self, e):
        old = self.zoom
        self.zoom = min(12.0, max(1.0, self.zoom * (1.2 if e.angleDelta().y() > 0 else 1 / 1.2)))
        at = e.position() - QPointF(self.width() / 2, self.height() / 2)
        self.shift = at - (at - self.shift) * (self.zoom / old) if self.zoom > 1 else QPointF()
        self.update()

    def mousePressEvent(self, e):
        self.grab_at, self.pressed_at = e.position() - self.shift, e.position()

    def mouseMoveEvent(self, e):
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.person_at(e.position()) else Qt.CursorShape.ArrowCursor)
        if self.grab_at is not None and self.zoom > 1:
            self.shift = e.position() - self.grab_at
            self.update()

    def mouseReleaseEvent(self, e):
        self.grab_at = None
        person = self.person_at(e.position())
        if person and (e.position() - self.pressed_at).manhattanLength() < 6:
            self.face.emit(person)


class Viewer(QDialog):
    """One photo or video at a time, over the items of a grid or list."""

    def __init__(self, library: Library, streamer: Streamer, items: list[Item], index: int, ticks: set[Item] | None,
                 previews: Previews | None = None, parent=None):
        super().__init__(parent)
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PyQt6.QtMultimediaWidgets import QVideoWidget
        self.library, self.streamer, self.items, self.index = library, streamer, items, index
        self.ticks, self.previews, self.changed = ticks, previews, False
        self.person: int | None = None  # set when a face was clicked
        self.marks: list[tuple] = []
        self.setWindowTitle("Viewer")
        self.resize(1100, 780)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 12)
        box.setSpacing(10)
        self.stack = QStackedWidget()
        self.picture, self.screen = Picture(), QVideoWidget()
        self.stack.addWidget(self.picture)
        self.stack.addWidget(self.screen)
        box.addWidget(self.stack, 1)
        self.audio, self.player = QAudioOutput(self), QMediaPlayer(self)
        self.player.setAudioOutput(self.audio)
        self.player.setVideoOutput(self.screen)
        self.playing_state = QMediaPlayer.PlaybackState.PlayingState

        self.controls = QWidget()
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(14, 0, 14, 0)
        self.play = button("Pause", self._toggle)
        self.play.setFixedWidth(80)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.clock = label("", "muted")
        for w in (self.play, self.slider, self.clock):
            row.addWidget(w)
        box.addWidget(self.controls)
        self.player.positionChanged.connect(self._moved)
        self.player.durationChanged.connect(lambda d: self.slider.setRange(0, d))
        self.player.playbackStateChanged.connect(
            lambda s: self.play.setText("Pause" if s == self.playing_state else "Play"))
        self.player.errorOccurred.connect(lambda _, text: self.note.setText(f"Cannot play this here ({text}). "
                                                                           "Try “Open in another app”."))
        self.slider.sliderReleased.connect(lambda: self.player.setPosition(self.slider.value()))

        row = QHBoxLayout()
        row.setContentsMargins(14, 0, 14, 0)
        words = QVBoxLayout()
        words.setSpacing(1)
        self.name, self.note = label("", "h3"), label("", "muted")
        words.addWidget(self.name)
        words.addWidget(self.note)
        row.addLayout(words, 1)
        self.tick = button("Tick", self._tick)
        self.tick.setVisible(ticks is not None)
        self.mark = button("Faces", self._mark, "", "Mark faces. Click one to see all photos of that person.")
        self.mark.setCheckable(True)
        self.mark.setChecked(theme.load_settings().get("mark_faces", True))
        self.picture.face.connect(self._face)
        self.back, self.next = button("Previous", lambda: self.step(-1)), button("Next", lambda: self.step(1))
        for b in (self.mark, self.tick, button("Open in another app", self._external), self.back, self.next):
            b.setAutoDefault(False)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            row.addWidget(b)
        self.play.setAutoDefault(False)
        self.play.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        box.addLayout(row)
        self.show_current()

    @property
    def item(self) -> Item:
        return self.items[self.index]

    def show_current(self):
        i = self.item
        self.player.stop()
        self.player.setSource(QUrl())
        self.controls.setVisible(i.video)
        self.stack.setCurrentIndex(1 if i.video else 0)
        self.name.setText(self.name.fontMetrics().elidedText(i.name, Qt.TextElideMode.ElideMiddle, 420))
        self.name.setToolTip(i.path)
        self.back.setEnabled(self.index > 0)
        self.next.setEnabled(self.index < len(self.items) - 1)
        self._name_tick()
        self.marks = [] if i.video else self.library.faces_in(i)
        self.mark.setVisible(bool(self.marks))
        self.mark.setText("Hide faces" if self.mark.isChecked() else "Show faces")
        self.picture.faces = self.marks if self.mark.isChecked() else []
        self.facts = "   ·   ".join(x for x in (
            f"{i.when:%d %b %Y, %H:%M}" if i.when else "", i.folder, human_size(i.size),
            f"{i.width} × {i.height}" if i.width else "", f"{self.index + 1:,} of {len(self.items):,}") if x)
        self.note.setText(self.facts)
        if i.video:
            self.player.setSource(QUrl(self.streamer.url(self.library.phone, i.path, i.size, i.mime)))
            self.player.play()
            return
        small = self.previews.get(i) if self.previews else None
        if small is None:
            raw = self.library.cached([i]).get(i)
            small = QImage.fromData(raw) if raw else None
        self.picture.show_image(small)
        self.note.setText(self.facts + "   ·   loading full size…")
        library = self.library

        def load(_):
            if i.mime in media._READABLE:
                image = media.decode(library.phone.read_bytes(f"cat {shlex.quote(i.path)}", 180), 8000)
                if image:
                    return image, ""
            return library.fetch([i], 2000).get(i), "preview only: this format cannot be shown here in full size"

        def done(got):
            if self.item != i:
                return  # moved on meanwhile
            image, remark = got
            if image:
                self.picture.show_image(image, keep_view=True)
            self.note.setText(self.facts + (f"   ·   {remark}" if remark else "") if image else
                              "This picture could not be loaded.")
        Task(load, done, lambda text: self.note.setText(text)).start()

    def _mark(self):
        theme.save_settings(mark_faces=self.mark.isChecked())
        self.mark.setText("Hide faces" if self.mark.isChecked() else "Show faces")
        self.picture.faces = self.marks if self.mark.isChecked() else []
        self.picture.update()

    def _face(self, person: int):
        self.person = person
        self.accept()

    def step(self, by: int):
        n = self.index + by
        if 0 <= n < len(self.items):
            self.index = n
            self.show_current()

    def _moved(self, at: int):
        if not self.slider.isSliderDown():
            self.slider.setValue(at)
        self.clock.setText(f"{length(at / 1000)} / {length(self.player.duration() / 1000)}")

    def _toggle(self):
        self.player.pause() if self.player.playbackState() == self.playing_state else self.player.play()

    def _name_tick(self):
        if self.ticks is not None:
            self.tick.setText("Untick" if self.item in self.ticks else "Tick")

    def _tick(self):
        if self.ticks is not None:
            self.ticks.symmetric_difference_update({self.item})
            self.changed = True
            self._name_tick()

    def _external(self):
        self.player.pause()
        facts = self.facts
        open_elsewhere(self.library.phone, self.item, lambda text: self.note.setText(text or facts))

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.step(1 if e.key() == Qt.Key.Key_Right else -1)
        elif e.key() == Qt.Key.Key_Space:
            self._toggle() if self.item.video else self._tick()
        else:
            super().keyPressEvent(e)

    def done(self, code):
        self.player.stop()
        self.player.setSource(QUrl())
        super().done(code)


def open_elsewhere(phone, i: Item, say) -> None:
    """Copy to a temporary folder and open with the computer's own app."""
    folder = Path(tempfile.gettempdir()) / "android-trimleaf"
    target = folder / f"{abs(i.id)}-{re.sub(r'[^\w.\-]', '_', i.name)[-80:]}"
    say("Copying it to this computer…")

    def work(_):
        folder.mkdir(exist_ok=True)
        return phone.run("pull", i.path, str(target), timeout=1800)

    def done(r: Result):
        say("" if r.ok else actions.explain(r.output))
        if r.ok:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
    Task(work, done, say).start()


def clear_temp():
    shutil.rmtree(Path(tempfile.gettempdir()) / "android-trimleaf", ignore_errors=True)


class MediaPage(ToolTab):
    VIEWS = [("all", "All"), ("people", "People"), ("things", "Things"), ("camera", "Camera"), ("video", "Videos"), ("shots", "Screenshots"), ("whatsapp", "WhatsApp"),
             ("large", "Large files"),
             ("documents", "Documents and receipts"), ("graphics", "Graphics and memes"), ("similar", "Similar photos"), ("blurry", "Possibly blurry"), ("dark", "Dark or blank")]
    NEEDS_LOOK = ("documents", "graphics", "similar", "blurry", "dark")

    def __init__(self, window):
        super().__init__(window)
        self.library: Library | None = None
        self.previews: Previews | None = None
        self.streamer: Streamer | None = None
        self.opened_for = self.loading_for = None
        self.waiting: list = []
        self.view, self.groups, self.looks = "all", [], {}
        self.person: Person | None = None  # whose photos are shown
        self.people: list[Person] = []
        self.theirs: set[str] = set()
        self.query = ""
        self.scenes: scenes.Index | None = None     # what every photo shows; loaded when first needed
        self.things: dict[str, list] = {}
        self.results: list[tuple] = []
        self.searching = 0
        self.found: dict[str, list] = {}
        self.analyzing = self.stop = False
        self.chips = {}
        chips = QWidget()
        flow = wrapping(chips, FlowLayout(chips))
        for key, name in self.VIEWS:
            b = button(name, lambda key=key: self.choose(key), "chip")
            b.setCheckable(True)
            self.chips[key] = b
            flow.addWidget(b)
        self.box.addWidget(chips)

        tools = QWidget()
        row = wrapping(tools, FlowLayout(tools, 9, 36))
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search: car, phone, beach…")
        self.search_box.setFixedWidth(230)
        self.search_box.setClearButtonEnabled(True)
        self.search_box.returnPressed.connect(self.search)
        self.search_box.textChanged.connect(lambda text: self.choose("all") if not text and self.view == "search" else None)
        self.album = QComboBox()
        self.album.setFixedWidth(190)
        self.album.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.album.currentIndexChanged.connect(lambda _: self.refresh())
        self.order = QComboBox()
        for text, key in (("Newest first", "new"), ("Oldest first", "old"), ("Largest first", "big")):
            self.order.addItem(text, key)
        self.order.currentIndexChanged.connect(lambda _: self.refresh())
        self.dates = DateFilter()
        self.dates.changed.connect(self.refresh)
        self.info = label("", "muted")
        self.bar = QProgressBar()
        self.bar.setFixedWidth(120)
        self.bar.setTextVisible(False)
        self.bar.hide()
        self.look = button("Analyze photos", self.toggle_analysis, "primary",
                           "Finds documents, memes, similar, blurry and dark photos. Only looks at the folder and dates chosen here. "
                           "Runs on the phone and this computer; nothing is uploaded.")
        self.wipe = button("Forget saved previews", self.forget, "link",
                           "Previews and results are kept in data/media on this computer")
        self.everyone = button("", self._toggle_everyone, "link")
        self.erase = button("Delete face data…", self.erase_faces, "link",
                            "Deletes all faces, names and groups from this computer. Photos are not touched.")
        for w in (self.search_box, self.album, self.dates, self.order):
            row.addWidget(w)
        for w in (self.look, self.bar, self.info, self.wipe, self.everyone, self.erase):
            row.addWidget(w)
        self.box.addWidget(tools)

        self.who = QWidget()
        row = wrapping(self.who, FlowLayout(self.who, 9, 36))
        self.face, self.called = label(), label("", "h2")
        # Changing groups while faces are being sorted would be overwritten, so these wait.
        self.edits = [button("Name…", self.name_person), button("Same person as…", self.merge_person, "",
                                                             "Join this person with another group of the same person"),
                      button("Ticked are not this person", self.not_person, "", "Take the ticked photos out of this person"),
                      button("Hide", self.hide_person, "", "Do not show this person in the list")]
        for w in (button("All people", lambda: self.show_person(None), "", "Back to everyone"), self.face, self.called,
                  *self.edits):
            row.addWidget(w)
        self.box.addWidget(self.who)
        self.who.hide()

        frame, inner = card(margins=(12, 12, 6, 12))
        self.people_list = PeopleList()
        self.people_list.opened.connect(self.show_person)
        self.things_list = ThingsList(120)
        self.things_list.opened.connect(lambda n: self.search(list(scenes.THINGS)[n]))
        self.show_all = False
        self.grid = Grid()
        self.grid.opened.connect(self.open)
        self.grid.ticked.connect(self._selection)
        inner.addWidget(self.grid)
        inner.addWidget(self.people_list)
        inner.addWidget(self.things_list)
        self.people_list.hide()
        self.things_list.hide()
        self.box.addWidget(frame, 1)

        frame, inner = card("actionbar", (14, 9, 10, 9))
        row = QHBoxLayout()
        self.chosen = label()
        self.best = button("Tick all but the best of each group", self.tick_spares, "link")
        self.tick_all = button("Tick all shown", lambda: self.grid.tick(self.grid.flat, True), "link")
        self.untick = button("Untick all", lambda: self.grid.tick(list(self.grid.ticks), False), "link")
        self.copy = button("Copy to computer…", self.copy_out)
        self.delete = button("Delete from phone…", self.remove, "danger")
        for w in (self.chosen, self.best, self.tick_all, self.untick):
            row.addWidget(w)
        row.addStretch()
        row.addWidget(self.copy)
        row.addWidget(self.delete)
        inner.addLayout(row)
        self.box.addWidget(frame)
        self._selection()

    # --- opening the library ---
    def scanned(self):
        w = self.window_
        if not w.snapshot:
            self.shut()
            self.found, self.looks = {}, {}
            self.people, self.person, self.theirs = [], None, set()
            self.scenes, self.things, self.results = None, {}, []
            self.grid.ticks.clear()
            self.grid.show_items([])
            return
        if not self.analyzing:
            self.opened_for = None  # a rescan also looks for new photos
        if w.page == "media":
            self.ensure()

    def shut(self):
        self.stop = True
        if self.previews:
            self.previews.stop()
        self.library = self.previews = self.grid.previews = None
        self.opened_for = self.loading_for = None
        self.waiting = []

    def ensure(self, then=None):
        """Read the list of media once per phone, then call `then`."""
        w = self.window_
        if not w.snapshot or not w.phone:
            return
        key = (w.phone.serial, w.snapshot.user)
        if self.opened_for == key and self.library:
            if then:
                then()
            return
        if then:
            self.waiting.append(then)
        if self.loading_for == key:
            return
        self.loading_for = key
        if not self.library:
            self.grid.show_items([], "Reading the phone's photo library…")
        phone, user = w.phone, w.snapshot.user
        folder = MEDIA_ROOT / PhoneMemory(w.snapshot.device_id, user).folder.name

        def work(_):
            library = Library(phone, user, folder).load()
            return library, library.looks(), library.people()

        def done(got):
            if self.loading_for != key:
                return  # another phone was chosen meanwhile
            if self.previews:
                self.previews.stop()
            self.library, self.looks, self.people = got
            self.scenes, self.things, self.results = None, {}, []
            self.person, self.theirs = None, set()
            self.grid.ticks.intersection_update(self.library.items)
            self.previews = self.grid.previews = Previews(self.library)
            self.previews.arrived.connect(self.grid.viewport().update)
            self.opened_for, self.loading_for = key, None
            self.dates.set_years(years_of(self.library.items))
            self._albums()
            self._sort_out()
            waiting, self.waiting = self.waiting, []
            for f in waiting:
                f()

        def failed(text):
            self.loading_for, self.waiting = None, []
            self.grid.show_items([], text)
        Task(work, done, failed).start()

    def _albums(self):
        folders: dict[str, int] = {}
        for i in self.library.items:
            f = i.path.rsplit("/", 1)[0]
            folders[f] = folders.get(f, 0) + 1
        keep = self.album.currentData()
        self.album.blockSignals(True)
        self.album.clear()
        self.album.addItem("All folders", "")
        for f, n in sorted(folders.items(), key=lambda x: -x[1]):
            self.album.addItem(f"{f.rsplit('/', 1)[1]}  {n:,}", f)
            self.album.setItemData(self.album.count() - 1, f, Qt.ItemDataRole.ToolTipRole)
        self.album.setCurrentIndex(max(0, self.album.findData(keep)))
        self.album.blockSignals(False)

    # --- views ---
    def _sort_out(self):
        """Group similar photos off the UI thread: comparing 50,000 takes seconds."""
        library, seen = self.library, self.looks
        items = library.items

        def work(_):
            return {key: getattr(looks, key)(items, seen) for key in self.NEEDS_LOOK}

        def done(found):
            if self.library is library:
                self.found = found
                self.refresh()
        self.refresh()
        if seen:
            Task(work, done).start()

    def choose(self, key):
        if self.previews:
            self.previews.failed.clear()  # give them another chance
        self.view = key
        self.person, self.theirs = None, set()
        self.refresh()
        if key == "things":
            self._load_scenes()

    def _select(self, key, items):
        tests = {"camera": lambda i: i.camera, "video": lambda i: i.video, "shots": lambda i: i.screenshot,
                 "whatsapp": lambda i: i.whatsapp, "large": lambda i: i.size >= 20 * 2 ** 20}
        return [i for i in items if tests[key](i)] if key in tests else items

    def _here(self) -> list[Item]:
        folder = self.album.currentData() or ""
        return [i for i in self.dates.filter(self.library.items) if not folder or i.path.rsplit("/", 1)[0] == folder]

    @staticmethod
    def _months(items):
        sections, last = [], None
        for i in items:
            key = (i.when.year, i.when.month) if i.when else None
            if not sections or key != last:
                sections.append((f"{i.when:%B %Y}" if i.when else "No date", []))
                last = key
            sections[-1][1].append(i)
        return sections

    def refresh(self):
        for key, b in self.chips.items():
            b.setChecked(key == self.view)
        lib, listing = self.library, self.view == "people" and not self.person
        tiles = self.view == "things"
        self.look.setText("Stop" if self.analyzing else "Find faces" if self.view == "people" else
                          "Learn my photos" if self.view in ("things", "search") else "Analyze photos")
        self.who.setVisible(bool(lib and self.person))
        for b in self.edits:
            b.setEnabled(not self.analyzing)
        self.edits[-1].setText("Show again" if self.person and self.person.hidden else "Hide")
        self.people_list.setVisible(bool(lib and listing))
        self.things_list.setVisible(bool(lib and tiles))
        self.grid.setVisible(not (lib and (listing or tiles)))
        self.wipe.setVisible(self.view != "people")
        self.erase.setVisible(bool(listing and self.people and not self.analyzing))
        self.everyone.setVisible(False)
        if not lib:
            return
        if listing:
            self._list_people()
            return
        if tiles:
            self._list_things()
            return
        here = self._here()
        if self.person:
            here = [i for i in here if i.path in self.theirs]
        allowed, empty = {i.path for i in here}, "Nothing here."
        if self.view in self.NEEDS_LOOK and not self.looks:
            empty = "Click “Analyze photos” to find these. You can keep browsing while it works."
        if self.view == "search":
            self.groups = []
            sections, empty = self._found_sections({(i.path, i.size): i for i in here})
        elif self.view == "similar":
            groups = [[i for i in g if i.path in allowed]
                      for g in self.found.get("similar", [])]
            self.groups = [g for g in groups if len(g) > 1]
            sections = [(f"{len(g)} similar, {human_size(sum(i.size for i in g[1:]))} to free if you keep only the first",
                         g) for g in self.groups]
        else:
            self.groups = []
            if self.view in self.NEEDS_LOOK:
                items = [i for i in self.found.get(self.view, []) if i.path in allowed]
            else:
                items = self._select(self.view, here)
            order = "big" if self.view == "large" else self.order.currentData()
            if self.view != "blurry":  # that one stays blurriest first
                if order == "big":
                    items = sorted(items, key=lambda i: -i.size)
                elif order == "old":
                    items = items[::-1]
            by_month = order != "big" and self.view != "blurry" and len(items) > 12
            sections = self._months(items) if by_month else [("", items)]
        self.order.setEnabled(self.view not in ("similar", "blurry", "large", "search"))
        self.grid.show_items(sections, empty)
        n = len(self.grid.flat)
        self.info.setText(f"{n:,} items, {human_size(sum(i.size for i in self.grid.flat))}" if n else "")
        self._selection()

    # --- what photos show ---
    def _load_scenes(self, then=None):
        """Read the measurements off the UI thread; with 50,000 photos that is 130 MB."""
        library = self.library
        if not library or self.scenes is not None or not scenes.installed():
            if then and self.scenes is not None:
                then()
            return

        def work(_):
            index = scenes.Index(library)
            return index, index.things() if len(index) else {}

        def done(got):
            if self.library is library:
                self.scenes, self.things = got
                self.refresh()
                if then:
                    then()
        self.info.setText("Loading…")
        Task(work, done, lambda text: self.info.setText(text)).start()

    def _list_things(self):
        # Cards, posters and screenshots with text on them look a little like everything. Searching still finds them.
        drawn = set(self.found.get("graphics", ()))
        items = {(i.path, i.size): i for i in self._here() if i not in drawn and not i.screenshot}
        tiles, wanted = [], {}
        for n, name in enumerate(scenes.THINGS):
            hits = [items[k] for k in self.things.get(name, ()) if k in items]
            if len(hits) >= 3:
                tiles.append((n, name, len(hits), hits[0]))
                wanted[hits[0]] = None
        covers = self.library.cached(list(wanted))
        tiles = [Person(n, name, 0, size, covers[i]) for n, name, size, i in sorted(tiles, key=lambda t: -t[2]) if i in covers]
        self.grid.show_items([])
        self.things_list.show_people(tiles, "Click “Learn my photos” once. Then you can search them for anything, such as “red car” or “phone on "
                                     "a table”. It works on this computer only, and you can keep browsing meanwhile."
                                     if not self.scenes else "Nothing common stands out here. Try the search box.")
        if not self.analyzing:
            self.info.setText(f"{len(self.scenes):,} photos can be searched" if self.scenes else "")
        self.groups = []
        self._selection()

    def search(self, text: str = ""):
        """Show the photos that fit some words."""
        text = " ".join((text or self.search_box.text()).split())
        if not text or not self.library:
            return
        self.search_box.setText(text)
        self.view, self.query, self.results, self.person, self.theirs = "search", text, [], None, set()
        self.searching = turn = self.searching + 1
        self.refresh()

        def run():
            index, phrase = self.scenes, scenes.THINGS.get(text, text)
            if turn != self.searching or not index:
                return

            def done(found):
                if turn == self.searching and self.view == "search":
                    self.results = found
                    self.refresh()
            self.info.setText("Searching…")
            Task(lambda _: index.search(phrase), done, lambda e: self.info.setText(e)).start()
        self._load_scenes(run)

    def _found_sections(self, here: dict):
        if not self.scenes:
            return [], "Click “Learn my photos” once, then search for anything. It works on this computer only."
        hits = [(here[k], score) for k, score in self.results if k in here]
        best = [i for i, score in hits if score >= scenes.LIKELY]
        more = [i for i, score in hits if scenes.MAYBE <= score < scenes.LIKELY][:300]
        if best or more:
            return [(f"{title} for “{self.query}”", found) for title, found in (("Best matches", best), ("Could also fit", more)) if found], ""
        closest = [i for i, _ in hits[:24]]
        return ([(f"Nothing clearly shows “{self.query}”. The closest:", closest)] if closest else []), "Nothing found."

    # --- people ---
    def _list_people(self):
        shown, few = [], 0
        for p in self.people:
            if self.show_all or p.name and not p.hidden or p.photos >= 3 and not p.hidden:
                shown.append(p)
            else:
                few += 1
        self.grid.show_items([])
        self.people_list.show_people(shown, "" if self.people else
                                     "Click “Find faces” to sort your photos by person. It works on this computer only, and "
                                     "you can keep browsing meanwhile.")
        if not self.analyzing:
            self.info.setText(f"{count(len(shown), 'person', 'people')}" if shown else "")
        self.everyone.setText("Show fewer" if self.show_all else f"Show {few:,} more: hidden, or in only one or two photos")
        self.everyone.setVisible(bool(few or self.show_all))
        self.groups = []
        self._selection()

    def _toggle_everyone(self):
        self.show_all = not self.show_all
        self.refresh()

    def show_person(self, person: int | None):
        """Show all photos of one person, or everyone when None."""
        if not self.library:
            return
        if self.view != "people":  # came from a face in the viewer: look through everything
            for box in (self.album, self.dates):
                box.blockSignals(True)
            self.album.setCurrentIndex(0)
            self.dates.reset()
            for box in (self.album, self.dates):
                box.blockSignals(False)
        self.view = "people"
        self.person = next((p for p in self.people if p.id == person), None)
        self.theirs = self.library.paths_of(person) if self.person else set()
        if self.person:
            self.face.setPixmap(PeopleList.round(self.person.jpg, 34, self.devicePixelRatioF()))
            self.called.setText(self.person.name or "No name yet")
        self.refresh()

    def _people_changed(self, show: int | None):
        self.people = self.library.people()
        self.show_person(show)

    def name_person(self):
        name = ask_name(self.window_, self.person, [p.name for p in self.people if p.name])
        if name is None:
            return
        same = next((p for p in self.people if name and p.name.casefold() == name.casefold() and p.id != self.person.id), None)
        if same:
            self._merge(same)
            return
        self.library.name_person(self.person.id, name)
        self._people_changed(self.person.id)

    def merge_person(self):
        pick = PickPerson([p for p in self.people if p.id != self.person.id], self.window_)
        if pick.exec() and pick.chosen:
            self._merge(next(p for p in self.people if p.id == pick.chosen))

    def _merge(self, other: Person):
        mine = self.person
        if self.window_.confirm("Same person", f"Put these together as one person? {mine.photos + other.photos:,} photos in all. "
                                "This cannot be split again in one step.",
                                [f"{p.name or 'No name'}: {count(p.photos, 'photo')}" for p in (mine, other)], "They are the same"):
            self.library.merge_people(mine.id, other.id)
            self._people_changed(mine.id)

    def not_person(self):
        wrong = [i.path for i in self.grid.ticks if i.path in self.theirs]
        if not wrong:
            self.window_.statusBar().showMessage("Tick the photos that do not show this person first.", 8000)
            return
        self.library.not_person(self.person.id, wrong)
        self.grid.tick([i for i in self.grid.ticks if i.path in self.theirs], False)
        self._people_changed(self.person.id)

    def hide_person(self):
        self.library.hide_person(self.person.id, not self.person.hidden)
        self._people_changed(None)

    def erase_faces(self):
        if not self.analyzing and self.window_.confirm(
                "Delete face data", "Delete all faces, names and groups from this computer? Photos on the phone are not "
                "touched.", [count(len(self.people), "person", "people")], "Delete face data"):
            self.library.clear_faces()
            self._people_changed(None)

    def _selection(self):
        ticks = self.grid.ticks
        if ticks:
            shown = sum(i in ticks for i in self.grid.flat)
            hidden = f"   ({len(ticks) - shown:,} not in this view)" if shown < len(ticks) else ""
            self.chosen.setText(f"<b>{len(ticks):,} ticked</b>, {human_size(sum(i.size for i in ticks))}{hidden}")
        else:
            self.chosen.setText("Click a face to see all photos of that person." if self.view == "people" and not self.person
                                else "Click a tile to see its photos, or type anything in the search box." if self.view == "things"
                                else "Hover a photo and click the circle to tick it. Click the photo to view it.")
        for b in (self.copy, self.delete, self.untick):
            b.setVisible(bool(ticks))
        self.best.setVisible(bool(self.groups))
        self.tick_all.setVisible(bool(self.grid.flat) and not self.groups)

    def tick_spares(self):
        for g in self.groups:
            self.grid.ticks.discard(g[0])
        self.grid.tick([i for g in self.groups for i in g[1:]], True)

    def open(self, index):
        self.show_viewer(self.grid.flat, index, self.grid.ticks)
        self.grid.viewport().update()
        self._selection()

    def show_viewer(self, items, index, ticks=None):
        self.streamer = self.streamer or Streamer()
        viewer = Viewer(self.library, self.streamer, items, index, ticks, self.previews, self.window_)
        viewer.exec()
        if viewer.person:
            self.window_.go("media")
            self.show_person(viewer.person)

    # --- analyzer ---
    def toggle_analysis(self):
        if self.analyzing:
            self.stop = True
            self.look.setEnabled(False)
            self.info.setText("Stopping…")
            return
        if not self.library:
            return
        people = self.view == "people"
        learning = self.view in ("things", "search")
        if people and not faces.installed() and not FacesDialog(self.window_).exec():
            return
        if learning and not scenes.installed() and not ScenesDialog(self.window_).exec():
            return
        library, self.stop, self.analyzing = self.library, False, True
        self.look.setText("Stop")
        self.bar.setRange(0, 0)
        self.bar.show()
        items, began, step = self._here(), time.monotonic(), "Analyzed"
        self.refresh()

        def work(emit):
            looked_at = [i for i in items if not i.screenshot] if people else items
            _, unread = looks.analyze(library, looked_at, lambda done, total: emit(
                ("Step 1 of 2: looked at" if people else "Preparing" if learning else "Analyzed", done, total)), lambda: self.stop)
            if learning:
                if not self.stop:
                    scenes.index(library, items, lambda what, done, total: emit((what, done, total)), lambda: self.stop)
                return unread
            if people:
                if not self.stop:
                    unread = faces.scan(library, items, lambda done, total: emit(("Step 2 of 2: searched", done, total)),
                                        lambda: self.stop)[1]
                emit(("Sorting faces into people…", 0, 0))
                faces.arrange(library)
            return unread

        def progress(state):
            nonlocal began, step
            what, done, total = state
            if what != step:
                if learning and what.startswith("Taking") and self.library is library:
                    self.scenes = None  # the quick pass is done: searching works from here on
                    self._load_scenes(lambda: self.search() if self.view == "search" else None)
                began, step = time.monotonic(), what
            if not total:
                self.bar.setRange(0, 0)
                if self.library is library and what.endswith("…"):
                    self.info.setText(what)
                return
            self.bar.setRange(0, max(1, total))
            self.bar.setValue(done)
            if self.library is library:
                rate = done / max(0.1, time.monotonic() - began)
                minutes = (total - done) / rate / 60 if done > 100 else 0
                left = f", about {count(max(1, round(minutes)), 'minute')} left" if minutes else ""
                self.info.setText(f"{what} {done:,} of {total:,}{left}")

        def end(text=""):
            self.analyzing = False
            self.look.setEnabled(True)
            self.bar.hide()
            if self.library is library:
                self.looks = library.looks()
                if people:
                    self.people = library.people()
                    self.person, self.theirs = None, set()  # groups may have new numbers
                if learning:
                    self.scenes = None
                    self._load_scenes(lambda: self.search() if self.view == "search" else None)
                self._sort_out()
                if text:
                    self.window_.statusBar().showMessage(text, 10000)
        Task(work, lambda unread: end(f"{count(unread, 'photo')} could not be read. Analyze again to retry."
                                      if unread else "Analysis finished." if not self.stop else ""), end, progress).start()

    def forget(self):
        if self.library and not self.analyzing and self.window_.confirm(
                "Forget saved previews", "Delete the small previews and analysis results kept on this computer? Photos on "
                "the phone are not touched.", [str(self.library.file)], "Delete previews"):
            self.library.clear_cache()
            self.looks, self.found = {}, {}
            self.scenes, self.things, self.results = None, {}, []
            self.refresh()

    # --- acting on ticked items ---
    def copy_out(self):
        copy_files(self.window_, list(self.grid.ticks))

    def remove(self):
        library = self.library

        def finished(gone):
            library.forget([i.path for i in gone])
            self.grid.ticks.difference_update(gone)
            if self.library is library:
                self._albums()
                self.refresh()
        delete_files(self.window_, list(self.grid.ticks), finished)
