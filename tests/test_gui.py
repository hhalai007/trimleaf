from datetime import datetime, timedelta

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog

from trimleaf.adb import Device, Phone, Result
from trimleaf.models import App, Snapshot
from trimleaf.ratings import Rating
from trimleaf.ui import window as w

NOW = datetime(2026, 12, 22, 12)
QAPP = QApplication.instance() or QApplication([])  # keep a reference: Qt dies without it


class NoAdb:
    def devices(self):
        return [Device("fake", "device", "Sample")]


def sample() -> Snapshot:
    def app(pkg, days, pct, mb, access=(), **kw):
        return App(pkg, uid=10200, days_unused=days, battery_pct=pct, battery_mah=pct * 50, size=mb * 2 ** 20,
                   access=set(access), first_install=NOW - timedelta(days=300), last_opened=NOW - timedelta(days=days),
                   installer=kw.pop("installer", "com.android.vending"), target_sdk=34, **kw)
    return Snapshot(now=NOW, android="15", model="Sample phone (test data)", battery_level="81", battery_temp="29",
                    storage_total=128 * 2 ** 30, storage_free=21 * 2 ** 30, history_start=NOW - timedelta(days=250),
                    capacity=5000, removed_system=["com.google.android.apps.tachyon"], apps=[
        app("com.whatsapp", 0, 4.2, 5200, ["notifications", "camera", "mic", "contacts"], background_mah=150),
        app("com.zhiliaoapp.musically", 1, 11.8, 2900, ["camera", "mic"], background_mah=60),
        app("com.oldgame.dragons", 143, 0, 1800),
        app("com.cheap.flashlight", 96, 1.4, 38, ["overlay", "sms", "bglocation", "location"], installer="",
            background_mah=65),
        app("com.scan.pdfmaker", 61, 0, 120, ["allfiles", "files"]),
        app("com.spotify.music", 4, 2.1, 910, background_mah=90),
        app("com.booster.cleaner", 40, 0.6, 85, ["accessibility", "usage", "install"], battery_exempt=True),
        app("com.google.android.youtube", 0, 6.3, 700, system=True),
        app("com.android.systemui", 0, 3, 90, system=True)])


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(w.ratings, "load", lambda: {
        "com.google.android.youtube": Rating("high risk", "Video <app>", ("com.whatsapp",))})
    x = w.Window(NoAdb())
    x.timer.stop()
    x.phone = Phone(None, "fake")
    x.show_snapshot(sample())
    yield x
    x.close()


def shown(x):
    return {a.package for a in x.proxy.shown()}


def pick(x, label):
    x.presets.setCurrentRow(next(i for i, p in enumerate(w.PRESETS) if p.label == label))


def test_filters_presets_and_counts(win):
    assert len(shown(win)) == 7 == win.proxy.rowCount()
    pick(win, "Cleanup candidates")
    assert shown(win) == {"com.cheap.flashlight", "com.scan.pdfmaker", "com.booster.cleaner"}
    assert win.presets.text(win.presets.currentRow()).endswith("  3")
    win.unused.setValue(90)
    assert shown(win) == {"com.cheap.flashlight"} and win.proxy.rowCount() == 1
    win.reset_filters()
    win.table.sortByColumn(w.BATTERY, Qt.SortOrder.DescendingOrder)
    assert win.proxy.index(0, w.PACKAGE).data() == "com.zhiliaoapp.musically"


def test_ticks_survive_filter_and_are_flagged(win):
    win.tick_all.click()
    pick(win, "Unused 90+ days")
    assert len(win.picked()) == 7 and "5 hidden" in win.selected.text()
    win.untick.click()
    assert not win.picked() and not any(b.isEnabled() for b in win.action_buttons)


def test_uninstall_confirms_and_skips_protected(win, monkeypatch):
    calls, dialogs = [], []
    monkeypatch.setattr(w.Window, "_on_apps", lambda s, kind, apps, *a, **k: calls.append([x.package for x in apps]))
    win.kind.setCurrentIndex(2)
    win.model.set_checked(["com.android.systemui", "com.google.android.youtube", "com.oldgame.dragons"], True)

    def answer(value):
        def run(d):
            dialogs.append(d)
            return value
        return run
    monkeypatch.setattr(w.ConfirmDialog, "exec", answer(QDialog.DialogCode.Rejected.value))
    win.uninstall()
    assert calls == []
    monkeypatch.setattr(w.ConfirmDialog, "exec", answer(QDialog.DialogCode.Accepted.value))
    win.uninstall()
    assert calls == [["com.oldgame.dragons", "com.google.android.youtube"]] or \
        sorted(calls[0]) == ["com.google.android.youtube", "com.oldgame.dragons"]
    from PyQt6.QtWidgets import QPushButton
    go = next(b for b in dialogs[-1].findChildren(QPushButton) if "Uninstall" in b.text())
    assert not go.isEnabled()  # a system app is included, so the box must be ticked first


