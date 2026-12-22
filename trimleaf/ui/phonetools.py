"""Phone tools: settings, switches, sending things, recording, and maintenance."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLineEdit, QMessageBox, QVBoxLayout, QWidget)

from .. import actions, changes, controls, ratings
from ..adb import Phone
from ..memory import PhoneMemory
from ..scanner import scan
from .common import Task
from .dialogs import ChecklistDialog
from .tools import ToolTab
from .vitals import report
from .widgets import FlowLayout, button, card, label, wrapping


class PhoneTab(ToolTab):
    def __init__(self, window):
        super().__init__(window)
        from .pages import scroller
        area, self.body = scroller()
        self.box.addWidget(area)
        self.loaded_for = None
        self.settings: dict[str, str] = {}

        columns = QHBoxLayout()
        columns.setSpacing(14)
        self.body.addLayout(columns)
        left, right = QVBoxLayout(), QVBoxLayout()
        for c in (left, right):
            c.setSpacing(14)
            columns.addLayout(c, 1)

        box = self._card(left, "Settings", "Every change here can be reversed under Undo and results.")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(0, 1)
        self.choices = {}
        for n, (key, choice) in enumerate(controls.CHOICES.items()):
            words = QVBoxLayout()
            words.setSpacing(1)
            words.addWidget(label(choice.title))
            if choice.note:
                words.addWidget(label(choice.note, "muted", True))
            pick = QComboBox()
            pick.setMinimumWidth(170)
            pick.addItems([name for name, _ in choice.options])
            pick.setCurrentIndex(-1)
            pick.activated.connect(lambda option, key=key: self.choose(key, option))
            self.choices[key] = pick
            grid.addLayout(words, n, 0)
            grid.addWidget(pick, n, 1)
        box.addLayout(grid)

        box = self._card(left, "Switches")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1)
        self.switches = {}
        for n, (key, (title, _, _, cable)) in enumerate(controls.SWITCHES.items()):
            b = button("Unknown", lambda key=key: self.switch(key))
            b.setMinimumWidth(110)
            self.switches[key] = b
            grid.addWidget(label(title), n, 0)
            grid.addWidget(b, n, 1)
        box.addLayout(grid)
        self.cable = label("Wi-Fi and airplane mode need a cable: they would cut the connection in use.", "muted", True)
        box.addWidget(self.cable)

        box = self._card(right, "Use the phone from here", "Helps when the screen or a button is broken.")
        self._row(box, *(button(k, lambda k=k: self.press(k)) for k in controls.KEYS))
        line = QHBoxLayout()
        self.text = QLineEdit()
        self.text.setPlaceholderText("Text for the field that is open on the phone, or a web address")
        line.addWidget(self.text, 1)
        line.addWidget(button("Type", self.type_text))
        line.addWidget(button("Open link", self.open_link))
        box.addLayout(line)

        box = self._card(right, "Send to the phone")
        self._row(box, button("Send files…", self.send, "", "Saves them in the phone's Download folder"),
                  button("Install APKs…", self.install),
                  button("Install one split app…", self.install_split, "", "Pick every part of one app, such as a folder saved by the "
                                                                         "backup option"))
        box = self._card(right, "Save from the phone")
        self._row(box, button("Screenshot…", self.shot), button("Record screen…", self.record),
                  button("Phone report…", self.report, "", "Hardware, battery, storage and sensors as a text file, without personal details"),
                  button("System log…", self.log), button("Bug report…", self.bug_report))

        box = self._card(right, "Recipe", "Repeat this clean-up on another phone.")
        self._row(box, button("Save recipe…", self.save_recipe, "", "Saves what you removed, disabled, limited, silenced and took access from"),
                  button("Apply a recipe…", self.apply_recipe, "", "Works on every connected phone you pick. You see each step first."))

        box = self._card(right, "Maintenance")
        self._row(box, button("Optimize apps…", self.optimize, "", "Lets Android compile your apps so they start faster"),
                  button("Clear all app caches", lambda: self.window_.tools[2].trim(), "", "Temporary files only"))

        box = self._card(right, "Power and connection")
        self._row(box, button("Restart…", lambda: self.power("restart", "Restart this phone now?")),
                  button("Turn off…", lambda: self.power("off", "Turn this phone off now? You need its power button to start it again.")),
                  button("Recovery mode…", lambda: self.power(
                      "recovery", "Restart into recovery mode? It is meant for repairs, and some of its options erase the phone. "
                      "To leave it, choose “Reboot system now” on the phone.")),
                  button("Bootloader…", lambda: self.power(
                      "bootloader", "Restart into the bootloader? It is meant for experts. To leave it, hold the power button until the "
                      "phone restarts.")),
                  button("Turn off USB debugging…", self.stop_debugging, "danger"))
        for c in (left, right):
            c.addStretch()
        self.body.addStretch()

    def _card(self, column, title, note=""):
        frame, box = card()
        box.addWidget(label(title, "h2"))
        if note:
            box.addWidget(label(note, "muted", True))
        column.addWidget(frame)
        return box

    @staticmethod
    def _row(box, *buttons):
        w = QWidget()
        flow = wrapping(w, FlowLayout(w, 8))
        for b in buttons:
            flow.addWidget(b)
        box.addWidget(w)

    # --- current values ---
    def scanned(self):
        self.loaded_for = None
        for pick in self.choices.values():
            pick.setCurrentIndex(-1)
        for b in self.switches.values():
            b.setText("Unknown")
        if self.isVisible():
            self.load()

    def showEvent(self, e):
        super().showEvent(e)
        if self.loaded_for is None:
            self.load()

    def load(self):
        phone = self.window_.phone
        if not phone:
            return
        self.loaded_for = phone.serial
        self.cable.setVisible(controls.wireless(phone.serial))

        def done(state):
            if self.window_.phone is phone:
                self.show_state(*state)
        Task(lambda _: controls.read_state(phone), done, lambda _: None).start()

    def show_state(self, settings, on):
        self.settings = settings
        for key, pick in self.choices.items():
            option = controls.current(controls.CHOICES[key], settings)
            pick.setCurrentIndex(-1 if option is None else option)
            pick.setPlaceholderText("Custom")
        for key, b in self.switches.items():
            b.setText("Unknown" if key not in on else "Turn off" if on[key] else "Turn on")
            b.setProperty("on", on.get(key))
            cut = controls.SWITCHES[key][3] and controls.wireless(self.window_.phone.serial)
            b.setEnabled(key in on and not cut)

    def _do(self, busy, name, fn, reload=False):
        w = self.window_
        if not w.ready():
            if reload:
                self.load()
            return
        w.quick(busy, name, fn)
        if reload:
            self._reload_after()

    def _reload_after(self):
        if self.window_.busy:
            QTimer.singleShot(300, self._reload_after)
        else:
            QTimer.singleShot(700, self.load)  # radios take a moment

    def choose(self, key, option):
        w = self.window_
        if w.phone and w.snapshot:
            target = changes.Target(w.phone, w.snapshot.user, w.memory)
            self._do("Changing the setting…", controls.CHOICES[key].title, lambda: controls.choose(target, key, option), True)

    def switch(self, key):
        phone, on = self.window_.phone, self.switches[key].property("on")
        if on is not None:
            self._do("Switching…", controls.SWITCHES[key][0], lambda: controls.switch(phone, key, not on), True)

    # --- commands ---
    def press(self, key):
        phone = self.window_.phone
        self._do("Pressing…", "press " + key, lambda: controls.press(phone, key))

    def type_text(self):
        phone, text = self.window_.phone, self.text.text()
        self._do("Typing…", "type text", lambda: controls.type_text(phone, text))

    def open_link(self):
        phone, link = self.window_.phone, self.text.text()
        self._do("Opening…", "open link", lambda: controls.open_link(phone, link))

    def send(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Choose files to send")
        w = self.window_
        if files and w.ready():
            phone, user = w.phone, w.snapshot.user
            w.bulk("Send to phone", files, lambda f: controls.send_file(phone, f, user), lambda f: Path(f).name, rescan=False)

    def _save_as(self, title, name, kind):
        target, _ = QFileDialog.getSaveFileName(self, title, name, kind)
        return target if target and self.window_.ready() else ""

    def record(self):
        name = datetime.now().strftime("phone-%Y%m%d-%H%M%S.mp4")
        box = QMessageBox(QMessageBox.Icon.Question, "Record screen", "How long? Everything on the screen is recorded, without sound.",
                          QMessageBox.StandardButton.Cancel, self)
        lengths = {box.addButton(text, QMessageBox.ButtonRole.AcceptRole): s for text, s in
                   (("15 seconds", 15), ("1 minute", 60), ("3 minutes", 180))}
        box.exec()
        seconds = lengths.get(box.clickedButton())
        target = self._save_as("Save recording", name, "Video (*.mp4)") if seconds else ""
        if target:
            phone = self.window_.phone
            self._do(f"Recording the screen for {seconds} seconds…", "record screen", lambda: controls.record(phone, target, seconds))

    def report(self):
        w = self.window_
        if w.snapshot and w.snapshot.details:
            target, _ = QFileDialog.getSaveFileName(self, "Save phone report", "phone-report.txt", "Text (*.txt)")
            if target:
                try:
                    Path(target).write_text(report(w.snapshot), encoding="utf-8")
                    w.statusBar().showMessage(target, 8000)
                except OSError as e:
                    QMessageBox.warning(self, "Could not save", str(e))

    PRIVATE = "It can contain private details, such as app names, accounts, network names and parts of messages. Share it only with someone you trust."

    def log(self):
        if self.window_.ready() and self.window_.confirm("System log", "Save the phone's recent system log? " + self.PRIVATE, [self.window_.snapshot.model], "Save"):
            target = self._save_as("Save system log", "phone-log.txt", "Text (*.txt)")
            phone = self.window_.phone
            if target:
                self._do("Saving the log…", "save log", lambda: controls.save_log(phone, target))

    def bug_report(self):
        if self.window_.ready() and self.window_.confirm("Bug report", "Collect Android's full bug report? It takes several minutes. " + self.PRIVATE,
                                                                 [self.window_.snapshot.model], "Collect"):
            target = self._save_as("Save bug report", "bug-report.zip", "Zip (*.zip)")
            phone = self.window_.phone
            if target:
                self._do("Collecting the bug report. This takes several minutes…", "bug report", lambda: controls.bug_report(phone, target))

    def optimize(self):
        phone = self.window_.phone
        if self.window_.ready() and self.window_.confirm("Optimize apps", "Let Android compile your apps now? It normally does this by itself at night. It can take "
                                "from a few minutes to an hour, warms the phone up and uses battery, so plug it in.",
                                                                 [self.window_.snapshot.model], "Optimize"):
            self._do("Android is optimizing the apps. This can take a while…", "optimize apps", lambda: controls.optimize_apps(phone))

    def power(self, how, question):
        w = self.window_
        if w.ready() and w.confirm("Power", question, [w.snapshot.model], "Continue"):
            phone = w.phone
            self._do("Sending…", how, lambda: controls.power(phone, how))

    def stop_debugging(self):
        w = self.window_
        if w.ready() and w.confirm("Turn off USB debugging", "Finished? This ends the connection, and no computer can control the phone until "
                                   "you turn USB debugging on again in Developer options.", [w.snapshot.model], "Turn off"):
            phone = w.phone
            self._do("Turning off…", "usb debugging off", lambda: controls.stop_debugging(phone))

    def install(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Choose apps to install", "", "Android apps (*.apk)")
        if files and self.window_.ready():
            phone = self.window_.phone
            self.window_.bulk("Install", files, lambda f: actions.install_apks(phone, [f]), lambda f: Path(f).name)

    def install_split(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Choose all parts of one app", "", "Android apps (*.apk)")
        if files and self.window_.ready():
            phone = self.window_.phone
            self.window_.quick("Installing…", "install", lambda: actions.install_apks(phone, files), rescan=True)

    def save_recipe(self):
        w = self.window_
        if not w.ready():
            return
        recipe = changes.make_recipe(w.snapshot, w.memory.changes())
        count = sum(len(recipe[k]) for k in changes.RECIPE_KINDS)
        if not count:
            QMessageBox.information(self, "Nothing to save", "You have not changed anything on this phone yet.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save recipe", "phone-recipe.json", "Recipe (*.json)")
        if path:
            try:
                Path(path).write_text(json.dumps(recipe, indent=2), encoding="utf-8")
            except OSError as e:
                QMessageBox.warning(self, "Could not save", str(e))
            else:
                w.statusBar().showMessage(f"Saved {count} steps to {path}", 8000)

    def apply_recipe(self):
        w = self.window_
        if not w.ready():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose a recipe", "", "Recipe (*.json)")
        if not path:
            return
        try:
            recipe = changes.read_recipe(path)
        except ValueError as e:
            QMessageBox.warning(self, "Cannot use this file", str(e))
            return
        devices = [d for d in w.device_list if d.ready]
        if len(devices) > 1:
            d = ChecklistDialog("Apply a recipe", "Which phones?", [x.label for x in devices], "Next", self)
            if not d.exec():
                return
            devices = [devices[i] for i in d.chosen()]
        adb = w.adb

        def plan(emit):
            steps = []
            for device in devices:
                emit(f"Checking {device.label}…")
                phone = Phone(adb, device.serial)
                s = scan(phone)
                target = changes.Target(phone, s.user, PhoneMemory(s.device_id, s.user))
                ratings.apply(s.apps, w.ratings)  # before planning: apps rated "keep" are protected
                steps += changes.plan_recipe(recipe, s, target)
            return steps
        w.background("Checking what the recipe would do…", plan, self._confirm_recipe)

    def _confirm_recipe(self, steps):
        if not steps:
            QMessageBox.information(self, "Nothing to do", "These phones already match the recipe.")
            return
        d = ChecklistDialog("Apply a recipe", "Untick anything you do not want. Uninstalling deletes that app's data, "
                            "which cannot be undone.", [s.title for s in steps], "Apply", self)
        if d.exec():
            self.window_.bulk("Apply recipe", [steps[i] for i in d.chosen()],
                              lambda s: changes.perform(s.target, s.kind, s.app, set(s.keys)), lambda s: s.title)

    def shot(self):
        name = datetime.now().strftime("phone-%Y%m%d-%H%M%S.png")
        target, _ = QFileDialog.getSaveFileName(self, "Save screenshot", name, "PNG (*.png)")
        if target and self.window_.ready():
            phone = self.window_.phone
            self.window_.quick("Taking screenshot…", "screenshot", lambda: actions.screenshot(phone, target))
