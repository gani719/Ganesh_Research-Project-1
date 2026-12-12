"""Home dashboard: Start Acquisition / Instructions / Code Snippets / Exit."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from core.data_models import MODEL_NAME, SOFTWARE_NAME, SOFTWARE_VERSION


class HomePanel(QWidget):
    start_requested = Signal()
    instructions_requested = Signal()
    snippets_requested = Signal()
    exit_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(16)
        title = QLabel(f"<h1>{SOFTWARE_NAME}</h1>")
        title.setAlignment(Qt.AlignCenter)
        sub = QLabel(f"{MODEL_NAME} 4-channel 20 MSa/s digitizer  -  35 T pulsed-magnet transport measurements"
                     f"<br><small>version {SOFTWARE_VERSION}</small>")
        sub.setAlignment(Qt.AlignCenter)
        self.mode_label = QLabel("")
        self.mode_label.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addWidget(self.mode_label)
        lay.addSpacing(12)
        self.buttons = {}
        for key, text, sig, name in (
            ("start", "1   Start Acquisition", self.start_requested, "primary"),
            ("instr", "2   Instructions and Concepts", self.instructions_requested, "home"),
            ("code", "3   Code Snippets / Hard-Code Mode", self.snippets_requested, "home"),
            ("exit", "4   Exit", self.exit_requested, "home"),
        ):
            b = QPushButton(text)
            b.setObjectName("home" if name == "home" else "primary")
            b.setMinimumWidth(480)
            b.setMinimumHeight(64)
            b.clicked.connect(sig)
            lay.addWidget(b, 0, Qt.AlignCenter)
            self.buttons[key] = b

    def set_mode(self, demo: bool, address: str) -> None:
        if demo:
            self.mode_label.setText("<b style='color:#e0a800'>DEMO MODE</b> - simulated digitizer, no hardware is used")
        else:
            self.mode_label.setText(f"<b style='color:#2e9e44'>HARDWARE MODE</b> - {address or 'no VISA address set'}")
