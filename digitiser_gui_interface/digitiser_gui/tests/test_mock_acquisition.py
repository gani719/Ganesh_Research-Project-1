import threading
import time

import numpy as np
import pytest

from core.acquisition_runner import AcquisitionFailed, run_acquisition, transfer_only
from core.plotting import baseline_offset, integrate_pickup, auto_time_unit, moving_average, split_up_down
from core.presets import preset_35t_shot, preset_bench_immediate, preset_bench_software
from digitiser import MockDigitizer, State


def fast_cfg():
    cfg = preset_35t_shot()
    cfg.timing.sample_rate = 1_000_000
    cfg.timing.duration_ms = 50.0
    cfg.trigger.timeout_s = 20
    return cfg


def test_full_shot_external_trigger():
    cfg = fast_cfg()
    dig = MockDigitizer(auto_fire_s=1.0, time_scale=50, seed=1)
    dig.connect()
    states = []
    res = run_acquisition(dig, cfg, status=states.append)
    assert res.success and len(res.time) == cfg.timing.record_samples
    assert sorted(res.channels) == [1, 2, 3, 4]
    assert res.time[cfg.timing.pre_trigger_samples] == 0.0
    assert any("FILLING" in s for s in states) and any("READY" in s for s in states)
    # pulse is visible: pickup is quiet before t=0 and large after
    pre = res.ch1[: cfg.timing.pre_trigger_samples]
    post = res.ch1[cfg.timing.pre_trigger_samples:]
    assert np.nanstd(pre) < 0.5 and np.nanmax(np.abs(post)) > 5
    assert res.metadata["timebase"]["pre_trigger_samples"] == cfg.timing.pre_trigger_samples
    assert res.metadata["config"]["experiment"]["shot_id"] == 1


def test_b_field_reconstruction_matches_the_simulated_pulse():
    cfg = fast_cfg()
    dig = MockDigitizer(auto_fire_s=0.5, time_scale=50, seed=2)
    dig.connect()
    res = run_acquisition(dig, cfg)
    b = integrate_pickup(res.time, res.ch1, 5e-3, 1, cfg.timing.pre_trigger_samples)
    assert 33.0 < b.max() < 37.0                       # mock peak field is 35 T
    up, down = split_up_down(b)
    assert up.stop - 1 == down.start == int(np.argmax(b))


def test_software_trigger_flow():
    cfg = preset_bench_software()
    cfg.trigger.timeout_s = 20
    dig = MockDigitizer(time_scale=50, seed=3)
    dig.connect()
    threading.Timer(0.3, dig.start).start()             # operator presses SOFTWARE TRIGGER
    res = run_acquisition(dig, cfg)
    assert res.success


def test_trigger_timeout():
    cfg = fast_cfg()
    cfg.trigger.timeout_s = 0.3
    dig = MockDigitizer(auto_fire_s=None, time_scale=50)
    dig.connect()
    with pytest.raises(AcquisitionFailed) as e:
        run_acquisition(dig, cfg)
    assert e.value.stage == "wait" and "No trigger" in str(e.value)


def test_abort():
    cfg = fast_cfg()
    dig = MockDigitizer(auto_fire_s=None, time_scale=1)
    dig.connect()
    threading.Timer(0.3, dig.abort).start()
    with pytest.raises(AcquisitionFailed) as e:
        run_acquisition(dig, cfg)
    assert "abort" in str(e.value).lower() and dig.state is State.ABORTED


def test_not_connected_is_reported():
    with pytest.raises(AcquisitionFailed):
        run_acquisition(MockDigitizer(), fast_cfg())


def test_overload_relay_is_flagged_and_data_nan():
    cfg = fast_cfg()
    dig = MockDigitizer(auto_fire_s=0.2, time_scale=50, simulate_overload=True, seed=4)
    dig.connect()
    res = run_acquisition(dig, cfg)
    assert any("RELAY TRIPPED" in w for w in res.warnings)
    assert np.isnan(res.ch2[-1]) and not np.isnan(res.ch2[0])
    assert res.metadata["channel_flags"]["2"]["overload_samples"] > 0


def test_higher_range_avoids_relay():
    cfg = fast_cfg()
    for c in cfg.channels:
        c.range_v = 16.0
    dig = MockDigitizer(auto_fire_s=0.2, time_scale=50, simulate_overload=True, seed=4)
    dig.connect()
    res = run_acquisition(dig, cfg)
    assert not any("RELAY" in w for w in res.warnings)


def test_transfer_can_be_repeated():
    cfg = fast_cfg()
    dig = MockDigitizer(auto_fire_s=0.2, time_scale=50, seed=5)
    dig.connect()
    first = run_acquisition(dig, cfg)
    again = transfer_only(dig, cfg)
    assert np.array_equal(first.ch2, again.ch2, equal_nan=True)


def test_plot_helpers():
    assert auto_time_unit(np.array([-0.01, 0.04]))[1] == "ms"
    assert auto_time_unit(np.array([0, 5e-6]))[1] == "µs"
    assert auto_time_unit(np.array([0, 3.0]))[1] == "s"
    y = np.arange(10.0)
    assert np.allclose(moving_average(y, 1), y)
    assert baseline_offset(np.ones(100) * 3, 100) == 3.0
