"""Colours, fonts and the style sheet, for light and dark."""
from __future__ import annotations

import json

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPalette, QPen, QPixmap

from ..adb import HOME

FOLDER = HOME / "data" / "ui"
LIGHT = dict(page="#f4f5f7", surface="#ffffff", raised="#f7f8fa", hover="#f0f2f5", ink="#191919", ink2="#666666",
             line="#e4e6ea", field="#c9cdd3", accent="#0b7a5e", accent_hover="#08644d", soft="#e1f2ec", track="#e9ecf0",
             good="#006c10", good_soft="#e3f5e5", warn="#8a5a00", warn_soft="#fdf1d6", bad="#c22f30",
             bad_soft="#fce9e9", mark="#138a6b")
DARK = dict(page="#0f1012", surface="#191919", raised="#202123", hover="#26282b", ink="#efefef", ink2="#9c9c9c",
            line="#2c2e31", field="#474b50", accent="#0c7f61", accent_hover="#109a77", soft="#12352b", track="#2b2d30",
            good="#53c556", good_soft="#16301a", warn="#f0b93a", warn_soft="#362a10", bad="#f08484",
            bad_soft="#3c1e1f", mark="#2bb58c")
T = dict(LIGHT)


def color(name: str) -> QColor:
    return QColor(T[name])


