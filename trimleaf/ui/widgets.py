"""Reusable pieces: cards, chips, meters and bars."""
from __future__ import annotations

from PyQt6.QtCore import QByteArray, QPoint, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from ..paths import ASSETS
from . import theme

_AVATARS = ["#257de0", "#6a4ce2", "#00866c", "#b3541e", "#b8467a", "#4a6b8a", "#7a6a1f", "#a83f3f"]


def count(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def label(text="", name="", wrap=False) -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


def button(text, slot, name="", tip="") -> QPushButton:
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    b.setToolTip(tip)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.clicked.connect(lambda: slot())
    return b


def card(name="card", margins=(18, 16, 18, 16), spacing=8) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame(objectName=name)
    box = QVBoxLayout(f)
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    return f, box


def clear(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear(item.layout())


def icon(name: str, color: QColor) -> QIcon:
    """One of our own line icons, in any colour."""
    data = (ASSETS / "icons" / f"{name}.svg").read_text(encoding="utf-8").replace("#000000", color.name())
    pix = QPixmap(48, 48)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    QSvgRenderer(QByteArray(data.encode())).render(p, QRectF(0, 0, 48, 48))
    p.end()
    return QIcon(pix)


def paint_avatar(p: QPainter, rect: QRect, name: str, key: str) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(_AVATARS[sum(key.encode()) % len(_AVATARS)]))
    p.drawRoundedRect(rect, 9, 9)
    font = QFont(p.font())
    font.setPixelSize(int(rect.height() * .45))
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor("#ffffff"))
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, name[:1].upper())
    p.restore()


def paint_bar(p: QPainter, rect: QRectF, share: float, color: str = "mark", track: bool = True) -> None:
    """Horizontal bar: square at the baseline, rounded at the data end."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    if track:
        p.setBrush(theme.color("track"))
        p.drawRoundedRect(rect, 3, 3)
    w = max(2.0, rect.width() * min(1.0, max(0.0, share))) if share > 0 else 0
    if w:
        bar, r = QRectF(rect.x(), rect.y(), w, rect.height()), min(4.0, w / 2, rect.height() / 2)
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        path.addRoundedRect(bar, r, r)
        path.addRect(QRectF(bar.x(), bar.y(), w - r, bar.height()))
        p.setBrush(theme.color(color))
        p.drawPath(path)
    p.restore()


class Meter(QWidget):
    def __init__(self, share=0.0, color="mark"):
        super().__init__()
        self.share, self.color = share, color
        self.setFixedHeight(6)

    def paintEvent(self, _):
        paint_bar(QPainter(self), QRectF(self.rect()), self.share, self.color)


class BarRow(QWidget):
    """name | bar | value, with a hover tooltip. Clickable when a slot is given."""

    def __init__(self, name, share, value, tip="", slot=None, name_width=130):
        super().__init__()
        self.share, self.slot, self.name_width = share, slot, name_width
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 3, 0, 3)
        row.setSpacing(12)
        text = label(name)
        text.setFixedWidth(name_width)
        text.setText(text.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, name_width))
        row.addWidget(text)
        self.area = QWidget()
        self.area.setMinimumWidth(60)
        self.area.setFixedHeight(14)
        row.addWidget(self.area, 1)
        number = label(value, "muted")
        number.setMinimumWidth(62)
        number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(number)
        self.setToolTip(tip or f"{name}: {value}")
        if slot:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _):
        g = self.area.geometry()
        paint_bar(QPainter(self), QRectF(g.x(), g.y() + 2, g.width(), 10), self.share, track=False)

    def mouseReleaseEvent(self, e):
        if self.slot and self.rect().contains(e.position().toPoint()):
            self.slot()


class FlowLayout(QLayout):
    """Lays children out left to right and wraps, like words."""

    def __init__(self, parent=None, gap=7, row_height=0):
        """row_height centres mixed widgets on a line of that height."""
        super().__init__(parent)
        self.items, self.gap, self.row_height = [], gap, row_height
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, i):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._place(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for i in self.items:
            if not i.isEmpty():
                size = size.expandedTo(i.minimumSize())
        return size

    def _place(self, rect, move):
        x, y, line = rect.x(), rect.y(), 0
        for item in self.items:
            if item.isEmpty():
                continue
            s = item.sizeHint()
            if x > rect.x() and x + s.width() > rect.right() + 1:
                x, y, line = rect.x(), y + line + self.gap, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), s) if not self.row_height else
                                 QRect(QPoint(x, y + (self.row_height - s.height()) // 2), s))
            x, line = x + s.width() + self.gap, max(line, s.height(), self.row_height)
        return y + line - rect.y()


def wrapping(widget: QWidget, flow: FlowLayout) -> FlowLayout:
    """Let a widget grow taller as its flow layout wraps."""
    policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    policy.setHeightForWidth(True)
    widget.setSizePolicy(policy)
    return flow


class PresetBar(QWidget):
    """Filter chips with counts. Empty ones stay out of the way."""
    currentRowChanged = pyqtSignal(int)

    def __init__(self, presets):
        super().__init__()
        flow = wrapping(self, FlowLayout(self))
        self.row, self.chips = 0, []
        for i, p in enumerate(presets):
            b = button(p.label, lambda i=i: self.setCurrentRow(i), "chip", p.tip)
            b.setCheckable(True)
            flow.addWidget(b)
            self.chips.append(b)
        self.chips[0].setChecked(True)

    def currentRow(self):
        return self.row

    def setCurrentRow(self, i):
        changed, self.row = i != self.row, i
        for n, b in enumerate(self.chips):
            b.setChecked(n == i)
        if changed:
            self.currentRowChanged.emit(i)

    def set_count(self, i, name, n, known):
        self.chips[i].setText(f"{name}  {n}" if known else name)
        self.chips[i].setVisible(i == 0 or i == self.row or bool(known and n))

    def text(self, i):
        return self.chips[i].text()
