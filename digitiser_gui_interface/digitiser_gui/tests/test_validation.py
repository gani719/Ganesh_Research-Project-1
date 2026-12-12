from core.data_models import AcquisitionConfig
from core.presets import preset_35t_shot, preset_bench_immediate
from core.validation import validate_config


def test_default_preset_is_valid():
    r = validate_config(preset_35t_shot())
    assert r.ok, r.text()


def test_memory_limit_is_enforced():
    cfg = preset_35t_shot()
    cfg.timing.duration_ms = 1700          # > 1.6 s at 20 MSa/s = > 32 MSa
    assert not validate_config(cfg).ok


def test_magnet_mode_rejects_immediate_and_software():
    for src in ("IMMediate", "SOFTware"):
        cfg = preset_35t_shot()
        cfg.trigger.trigger_source = src
        assert not validate_config(cfg).ok
    cfg = preset_bench_immediate()
    assert validate_config(cfg).ok


def test_bad_values_rejected():
    cfg = preset_35t_shot()
    cfg.timing.sample_rate = 12345
    cfg.channels[0].range_v = 3.0
    cfg.channels[1].coupling = "XX"
    cfg.trigger.timeout_s = 0
    r = validate_config(cfg)
    assert len(r.errors) >= 4


def test_no_enabled_channel_is_error():
    cfg = preset_35t_shot()
    for c in cfg.channels:
        c.enabled = False
    assert not validate_config(cfg).ok


def test_overvoltage_relay_warning_for_low_ranges():
    r = validate_config(preset_35t_shot())          # CH2/CH3 default to +-2 V
    assert any("PROTECTION" in w.upper() or "RELAY" in w.upper() for w in r.warnings)
    cfg = preset_35t_shot()
    for c in cfg.channels:
        c.range_v = 8.0
    assert not any("relay" in w.lower() for w in validate_config(cfg).warnings)


def test_nyquist_warning():
    cfg = preset_35t_shot()
    cfg.timing.sample_rate = 1_000_000
    cfg.timing.duration_ms = 50
    cfg.channels[0].filter_name = "LP_2_MHZ"
    assert any("Nyquist" in w for w in validate_config(cfg).warnings)


def test_channel_trigger_level_vs_range():
    cfg = preset_35t_shot()
    cfg.trigger.trigger_source = "CHANnel"
    cfg.trigger.trigger_channel = 2
    cfg.trigger.level_v = 1.99            # > 95 % of the 2 V range
    assert not validate_config(cfg).ok


def test_pickup_needs_calibration():
    cfg = preset_35t_shot()
    cfg.pickup.enabled = True
    assert not validate_config(cfg).ok
    cfg.pickup.na_m2 = 5e-3
    assert validate_config(cfg).ok


def test_config_roundtrip_and_old_file_tolerance():
    cfg = preset_35t_shot()
    cfg.experiment.operator = "G"
    again = AcquisitionConfig.from_json(cfg.to_json())
    assert again.to_dict() == cfg.to_dict()
    partial = AcquisitionConfig.from_dict({"timing": {"duration_ms": 12.0}, "unknown": 1})
    assert partial.timing.duration_ms == 12.0 and len(partial.channels) == 4
