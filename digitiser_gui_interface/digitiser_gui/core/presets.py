"""
Ready-made parameter sets. They are STARTING POINTS - check ranges and pulse length
against your own magnet, sample and wiring before a real shot.
"""
from __future__ import annotations

from typing import Callable, Dict

from .data_models import AcquisitionConfig


def preset_35t_shot() -> AcquisitionConfig:
    """35 T shot: master pulse on Trig In/Out, 50 ms window, 20 % baseline."""
    cfg = AcquisitionConfig()
    cfg.run_mode = "MAGNET SHOT"
    cfg.trigger.trigger_source = "EXTernal"
    cfg.trigger.arm_source = "IMMediate"
    cfg.trigger.ext_slope = "POSitive"
    cfg.timing.sample_rate = 20_000_000
    cfg.timing.duration_ms = 50.0
    cfg.timing.pre_trigger_pct = 20.0
    return cfg


def preset_channel_trigger() -> AcquisitionConfig:
    """No master pulse available: trigger on the dB/dt pickup (CH1) crossing +1 V."""
    cfg = preset_35t_shot()
    cfg.trigger.trigger_source = "CHANnel"
    cfg.trigger.trigger_channel = 1
    cfg.trigger.level_v = 1.0
    cfg.trigger.hysteresis_pct = 2.0
    return cfg


def preset_bench_immediate() -> AcquisitionConfig:
    """Bench test with no external signal at all: immediate trigger, short record."""
    cfg = AcquisitionConfig()
    cfg.run_mode = "BENCH TEST"
    cfg.trigger.trigger_source = "IMMediate"
    cfg.timing.sample_rate = 1_000_000
    cfg.timing.duration_ms = 10.0
    cfg.timing.pre_trigger_pct = 10.0
    cfg.trigger.timeout_s = 30.0
    return cfg


def preset_bench_software() -> AcquisitionConfig:
    """Bench test where the operator presses SOFTWARE TRIGGER."""
    cfg = preset_bench_immediate()
    cfg.trigger.trigger_source = "SOFTware"
    return cfg


def preset_bench_external() -> AcquisitionConfig:
    """Bench test with a function generator / pulser on Trig In/Out (TTL, <= 5 Vpp)."""
    cfg = preset_bench_immediate()
    cfg.trigger.trigger_source = "EXTernal"
    cfg.trigger.timeout_s = 60.0
    return cfg


PRESETS: Dict[str, Callable[[], AcquisitionConfig]] = {
    "35 T shot - external master trigger": preset_35t_shot,
    "35 T shot - channel trigger on dB/dt (CH1)": preset_channel_trigger,
    "Bench test - immediate trigger": preset_bench_immediate,
    "Bench test - software trigger": preset_bench_software,
    "Bench test - external pulse generator": preset_bench_external,
}
