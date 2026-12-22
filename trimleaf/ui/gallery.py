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
from PyQt6.QtWidgets import (QAbstractScrollArea, QComboBox, QDialog, QHBoxLayout, QLabel, QProgressBar,
                             QSlider, QStackedWidget, QVBoxLayout, QWidget)

from .. import actions, looks, media
from ..adb import HOME, Result
from ..media import Item, Library
from ..memory import PhoneMemory
from ..onphone import HelperError
from ..stream import Streamer
from . import theme
from .common import Task, human_size
from .filework import DateFilter, copy_files, delete_files, years_of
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
                        self.wake.wait()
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
    """Fits the picture; the wheel zooms, dragging moves."""

    def __init__(self):
        super().__init__()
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
        size = QSize(self.pix.size()).scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        w, h = size.width() * self.zoom, size.height() * self.zoom
        p.drawPixmap(QRectF((self.width() - w) / 2 + self.shift.x(), (self.height() - h) / 2 + self.shift.y(), w, h),
                     self.pix, QRectF(self.pix.rect()))

    def wheelEvent(self, e):
        old = self.zoom
        self.zoom = min(12.0, max(1.0, self.zoom * (1.2 if e.angleDelta().y() > 0 else 1 / 1.2)))
        at = e.position() - QPointF(self.width() / 2, self.height() / 2)
        self.shift = at - (at - self.shift) * (self.zoom / old) if self.zoom > 1 else QPointF()
        self.update()

    def mousePressEvent(self, e):
        self.grab_at = e.position() - self.shift

    def mouseMoveEvent(self, e):
        if self.grab_at is not None and self.zoom > 1:
            self.shift = e.position() - self.grab_at
            self.update()

    def mouseReleaseEvent(self, _):
        self.grab_at = None


class Viewer(QDialog):
    """One photo or video at a time, over the items of a grid or list."""

    def __init__(self, library: Library, streamer: Streamer, items: list[Item], index: int, ticks: set[Item] | None,
                 previews: Previews | None = None, parent=None):
        super().__init__(parent)
        from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PyQt6.QtMultimediaWidgets import QVideoWidget
        self.library, self.streamer, self.items, self.index = library, streamer, items, index
        self.ticks, self.previews, self.changed = ticks, previews, False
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
        self.back, self.next = button("Previous", lambda: self.step(-1)), button("Next", lambda: self.step(1))
        for b in (self.tick, button("Open in another app", self._external), self.back, self.next):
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
    VIEWS = [("all", "All"), ("camera", "Camera"), ("video", "Videos"), ("shots", "Screenshots"), ("whatsapp", "WhatsApp"),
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
        for w in (self.album, self.dates, self.order):
            row.addWidget(w)
        for w in (self.look, self.bar, self.info, self.wipe):
            row.addWidget(w)
        self.box.addWidget(tools)

        frame, inner = card(margins=(12, 12, 6, 12))
        self.grid = Grid()
        self.grid.opened.connect(self.open)
        self.grid.ticked.connect(self._selection)
        inner.addWidget(self.grid)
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
            return library, library.looks()

        def done(got):
            if self.loading_for != key:
                return  # another phone was chosen meanwhile
            if self.previews:
                self.previews.stop()
            self.library, self.looks = got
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
        self.refresh()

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
        lib = self.library
        if not lib:
            return
        here = self._here()
        allowed, empty = {i.path for i in here}, "Nothing here."
        if self.view in self.NEEDS_LOOK and not self.looks:
            empty = "Click “Analyze photos” to find these. You can keep browsing while it works."
        if self.view == "similar":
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
        self.order.setEnabled(self.view not in ("similar", "blurry", "large"))
        self.grid.show_items(sections, empty)
        n = len(self.grid.flat)
        self.info.setText(f"{n:,} items, {human_size(sum(i.size for i in self.grid.flat))}" if n else "")
        self._selection()

    def _selection(self):
        ticks = self.grid.ticks
        if ticks:
            shown = sum(i in ticks for i in self.grid.flat)
            hidden = f"   ({len(ticks) - shown:,} not in this view)" if shown < len(ticks) else ""
            self.chosen.setText(f"<b>{len(ticks):,} ticked</b>, {human_size(sum(i.size for i in ticks))}{hidden}")
        else:
            self.chosen.setText("Hover a photo and click the circle to tick it. Click the photo to view it.")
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
        Viewer(self.library, self.streamer, items, index, ticks, self.previews, self.window_).exec()

    # --- analyzer ---
    def toggle_analysis(self):
        if self.analyzing:
            self.stop = True
            self.look.setEnabled(False)
            self.info.setText("Stopping…")
            return
        if not self.library:
            return
        library, self.stop, self.analyzing = self.library, False, True
        self.look.setText("Stop")
        self.bar.setRange(0, 0)
        self.bar.show()
        items, began = self._here(), time.monotonic()

        def work(emit):
            _, unread = looks.analyze(library, items, lambda done, total: emit((done, total)), lambda: self.stop)
            return unread

        def progress(state):
            done, total = state
            self.bar.setRange(0, max(1, total))
            self.bar.setValue(done)
            if self.library is library:
                rate = done / max(0.1, time.monotonic() - began)
                minutes = (total - done) / rate / 60 if done > 100 else 0
                left = f", about {count(max(1, round(minutes)), 'minute')} left" if minutes else ""
                self.info.setText(f"Analyzed {done:,} of {total:,}{left}")

        def end(text=""):
            self.analyzing = False
            self.look.setText("Analyze photos")
            self.look.setEnabled(True)
            self.bar.hide()
            if self.library is library:
                self.looks = library.looks()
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
