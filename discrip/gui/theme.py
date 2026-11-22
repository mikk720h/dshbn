"""Light / dark look for the window: "auto" follows Windows' own setting."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

_default_style: str | None = None


def windows_is_dark(app: QApplication) -> bool:
    try:
        return app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:            # older Qt: no colour-scheme information
        return False


def dark_palette() -> QPalette:
    p = QPalette()
    base, window, text, mid = QColor(30, 30, 30), QColor(43, 43, 43), QColor(225, 225, 225), QColor(70, 70, 70)
    for role, color in ((QPalette.Window, window), (QPalette.WindowText, text), (QPalette.Base, base),
                        (QPalette.AlternateBase, window), (QPalette.ToolTipBase, window),
                        (QPalette.ToolTipText, text), (QPalette.Text, text), (QPalette.Button, window),
                        (QPalette.ButtonText, text), (QPalette.BrightText, QColor(255, 90, 90)),
                        (QPalette.Link, QColor(110, 170, 255)), (QPalette.Highlight, QColor(42, 110, 200)),
                        (QPalette.HighlightedText, QColor(255, 255, 255)), (QPalette.Mid, mid),
                        (QPalette.PlaceholderText, QColor(140, 140, 140))):
        p.setColor(role, color)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(120, 120, 120))
    return p


def apply(app: QApplication | None, mode: str) -> bool:
    """mode: auto | light | dark. Returns True when the dark look is in use."""
    global _default_style
    if app is None:
        return False
    if _default_style is None:
        _default_style = app.style().name()
    dark = mode == "dark" or (mode == "auto" and windows_is_dark(app))
    if dark:
        app.setStyle("Fusion")
        app.setPalette(dark_palette())
    else:
        app.setStyle(_default_style)
        app.setPalette(app.style().standardPalette())
    app.setProperty("discrip_dark", dark)
    return dark
