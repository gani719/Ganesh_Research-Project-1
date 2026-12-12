"""OPTION 2 - Instructions and Concepts. The text lives in docs/*.md so the same files are the user guide."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import QTabWidget, QTextBrowser, QVBoxLayout, QWidget

from core.settings import PROJECT_ROOT

DOCS = PROJECT_ROOT / "docs"


def _browser(filename: str) -> QTextBrowser:
    b = QTextBrowser()
    b.setOpenExternalLinks(True)
    path = DOCS / filename
    try:
        b.setMarkdown(path.read_text(encoding="utf-8"))
    except OSError as exc:
        b.setPlainText(f"Could not read {path}: {exc}")
    return b


class InstructionsPanel(QWidget):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.addTab(_browser("instructions.md"), "How to use and concepts")
        tabs.addTab(_browser("user_guide.md"), "35 T shot procedure and troubleshooting")
        lay.addWidget(tabs)
