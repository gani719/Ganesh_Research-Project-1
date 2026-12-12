import sys
import types

import numpy as np
import pytest

from core.presets import preset_35t_shot, preset_bench_immediate, preset_channel_trigger
from core.snippets import generate_script, get_snippets
from digitiser.scpi import build_config_commands
from tests.test_vendor_scpi import FakeInst, make


def test_sixteen_snippets_with_copyable_code():
    sn = get_snippets(preset_35t_shot())
    assert len(sn) == 16
    for s in sn:
        assert s.title and s.explanation and s.code.strip()
    assert "CONF:ACQ 20000000,1000000,200000,1,0,0" in sn[1].code


@pytest.mark.parametrize("factory", [preset_35t_shot, preset_channel_trigger, preset_bench_immediate])
def test_generated_commands_equal_what_the_driver_sends(factory):
    inst = FakeInst()
    dig, cfg = make(inst)
    fresh = factory()
    fresh.transfer_format = "ADC16"
    dig.configure(fresh)
    sent = [c for c in inst.sent if not c.endswith("?")]
    expected = [c for _, c, _ in build_config_commands(fresh) if c != "*CLS"]
    assert sent == expected


def test_generated_script_compiles_and_dry_runs(capsys, monkeypatch):
    src = generate_script(preset_35t_shot())
    ns = {"__name__": "generated"}
    exec(compile(src, "generated.py", "exec"), ns)
    monkeypatch.setattr(sys, "argv", ["generated.py", "--dry-run"])
    assert ns["main"]() == 0
    assert "CONF:ACQ 20000000,1000000,200000,1,0,0" in capsys.readouterr().out


def test_generated_script_runs_end_to_end_against_fake_instrument(tmp_path, monkeypatch):
    cfg = preset_bench_immediate()
    cfg.save_dir = str(tmp_path)
    cfg.trigger.timeout_s = 5
    for c in cfg.channels:
        c.range_v = 4.0
    inst = FakeInst()
    fake_visa = types.SimpleNamespace(ResourceManager=lambda *a, **k: types.SimpleNamespace(
        open_resource=lambda addr: inst, close=lambda: None))
    monkeypatch.setitem(sys.modules, "pyvisa", fake_visa)
    ns = {"__name__": "generated"}
    exec(compile(generate_script(cfg), "generated.py", "exec"), ns)
    monkeypatch.setattr(sys, "argv", ["generated.py", "--no-plot"])
    assert ns["main"]() == 0
    npz = next(tmp_path.glob("*.npz"))
    z = np.load(npz)
    assert len(z["time"]) == 10_000 and z["ch1"].shape == (10_000,)
    assert z["time"][1000] == pytest.approx(3e-8)          # latency from the record preamble
    assert next(tmp_path.glob("*.h5")).exists()
    assert not inst.errq                                    # every command matched the manual grammar
