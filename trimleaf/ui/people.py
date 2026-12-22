"""The list of people found in photos, and the dialogs around it."""
from __future__ import annotations

from PyQt6.QtCore import QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QImage, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (QCompleter, QDialog, QDialogButtonBox, QInputDialog, QLabel, QLineEdit, QListView, QListWidget,
                             QListWidgetItem, QVBoxLayout)

from .. import faces, scenes
from ..media import Person
from .common import Task
from .widgets import count, label


class PeopleList(QListWidget):
    """Round faces with a name and a number of photos."""
    opened = pyqtSignal(int)

    def __init__(self, size: int = 96):
        super().__init__()
        self.side, self.empty, self.known = size, "", {}
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setWordWrap(True)
        self.setIconSize(QSize(size, size))
        self.setGridSize(QSize(size + 36, size + 58))
        self.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.setObjectName("flush")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.itemClicked.connect(lambda i: self.opened.emit(i.data(Qt.ItemDataRole.UserRole)))
        self.itemActivated.connect(lambda i: self.opened.emit(i.data(Qt.ItemDataRole.UserRole)))

    @staticmethod
    def round(jpg: bytes, size: int, ratio: float = 1) -> QPixmap:
        real = round(size * ratio)
        image = QImage.fromData(jpg)
        if not image.isNull():  # a little tighter than the stored cut-out
            m = image.width() // 9
            image = image.copy(m, m, image.width() - 2 * m, image.height() - 2 * m)
        pix = QPixmap(real, real)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        path.addEllipse(QRectF(0, 0, real, real))
        p.setClipPath(path)
        p.drawImage(QRectF(0, 0, real, real), image)
        p.end()
        pix.setDevicePixelRatio(ratio)
        return pix

    def show_people(self, people: list[Person], empty: str = "") -> None:
        self.empty = empty
        at = self.verticalScrollBar().value()
        self.clear()
        for p in people:
            key = (p.id, hash(p.jpg))
            if key not in self.known:
                self.known[key] = QIcon(self.round(p.jpg, self.side, self.devicePixelRatioF()))
            i = QListWidgetItem(self.known[key], f"{p.name}\n{p.photos:,}" if p.name else f"{count(p.photos, 'photo')}")
            i.setData(Qt.ItemDataRole.UserRole, p.id)
            i.setTextAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            i.setSizeHint(QSize(self.side + 34, self.side + 56))
            i.setToolTip(p.name or "Click to see their photos")
            self.addItem(i)
        self.verticalScrollBar().setValue(at)
        self.viewport().update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if not self.count() and self.empty:
            p = QPainter(self.viewport())
            p.drawText(self.viewport().rect().adjusted(40, 0, -40, 0),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty)


class PickPerson(QDialog):
    def __init__(self, people: list[Person], parent=None):
        super().__init__(parent)
        self.chosen: int | None = None
        self.setWindowTitle("Same person as…")
        self.resize(640, 520)
        box = QVBoxLayout(self)
        box.addWidget(label("Click the other group of this person", "h2"))
        self.list = PeopleList(72)
        self.list.show_people(people)
        self.list.opened.connect(self._pick)
        box.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def _pick(self, person: int):
        self.chosen = person
        self.accept()


def ask_name(parent, person: Person, names: list[str]) -> str | None:
    d = QInputDialog(parent)
    d.setWindowTitle("Name this person")
    d.setLabelText("Who is this? A name you already use joins the two.")
    d.setTextValue(person.name)
    edit = d.findChild(QLineEdit)
    if edit and names:
        done = QCompleter(sorted(set(names)), d)
        done.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        edit.setCompleter(done)
    return " ".join(d.textValue().split())[:60] if d.exec() else None


class ThingsList(PeopleList):
    """Square tiles: things and scenes instead of people."""

    @staticmethod
    def round(jpg: bytes, size: int, ratio: float = 1) -> QPixmap:
        real, image = round(size * ratio), QImage.fromData(jpg)
        side = min(image.width(), image.height())
        pix = QPixmap(real, real)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, real, real), real / 10, real / 10)
        p.setClipPath(path)
        p.drawImage(QRectF(0, 0, real, real), image, QRectF((image.width() - side) / 2, (image.height() - side) / 2, side, side))
        p.end()
        pix.setDevicePixelRatio(ratio)
        return pix


class ModelDialog(QDialog):
    """Explains a feature and fetches its models. Accepted once they are there."""
    TITLE = HEAD = TEXT = ""
    SIZE = 0
    fetch = None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(self.TITLE)
        self.setMinimumWidth(560)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 18)
        box.setSpacing(14)
        box.addWidget(label(self.HEAD, "h1"))
        text: QLabel = label(self.TEXT, "", True)
        box.addWidget(text)
        self.message = label("", "muted", True)
        box.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = buttons.addButton("Download and start", QDialogButtonBox.ButtonRole.ActionRole)
        self.go.setObjectName("primary")
        self.go.clicked.connect(self._download)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def _download(self):
        self.go.setEnabled(False)
        self.message.setText("Downloading…")

        def failed(text):
            self.go.setEnabled(True)
            self.message.setText(f"That did not work: {text}")
        fetch = type(self).fetch
        Task(lambda emit: fetch(emit), lambda _: self.accept(), failed,
             lambda done: self.message.setText(f"Downloading… {done / 1e6:.0f} of {self.SIZE} MB")).start()


class FacesDialog(ModelDialog):
    TITLE, HEAD, SIZE, fetch = "Find faces", "Sort photos by person", 39, staticmethod(faces.download)
    TEXT = ("Trimleaf looks for faces in your photos and puts photos of the same person together.<br><br>"
            "<b>It stays on this computer.</b> Nothing is uploaded. Face cut-outs, the numbers that describe them and the names you "
            "give are saved in the app's data folder, not encrypted. You can delete them at any time.<br><br>"
            "<b>It makes mistakes,</b> above all with children, relatives who look alike, and small or turned faces. Check "
            "before you delete photos.<br><br>"
            "<b>Other people's faces are personal data.</b> Use this for your own photos, not to identify strangers.<br><br>"
            "It needs two free models from the OpenCV project (39 MB, from GitHub), downloaded once.")


class ScenesDialog(ModelDialog):
    TITLE, HEAD, SIZE, fetch = "Search photos", "Search photos by what they show", 156, staticmethod(scenes.download)
    TEXT = ("Type what you are looking for, such as <i>car</i>, <i>phone on a table</i> or <i>birthday cake</i>, or browse common things."
            "<br><br><b>It stays on this computer.</b> Neither your photos nor your searches are sent anywhere.<br><br>"
            "<b>It is a guess.</b> Small things in the background are easily missed, and some results will be wrong. It understands "
            "English best. Check before you delete photos.<br><br>"
            "It needs the free CLIP model (156 MB, from Hugging Face), downloaded once.")
