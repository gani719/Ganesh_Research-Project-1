"""
Hardware abstraction layer.

GUI and runner code talk ONLY to `DigitizerBase`. `MockDigitizer` simulates a shot
without hardware; `L4534ADigitizer` (vendor_digitizer.py) drives the real instrument
over VISA/SCPI. To support another instrument, subclass DigitizerBase.

Time convention (see core/timebase.py): sample index 0 is the first post-trigger
sample, so t = (i - pre_trigger_samples) / sample_rate (+ trigger latency).
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any, Callable, Dict, Optional

import numpy as np

from core.data_models import AcquisitionConfig, ChannelConfig, TriggerConfig

LogCallback = Callable[[str], None]
StatusCallback = Callable[[str], None]
ProgressCallback = Callable[[int, int], None]


# ---- exceptions ---------------------------------------------------------------

class DigitizerError(RuntimeError):
    """Base class for all digitizer problems."""


class NotConnectedError(DigitizerError):
    """The digitizer is not connected."""


class InstrumentCommandError(DigitizerError):
    """The instrument rejected a command (error queue not empty)."""


class TriggerTimeoutError(DigitizerError):
    """No trigger arrived within the timeout."""


class AcquisitionAbortedError(DigitizerError):
    """The operator aborted the acquisition."""


class DataIntegrityError(DigitizerError):
    """Received data is inconsistent (wrong length, wrong byte order, early completion)."""


# ---- state ---------------------------------------------------------------------

class State(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    IDLE = "IDLE"
    CONFIGURED = "CONFIGURED"
    ARMED_FILLING = "ARMED_FILLING"     # collecting pre-trigger samples; triggers are IGNORED
    WAIT_TRIGGER = "WAIT_TRIGGER"       # ready: a trigger now will be accepted
    ACQUIRING = "ACQUIRING"             # trigger seen, collecting post-trigger samples
    COMPLETE = "COMPLETE"
    ABORTED = "ABORTED"
    ERROR = "ERROR"


# Operator-facing text for each state (shared by every backend so the GUI behaves the same)
STATUS_TEXT = {
    State.ARMED_FILLING: "ARMED - FILLING PRE-TRIGGER BUFFER (triggers are accepted right after)",
    State.WAIT_TRIGGER: "ARMED - READY: WAITING FOR TRIGGER",
    State.ACQUIRING: "TRIGGERED - ACQUIRING",
    State.COMPLETE: "ACQUISITION COMPLETE",
}


class DigitizerBase(ABC):
    """Interface every digitizer backend implements."""

    model: str = "generic"

    def __init__(self, log_callback: Optional[LogCallback] = None):
        self.log_callback = log_callback
        self.identity: str = ""
        self.state: State = State.DISCONNECTED
        self.cfg: Optional[AcquisitionConfig] = None
        self.abort_event = threading.Event()
        self.channel_flags: Dict[int, Dict[str, Any]] = {}   # overload / clipping per channel
        self.preamble: Dict[str, Any] = {}                    # acquisition + record preamble
        self.trigger_latency_s: float = 0.0
        self.actual_pre_trigger_samples: int = 0
        self.actual_record_samples: int = 0

    # ---- logging -----------------------------------------------------------
    def _log(self, message: str) -> None:
        if self.log_callback:
            try:
                self.log_callback(message)
            except Exception:
                pass

    # ---- connection ---------------------------------------------------------
    @abstractmethod
    def connect(self) -> str:
        """Open the instrument; returns its identification string."""

    @abstractmethod
    def disconnect(self) -> None:
        """Close the instrument connection (never raises)."""

    @property
    def connected(self) -> bool:
        return self.state is not State.DISCONNECTED

    # ---- configuration building blocks ----------------------------------------
    @abstractmethod
    def set_sample_rate(self, sample_rate: int) -> None: ...

    @abstractmethod
    def set_record_length(self, record_samples: int) -> None: ...

    @abstractmethod
    def set_pre_trigger(self, pre_trigger_samples: int) -> None: ...

    @abstractmethod
    def set_trigger_mode(self, arm_source: str, trigger_source: str, arm_timer_s: float = 0.0) -> None: ...

    @abstractmethod
    def set_trigger_source(self, trigger: TriggerConfig) -> None:
        """Slope / channel-trigger details for the chosen trigger source."""

    @abstractmethod
    def set_trigger_level(self, channel: int, level_v: float, slope: str, hysteresis_pct: float) -> None: ...

    @abstractmethod
    def set_filter(self, channel: int, filter_name: str) -> None: ...

    @abstractmethod
    def set_channel_settings(self, channel: ChannelConfig) -> None: ...

    @abstractmethod
    def set_transfer_format(self, fmt: str) -> None: ...

    @abstractmethod
    def apply_configuration(self) -> None:
        """Commit settings that are sent as one block (e.g. the L4534A CONF:ACQ command)."""

    def configure(self, cfg: AcquisitionConfig) -> None:
        """Template method: push a complete AcquisitionConfig to the instrument."""
        if not self.connected:
            raise NotConnectedError("Digitizer is not connected.")
        self.cfg = cfg
        t, g = cfg.timing, cfg.trigger
        self._log("Configuring digitizer ...")
        self.set_sample_rate(t.sample_rate)
        self.set_record_length(t.record_samples)
        self.set_pre_trigger(t.pre_trigger_samples)
        for ch in cfg.channels:
            self.set_channel_settings(ch)
        self.set_trigger_mode(g.arm_source, g.trigger_source, g.arm_timer_s)
        self.set_trigger_source(g)
        if g.trigger_source in ("CHANnel", "OR"):
            self.set_trigger_level(g.trigger_channel, g.level_v, g.channel_slope, g.hysteresis_pct)
        self.set_transfer_format(cfg.transfer_format)
        self.apply_configuration()
        self.actual_record_samples = t.record_samples
        self.actual_pre_trigger_samples = t.pre_trigger_samples
        self.state = State.CONFIGURED

    # ---- acquisition ---------------------------------------------------------
    @abstractmethod
    def arm(self) -> None:
        """Start the acquisition (INIT). Returns immediately."""

    @abstractmethod
    def start(self) -> None:
        """Software trigger (and implicit arm). Safe to call from the GUI thread."""

    @abstractmethod
    def wait_acquisition_complete(self, timeout_s: float, status_callback: Optional[StatusCallback] = None) -> None:
        """Block until the record is complete. Raises TriggerTimeoutError /
        AcquisitionAbortedError / DataIntegrityError."""

    @abstractmethod
    def abort(self) -> None:
        """Abort now and return the instrument to idle. Safe to call from any thread."""

    # ---- data ------------------------------------------------------------------
    @abstractmethod
    def read_channel(self, channel_number: int) -> np.ndarray:
        """One channel as float32 volts (NaN where the input-protection relay had tripped)."""

    def read_all_channels(self, progress_callback: Optional[ProgressCallback] = None) -> Dict[int, np.ndarray]:
        """Read every enabled channel."""
        if self.cfg is None:
            raise DigitizerError("configure() must be called before reading data")
        chans = self.cfg.enabled_channels
        out: Dict[int, np.ndarray] = {}
        for i, n in enumerate(chans, 1):
            if self.abort_event.is_set():
                raise AcquisitionAbortedError("Data transfer aborted.")
            out[n] = self.read_channel(n)
            if progress_callback:
                progress_callback(i, len(chans))
        return out

    @abstractmethod
    def get_timebase(self) -> np.ndarray:
        """Time axis in seconds relative to the trigger event."""

    def get_status(self) -> State:
        return self.state

    def get_capabilities(self) -> Dict[str, Any]:
        return {"max_samples_per_record": 32_000_000}
