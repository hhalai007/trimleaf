"""Extra kinds of search that can be added: inside videos, in more languages, and by the text in pictures."""
from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QVBoxLayout

from .. import reader, scenes, vision
from . import theme
from .common import Task
from .widgets import button, card, label


def on(name: str) -> bool:
    """"closer", "films" or "reading": whether learning includes it."""
    # The closer look is most of the work, so slower computers start without it.
    return bool(theme.load_settings().get(name, name == "closer" and vision.CORES >= 8)) and (name != "reading" or reader.installed())


def forget_everywhere(root: Path, *tables: str) -> None:
    """Empty these tables for every phone this computer knows."""
    for file in root.glob("*/media.db"):
        with contextlib.closing(sqlite3.connect(file, timeout=20)) as db:
            there = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in there.intersection(tables):
                db.execute(f"DELETE FROM {table}")
            db.commit()
            db.execute("VACUUM")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


class ExtrasDialog(QDialog):
    ROWS = [
        ("closer", "Look closer at photos", "Finds a little more, above all small things in the background. Takes about four times as long as the "
         "quick look, which already makes everything searchable. Leave it off on a slow computer."),
        ("films", "Search in videos", "Finds the video and the moment in it, and plays from there. The phone takes a few small pictures out of "
         "each video; the videos themselves are not copied. No download."),
        ("languages", "Search in more languages", "Urdu, Hindi, Arabic and about 50 more. English searches get a little better as well. "
         "Works at once: nothing has to be learned again."),
        ("reading", "Read the text in pictures", "Finds photos and screenshots by the words in them, at any angle and even if a letter is wrong. "
         "English and other Latin letters, Chinese, Japanese, and simple Urdu print. Codes, passwords, card, account and identity numbers are "
         "left out of what is saved, as far as they are recognized. Screenshots come first; many photos can take hours.")]
    PACKS = {"languages": (scenes.LANGUAGES, 139), "reading": (reader.MODELS, 39)}

    def __init__(self, media_root: Path, parent=None):
        super().__init__(parent)
        self.root, self.changed, self.learn, self.busy = media_root, False, False, False
        self.setWindowTitle("Search settings")
        self.setFixedWidth(620)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 22, 24, 18)
        box.setSpacing(12)
        box.addWidget(label("Search settings", "h1"))
        box.addWidget(label("Add what you need. Everything runs on this computer and your phone; nothing is uploaded.", "muted", True))
        self.buttons, self.notes = {}, {}
        for key, name, text in self.ROWS:
            frame, inner = card(margins=(16, 12, 16, 12), spacing=4)
            row = QHBoxLayout()
            row.addWidget(label(name, "h3"), 1)
            self.buttons[key] = button("", lambda key=key: self.switch(key))
            self.buttons[key].setAutoDefault(False)
            row.addWidget(self.buttons[key])
            inner.addLayout(row)
            words = label(text, "", True)
            inner.addWidget(words)
            words.ensurePolished()
            words.setMinimumHeight(words.heightForWidth(620 - 2 * (24 + 17)))  # or the layout cuts off the last line
            self.notes[key] = label("", "muted", True)
            inner.addWidget(self.notes[key])
            box.addWidget(frame)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        box.addWidget(close)
        self.show_state()

    @staticmethod
    def active(key: str) -> bool:
        return vision.installed(scenes.LANGUAGES) if key == "languages" else on(key)

    def show_state(self):
        for key, b in self.buttons.items():
            here, pack = self.active(key), self.PACKS.get(key)
            b.setText(("Remove" if pack else "Turn off") if here else "Turn on" if not pack or vision.installed(pack[0])
                      else f"Download ({pack[1]} MB)")
            b.setObjectName("" if here else "primary")
            b.style().unpolish(b)
            b.style().polish(b)
            b.setEnabled(not self.busy)
            self.notes[key].setText("On. Learned with “Learn my photos”; turning it off deletes what was learned." if here and key in ("films", "reading")
                                    else "On." if here else "")
            self.notes[key].setVisible(here)

    def switch(self, key: str):
        pack, here = self.PACKS.get(key), self.active(key)

        def finished(_=None):
            self.busy, self.changed = False, True
            if key == "languages":
                scenes.forget_words()
            else:
                theme.save_settings(**{key: not here})
                self.learn = self.learn or not here
            self.show_state()

        def failed(text):
            self.busy = False
            self.show_state()
            self.notes[key].setText(f"That did not work: {text}")
            self.notes[key].show()

        def work(emit):
            if here:
                if key in ("films", "reading"):
                    forget_everywhere(self.root, *(("clip", "frame") if key == "films" else ("page",)))
                if pack:
                    vision.remove(pack[0])
            elif pack:
                vision.download(pack[0], emit)
        self.busy = True
        self.show_state()
        self.notes[key].setText("One moment…")
        self.notes[key].show()
        Task(work, finished, failed, lambda done: self.notes[key].setText(f"Downloading… {done / 1e6:.0f} of {pack[1]} MB")).start()

    def reject(self):
        if not self.busy:  # a download runs: wait for it
            super().reject()
