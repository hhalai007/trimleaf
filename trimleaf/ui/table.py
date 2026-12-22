"""The app list: model, filtering and sorting."""
from __future__ import annotations

from PyQt6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPoint, QRect, QRectF, QSize, QSortFilterProxyModel,
                          Qt, pyqtSignal)
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QStyle, QStyledItemDelegate, QTableView

from ..access import BY_KEY
from ..models import PRESETS, App, Criteria, Preset, matches
from . import theme
from .common import human_date, human_size
from .widgets import paint_avatar, paint_bar

COLUMNS = ["App", "Last opened", "Battery", "Size", "Alerts/day", "Critical access", "Removal", "Status", "Installed", "Package"]
APP, OPENED, BATTERY, SIZE, ALERTS, ACCESS, REMOVAL, STATUS, INSTALLED, PACKAGE = range(10)
REMOVAL_ORDER = ["", "Safe", "Some risk", "High risk", "Unrated", "Keep"]
SORT = Qt.ItemDataRole.UserRole
Role = Qt.ItemDataRole


def opened_text(a: App) -> str:
    if a.days_unused is None:
        return "unknown"
    if a.never_opened:
        return f"no record in {a.days_unused}+ days" if a.days_unused else "no record yet"
    return {0: "today", 1: "yesterday"}.get(a.days_unused, f"{a.days_unused} days ago")


def battery_text(a: App) -> str:
    if a.battery_mah is None:
        return "unknown"
    if a.battery_mah < 0.05:
        return "–"
    return f"{a.battery_pct:.1f}%" if a.battery_pct is not None else f"{a.battery_mah:.1f} mAh"


class AppModel(QAbstractTableModel):
    checked_changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.apps: list[App] = []
        self.checked: set[str] = set()

    def set_apps(self, apps: list[App], keep_checked: bool):
        self.beginResetModel()
        self.apps = apps
        self.checked = self.checked & {a.package for a in apps} if keep_checked else set()
        self.endResetModel()
        self.checked_changed.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.apps)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Role.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Role.DisplayRole:
            return COLUMNS[section]
        if orientation == Qt.Orientation.Horizontal and role == Role.TextAlignmentRole and section in (SIZE, ALERTS):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None

    def flags(self, index):
        f = super().flags(index)
        if index.isValid() and index.column() == APP:
            f |= Qt.ItemFlag.ItemIsUserCheckable
        return f

    def data(self, index, role=Role.DisplayRole):
        if not index.isValid():
            return None
        a, c = self.apps[index.row()], index.column()
        if role == Role.CheckStateRole and c == APP:
            return Qt.CheckState.Checked if a.package in self.checked else Qt.CheckState.Unchecked
        if role == Role.DisplayRole:
            return (a.name, opened_text(a), battery_text(a), human_size(a.size),
                    "unknown" if a.interruptions is None else str(a.interruptions or "–"),
                    ", ".join(BY_KEY[k].label for k in a.critical), a.removal, a.status,
                    human_date(a.first_install), a.package)[c]
        if role == SORT:
            return (a.name.lower(), -1 if a.days_unused is None else a.days_unused,
                    -1.0 if a.battery_mah is None else a.battery_mah, -1 if a.size is None else a.size,
                    -1 if a.interruptions is None else a.interruptions,
                    len(a.critical), REMOVAL_ORDER.index(a.removal), a.status, a.first_install.timestamp() if a.first_install else 0.0,
                    a.package)[c]
        if role == Role.ForegroundRole:
            if c == ALERTS and (a.interruptions or 0) >= 10 or c == OPENED and (a.days_unused or 0) >= 30:
                return theme.color("warn")
        if role == Role.TextAlignmentRole and c in (BATTERY, SIZE, ALERTS):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Role.ToolTipRole:
            if c == APP and a.protected:
                return f"Protected: {a.protected}"
            if c == REMOVAL and a.system:
                return a.protected and f"Protected: {a.protected}" or a.about[:600] or "No rating for this app"
            if c == ALERTS:
                return "Notifications that made a sound, vibrated or popped up in the last 24 hours"
            if c == ACCESS and a.critical:
                return "\n".join(f"{BY_KEY[k].label}: {BY_KEY[k].why}" for k in a.critical)
            if c == BATTERY and a.shared_uid > 1 and (a.battery_mah or 0) >= 0.05:
                return f"Android counts this together for {a.shared_uid} apps that share an identity"
            return self.data(index)
        return None

    def setData(self, index, value, role=Role.EditRole):
        if role != Role.CheckStateRole or index.column() != APP:
            return False
        self.set_checked([self.apps[index.row()].package], Qt.CheckState(value) == Qt.CheckState.Checked)
        return True

    def set_checked(self, packages, on: bool):
        (self.checked.update if on else self.checked.difference_update)(packages)
        if self.apps:
            self.dataChanged.emit(self.index(0, APP), self.index(len(self.apps) - 1, APP), [Role.CheckStateRole])
        self.checked_changed.emit()