def test_background_work_reports_back(win):
    import time
    got = []
    win.bulk("Test", [1, 2], lambda i: Result(True, "Done"), str, rescan=False, finished=got.extend)
    assert win.busy
    end = time.time() + 5
    while win.busy and time.time() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert [n for n, _ in got] == ["1", "2"] and not win.busy


def test_other_tabs(win):
    from trimleaf.actions import PhoneFile
    _, _, storage, restore, _ = win.tools
    assert restore.list.count() == 1
    storage.fill([PhoneFile("/storage/emulated/0/a.mp4", 5), PhoneFile("/storage/emulated/0/b.mp4", 900)], False)
    assert storage.table.item(0, 0).text().endswith("b.mp4")


def test_ratings_reach_list_preset_and_warnings(win, monkeypatch):
    yt = next(a for a in win.model.apps if a.package.endswith("youtube"))
    assert yt.removal == "High risk"
    warnings = " ".join(win._removal_warnings([yt]))
    assert "High risk" in warnings and "needed by WhatsApp" in warnings
    monkeypatch.setattr(w.ratings, "download", lambda: {yt.package: Rating("safe")})
    win.get_ratings()
    import time
    end = time.time() + 5
    while win.busy and time.time() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert yt.removal == "Safe"
    pick(win, "System: safe to remove")
    assert shown(win) == {yt.package} and win.kind.currentData() == "system"
    pick(win, "All apps")
    assert len(shown(win)) == 7 and win.kind.currentData() == "user"


def test_changes_history_and_jump(win, tmp_path):
    from trimleaf.changes import describe
    from trimleaf.memory import Effect, PhoneMemory
    mem = PhoneMemory("x")
    first, later = sample(), sample()
    mem.remember(first, NOW - timedelta(days=2))
    app = next(a for a in later.apps if a.package == "com.spotify.music")
    app.access.add("overlay")
    mem.remember(later, NOW)
    mem.add_change("limit", app, {"limited": False, "exempt": False})
    mem.add_change("clear_data", app, {})
    limit = next(c for c in mem.changes() if c.kind == "limit")
    win.show_snapshot(later, mem, {limit.id: Effect(10, 4, 9, 9, .2, .2, True)})
    changed, history = win.tools[:2]
    assert changed.table.rowCount() == 1 and "Draws over" in changed.table.item(0, 2).text()
    changed.table.selectRow(0)
    changed.jump()
    assert win.page == "apps" and win.current().package == "com.spotify.music"
    assert history.table.rowCount() == 2
    texts = {history.table.item(r, 2).text(): history.table.item(r, 3).text() for r in range(2)}
    assert texts[describe(limit)] == "Helped: 60% less drain"
    history.table.selectAll()
    assert [c.kind for c in history.selected()] == ["limit"]  # cleared data cannot come back


def test_unused_access_is_taken_per_app(win, monkeypatch):
    calls = []
    apps = {a.package: a for a in win.model.apps}
    apps["com.cheap.flashlight"].idle_access = {"sms"}
    apps["com.booster.cleaner"].idle_access = {"usage"}
    monkeypatch.setattr(w.Window, "_on_apps", lambda s, kind, picked, keys, **k:
                        calls.append((kind, {a.package: keys(a) for a in picked})))
    monkeypatch.setattr(w.ConfirmDialog, "exec", lambda d: 1)
    win.model.set_checked(list(apps), True)
    win.revoke_idle()
    assert calls == [("revoke", {"com.cheap.flashlight": {"sms"}, "com.booster.cleaner": {"usage"}})]


def test_window_fits_any_screen(win, monkeypatch):
    from types import SimpleNamespace

    from PyQt6.QtCore import QRect
    for area in (QRect(0, 0, 1536, 816), QRect(3840, 0, 1280, 672)):
        monkeypatch.setattr(win, "screen", lambda a=area: SimpleNamespace(availableGeometry=lambda: a), raising=False)
        win.setGeometry(area.x() + 200, area.y() + 100, 1700, 1000)
        win.fit()
        assert area.contains(win.frameGeometry())


