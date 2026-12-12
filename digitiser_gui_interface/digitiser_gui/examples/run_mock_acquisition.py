"""Run a complete simulated shot without the GUI, save it, and print a summary.

    python examples/run_mock_acquisition.py

Switching to the real instrument = replace MockDigitizer(...) by
    from digitiser.vendor_digitizer import L4534ADigitizer
    dig = L4534ADigitizer("TCPIP0::192.168.0.101::inst0::INSTR")      # or the USB address from Scan
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import file_io
from core.acquisition_runner import run_acquisition
from core.plotting import integrate_pickup
from core.presets import preset_35t_shot
from digitiser import MockDigitizer

cfg = preset_35t_shot()
cfg.timing.sample_rate = 2_000_000          # keep the demo light
cfg.trigger.timeout_s = 30

dig = MockDigitizer(auto_fire_s=1.0, time_scale=20)       # time_scale speeds the simulation up
dig.connect()
result = run_acquisition(dig, cfg, status=print, log_cb=print)

out = Path("data") / "example"
paths = file_io.save_result(result, out / file_io.default_basename(result), "npz")
print("saved:", paths)

b = integrate_pickup(result.time, result.ch1, 5e-3, 1, cfg.timing.pre_trigger_samples)
print(f"samples: {len(result.time):,}   peak field from the simulated pickup: {b.max():.2f} T")
for w in result.warnings:
    print("WARNING:", w)
