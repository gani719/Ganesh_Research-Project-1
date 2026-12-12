"""Small JSON-backed store for user preferences (last folder, operator, VISA address, ...)."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("daq")


class UserSettings:
    """Key/value preferences saved to config/user_settings.json after every change."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else PROJECT_ROOT / "config" / "user_settings.json"
        self._data: Dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        try:
            self._data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._data = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        if self._data.get(key) == value:
            return
        self._data[key] = value
        self.save()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        except OSError as exc:          # read-only install etc.: never fatal
            log.warning("Could not save user settings: %s", exc)
