"""Qt-free helpers used by the plot panel (kept separate so they can be unit-tested)."""
from __future__ import annotations

from typing import Dict, Tuple

import numpy as np


def auto_time_unit(time_s: np.ndarray) -> Tuple[float, str]:
    """Pick s / ms / us / ns from the largest |t|. Returns (multiplier, unit label)."""
    if time_s is None or len(time_s) == 0:
        return 1.0, "s"
    span = float(np.nanmax(np.abs(time_s)))
    if span >= 1.0:
        return 1.0, "s"
    if span >= 1e-3:
        return 1e3, "ms"
    if span >= 1e-6:
        return 1e6, "µs"
    return 1e9, "ns"


def moving_average(y: np.ndarray, n: int) -> np.ndarray:
    """Centered moving average with edge handling; n <= 1 returns the input unchanged."""
    y = np.asarray(y, dtype=np.float64)
    if n <= 1 or len(y) < n:
        return y
    kernel = np.ones(n) / n
    pad = n // 2
    padded = np.pad(y, (pad, n - 1 - pad), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def baseline_offset(y: np.ndarray, pre_trigger_samples: int) -> float:
    """Mean of the pre-trigger samples (skipping the last 10 % next to the trigger)."""
    n = int(pre_trigger_samples * 0.9)
    if n < 2:
        return 0.0
    seg = np.asarray(y[:n], dtype=np.float64)
    seg = seg[np.isfinite(seg)]
    return float(seg.mean()) if len(seg) else 0.0


def integrate_pickup(time_s: np.ndarray, dbdt_v: np.ndarray, na_m2: float,
                     polarity: int = 1, pre_trigger_samples: int = 0) -> np.ndarray:
    """B(t) [T] from a dB/dt pickup coil:  B = polarity/(N*A) * integral(V dt).

    The pre-trigger mean is subtracted first (removes the DC offset that would
    otherwise integrate into a linear drift). NaN samples (relay trip) are treated as 0.
    """
    if na_m2 <= 0:
        raise ValueError("NA must be > 0")
    v = np.asarray(dbdt_v, dtype=np.float64)
    v = v - baseline_offset(v, pre_trigger_samples)
    v = np.nan_to_num(v, nan=0.0)
    dt = np.diff(time_s)
    b = np.concatenate(([0.0], np.cumsum(0.5 * (v[1:] + v[:-1]) * dt)))
    return polarity * b / na_m2


def split_up_down(b: np.ndarray) -> Tuple[slice, slice]:
    """Slices of the rising and falling part of a pulse, split at the field maximum."""
    k = int(np.nanargmax(b)) if len(b) else 0
    return slice(0, k + 1), slice(k, len(b))


def channel_stats(y: np.ndarray, range_v: float | None = None) -> Dict[str, float]:
    """Min/max/rms and data-quality counters for the acquisition summary."""
    y = np.asarray(y, dtype=np.float64)
    finite = y[np.isfinite(y)]
    out: Dict[str, float] = {"n": float(len(y)), "nan": float(len(y) - len(finite))}
    if len(finite):
        out.update(min=float(finite.min()), max=float(finite.max()),
                   p2p=float(np.ptp(finite)), rms=float(np.sqrt(np.mean(finite ** 2))))
        if range_v:
            out["clipped"] = float(np.count_nonzero(np.abs(finite) >= 0.999 * range_v))
    return out
