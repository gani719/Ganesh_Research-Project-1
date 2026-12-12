"""OPTION 3 - code snippets and standalone-script generation (hard-code mode)."""
from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import QRegularExpression, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
    QVBoxLayout, QWidget,
)

from core.data_models import AcquisitionConfig
from core.settings import PROJECT_ROOT
from core.snippets import Snippet, generate_script, get_snippets

log = logging.getLogger("daq")
GENERATED_DIR = PROJECT_ROOT / "scripts" / "generated"


class PythonHighlighter(QSyntaxHighlighter):
    """Minimal Python highlighter (keywords, strings, comments, numbers)."""

    def __init__(self, doc):
        super().__init__(doc)
        def fmt(color: str, bold: bool = False) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.Bold)
            return f
        kw = r"\b(?:import|from|as|def|return|if|else|elif|for|while|in|with|try|except|raise|class|not|and|or|is|None|True|False|break|continue|pass|lambda)\b"
        self.rules = [
            (QRegularExpression(kw), fmt("#1f6fd6", True)),
            (QRegularExpression(r"\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b"), fmt("#b5651d")),
            (QRegularExpression(r"\"[^\"\\]*(?:\\.[^\"\\]*)*\"|'[^'\\]*(?:\\.[^'\\]*)*'"), fmt("#2e8b57")),
            (QRegularExpression(r"#[^\n]*"), fmt("#7a7f87")),
        ]

    def highlightBlock(self, text: str) -> None:
        for rx, f in self.rules:
            it = rx.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), f)


class CodeSnippetsPanel(QWidget):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.snippets: List[Snippet] = []
        self.cfg = AcquisitionConfig()
        self.visa_address = "USB0::0x0957::0x1D18::MYXXXXXXXX::0::INSTR"
        self.script_text = ""
        self.script_path: Optional[Path] = None

        lay = QVBoxLayout(self)
        head = QLabel("<b>Hard-code mode</b> - every GUI step as plain Python. The numbers below come from the "
                      "current parameters (locked ones if you have locked them). The same SCPI commands run "
                      "inside this GUI.")
        head.setWordWrap(True)
        lay.addWidget(head)
        split = QSplitter(Qt.Horizontal)
        lay.addWidget(split, 1)
        self.listw = QListWidget()
        self.listw.setMaximumWidth(330)
        split.addWidget(self.listw)
        right = QWidget()
        rl = QVBoxLayout(right)
        self.title = QLabel("")
        self.title.setStyleSheet("font-size: 13pt; font-weight: bold;")
        self.expl = QLabel("")
        self.expl.setWordWrap(True)
        self.code = QPlainTextEdit()
        self.code.setReadOnly(True)
        self.code.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.code.setFont(QFont("Consolas", 10))
        PythonHighlighter(self.code.document())
        rl.addWidget(self.title)
        rl.addWidget(self.expl)
        rl.addWidget(self.code, 1)
        row = QHBoxLayout()
        self.copy_btn = QPushButton("Copy")
        self.gen_btn = QPushButton("Generate Standalone Acquisition Script")
        self.gen_btn.setObjectName("primary")
        self.open_btn = QPushButton("Open scripts folder")
        row.addWidget(self.copy_btn)
        row.addStretch(1)
        row.addWidget(self.open_btn)
        row.addWidget(self.gen_btn)
        rl.addLayout(row)
        split.addWidget(right)
        split.setStretchFactor(1, 1)

        self.listw.currentRowChanged.connect(self._show)
        self.copy_btn.clicked.connect(self._copy)
        self.gen_btn.clicked.connect(self.generate)
        self.open_btn.clicked.connect(lambda: (GENERATED_DIR.mkdir(parents=True, exist_ok=True),
                                               QDesktopServices.openUrl(QUrl.fromLocalFile(str(GENERATED_DIR)))))

    def refresh(self, cfg: AcquisitionConfig, visa_address: str = "") -> None:
        """Rebuild all snippets from the given parameters."""
        self.cfg = cfg
        if visa_address:
            self.visa_address = visa_address
        self.snippets = get_snippets(cfg, self.visa_address)
        row = max(0, self.listw.currentRow())
        self.listw.blockSignals(True)
        self.listw.clear()
        self.listw.addItems([s.title for s in self.snippets])
        if self.script_text:
            self.listw.addItem("* Generated standalone script")
        self.listw.blockSignals(False)
        self.listw.setCurrentRow(min(row, self.listw.count() - 1))
        self._show(self.listw.currentRow())

    def _show(self, row: int) -> None:
        if row < 0:
            return
        if row < len(self.snippets):
            s = self.snippets[row]
            self.title.setText(s.title)
            self.expl.setText(s.explanation)
            self.code.setPlainText(s.code)
        else:
            self.title.setText("Generated standalone script")
            where = str(self.script_path) if self.script_path else "(not saved)"
            self.expl.setText(f"Runs without the GUI:  python {self.script_path.name if self.script_path else 'script.py'}"
                              f"   (add --dry-run to print the SCPI sequence without hardware).  Saved to: {where}")
            self.code.setPlainText(self.script_text)
        self.copy_btn.setText("Copy script" if row >= len(self.snippets) else "Copy")

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.code.toPlainText())
        log.info("Code copied to clipboard (%d characters)", len(self.code.toPlainText()))

    def generate(self) -> None:
        exp = self.cfg.experiment
        stem = re.sub(r"[^A-Za-z0-9_]+", "_", exp.experiment_name).strip("_") or "shot"
        name = f"acquire_{stem}_shot{exp.shot_id:03d}_{datetime.now():%Y%m%d_%H%M%S}.py"
        self.script_text = generate_script(self.cfg, self.visa_address, name)
        try:
            GENERATED_DIR.mkdir(parents=True, exist_ok=True)
            self.script_path = GENERATED_DIR / name
            self.script_path.write_text(self.script_text, encoding="utf-8")
            log.info("Standalone script written: %s", self.script_path)
        except OSError as exc:
            self.script_path = None
            QMessageBox.warning(self, "Script not saved", f"Generated the script but could not write it:\n{exc}")
        self.refresh(self.cfg)
        self.listw.setCurrentRow(self.listw.count() - 1)
