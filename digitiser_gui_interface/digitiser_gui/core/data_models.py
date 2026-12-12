"""
Data models for the L4534A pulsed-magnet DAQ.

Every limit/enumeration here is taken from the Agilent L4532A/34A User's Guide
(ch. 6 "Configuring the Digitizer"):
  * sample rates ..... 1 kSa/s ... 20 MSa/s (14 discrete values)
  * ranges ........... +-0.25 ... +-256 V (11 values)
  * coupling ......... AC | DC           * filters ... LP_200_KHZ | LP_2_MHZ | LP_20_MHZ
  * record size ...... multiple of 4, min 8, max set by memory (32 MSa/ch std, 128 MSa deep)
  * pre-trigger ...... multiple of 4, max = record size - 4
  * input impedance .. 1 MOhm || 40 pF (fixed - there is no 50 Ohm option)
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, fields, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Type, TypeVar

import numpy as np

MODEL_NAME = "Agilent/Keysight L4534A"
SOFTWARE_NAME = "L4534A Pulsed-Magnet DAQ"
SOFTWARE_VERSION = "1.0.0"
NUM_CHANNELS = 4

SAMPLE_RATES = (
    1_000, 2_000, 5_000, 10_000, 20_000, 50_000, 100_000, 200_000, 500_000,
    1_000_000, 2_000_000, 5_000_000, 10_000_000, 20_000_000,
)
RANGES_V = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0)
COUPLINGS = ("DC", "AC")
FILTERS = ("LP_20_MHZ", "LP_2_MHZ", "LP_200_KHZ")
FILTER_BW_HZ = {"LP_20_MHZ": 20e6, "LP_2_MHZ": 2e6, "LP_200_KHZ": 200e3}
FILTER_LABELS = {
    "LP_20_MHZ": "20 MHz (full bandwidth)",
    "LP_2_MHZ": "2 MHz low-pass",
    "LP_200_KHZ": "200 kHz low-pass",
}
ARM_SOURCES = ("IMMediate", "EXTernal", "SOFTware", "TIMer")
TRIGGER_SOURCES = ("EXTernal", "IMMediate", "SOFTware", "CHANnel", "OR")
SLOPES = ("POSitive", "NEGative")
TRANSFER_FORMATS = ("ADC16", "REAL32", "REAL64")
RUN_MODES = ("MAGNET SHOT", "BENCH TEST")

# Stored by the digitizer when the input-protection relay trips
OVERLOAD_REAL = 9.91e37
OVERLOAD_ADC = -32768

T = TypeVar("T")


def _ceil4(value: float) -> int:
    return int(math.ceil(value / 4.0) * 4)


# ----------------------------------------------------------------------------
# Configuration dataclasses
# ----------------------------------------------------------------------------

@dataclass
class ChannelConfig:
    number: int
    enabled: bool = True
    label: str = ""
    unit: str = "V"
    scale: float = 1.0          # physical units per volt (display / analysis only)
    range_v: float = 2.0
    coupling: str = "DC"
    filter_name: str = "LP_2_MHZ"


@dataclass
class TimingConfig:
    sample_rate: int = 20_000_000
    duration_ms: float = 50.0
    pre_trigger_pct: float = 20.0
    holdoff_s: float = 0.0       # 0..10 s, 50 ns steps
    delay_s: float = 0.0         # 0..3600 s
    num_records: int = 1         # the GUI supports single-record shots only

    @property
    def record_samples(self) -> int:
        """Samples per record, coerced UP to a multiple of 4 (min 8) like the digitizer does."""
        raw = self.duration_ms * 1e-3 * self.sample_rate
        return max(8, _ceil4(round(raw)))

    @property
    def pre_trigger_samples(self) -> int:
        n = self.record_samples
        pre = _ceil4(round(n * self.pre_trigger_pct / 100.0))
        return max(0, min(n - 4, pre))

    @property
    def post_trigger_samples(self) -> int:
        return self.record_samples - self.pre_trigger_samples

    @property
    def dt_s(self) -> float:
        return 1.0 / self.sample_rate

    @property
    def actual_duration_s(self) -> float:
        return self.record_samples / self.sample_rate

    @property
    def pre_trigger_time_s(self) -> float:
        return self.pre_trigger_samples / self.sample_rate


@dataclass
class TriggerConfig:
    arm_source: str = "IMMediate"
    arm_timer_s: float = 0.0
    trigger_source: str = "EXTernal"
    ext_slope: str = "POSitive"          # applies to external ARM and TRIGGER (one BNC)
    trigger_channel: int = 1
    level_v: float = 1.0
    channel_slope: str = "POSitive"
    hysteresis_pct: float = 2.0
    timeout_s: float = 180.0             # how long to wait for the trigger


@dataclass
class PickupConfig:
    """dB/dt pickup-coil calibration; used only for the derived B(t) in the plot panel."""
    enabled: bool = False
    channel: int = 1
    na_m2: float = 0.0                   # effective area x turns [m^2]
    polarity: int = 1                    # +1 / -1


@dataclass
class ExperimentInfo:
    experiment_name: str = "pulsed_magnet_transport"
    shot_id: int = 1
    operator: str = ""
    sample_name: str = ""
    bank_voltage: str = ""
    notes: str = ""


def default_channels() -> List[ChannelConfig]:
    return [
        ChannelConfig(1, True, "dB/dt pickup", "V", 1.0, 256.0, "DC", "LP_2_MHZ"),
        ChannelConfig(2, True, "Sample Vxx", "V", 1.0, 2.0, "DC", "LP_2_MHZ"),
        ChannelConfig(3, True, "Sample Vxy", "V", 1.0, 2.0, "DC", "LP_2_MHZ"),
        ChannelConfig(4, True, "Aux / current monitor", "V", 1.0, 16.0, "DC", "LP_2_MHZ"),
    ]


@dataclass
class AcquisitionConfig:
    run_mode: str = "MAGNET SHOT"
    experiment: ExperimentInfo = field(default_factory=ExperimentInfo)
    timing: TimingConfig = field(default_factory=TimingConfig)
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    channels: List[ChannelConfig] = field(default_factory=default_channels)
    pickup: PickupConfig = field(default_factory=PickupConfig)
    transfer_format: str = "ADC16"
    save_dir: str = "data"

    # ---- helpers ---------------------------------------------------------
    def channel(self, number: int) -> ChannelConfig:
        for ch in self.channels:
            if ch.number == number:
                return ch
        raise KeyError(f"channel {number}")

    @property
    def enabled_channels(self) -> List[int]:
        return [c.number for c in self.channels if c.enabled]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AcquisitionConfig":
        """Build from a dict; unknown keys are ignored and missing keys keep their
        defaults, so older parameter files keep loading."""
        cfg = _build(cls, data)
        have = {c.number: c for c in cfg.channels}
        defaults = {c.number: c for c in default_channels()}
        cfg.channels = [have.get(n, defaults[n]) for n in range(1, NUM_CHANNELS + 1)]
        return cfg

    @classmethod
    def from_json(cls, text: str) -> "AcquisitionConfig":
        return cls.from_dict(json.loads(text))


_NESTED = {
    "experiment": ExperimentInfo, "timing": TimingConfig,
    "trigger": TriggerConfig, "pickup": PickupConfig,
}


def _build(cls: Type[T], data: Any) -> T:
    if not isinstance(data, dict):
        return cls()  # type: ignore[call-arg]
    kwargs: Dict[str, Any] = {}
    for f in fields(cls):  # type: ignore[arg-type]
        if f.name not in data:
            continue
        value = data[f.name]
        if cls is AcquisitionConfig and f.name in _NESTED:
            kwargs[f.name] = _build(_NESTED[f.name], value)
        elif cls is AcquisitionConfig and f.name == "channels":
            kwargs[f.name] = [_build(ChannelConfig, c) for c in value]
        else:
            kwargs[f.name] = value
    return cls(**kwargs)  # type: ignore[call-arg]


# ----------------------------------------------------------------------------
# Result
# ----------------------------------------------------------------------------

@dataclass
class AcquisitionResult:
    time: np.ndarray = field(default_factory=lambda: np.zeros(0))
    ch1: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    ch2: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    ch3: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    ch4: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=datetime.now)
    success: bool = True
    error_message: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    def channel(self, number: int) -> np.ndarray:
        return getattr(self, f"ch{number}")

    def set_channel(self, number: int, data: np.ndarray) -> None:
        setattr(self, f"ch{number}", data)

    @property
    def channels(self) -> Dict[int, np.ndarray]:
        """Channels that actually contain data."""
        return {n: self.channel(n) for n in range(1, NUM_CHANNELS + 1) if len(self.channel(n))}
