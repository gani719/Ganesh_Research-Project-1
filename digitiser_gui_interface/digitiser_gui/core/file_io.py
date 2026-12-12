"""
Saving and loading acquisitions (.h5, .npz, .csv, .txt).

* Writes are atomic: data goes to "<name>.tmp" first and is renamed on success,
  so a crash or full disk never leaves a half-written shot file behind.
* Nothing is overwritten unless overwrite=True.
* Arrays are volts (float32 for samples, float64 for time). Channel scale/unit and
  all settings are stored as metadata; the file never silently rescales the data.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import numpy as np

from .data_models import (AcquisitionResult, NUM_CHANNELS, SOFTWARE_NAME, SOFTWARE_VERSION)

SUPPORTED_FORMATS = ("h5", "npz", "csv", "txt")


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (datetime,)):
        return obj.isoformat()
    return str(obj)


def metadata_json(result: AcquisitionResult) -> str:
    meta = dict(result.metadata)
    meta.setdefault("timestamp", result.timestamp.isoformat(timespec="seconds"))
    meta.setdefault("software", f"{SOFTWARE_NAME} {SOFTWARE_VERSION}")
    meta["warnings"] = list(result.warnings)
    return json.dumps(meta, indent=2, default=_json_default)


def default_basename(result: AcquisitionResult) -> str:
    cfg = result.metadata.get("config", {})
    exp = cfg.get("experiment", {})
    name = str(exp.get("experiment_name", "shot")).strip().replace(" ", "_") or "shot"
    shot = int(exp.get("shot_id", 1))
    return f"{name}_shot{shot:03d}_{result.timestamp.strftime('%Y%m%d_%H%M%S')}"


def _check_target(path: Path, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)


def _tmp(path: Path) -> Path:
    return path.with_name(path.name + ".tmp")


def _finish(tmp: Path, final: Path) -> Path:
    os.replace(tmp, final)
    return final


def _channel_cfg(result: AcquisitionResult, n: int) -> Dict[str, Any]:
    for c in result.metadata.get("config", {}).get("channels", []):
        if c.get("number") == n:
            return c
    return {}


# ----------------------------------------------------------------------------
# Savers
# ----------------------------------------------------------------------------

def save_h5(result: AcquisitionResult, path: Path, overwrite: bool = False) -> Path:
    """HDF5 layout:  /data/time, /data/ch1..ch4 (+ per-channel attrs);
    root attrs = key facts;  /meta/metadata_json, /meta/config_json = full settings."""
    import h5py  # imported lazily: h5py is optional until you save .h5

    path = Path(path)
    _check_target(path, overwrite)
    tb = result.metadata.get("timebase", {})
    cfg = result.metadata.get("config", {})
    tmp = _tmp(path)
    with h5py.File(tmp, "w") as f:
        f.attrs["software"] = f"{SOFTWARE_NAME} {SOFTWARE_VERSION}"
        f.attrs["digitizer_model"] = str(result.metadata.get("digitizer_model", ""))
        f.attrs["instrument_idn"] = str(result.metadata.get("instrument_idn", ""))
        f.attrs["timestamp"] = result.timestamp.isoformat(timespec="seconds")
        exp = cfg.get("experiment", {})
        f.attrs["experiment_name"] = str(exp.get("experiment_name", ""))
        f.attrs["shot_id"] = int(exp.get("shot_id", 0))
        f.attrs["operator"] = str(exp.get("operator", ""))
        f.attrs["sample_rate_hz"] = float(tb.get("sample_rate_hz", 0))
        f.attrs["record_samples"] = int(tb.get("record_samples", len(result.time)))
        f.attrs["pre_trigger_samples"] = int(tb.get("pre_trigger_samples", 0))
        f.attrs["trigger_latency_s"] = float(tb.get("trigger_latency_s", 0.0))
        f.attrs["trigger_source"] = str(cfg.get("trigger", {}).get("trigger_source", ""))
        f.attrs["time_reference"] = "seconds relative to trigger event (t=0 at trigger)"
        grp = f.create_group("data")
        grp.create_dataset("time", data=result.time, compression="gzip", compression_opts=4, chunks=True)
        flags = result.metadata.get("channel_flags", {})
        for n, arr in result.channels.items():
            ds = grp.create_dataset(f"ch{n}", data=np.asarray(arr, dtype=np.float32),
                                    compression="gzip", compression_opts=4, chunks=True)
            c = _channel_cfg(result, n)
            ds.attrs["label"] = str(c.get("label", f"CH{n}"))
            ds.attrs["unit_after_scale"] = str(c.get("unit", "V"))
            ds.attrs["scale_units_per_volt"] = float(c.get("scale", 1.0))
            ds.attrs["range_v"] = float(c.get("range_v", 0.0))
            ds.attrs["coupling"] = str(c.get("coupling", ""))
            ds.attrs["filter"] = str(c.get("filter_name", ""))
            ds.attrs["stored_unit"] = "V"
            ds.attrs["overload_samples"] = int(flags.get(str(n), flags.get(n, {})).get("overload_samples", 0))
        meta = f.create_group("meta")
        meta.create_dataset("metadata_json", data=metadata_json(result))
        meta.create_dataset("config_json", data=json.dumps(cfg, indent=2, default=_json_default))
    return _finish(tmp, path)


def save_npz(result: AcquisitionResult, path: Path, overwrite: bool = False) -> Path:
    """Arrays: time, ch1..ch4 (volts) and metadata_json (a JSON string)."""
    path = Path(path)
    _check_target(path, overwrite)
    arrays: Dict[str, Any] = {"time": result.time}
    for n, arr in result.channels.items():
        arrays[f"ch{n}"] = np.asarray(arr, dtype=np.float32)
    arrays["metadata_json"] = np.array(metadata_json(result))
    tmp = _tmp(path)
    with open(tmp, "wb") as fh:          # file object => numpy will not append ".npz"
        np.savez_compressed(fh, **arrays)
    return _finish(tmp, path)


def _write_table(result: AcquisitionResult, fh, delimiter: str, header_comments: bool) -> None:
    chans = result.channels
    cols = ["time_s"] + [f"ch{n}" for n in chans]
    if header_comments:
        for line in metadata_json(result).splitlines():
            fh.write(f"# {line}\n")
    data = np.column_stack([result.time] + [np.asarray(chans[n], dtype=np.float64) for n in chans])
    fmt = ["%.9e"] + ["%.7e"] * len(chans)
    fh.write(delimiter.join(cols) + "\n")
    np.savetxt(fh, data, delimiter=delimiter, fmt=fmt)


def save_csv(result: AcquisitionResult, path: Path, overwrite: bool = False) -> List[Path]:
    """One row per sample: time_s,ch1..ch4. Metadata goes to '<name>_metadata.json'
    because CSV cannot hold structured metadata. Returns [csv, json]."""
    path = Path(path)
    meta_path = path.with_name(path.stem + "_metadata.json")
    _check_target(path, overwrite)
    if meta_path.exists() and not overwrite:
        raise FileExistsError(f"{meta_path} already exists")
    tmp = _tmp(path)
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        _write_table(result, fh, ",", header_comments=False)
    meta_path.write_text(metadata_json(result), encoding="utf-8")
    return [_finish(tmp, path), meta_path]


def save_txt(result: AcquisitionResult, path: Path, overwrite: bool = False) -> Path:
    """Tab-separated text with the metadata as '#' comment lines at the top."""
    path = Path(path)
    _check_target(path, overwrite)
    tmp = _tmp(path)
    with open(tmp, "w", encoding="utf-8") as fh:
        _write_table(result, fh, "\t", header_comments=True)
    return _finish(tmp, path)


def save_result(result: AcquisitionResult, path: Path, fmt: str, overwrite: bool = False) -> List[Path]:
    """Save in one format; returns every file written."""
    fmt = fmt.lower().lstrip(".")
    path = Path(path)
    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported format '{fmt}' (use one of {SUPPORTED_FORMATS})")
    if path.suffix.lower() != f".{fmt}":
        path = path.with_name(path.name + f".{fmt}")
    if fmt == "h5":
        return [save_h5(result, path, overwrite)]
    if fmt == "npz":
        return [save_npz(result, path, overwrite)]
    if fmt == "csv":
        return save_csv(result, path, overwrite)
    return [save_txt(result, path, overwrite)]


# ----------------------------------------------------------------------------
# Loaders (used by "Open previous shot" in the plot panel)
# ----------------------------------------------------------------------------

def load_result(path: Path) -> AcquisitionResult:
    """Load a .h5 or .npz written by this program."""
    path = Path(path)
    res = AcquisitionResult()
    if path.suffix.lower() == ".npz":
        with np.load(path, allow_pickle=False) as z:
            res.time = z["time"]
            for n in range(1, NUM_CHANNELS + 1):
                if f"ch{n}" in z.files:
                    res.set_channel(n, z[f"ch{n}"])
            if "metadata_json" in z.files:
                res.metadata = json.loads(str(z["metadata_json"]))
    elif path.suffix.lower() in (".h5", ".hdf5"):
        import h5py
        with h5py.File(path, "r") as f:
            res.time = f["data/time"][()]
            for n in range(1, NUM_CHANNELS + 1):
                if f"data/ch{n}" in f:
                    res.set_channel(n, f[f"data/ch{n}"][()])
            raw = f["meta/metadata_json"][()]
            res.metadata = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
    else:
        raise ValueError("Only .h5 and .npz files can be re-opened")
    ts = res.metadata.get("timestamp")
    if ts:
        try:
            res.timestamp = datetime.fromisoformat(ts)
        except ValueError:
            pass
    res.warnings = list(res.metadata.get("warnings", []))
    return res