class AppFilter(QSortFilterProxyModel):
    def __init__(self, model: AppModel):
        super().__init__()
        self.criteria, self.preset = Criteria(), PRESETS[0]
        self.setSourceModel(model)
        self.setSortRole(SORT)

    def apply(self, criteria: Criteria, preset: Preset):
        self.criteria, self.preset = criteria, preset
        self.invalidate()

    def accepts(self, app: App) -> bool:
        return matches(app, self.criteria) and self.preset.test(app)

    def filterAcceptsRow(self, row, parent):
        return self.accepts(self.sourceModel().apps[row])

    def shown(self) -> list[App]:
        return [a for a in self.sourceModel().apps if self.accepts(a)]


class AppTable(QTableView):
    """Keeps app names readable: on a narrow window, other columns shrink or hide first."""
    NAME = 230

    def fit_columns(self):
        wide = {OPENED: 118, BATTERY: 82, SIZE: 78, ALERTS: 88, ACCESS: 205, REMOVAL: 96}
        if self.isColumnHidden(REMOVAL):
            del wide[REMOVAL]
        room = self.viewport().width() - self.NAME - sum(wide.values())
        if room < 0:
            wide[ACCESS] = 150
            room += 55
        for col in (ALERTS, SIZE):
            hide = room < 0
            self.setColumnHidden(col, hide)
            room += wide[col] if hide else 0
        for col, width in wide.items():
            self.horizontalHeader().resizeSection(col, width)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit_columns()


# --- drawing --------------------------------------------------------------------