def load_settings() -> dict:
    try:
        data = json.loads((FOLDER / "settings.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**values) -> None:
    try:
        FOLDER.mkdir(parents=True, exist_ok=True)
        (FOLDER / "settings.json").write_text(json.dumps({**load_settings(), **values}))
    except OSError:
        pass  # only preferences


def load_mode() -> str:
    mode = load_settings().get("theme")
    return mode if mode in ("light", "dark") else ""


def is_dark() -> bool:
    return T["page"] == DARK["page"]


def _glyphs(name: str) -> dict[str, str]:
    """Qt style sheets need image files for arrows and ticks."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    out = {}
    for shape, points, ink in (("down", ((3, 6), (8, 11), (13, 6)), T["ink2"]),
                               ("tick", ((3, 8), (7, 12), (13, 4)), "#ffffff")):
        pix = QPixmap(32, 32)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(ink), 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline([QPointF(2 * x, 2 * y) for x, y in points])
        p.end()
        path = FOLDER / f"{shape}-{name}.png"
        pix.save(str(path))
        out[shape] = path.as_posix()
    return out


def apply(app, mode: str = "") -> None:
    """mode: light, dark, or empty to follow the system."""
    hints = QGuiApplication.styleHints()
    if hasattr(hints, "setColorScheme"):  # also turns the window's title bar dark
        hints.setColorScheme({"light": Qt.ColorScheme.Light, "dark": Qt.ColorScheme.Dark}.get(
            mode, Qt.ColorScheme.Unknown))
    dark = mode == "dark" or not mode and hints.colorScheme() == Qt.ColorScheme.Dark
    T.clear()
    T.update(DARK if dark else LIGHT)
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue", "Arial"])
    font.setPointSizeF(9.75)
    app.setFont(font)
    pal, R = QPalette(), QPalette.ColorRole
    for role, name in ((R.Window, "page"), (R.Base, "surface"), (R.AlternateBase, "surface"), (R.Button, "surface"),
                       (R.WindowText, "ink"), (R.Text, "ink"), (R.ButtonText, "ink"), (R.ToolTipBase, "raised"),
                       (R.ToolTipText, "ink"), (R.PlaceholderText, "ink2"), (R.Highlight, "accent"),
                       (R.Link, "mark")):
        pal.setColor(role, color(name))
    pal.setColor(R.HighlightedText, QColor("#ffffff"))
    app.setPalette(pal)
    app.setStyleSheet(_qss({**T, **_glyphs("dark" if dark else "light")}))


def _qss(t: dict) -> str:
    return """
* { outline: none; }
QMainWindow, QDialog, QMessageBox { background: %(page)s; }
QLabel { background: transparent; }
QToolTip { background: %(raised)s; color: %(ink)s; border: 1px solid %(line)s; padding: 6px 8px; }
QFrame#sidebar { background: %(surface)s; border: none; border-right: 1px solid %(line)s; }
QFrame#card, QFrame#actionbar { background: %(surface)s; border: 1px solid %(line)s; border-radius: 12px; }
QFrame#inset { background: %(raised)s; border: none; border-radius: 9px; }
QFrame#notice { background: %(warn_soft)s; border: none; border-radius: 9px; }
QFrame#notice QLabel { color: %(warn)s; }
QLabel#brand { font-size: 16px; font-weight: 600; }
QLabel#h1 { font-size: 23px; font-weight: 600; }
QLabel#h2 { font-size: 15px; font-weight: 600; }
QLabel#h3 { font-weight: 600; }
QLabel#value { font-size: 25px; font-weight: 600; }
QLabel#muted { color: %(ink2)s; }
QPushButton { background: %(surface)s; color: %(ink)s; border: 1px solid %(field)s; border-radius: 7px;
  padding: 7px 14px; }
QPushButton:hover { background: %(hover)s; }
QPushButton:pressed { background: %(line)s; }
QPushButton:focus { border-color: %(mark)s; }
QPushButton:disabled { color: %(ink2)s; border-color: %(line)s; background: transparent; }
QPushButton#primary { background: %(accent)s; color: white; border-color: %(accent)s; font-weight: 600; }
QPushButton#primary:hover { background: %(accent_hover)s; border-color: %(accent_hover)s; }
QPushButton#primary:disabled { background: %(track)s; color: %(ink2)s; border-color: %(track)s; }
QPushButton#danger { color: %(bad)s; border-color: %(bad)s; }
QPushButton#danger:hover { background: %(bad_soft)s; }
QPushButton#danger:disabled { color: %(ink2)s; border-color: %(line)s; }
QPushButton#link { border: none; background: transparent; color: %(mark)s; padding: 5px 8px; }
QPushButton#link:hover { background: %(soft)s; }
QPushButton#nav { border: none; background: transparent; text-align: left; padding: 7px 12px; border-radius: 8px; }
QPushButton#nav:hover { background: %(hover)s; }
QPushButton#nav:checked { background: %(soft)s; font-weight: 600; }
QPushButton#nav:focus { border: 1px solid %(mark)s; padding: 6px 11px; }
QPushButton#chip { border: 1px solid %(line)s; border-radius: 14px; padding: 5px 12px; background: %(surface)s; }
QPushButton#chip:hover { background: %(hover)s; }
QPushButton#chip:checked { background: %(accent)s; border-color: %(accent)s; color: white; }
QPushButton::menu-indicator { image: url("%(down)s"); width: 11px; height: 11px; subcontrol-position: right center;
  right: 9px; }
QPushButton#menu { padding-right: 28px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { background: %(surface)s; color: %(ink)s; border: 1px solid %(field)s;
  border-radius: 7px; padding: 6px 10px; min-height: 19px; selection-background-color: %(accent)s; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: %(mark)s; }
QComboBox { padding-right: 26px; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: url("%(down)s"); width: 12px; height: 12px; }
QComboBox QAbstractItemView { background: %(surface)s; border: 1px solid %(line)s; padding: 4px;
  selection-background-color: %(soft)s; selection-color: %(ink)s; }
QMenu { background: %(surface)s; border: 1px solid %(line)s; padding: 5px; }
QMenu::item { padding: 7px 22px 7px 12px; border-radius: 5px; }
QMenu::item:selected { background: %(soft)s; color: %(ink)s; }
QMenu::separator { height: 1px; background: %(line)s; margin: 5px 6px; }
QCheckBox { spacing: 8px; background: transparent; }
QCheckBox::indicator, QListWidget::indicator, QTableWidget::indicator { width: 16px; height: 16px; border: 1px solid %(field)s;
  border-radius: 4px; background: %(surface)s; }
QCheckBox::indicator:checked, QListWidget::indicator:checked, QTableWidget::indicator:checked { background: %(accent)s; border-color: %(accent)s;
  image: url("%(tick)s"); }
QTableView, QTableWidget, QListWidget, QTextBrowser, QPlainTextEdit { background: %(surface)s; color: %(ink)s;
  border: 1px solid %(line)s; border-radius: 10px; selection-background-color: %(soft)s; selection-color: %(ink)s; }
QTableView#flush, QListWidget#flush, QTextBrowser#flush { border: none; border-radius: 0; }
QTableWidget::item { padding: 8px 10px; border-bottom: 1px solid %(line)s; }
QTableWidget::item:selected, QListWidget::item:selected { background: %(soft)s; color: %(ink)s; }
QListWidget::item { padding: 7px 9px; border-radius: 6px; }
QListWidget::item:hover { background: %(hover)s; }
QHeaderView { background: transparent; }
QHeaderView::section { background: %(surface)s; color: %(ink2)s; border: none; border-bottom: 1px solid %(line)s;
  padding: 9px 10px; font-weight: 600; text-align: left; }
QHeaderView::up-arrow, QHeaderView::down-arrow { width: 0; height: 0; }
QTableCornerButton::section { background: %(surface)s; border: none; }
QScrollArea, QScrollArea > QWidget > QWidget#scrollbody { background: transparent; border: none; }
QScrollBar:vertical { background: transparent; width: 11px; margin: 2px; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 2px; }
QScrollBar::handle { background: %(field)s; border-radius: 3px; min-height: 32px; min-width: 32px; }
QScrollBar::handle:hover { background: %(ink2)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSplitter::handle { background: transparent; }
QGroupBox { background: %(surface)s; border: 1px solid %(line)s; border-radius: 12px; margin-top: 0;
  padding: 38px 10px 10px 10px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: padding; subcontrol-position: top left; left: 18px; top: 14px; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: transparent; color: %(ink2)s; padding: 8px 4px; margin-right: 20px;
  border: none; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { color: %(ink)s; border-bottom-color: %(mark)s; font-weight: 600; }
QStatusBar { background: %(surface)s; border-top: 1px solid %(line)s; color: %(ink2)s; }
QStatusBar::item { border: none; }
QSlider::groove:horizontal { height: 4px; background: %(track)s; border-radius: 2px; }
QSlider::sub-page:horizontal { background: %(mark)s; border-radius: 2px; }
QSlider::handle:horizontal { background: %(mark)s; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }
QProgressBar { background: %(track)s; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: %(mark)s; border-radius: 3px; }
""" % t
