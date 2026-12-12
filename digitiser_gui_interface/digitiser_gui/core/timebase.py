"""Time-axis convention for the L4534A.

FETCh sample index 0 is the first POST-trigger sample; negative indices are
pre-trigger samples (manual, "Retrieving Sample Data as ADC Codes"). A record of
N samples with P pre-trigger samples therefore starts at index -P:

    t[i] = (i - P) / fs + latency          i = 0 .. N-1

`latency` is <trigger_time_stamp_latency> from FETCh:WAVeform:RECord:PREamble?
(seconds from the trigger event to sample 0). It is 0 when unknown.
"""
from __future__ import annotations

import numpy as np


def make_time_axis(num_samples: int, pre_trigger_samples: int, sample_rate: float,
                   trigger_latency_s: float = 0.0) -> np.ndarray:
    """Return the time axis in seconds, relative to the trigger event."""
    if sample_rate <= 0:
        raise ValueError("sample_rate must be > 0")
    if num_samples < 0 or not (0 <= pre_trigger_samples <= num_samples):
        raise ValueError("pre_trigger_samples must lie within 0..num_samples")
    idx = np.arange(num_samples, dtype=np.float64)
    return (idx - pre_trigger_samples) / float(sample_rate) + float(trigger_latency_s)
