"""Dialogs shown before the main window, and the About box."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QVBoxLayout

from .. import platform_tools
from ..about import DISCLAIMER, DISCLAIMER_VERSION, REPO, SUPPORT, VERSION
from ..paths import ASSETS, HOME
from . import theme
from .common import Task
from .widgets import card, label


def _head(title: str, text: str) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(14)
    logo = label()
    pix = QPixmap(str(ASSETS / "trimleaf.png")).scaled(112, 112, transformMode=Qt.TransformationMode.SmoothTransformation)
    pix.setDevicePixelRatio(2)
    logo.setPixmap(pix)
    row.addWidget(logo)
    words = QVBoxLayout()
    words.setSpacing(2)
    words.addWidget(label(title, "h1"))
    words.addWidget(label(text, "muted", True))
    row.addLayout(words, 1)
    return row


class DisclaimerDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Before you start")
        self.setMinimumWidth(600)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 18)
        box.setSpacing(14)
        box.addLayout(_head("Before you start", "Please read this once."))
        frame, inner = card()
        for text in DISCLAIMER:
            line = QHBoxLayout()
            line.addWidget(label("•"), alignment=Qt.AlignmentFlag.AlignTop)
            line.addWidget(label(text, "", True), 1)
            inner.addLayout(line)
        box.addWidget(frame)
        self.tick = QCheckBox("I have read this and accept the risk")
        box.addWidget(self.tick)
        buttons = QDialogButtonBox()
        self.go = buttons.addButton("Continue", QDialogButtonBox.ButtonRole.AcceptRole)
        self.go.setObjectName("primary")
        self.go.setEnabled(False)
        buttons.addButton("Quit", QDialogButtonBox.ButtonRole.RejectRole)
        self.tick.toggled.connect(self.go.setEnabled)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)


def accepted() -> bool:
    """Show the disclaimer until it has been accepted once."""
    if theme.load_settings().get("disclaimer") == DISCLAIMER_VERSION:
        return True
    if not DisclaimerDialog().exec():
        return False
    theme.save_settings(disclaimer=DISCLAIMER_VERSION)
    return True


class AdbDialog(QDialog):
    """Offers to fetch adb from Google. Accepted once it is there."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("One more thing: adb")
        self.setMinimumWidth(540)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 18)
        box.setSpacing(14)
        box.addLayout(_head("Trimleaf needs adb", "Google's free tool for talking to Android phones. It is not on this "
                                                 "computer yet."))
        text = label(f"Trimleaf can download it from Google (about 8 MB) into<br><code>{HOME / 'platform-tools'}</code>."
                     f"<br><br>By downloading you accept <a href='{platform_tools.TERMS}'>Google's terms</a> for it. "
                     "If you already have adb, set the ADB environment variable to its full path instead.", "", True)
        text.setOpenExternalLinks(True)
        box.addWidget(text)
        self.message = label("", "muted", True)
        box.addWidget(self.message)
        buttons = QDialogButtonBox()
        self.go = buttons.addButton("Download from Google", QDialogButtonBox.ButtonRole.ActionRole)
        self.go.setObjectName("primary")
        self.go.clicked.connect(self._download)
        buttons.addButton("Quit", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

    def _download(self):
        self.go.setEnabled(False)
        self.message.setText("Downloading…")

        def failed(text):
            self.go.setEnabled(True)
            self.message.setText(f"That did not work: {text}")
        Task(lambda _: platform_tools.download(), lambda _: self.accept(), failed).start()


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("About Trimleaf")
        self.setMinimumWidth(600)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 18)
        box.setSpacing(14)
        box.addLayout(_head(f"Trimleaf {VERSION}", "Tidy up your Android phone from your PC."))
        text = label(f"Free software under the GNU GPL, version 3. <a href='{REPO}'>Source code, help and new versions</a>."
                     f"<br>Every feature is free. <a href='{SUPPORT}'>Support the work on Patreon</a>."
                     "<br>Ratings for system apps come from Universal Android Debloater Next Generation (GPL-3.0). "
                     f"Built with Python, Qt and NumPy.<br><br>Your scans, previews and history stay on this computer, in"
                     f"<br><code>{HOME}</code>", "", True)
        text.setOpenExternalLinks(True)
        box.addWidget(text)
        frame, inner = card()
        inner.addWidget(label("Disclaimer", "h2"))
        inner.addWidget(label("\n\n".join(DISCLAIMER), "muted", True))
        box.addWidget(frame)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