class RowDelegate(QStyledItemDelegate):
    """Draws whole rows in one style: avatar and name, thin battery bars, access chips."""
    HEIGHT = 54

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.scale = 1.0  # the largest battery share, so bars are comparable

    def sizeHint(self, option, index):
        return QSize(100, self.HEIGHT)

    @staticmethod
    def _box(rect: QRect) -> QRect:
        return QRect(rect.x() + 14, rect.center().y() - 8, 17, 17)

    def paint(self, p, option, index):
        app = index.model().mapToSource(index)
        app = index.model().sourceModel().apps[app.row()]
        col, r = index.column(), option.rect
        p.save()
        p.setClipRect(r)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        p.fillRect(r, theme.color("soft" if selected else "surface"))
        p.setPen(theme.color("line"))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        if col == APP:
            self._app(p, r, app, index)
        elif col == ACCESS:
            self._chips(p, r, [(BY_KEY[k].label, "bad" if len(app.critical) >= 3 else "warn") for k in app.critical])
        elif col == REMOVAL and app.removal:
            tone = {"Safe": "good", "Some risk": "warn", "High risk": "bad", "Keep": "bad"}.get(app.removal, "")
            self._chips(p, r, [(app.removal, tone)])
        else:
            text = index.data()
            brush = index.data(Role.ForegroundRole)
            muted = text in ("unknown", "–", "") or col in (INSTALLED, STATUS)
            p.setPen(brush or theme.color("ink2" if muted else "ink"))
            inner = r.adjusted(10, 0, -10, 0)
            align = Qt.AlignmentFlag.AlignVCenter | (
                Qt.AlignmentFlag.AlignRight if col in (SIZE, ALERTS) else Qt.AlignmentFlag.AlignLeft)
            if col == BATTERY and app.battery_pct and text != "–":
                inner.adjust(0, -7, 0, -7)
                paint_bar(p, QRectF(r.x() + 10, r.center().y() + 9, r.width() - 20, 4),
                          app.battery_pct / self.scale)
            p.drawText(inner, align, p.fontMetrics().elidedText(str(text), Qt.TextElideMode.ElideRight, inner.width()))
        p.restore()

    def _app(self, p, r, app, index):
        box = self._box(r)
        on = Qt.CheckState(index.data(Role.CheckStateRole)) == Qt.CheckState.Checked
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(theme.color("accent" if on else "field"), 1.2))
        p.setBrush(theme.color("accent" if on else "surface"))
        p.drawRoundedRect(box, 4, 4)
        if on:
            p.setPen(QPen(QColor("#ffffff"), 1.8, cap=Qt.PenCapStyle.RoundCap))
            p.drawPolyline([box.topLeft() + QPoint(*xy) for xy in ((4, 9), (7, 12), (13, 5))])
        face = QRect(box.right() + 13, r.center().y() - 16, 34, 34)
        paint_avatar(p, face, app.name, app.package)
        x, w = face.right() + 12, r.right() - face.right() - 20
        font = QFont(p.font())
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(theme.color("ink" if app.enabled else "ink2"))
        fm = p.fontMetrics()
        p.drawText(x, r.center().y() - 3, fm.elidedText(app.name, Qt.TextElideMode.ElideRight, w))
        font.setWeight(QFont.Weight.Normal)
        font.setPointSizeF(font.pointSizeF() - 1)
        p.setFont(font)
        p.setPen(theme.color("ink2"))
        p.drawText(x, r.center().y() + 15, p.fontMetrics().elidedText(app.package, Qt.TextElideMode.ElideMiddle, w))

    @staticmethod
    def _chips(p, r, chips):
        font = QFont(p.font())
        font.setPointSizeF(font.pointSizeF() - .75)
        p.setFont(font)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fm, x, limit = p.fontMetrics(), r.x() + 8, r.right() - 6
        for i, (text, tone) in enumerate(chips):
            left = len(chips) - i
            reserve = fm.horizontalAdvance(f"+{left - 1}") + 12 if left > 1 else 0
            w = fm.horizontalAdvance(text) + 16
            if x + w + reserve > limit:
                if i == 0 and limit - x - reserve > 50:  # always name at least one
                    w = limit - x - reserve
                    text = fm.elidedText(text, Qt.TextElideMode.ElideRight, w - 14)
                    left -= 1
                else:
                    p.setPen(theme.color("ink2"))
                    p.drawText(QRect(x + 2, r.y(), 50, r.height()), Qt.AlignmentFlag.AlignVCenter, f"+{left}")
                    return
            box = QRect(x, r.center().y() - 11, w, 23)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.color(f"{tone}_soft" if tone else "track"))
            p.drawRoundedRect(box, 11, 11)
            p.setPen(theme.color(tone or "ink2"))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
            x += w + 5

    def editorEvent(self, event, model, option, index):
        if index.column() != APP:
            return False
        click = event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton \
            and event.position().x() < self._box(option.rect).right() + 9
        space = event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Space
        if not (click or space):
            return False
        on = Qt.CheckState(index.data(Role.CheckStateRole)) == Qt.CheckState.Checked
        return model.setData(index, Qt.CheckState.Unchecked if on else Qt.CheckState.Checked, Role.CheckStateRole)
