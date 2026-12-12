"""
Acquisition sequence, independent of Qt so it can run from the GUI worker thread, a script
or a unit test:

    configure -> arm -> wait for trigger -> transfer -> build AcquisitionResult

If the TRANSFER step fails the record is still in the digitizer's memory (until the next
INIT), so `AcquisitionFailed.stage == "transfer"` tells the GUI it may call `transfer_only()`.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from digitiser.base import DigitizerBase, DigitizerError, State
from .data_models import (AcquisitionConfig, AcquisitionResult, MODEL_NAME, NUM_CHANNELS,
                          SOFTWARE_NAME, SOFTWARE_VERSION)

log = logging.getLogger("daq")
Cb = Optional[Callable[[str], None]]


class AcquisitionFailed(Exception):
    """Raised by the runner. `stage` is one of configure / arm / wait / transfer."""

    def __init__(self, message: str, stage: str, cause: Optional[BaseException] = None):
        super().__init__(message)
        self.stage = stage
        self.cause = cause


def _quality_warnings(dig: DigitizerBase, cfg: AcquisitionConfig, t: np.ndarray) -> List[str]:
    out: List[str] = []
    for n in cfg.enabled_channels:
        f = dig.channel_flags.get(n, {})
        label = cfg.channel(n).label or f"CH{n}"
        if f.get("overload_samples", 0):
            out.append(f"CH{n} ({label}): INPUT-PROTECTION RELAY TRIPPED - {f['overload_samples']:,} samples "
                       f"are invalid (NaN). Use a higher range or reduce pickup. {f.get('error_text', '')}".strip())
        if f.get("clipped_samples", 0):
            out.append(f"CH{n} ({label}): {f['clipped_samples']:,} samples at full scale (clipped) - "
                       f"increase the range above +-{cfg.channel(n).range_v:g} V.")
    return out


def build_result(dig: DigitizerBase, cfg: AcquisitionConfig, data: Dict[int, np.ndarray]) -> AcquisitionResult:
    t = dig.get_timebase()
    res = AcquisitionResult(time=t, timestamp=datetime.now(), success=True)
    for n, arr in data.items():
        res.set_channel(n, np.asarray(arr, dtype=np.float32))
    tim = cfg.timing
    res.metadata = {
        "software": f"{SOFTWARE_NAME} {SOFTWARE_VERSION}",
        "digitizer_model": getattr(dig, "model", MODEL_NAME),
        "instrument_idn": dig.identity,
        "timestamp": res.timestamp.isoformat(timespec="seconds"),
        "config": cfg.to_dict(),
        "timebase": {
            "sample_rate_hz": tim.sample_rate,
            "record_samples": int(dig.actual_record_samples),
            "pre_trigger_samples": int(dig.actual_pre_trigger_samples),
            "trigger_latency_s": float(dig.trigger_latency_s),
            "dt_s": 1.0 / tim.sample_rate,
            "time_start_s": float(t[0]) if len(t) else 0.0,
            "time_end_s": float(t[-1]) if len(t) else 0.0,
            "convention": "t = (i - pre_trigger_samples)/fs + trigger_latency; t=0 at the trigger event",
        },
        "preamble": dict(dig.preamble),
        "channel_flags": {str(k): v for k, v in dig.channel_flags.items()},
        "stored_unit": "V (raw volts at the BNC; apply channel scale from config for physical units)",
    }
    res.warnings = _quality_warnings(dig, cfg, t)
    return res


def transfer_only(dig: DigitizerBase, cfg: AcquisitionConfig, status: Cb = None, log_cb: Cb = None,
                  progress: Optional[Callable[[int, int], None]] = None) -> AcquisitionResult:
    """Read the already-acquired record again (e.g. after a failed transfer)."""
    say = status or (lambda s: None)
    lg = log_cb or log.info
    say("TRANSFERRING DATA")
    try:
        data = dig.read_all_channels(progress)
        res = build_result(dig, cfg, data)
    except Exception as exc:
        raise AcquisitionFailed(f"Data transfer failed: {exc}", "transfer", exc) from exc
    say("TRANSFER COMPLETE")
    lg(f"Transfer complete: {len(res.time):,} samples x {len(res.channels)} channels")
    for w in res.warnings:
        lg(f"WARNING: {w}")
    return res


def run_acquisition(dig: DigitizerBase, cfg: AcquisitionConfig, status: Cb = None, log_cb: Cb = None,
                    progress: Optional[Callable[[int, int], None]] = None) -> AcquisitionResult:
    """Full shot. Raises AcquisitionFailed."""
    say = status or (lambda s: None)
    lg = log_cb or log.info

    stage = "configure"
    try:
        say("CONFIGURING")
        dig.configure(cfg)
        say("CONFIGURED")
        lg("Configuration accepted by the digitizer.")

        stage = "arm"
        dig.arm()
        lg("Armed. Waiting for the trigger ...")

        stage = "wait"
        dig.wait_acquisition_complete(cfg.trigger.timeout_s, status_callback=say)
        lg("Acquisition complete in digitizer memory.")
    except Exception as exc:
        raise AcquisitionFailed(f"{exc}", stage, exc) from exc

    return transfer_only(dig, cfg, status, log_cb, progress)
