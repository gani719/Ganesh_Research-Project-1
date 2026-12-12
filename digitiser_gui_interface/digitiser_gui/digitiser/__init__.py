"""Digitizer backends. Use create_digitizer() to get one by name."""
from __future__ import annotations

from typing import Any, Callable, Optional

from .base import (AcquisitionAbortedError, DataIntegrityError, DigitizerBase, DigitizerError,
                   InstrumentCommandError, NotConnectedError, State, TriggerTimeoutError)
from .mock_digitizer import MockDigitizer

__all__ = [
    "DigitizerBase", "MockDigitizer", "State", "DigitizerError", "NotConnectedError",
    "InstrumentCommandError", "TriggerTimeoutError", "AcquisitionAbortedError",
    "DataIntegrityError", "create_digitizer",
]


def create_digitizer(kind: str, log_callback: Optional[Callable[[str], None]] = None, **kwargs: Any) -> DigitizerBase:
    """kind = "mock" (no hardware) or "l4534a" (real instrument; kwargs: visa_address, backend, chunk_size).

    The real driver is imported lazily so the GUI still starts - in demo mode - when pyvisa or a
    VISA library is missing.
    """
    kind = kind.lower()
    if kind == "mock":
        return MockDigitizer(log_callback=log_callback, **kwargs)
    if kind in ("l4534a", "vendor", "hardware"):
        try:
            from .vendor_digitizer import L4534ADigitizer
        except ImportError as exc:       # pyvisa not installed
            raise DigitizerError(f"Hardware driver unavailable ({exc}). Install pyvisa, or use demo mode.") from exc
        return L4534ADigitizer(log_callback=log_callback, **kwargs)
    raise ValueError(f"Unknown digitizer kind '{kind}'")
