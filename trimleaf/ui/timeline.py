"""The timeline under a video: one row for each person and thing, with a bar wherever they are visible."""
from __future__ import annotations

from dataclasses import dataclass, field

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QFont, QImage, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QAbstractScrollArea, QFrame, QLabel, QVBoxLayout

from . import theme

NAMES, HEAD, ROW, EDGE = 176, 26, 36, 12    # pixels: the names, the ruler, a row, the empty right edge
STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200)


def clock(ms: float) -> str:
    m, s = divmod(int(ms // 1000), 60)
    return f"{m // 60}:{m % 60:02}:{s:02}" if m >= 60 else f"{m}:{s:02}"


@dataclass
class Row:
    kind: str                               # "person", "thing" or "found"
    id: int
    name: str
    spans: list[tuple[int, int]]
    face: QPixmap | None = None
    note: str = ""
    faint: bool = False
    hits: list[int] = field(default_factory=list)


class Preview(QFrame):
    """A small picture beside the mouse."""

    def __init__(self, parent):
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint, objectName="inset")
        box = QVBoxLayout(self)
        box.setContentsMargins(5, 5, 5, 5)
        box.setSpacing(3)
        self.picture, self.text = QLabel(), QLabel()
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(self.picture)
        box.addWidget(self.text)

    def show_at(self, at: QPoint, jpg: bytes | None, text: str):
        pix = QPixmap.fromImage(QImage.fromData(jpg)) if jpg else QPixmap()
        self.picture.setVisible(not pix.isNull())
        self.picture.setPixmap(pix)
        self.text.setText(text)
        self.adjustSize()
        screen = self.parentWidget().screen().availableGeometry()
        x = max(screen.left() + 4, min(at.x() - self.width() // 2, screen.right() - self.width() - 4))
        y = at.y() - self.height() - 18
        self.move(x, y if y > screen.top() else at.y() + 24)
        self.show()


class Timeline(QAbstractScrollArea):
    jumped = pyqtSignal(int, int)           # milliseconds, row (or -1)
    chosen = pyqtSignal(int)                # row whose name was clicked
    asked = pyqtSignal(int, QPoint)         # row with a right click

    def __init__(self):
        super().__init__()
        self.rows: list[Row] = []
        self.length, self.at, self.done, self.zoom = 0, 0, 0, 1.0
        self.selected: tuple[str, int] | None = None
        self.picture = lambda ms: None      # gives the small picture for a time
        self.preview: Preview | None = None
        self.empty = ""
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setMinimumHeight(HEAD + 2 * ROW)
        self.setAccessibleName("Timeline")

    # --- content ---
    def show_rows(self, rows: list[Row], length: int, done: int):
        self.rows, self.length, self.done = rows, length, done
        self._measure()

    def set_time(self, ms: int):
        old, self.at = self.x(self.at), ms
        new = self.x(ms)
        if round(old) != round(new):
            wide = self.viewport().width()
            if self.zoom > 1 and not NAMES <= new <= wide - EDGE and NAMES <= old <= wide - EDGE:  # turn the page while it plays
                bar = self.horizontalScrollBar()
                bar.setValue(bar.value() + round(new - NAMES - 30))
            self.viewport().update()

    def set_zoom(self, zoom: float, around: float | None = None):
        """`around`: the x that stays where it is."""
        around = around if around is not None else min(max(self.x(self.at), NAMES), self.viewport().width() - EDGE)
        ms = self.ms(around)
        self.zoom = max(1.0, min(zoom, max(1.0, self.length / 1000 / 20)))   # at most about 20 seconds across
        self._measure()
        self.horizontalScrollBar().setValue(round(ms / max(1, self.length) * self._wide() - (around - NAMES)))
        self.viewport().update()

    def _wide(self) -> float:
        return max(50, self.viewport().width() - NAMES - EDGE) * self.zoom

    def x(self, ms: float) -> float:
        return NAMES + ms / max(1, self.length) * self._wide() - self.horizontalScrollBar().value()

    def ms(self, x: float) -> int:
        return int(max(0, min(self.length, (x - NAMES + self.horizontalScrollBar().value()) / self._wide() * self.length)))

    def _measure(self):
        view = self.viewport().size()
        shown = max(50, view.width() - NAMES - EDGE)
        self.horizontalScrollBar().setPageStep(shown)
        self.horizontalScrollBar().setSingleStep(60)
        self.horizontalScrollBar().setRange(0, round(self._wide() - shown))
        self.verticalScrollBar().setPageStep(view.height() - HEAD)
        self.verticalScrollBar().setSingleStep(ROW)
        self.verticalScrollBar().setRange(0, max(0, len(self.rows) * ROW + HEAD - view.height()))
        self.viewport().update()

    def resizeEvent(self, _):
        self._measure()

    def _row(self, y: float) -> int:
        n = int((y - HEAD + self.verticalScrollBar().value()) // ROW)
        return n if y >= HEAD and 0 <= n < len(self.rows) else -1

    def _y(self, n: int) -> int:
        return HEAD + n * ROW - self.verticalScrollBar().value()

    def _span(self, n: int, x: float) -> int | None:
        """The bar or mark under the mouse: its beginning."""
        row = self.rows[n]
        near = [h for h in row.hits if abs(self.x(h) - x) <= 8]
        if near:
            return min(near, key=lambda h: abs(self.x(h) - x))
        for a, b in row.spans:
            left = self.x(a)
            if left - 3 <= x <= max(self.x(b), left + 5) + 3:
                return a
        return None

    # --- painting ---
    def paintEvent(self, _):
        p = QPainter(self.viewport())
        wide, tall = self.viewport().width(), self.viewport().height()
        p.fillRect(self.viewport().rect(), theme.color("surface"))
        if not self.length:
            p.setPen(theme.color("ink2"))
            p.drawText(self.viewport().rect().adjusted(40, 0, -40, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty)
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRect(NAMES, 0, wide - NAMES, tall)
        self._ruler(p, area)
        for n, row in enumerate(self.rows):
            y = self._y(n)
            if y + ROW < HEAD or y > tall:
                continue
            p.setClipRect(QRect(0, HEAD, wide, tall - HEAD))
            chosen = self.selected == (row.kind, row.id)
            if chosen:
                p.fillRect(QRect(0, y, wide, ROW), theme.color("soft"))
            self._name(p, row, y, chosen)
            p.setClipRect(QRect(NAMES, HEAD, wide - NAMES, tall - HEAD))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.color("track"))
            left, right = self.x(0), self.x(self.length)
            p.drawRoundedRect(QRectF(left, y + ROW / 2 - 1, right - left, 2), 1, 1)
            colour = theme.color("mark" if row.kind == "person" else "field" if row.kind == "thing" else "warn")
            colour.setAlphaF(.4 if row.faint else 1)
            p.setBrush(colour)
            for a, b in row.spans:
                x, end = self.x(a), self.x(b)
                if end >= NAMES and x <= wide:
                    p.drawRoundedRect(QRectF(x, y + 9, max(5, end - x), ROW - 18), 3, 3)
            for h in reversed(row.hits):
                x, middle = self.x(h), y + ROW / 2
                p.setPen(QPen(theme.color("soft" if chosen else "surface"), 1.5))
                p.drawPolygon(QPolygonF([QPointF(x + a, middle + b) for a, b in ((0, -7), (7, 0), (0, 7), (-7, 0))]))
        p.setClipping(False)
        if self.done < self.length:     # not looked at yet
            shade = theme.color("page")
            shade.setAlphaF(.75)
            x = max(NAMES, self.x(self.done))
            p.fillRect(QRectF(x, HEAD, wide - x, tall - HEAD), shade)
        x = self.x(self.at)
        if NAMES - 1 <= x <= wide:
            p.setPen(QPen(theme.color("bad"), 1.5))
            p.drawLine(round(x), HEAD - 8, round(x), tall)
        if not self.rows and self.empty:
            p.setPen(theme.color("ink2"))
            p.drawText(QRect(NAMES, HEAD, wide - NAMES, tall - HEAD), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty)

    def _ruler(self, p: QPainter, area: QRect):
        each = next((s for s in STEPS if s * 1000 / self.length * self._wide() >= 84), STEPS[-1]) * 1000
        p.setPen(theme.color("ink2"))
        small = QFont(self.font())
        small.setPointSizeF(max(7.0, small.pointSizeF() - 1))
        p.setFont(small)
        t = self.ms(NAMES) // each * each
        while t <= self.length and self.x(t) < area.right():
            x = self.x(t)
            if x >= NAMES - 1:
                p.setPen(theme.color("line"))
                p.drawLine(round(x), HEAD - 6, round(x), self.viewport().height())
                p.setPen(theme.color("ink2"))
                if x + 40 < area.right():
                    p.drawText(QRectF(x + 4, 0, 80, HEAD - 4), Qt.AlignmentFlag.AlignVCenter, clock(t))
            t += each
        p.setFont(self.font())

    def _name(self, p: QPainter, row: Row, y: int, chosen: bool):
        x = 10
        if row.face is not None:
            p.setOpacity(.45 if row.faint else 1)
            p.drawPixmap(QRect(8, y + 4, ROW - 8, ROW - 8), row.face)
            p.setOpacity(1)
            x = 8 + ROW
        font = QFont(self.font())
        font.setBold(chosen or row.kind == "found")
        p.setFont(font)
        note = p.fontMetrics().horizontalAdvance(row.note) + 8 if row.note else 0
        room = NAMES - x - 8 - note
        p.setPen(theme.color("ink2" if row.faint or row.kind == "thing" else "ink"))
        p.drawText(QRect(x, y, room, ROW), Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(row.name, Qt.TextElideMode.ElideRight, room))
        p.setPen(theme.color("ink2"))
        p.drawText(QRect(x, y, NAMES - x - 10, ROW), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, row.note)
        p.setFont(self.font())

    # --- mouse ---
    def mouseMoveEvent(self, e):
        if not self.length:
            return
        x, y = e.position().x(), e.position().y()
        n = self._row(y)
        hit = self._span(n, x) if n >= 0 and x >= NAMES else None
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if hit is not None or (n >= 0 and x < NAMES and self.rows[n].kind != "thing")
                                  else Qt.CursorShape.ArrowCursor)
        if x < NAMES or x > self.x(self.length) + 2:
            self._hide()
            if n >= 0:
                row = self.rows[n]
                self.viewport().setToolTip(f"{row.name}: click to see only these moments" if row.kind == "person" else row.name)
            return
        self.viewport().setToolTip("")
        # Over a mark, show what is there; elsewhere, what is under the mouse.
        ms = hit if n >= 0 and hit in self.rows[n].hits else self.ms(x)
        self.preview = self.preview or Preview(self)
        self.preview.show_at(e.globalPosition().toPoint(), self.picture(ms),
                             (f"{self.rows[n].name}   ·   " if hit is not None else "") + clock(ms))

    def _hide(self):
        if self.preview:
            self.preview.hide()

    def leaveEvent(self, _):
        self._hide()

    def hideEvent(self, _):
        self._hide()

    def mousePressEvent(self, e):
        if not self.length:
            return
        x, n = e.position().x(), self._row(e.position().y())
        if e.button() == Qt.MouseButton.RightButton:
            if n >= 0:
                self._hide()
                self.asked.emit(n, e.globalPosition().toPoint())
        elif x < NAMES:
            if n >= 0:
                self.chosen.emit(n)
        else:
            hit = self._span(n, x) if n >= 0 else None
            # A long bar goes to where it was clicked, the beginning of a bar a little before it.
            start = hit is not None and (hit in self.rows[n].hits or self.x(hit) + 12 >= x)
            self.jumped.emit(max(0, hit - 1000) if start else self.ms(x), n if hit is not None else -1)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._hide()
            self.set_zoom(self.zoom * 1.25 ** (e.angleDelta().y() / 120), max(NAMES, e.position().x()))
        elif e.modifiers() & Qt.KeyboardModifier.ShiftModifier or e.angleDelta().x():
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - (e.angleDelta().x() or e.angleDelta().y()))
        else:
            super().wheelEvent(e)
        self.viewport().update()

    def scrollContentsBy(self, *_):
        self.viewport().update()