def test_names_stay_readable_when_narrow(win):
    win.go("apps")
    win.show()
    for width in (1000, 1264, 1600):
        for kind in (0, 1):
            win.resize(width, 640)
            win.kind.setCurrentIndex(kind)
            QApplication.processEvents()
            assert win.table.columnWidth(w.APP) >= 170, (width, kind)
    assert not win.table.isColumnHidden(w.ALERTS)


def test_documents_page(win, monkeypatch):
    from trimleaf.media import Item
    from trimleaf.ui import documents as d
    page, base = win.documents, "/storage/emulated/0/Download/"

    def doc(n, name, size, days=1):
        return Item(-n, False, base + name, size, (datetime.now() - timedelta(days=days)).timestamp())
    a, b, c, e = doc(1, "Plan.pdf", 50, 3), doc(2, "Plan (1).pdf", 50, 2), doc(3, "Big.zip", 2 ** 24), doc(4, "Old.docx", 9, 800)
    page.items, page.same = [a, b, c, e], [[a, b]]
    page.refresh()
    assert page.table.rowCount() == 4
    page.choose("large")
    assert page.shown == [c]
    page.choose("old")
    assert page.shown == [e]
    page.choose("versions")
    assert page.groups == [[b, a]]
    page.choose("same")
    page.tick_spares()
    assert page.ticks == {b}
    calls = []
    monkeypatch.setattr(d, "delete_files", lambda w, items, finished, keep: calls.append((items, keep)) or finished(items))
    page.remove()
    assert calls == [([b], {b: a})] and page.items == [a, c, e] and page.same == [] and not page.ticks
    page.choose("all")
    page.search.setText("plan")
    page.refresh()
    assert page.shown == [a]


def test_disclaimer_is_asked_once(monkeypatch):
    from trimleaf.ui import welcome
    answers = [0, 1]
    monkeypatch.setattr(welcome.DisclaimerDialog, "exec", lambda d: answers.pop(0))
    assert not welcome.accepted()
    assert welcome.accepted() and welcome.accepted() and answers == []
    d = welcome.DisclaimerDialog()
    assert not d.go.isEnabled()
    d.tick.setChecked(True)
    assert d.go.isEnabled()


def test_pdf_preview(win, tmp_path):
    from PyQt6.QtGui import QPdfWriter
    writer = QPdfWriter(str(tmp_path / "a.pdf"))
    from PyQt6.QtGui import QPainter
    p = QPainter(writer)
    p.drawText(100, 100, "page one")
    writer.newPage()
    p.end()
    page = win.documents
    page._show_pdf((tmp_path / "a.pdf").read_bytes(), "PDF, 1 KB\nDownload/a.pdf")
    assert "2 pages" in page.facts.text() and page.stack.currentWidget() is page.pdf_view
    page._show_pdf(b"junk", "x")
    assert "damaged" in page.facts.text()


def test_taskbar_identity_never_gets_in_the_way(win):
    from trimleaf.ui import taskbar
    # Tests have no real windows to claim; the program must start all the same.
    assert taskbar.claim_window(int(win.winId())) is False and taskbar.claim_window(0) is False


def test_enter_connects_and_does_not_close(monkeypatch):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QDialogButtonBox

    from trimleaf.ui.dialogs import ConnectDialog

    class NoAdb:
        def discover(self):
            return []
    d, asked, closed = ConnectDialog(NoAdb(), None), [], []
    monkeypatch.setattr(d, "_connect", lambda: asked.append("connect"))
    monkeypatch.setattr(d, "_pair", lambda: asked.append("pair"))
    d.finished.connect(closed.append)
    d.show()
    d.activateWindow()
    QApplication.processEvents()

    def enter(field, text, key=Qt.Key.Key_Return):
        field.setFocus()
        field.setText(text)
        QTest.keyClick(field, key)
    enter(d.address, "")
    assert asked == [] and d.isVisible()
    enter(d.address, "192.168.1.20:41234")
    enter(d.address, "192.168.1.20:41234", Qt.Key.Key_Enter)
    assert asked == ["connect", "connect"] and d.isVisible()
    enter(d.pair_address, "192.168.1.20:37123")
    assert len(asked) == 2 and d.focusWidget() is d.code  # the code is still missing
    enter(d.code, "123456")
    assert asked[2:] == ["pair"] and d.isVisible()
    d.working = True
    enter(d.address, "192.168.1.20:41234")  # not twice at once
    assert len(asked) == 3 and not closed
    close = d.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
    close.setFocus()
    QTest.keyClick(close, Qt.Key.Key_Return)
    assert closed == [0]
