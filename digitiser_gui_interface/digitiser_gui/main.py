#!/usr/bin/env python3
"""L4534A Pulsed-Magnet DAQ - application entry point.

    python main.py            # normal start
    python main.py --demo     # force demo mode (simulated digitizer)
    python main.py --dark     # dark theme
"""
from __future__ import annotations

import argparse
import sys


def _check_dependencies() -> None:
    missing = []
    for module, package in (("PySide6", "PySide6"), ("pyqtgraph", "pyqtgraph"), ("numpy", "numpy")):
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    if missing:
        sys.exit("Missing required packages: " + ", ".join(missing) +
                 "\nInstall them with:  pip install -r requirements.txt")


def _install_excepthook() -> None:
    """Without a console (pythonw) uncaught errors would vanish: log them and show a dialog."""
    import traceback
    from pathlib import Path

    def hook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            folder = Path(__file__).resolve().parent / "logs"
            folder.mkdir(exist_ok=True)
            with (folder / "crash.log").open("a", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError:
            pass
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
            if QApplication.instance():
                QMessageBox.critical(None, "Unexpected error", text[-1500:] + "\n(also saved in logs/crash.log)")
        except Exception:
            pass
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook


def main() -> int:
    ap = argparse.ArgumentParser(description="L4534A Pulsed-Magnet DAQ")
    ap.add_argument("--demo", action="store_true", help="start in demo mode (simulated digitizer)")
    ap.add_argument("--dark", action="store_true", help="dark theme")
    ap.add_argument("--light", action="store_true", help="light theme")
    args = ap.parse_args()
    _check_dependencies()
    _install_excepthook()

    from PySide6.QtWidgets import QApplication
    from gui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("L4534A Pulsed-Magnet DAQ")
    dark = True if args.dark else (False if args.light else None)
    window = MainWindow(dark=dark, force_demo=args.demo)
    window.showMaximized()          # always fits the screen: no buttons hidden below the edge
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
