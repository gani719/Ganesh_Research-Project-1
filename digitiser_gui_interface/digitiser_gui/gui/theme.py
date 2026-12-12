"""Theme (light / dark stylesheet) and the status colour scheme.

Colour code (as requested for lab use):
  green  = ready            yellow = armed / waiting / transferring
  red    = acquiring / error / abort        blue = complete / saved
"""
from __future__ import annotations

GREEN = "#2e9e44"
YELLOW = "#e0a800"
RED = "#d13b3b"
BLUE = "#2f6fdb"
GREY = "#7a7f87"

CHANNEL_COLORS = ["#e6194b", "#3cb44b", "#4363d8", "#f58231"]   # CH1..CH4 (works on light and dark)

_BASE = """
QWidget { font-size: 10.5pt; }
QPushButton { padding: 6px 14px; border-radius: 4px; }
QPushButton:disabled { color: #8a8f96; }
QGroupBox { font-weight: bold; border: 1px solid %(border)s; border-radius: 6px; margin-top: 10px; padding-top: 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QPlainTextEdit, QTextBrowser { font-family: Consolas, 'DejaVu Sans Mono', monospace; }
QPushButton#primary { background: %(accent)s; color: white; font-weight: bold; padding: 9px 18px; }
QPushButton#primary:disabled { background: %(disabled)s; color: #d0d3d8; }
QPushButton#danger { background: %(red)s; color: white; font-weight: bold; padding: 9px 18px; }
QPushButton#danger:disabled { background: %(disabled)s; color: #d0d3d8; }
QPushButton#home { font-size: 14pt; padding: 18px 28px; font-weight: bold; }
"""

LIGHT = _BASE % dict(border="#c3c7cd", accent=BLUE, red=RED, disabled="#b9bec6") + """
QWidget { background: #f4f5f7; color: #1d2025; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextBrowser, QListWidget
 { background: #ffffff; border: 1px solid #c3c7cd; border-radius: 3px; padding: 2px 4px; }
QPushButton { background: #e4e7ec; border: 1px solid #c3c7cd; }
QPushButton:hover { background: #d8dce3; }
"""

DARK = _BASE % dict(border="#454b55", accent="#3b78e0", red="#c43c3c", disabled="#3a3f47") + """
QWidget { background: #1f2329; color: #e3e6ea; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextBrowser, QListWidget
 { background: #2a2f37; border: 1px solid #454b55; border-radius: 3px; padding: 2px 4px; color: #e3e6ea; }
QPushButton { background: #333943; border: 1px solid #454b55; }
QPushButton:hover { background: #3d4450; }
QComboBox QAbstractItemView { background: #2a2f37; color: #e3e6ea; selection-background-color: #3b78e0; }
QToolTip { background: #2a2f37; color: #e3e6ea; border: 1px solid #454b55; }
"""
