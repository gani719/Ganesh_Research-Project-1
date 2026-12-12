import numpy as np
import pytest

from core.data_models import TimingConfig
from core.timebase import make_time_axis


def test_trigger_sample_is_t_zero():
    t = make_time_axis(1000, 200, 1e6)
    assert t[200] == 0.0
    assert t[0] == pytest.approx(-200e-6)
    assert t[-1] == pytest.approx(799e-6)


def test_latency_shifts_axis():
    t = make_time_axis(100, 10, 1e3, trigger_latency_s=2e-3)
    assert t[10] == pytest.approx(2e-3)


def test_spacing_is_one_over_fs():
    t = make_time_axis(50, 5, 20e6)
    assert np.allclose(np.diff(t), 50e-9)


@pytest.mark.parametrize("n,pre,fs", [(10, 11, 1e6), (10, -1, 1e6), (10, 2, 0)])
def test_bad_arguments(n, pre, fs):
    with pytest.raises(ValueError):
        make_time_axis(n, pre, fs)


def test_timing_config_matches_manual_rules():
    t = TimingConfig(sample_rate=20_000_000, duration_ms=50.0, pre_trigger_pct=20.0)
    assert t.record_samples == 1_000_000
    assert t.pre_trigger_samples == 200_000
    assert t.record_samples % 4 == 0 and t.pre_trigger_samples % 4 == 0
    # coerced up to a multiple of 4, min 8, pre-trigger <= N-4
    assert TimingConfig(1000, 0.001).record_samples == 8
    t2 = TimingConfig(1_000_000, 1.0003, 99.9)
    assert t2.record_samples % 4 == 0
    assert t2.pre_trigger_samples <= t2.record_samples - 4
