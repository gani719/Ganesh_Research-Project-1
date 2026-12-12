import json

import numpy as np
import pytest

from core import file_io
from core.data_models import AcquisitionResult
from core.presets import preset_35t_shot
from core.timebase import make_time_axis


def make_result():
    cfg = preset_35t_shot()
    n, pre = 4000, 800
    t = make_time_axis(n, pre, 1e6)
    r = AcquisitionResult(time=t)
    rng = np.random.default_rng(1)
    for ch in (1, 2, 3, 4):
        r.set_channel(ch, rng.normal(size=n).astype(np.float32))
    r.metadata = {"config": cfg.to_dict(), "digitizer_model": "test", "instrument_idn": "X,Y,0,1",
                  "timebase": {"sample_rate_hz": 1e6, "record_samples": n, "pre_trigger_samples": pre,
                               "trigger_latency_s": 0.0},
                  "channel_flags": {"2": {"overload_samples": 3}}}
    r.warnings = ["a warning"]
    return r


@pytest.mark.parametrize("fmt", ["h5", "npz"])
def test_roundtrip(tmp_path, fmt):
    r = make_result()
    (path,) = file_io.save_result(r, tmp_path / "shot", fmt)
    assert path.suffix == f".{fmt}" and path.exists()
    back = file_io.load_result(path)
    assert np.allclose(back.time, r.time)
    for ch in (1, 2, 3, 4):
        assert np.array_equal(back.channel(ch), r.channel(ch))
    assert back.metadata["config"]["experiment"]["shot_id"] == 1
    assert back.warnings == ["a warning"]


def test_csv_and_txt(tmp_path):
    r = make_result()
    csv_path, meta_path = file_io.save_result(r, tmp_path / "shot", "csv")
    lines = csv_path.read_text().splitlines()
    assert lines[0] == "time_s,ch1,ch2,ch3,ch4" and len(lines) == 4001
    assert json.loads(meta_path.read_text())["digitizer_model"] == "test"
    (txt,) = file_io.save_result(r, tmp_path / "shot", "txt")
    assert txt.read_text().startswith("# {")


def test_no_silent_overwrite_and_no_tmp_left(tmp_path):
    r = make_result()
    file_io.save_result(r, tmp_path / "a", "npz")
    with pytest.raises(FileExistsError):
        file_io.save_result(r, tmp_path / "a", "npz")
    file_io.save_result(r, tmp_path / "a", "npz", overwrite=True)
    assert not list(tmp_path.glob("*.tmp"))


def test_failed_save_leaves_no_partial_file(tmp_path, monkeypatch):
    r = make_result()
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(np, "savez_compressed", boom)
    with pytest.raises(OSError):
        file_io.save_npz(r, tmp_path / "x.npz")
    assert not (tmp_path / "x.npz").exists()


def test_unsupported_format(tmp_path):
    with pytest.raises(ValueError):
        file_io.save_result(make_result(), tmp_path / "x", "xlsx")


def test_h5_structure_and_attrs(tmp_path):
    import h5py
    (p,) = file_io.save_result(make_result(), tmp_path / "s", "h5")
    with h5py.File(p) as f:
        assert set(["time", "ch1", "ch2", "ch3", "ch4"]) <= set(f["data"].keys())
        assert f.attrs["sample_rate_hz"] == 1e6 and f.attrs["pre_trigger_samples"] == 800
        assert f["data/ch2"].attrs["overload_samples"] == 3
        assert f["data/ch1"].attrs["stored_unit"] == "V"
