"""Logging: a daily log file in logs/ plus an optional callback handler for the GUI log panel."""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .settings import PROJECT_ROOT

LOGGER_NAME = "daq"
FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class CallbackHandler(logging.Handler):
    """Calls `callback(level_name, formatted_message)` for every record (thread-safe if the
    callback is, e.g. a Qt signal emit)."""

    def __init__(self, callback: Callable[[str, str], None]):
        super().__init__(level=logging.DEBUG)
        self.callback = callback
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.callback(record.levelname, self.format(record))
        except Exception:               # a logging failure must never break an acquisition
            self.handleError(record)


def setup_logging(log_dir: Optional[Path] = None, level: int = logging.INFO) -> logging.Logger:
    """Idempotent: configures the 'daq' logger with a file handler in `log_dir`."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    if any(getattr(h, "_daq_file", False) for h in logger.handlers):
        return logger
    directory = Path(log_dir) if log_dir else PROJECT_ROOT / "logs"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(directory / f"daq_{datetime.now():%Y%m%d}.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter(FORMAT, DATE_FORMAT))
        fh.setLevel(level)
        fh._daq_file = True  # type: ignore[attr-defined]
        logger.addHandler(fh)
    except OSError as exc:
        logger.addHandler(logging.StreamHandler())
        logger.warning("File logging disabled: %s", exc)
    return logger
