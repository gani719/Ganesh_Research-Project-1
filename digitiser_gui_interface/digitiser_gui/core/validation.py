"""
Parameter validation.

Hard limits come from the L4532A/34A User's Guide (see data_models.py); site-specific
limits (memory option, timeouts, warning thresholds) are read from config/limits.json
so they can be edited without touching the code.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .data_models import (
    AcquisitionConfig, ARM_SOURCES, COUPLINGS, FILTERS, FILTER_BW_HZ, RANGES_V,
    RUN_MODES, SAMPLE_RATES, SLOPES, TRANSFER_FORMATS, TRIGGER_SOURCES,
)

DEFAULT_LIMITS: Dict[str, Any] = {
    "max_samples_per_record": 32_000_000,      # standard memory; 128_000_000 with deep-memory option
    "deep_memory": False,
    "max_trigger_timeout_s": 86_400,
    "overvoltage_relay_range_v": 2.0,          # relay only engages on ranges <= this ...
    "overvoltage_threshold_v": 10.0,           # ... and trips above ~this input voltage
    "large_transfer_warn_mb": 400,
}

LIMITS_FILE = Path(__file__).resolve().parent.parent / "config" / "limits.json"


def load_limits(path: Optional[Path] = None) -> Dict[str, Any]:
    limits = dict(DEFAULT_LIMITS)
    p = Path(path) if path else LIMITS_FILE
    try:
        limits.update(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if limits.get("deep_memory") and limits["max_samples_per_record"] <= 32_000_000:
        limits["max_samples_per_record"] = 128_000_000
    return limits


@dataclass
class ValidationReport:
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    infos: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def text(self) -> str:
        lines = [f"ERROR: {e}" for e in self.errors]
        lines += [f"WARNING: {w}" for w in self.warnings]
        lines += [f"INFO: {i}" for i in self.infos]
        return "\n".join(lines)


def validate_config(cfg: AcquisitionConfig, limits: Optional[Dict[str, Any]] = None) -> ValidationReport:
    lim = limits or load_limits()
    r = ValidationReport()
    t, g = cfg.timing, cfg.trigger
    magnet = cfg.run_mode == "MAGNET SHOT"

    # ---- mode / timing ------------------------------------------------------
    if cfg.run_mode not in RUN_MODES:
        r.errors.append(f"Run mode must be one of {RUN_MODES}.")
    if t.sample_rate not in SAMPLE_RATES:
        r.errors.append(f"Sample rate {t.sample_rate} Sa/s is not supported "
                        f"(allowed: {', '.join(f'{s:,}' for s in SAMPLE_RATES)}).")
    if t.duration_ms <= 0:
        r.errors.append("Record duration must be > 0 ms.")
    n = t.record_samples
    if n > lim["max_samples_per_record"]:
        max_ms = lim["max_samples_per_record"] / max(t.sample_rate, 1) * 1e3
        r.errors.append(f"Record of {n:,} samples exceeds the memory limit of "
                        f"{lim['max_samples_per_record']:,} samples/channel "
                        f"(max {max_ms:,.1f} ms at this sample rate).")
    if not (0.0 <= t.pre_trigger_pct <= 99.9):
        r.errors.append("Pre-trigger must be between 0 and 99.9 %.")
    if not (0.0 <= t.holdoff_s <= 10.0):
        r.errors.append("Trigger hold-off must be between 0 and 10 s.")
    if not (0.0 <= t.delay_s <= 3600.0):
        r.errors.append("Trigger delay must be between 0 and 3600 s.")
    if t.num_records != 1:
        r.errors.append("This GUI supports single-record shots (num_records = 1).")

    # ---- arm / trigger ------------------------------------------------------
    if g.arm_source not in ARM_SOURCES:
        r.errors.append(f"Arm source must be one of {ARM_SOURCES}.")
    if g.trigger_source not in TRIGGER_SOURCES:
        r.errors.append(f"Trigger source must be one of {TRIGGER_SOURCES}.")
    if g.ext_slope not in SLOPES or g.channel_slope not in SLOPES:
        r.errors.append("Slope must be POSitive or NEGative.")
    if g.arm_source == "TIMer" and not (0.0 <= g.arm_timer_s <= 3600.0):
        r.errors.append("Arm timer must be between 0 and 3600 s.")
    if not (0 < g.timeout_s <= lim["max_trigger_timeout_s"]):
        r.errors.append(f"Trigger timeout must be > 0 and <= {lim['max_trigger_timeout_s']} s.")
    if g.trigger_source in ("CHANnel", "OR"):
        if g.trigger_channel not in (1, 2, 3, 4):
            r.errors.append("Trigger channel must be 1-4.")
        else:
            rng = cfg.channel(g.trigger_channel).range_v
            if abs(g.level_v) > 0.95 * rng:
                r.errors.append(f"Trigger level {g.level_v} V must be within 95 % of the "
                                f"CH{g.trigger_channel} range (+-{0.95 * rng:g} V).")
            if not (0.0 <= g.hysteresis_pct <= 100.0):
                r.errors.append("Trigger hysteresis must be 0-100 % of range.")
    if magnet and g.trigger_source in ("IMMediate", "SOFTware"):
        r.errors.append("MAGNET SHOT mode needs EXTernal (master pulse) or CHANnel/OR triggering. "
                        "IMMediate/SOFTware would capture before the pulse - use BENCH TEST for those.")
    if g.trigger_source == "EXTernal" and g.arm_source == "EXTernal":
        r.warnings.append("External ARM and external TRIGGER share the same Trig In/Out BNC and slope; "
                          "use arm = IMMediate unless you really need an external arm.")

    # ---- channels -----------------------------------------------------------
    if not cfg.enabled_channels:
        r.errors.append("Enable at least one channel.")
    for ch in cfg.channels:
        name = f"CH{ch.number}"
        if ch.range_v not in RANGES_V:
            r.errors.append(f"{name}: range +-{ch.range_v} V not supported.")
        if ch.coupling not in COUPLINGS:
            r.errors.append(f"{name}: coupling must be AC or DC.")
        if ch.filter_name not in FILTERS:
            r.errors.append(f"{name}: filter must be one of {FILTERS}.")
        if ch.scale == 0:
            r.errors.append(f"{name}: scale (units per volt) must not be 0.")
        if ch.enabled:
            if ch.range_v <= lim["overvoltage_relay_range_v"]:
                r.warnings.append(
                    f"{name} (+-{ch.range_v:g} V range): the input-protection relay trips above about "
                    f"+-{lim['overvoltage_threshold_v']:g} V and DISCONNECTS the channel for the rest of the "
                    f"shot. Pulsed-field pickup can exceed this - use a range >= 4 V if unsure.")
            if ch.coupling == "AC" and magnet:
                r.warnings.append(f"{name}: AC coupling (-3 dB < 10 Hz) distorts slow, ms-scale pulses; "
                                  "use DC unless you need to remove a large offset.")
            bw = FILTER_BW_HZ.get(ch.filter_name, 0)
            if bw > t.sample_rate / 2:
                r.warnings.append(f"{name}: {bw / 1e6:g} MHz analog filter is above the Nyquist limit "
                                  f"({t.sample_rate / 2e6:g} MHz) - out-of-band noise can alias. "
                                  "Pick a narrower filter or a higher sample rate.")

    # ---- pickup / transfer ---------------------------------------------------
    p = cfg.pickup
    if p.enabled:
        if p.channel not in (1, 2, 3, 4) or p.channel not in cfg.enabled_channels:
            r.errors.append("The dB/dt pickup channel must be an enabled channel.")
        if p.na_m2 <= 0:
            r.errors.append("Pickup calibration NA (area x turns) must be > 0 to compute B(t).")
        if p.polarity not in (-1, 1):
            r.errors.append("Pickup polarity must be +1 or -1.")
    if cfg.transfer_format not in TRANSFER_FORMATS:
        r.errors.append(f"Transfer format must be one of {TRANSFER_FORMATS}.")

    # ---- advisories ---------------------------------------------------------
    bytes_per = {"ADC16": 2, "REAL32": 4, "REAL64": 8}.get(cfg.transfer_format, 8)
    mb = n * bytes_per * max(len(cfg.enabled_channels), 1) / 1e6
    if mb > lim["large_transfer_warn_mb"]:
        r.warnings.append(f"Transfer will be about {mb:,.0f} MB; ADC16 is the fastest format.")
    if magnet and t.pre_trigger_pct < 5.0:
        r.warnings.append("Less than 5 % pre-trigger leaves almost no baseline before the pulse.")
    if t.record_samples != round(t.duration_ms * 1e-3 * t.sample_rate):
        r.infos.append(f"Record length is coerced up to {t.record_samples:,} samples (multiple of 4).")
    if g.trigger_source in ("EXTernal", "OR") or g.arm_source == "EXTernal":
        r.infos.append(f"Arm first, then fire - no timing needed. (The digitizer only accepts a trigger "
                       f"{t.pre_trigger_time_s * 1e3:.0f} ms after arming, while it stores the pre-trigger samples; this only "
                       "matters if your master pulse is generated within that time of ARM.)")
    return r
