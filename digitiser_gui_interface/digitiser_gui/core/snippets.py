"""
Hard-code mode: code snippets and a complete standalone acquisition script, both generated
from the CURRENT parameters so the numbers in them are the ones you locked in the GUI.

The standalone script uses only pyvisa + numpy (+ h5py / matplotlib for saving / plotting) and the
same SCPI commands as the GUI driver (digitiser/scpi.py is the single source of truth).
"""
from __future__ import annotations

import pprint
from dataclasses import dataclass
from datetime import datetime
from typing import List

from digitiser.scpi import SCPI, build_config_commands
from .data_models import AcquisitionConfig, SOFTWARE_NAME, SOFTWARE_VERSION


@dataclass
class Snippet:
    title: str
    explanation: str
    code: str


def get_snippets(cfg: AcquisitionConfig, visa_address: str = "USB0::0x0957::0x1D18::MYXXXXXXXX::0::INSTR") -> List[Snippet]:
    t, g = cfg.timing, cfg.trigger
    cmds = build_config_commands(cfg)
    chan_lines = "\n".join(f'inst.write("{c}")   # {n}' for n, c, _ in cmds if c.startswith("CONF:CHAN:ATTR"))
    acq = next(c for _, c, _ in cmds if c.startswith("CONF:ACQ "))
    trig_lines = "\n".join(f'inst.write("{c}")   # {n}' for n, c, _ in cmds
                           if c.startswith(("CONF:ARM", "CONF:TRIG:SOUR", "CONF:EXT")))
    fmt_lines = "\n".join(f'inst.write("{c}")   # {n}' for n, c, _ in cmds if c.startswith("FORM:"))
    fetch = SCPI["fetch_adc"] if cfg.transfer_format == "ADC16" else SCPI["fetch_volt"]
    dtype = {"ADC16": "h", "REAL32": "f", "REAL64": "d"}[cfg.transfer_format]
    rng = ", ".join(f"{c.number}: {c.range_v:g}" for c in cfg.channels)
    pre, n, fs = t.pre_trigger_samples, t.record_samples, t.sample_rate

    fetch_f = fetch.replace("{ch}", "{ch}")          # e.g. FETC:WAV:ADC? (@{ch})
    if cfg.transfer_format == "ADC16":
        convert = ("    volts = raw.astype(np.float32) * np.float32(RANGES[ch] / 32767.0)\n"
                   "    volts[raw == -32768] = np.nan            # protection relay tripped")
    else:
        convert = ("    volts = raw.astype(np.float32)\n"
                   "    volts[np.abs(raw) > 9e37] = np.nan       # 9.91E37 = protection relay tripped")
    read_code = (f"RANGES = {{{rng}}}\ndata = {{}}\ninst.timeout = 120_000                   # large transfers\n"
                 f"for ch in (1, 2, 3, 4):\n"
                 f"    inst.write(f\"{fetch_f}\")\n"
                 f"    raw = inst.read_binary_values(datatype=\"{dtype}\", is_big_endian=True, container=np.array)\n"
                 f"{convert}\n    data[ch] = volts")
    return [
        Snippet("1. Connect to the digitizer",
                "Open the VISA resource (USB, LAN or socket) and check the identity. Use Scan in the GUI, "
                "Keysight Connection Expert or `python -m pyvisa info` to find the address. For LAN use "
                "'TCPIP0::<ip>::inst0::INSTR'. The large read buffer is NOT set here - USBTMC drivers can refuse it.",
                f'''import pyvisa
rm = pyvisa.ResourceManager()
inst = rm.open_resource("{visa_address}")
inst.read_termination = "\\n"
inst.write_termination = "\\n"
inst.timeout = 5000                      # ms
print(inst.query("*IDN?"))
inst.write("*CLS")                       # clear status + error queue'''),
        Snippet("2. Set the sample rate",
                f"Sample rate is the first argument of CONF:ACQ (allowed: 1 kSa/s ... 20 MSa/s). "
                f"Now {fs:,} Sa/s -> dt = {1e9 / fs:g} ns. CONF:ACQ sets rate, record length, pre-trigger, "
                "records, hold-off and delay in ONE command - snippets 2, 3 and 6 are the same line, "
                "shown separately to explain each argument.",
                f'inst.write("{acq}")\n#              rate   samples  pre   records holdoff delay'),
        Snippet("3. Set the record length",
                f"Second argument of CONF:ACQ: samples per record = {n:,} ({t.actual_duration_s * 1e3:g} ms). "
                "Must be a multiple of 4, minimum 8; at most 32 MSa/channel (128 MSa with the deep-memory option). "
                "Longer records take longer to transfer.",
                f'RECORD_SAMPLES = {n}\ninst.write("{acq}")   # same command, see snippet 2'),
        Snippet("4. Set arm and trigger mode",
                "ARM source decides when the digitizer starts looking for a trigger (IMMediate = right after INIT). "
                "TRIGGER source decides what starts the record. For a magnet shot use EXTernal (master pulse "
                "into Trig In/Out, TTL <= 5 Vpp, >= 200 ns wide).",
                trig_lines),
        Snippet("5. Trigger source, slope and level",
                "External: only the slope matters (one slope for external arm and trigger). Channel trigger: "
                "CONF:TRIG:SOUR:CHAN:EDGE (@ch),level_V,slope,hysteresis_% with CONF:TRIG:SOUR CHANnel. "
                "Trig In/Out is also an OUTPUT; NONE,OFF guarantees the digitizer never drives your master "
                "trigger line.",
                f'''inst.write("{SCPI["ext_slope"].format(slope=g.ext_slope)}")      # external slope
inst.write("{SCPI["trig_out"]}")        # never drive the BNC
# channel-edge trigger example (needs CONF:TRIG:SOUR CHANnel):
inst.write("{SCPI["ch_edge"].format(ch=g.trigger_channel, level=g.level_v, slope=g.channel_slope, hyst=g.hysteresis_pct)}")'''),
        Snippet("6. Set the pre-trigger",
                f"Third argument of CONF:ACQ: {pre:,} pre-trigger samples = {t.pre_trigger_time_s * 1e3:g} ms "
                f"({t.pre_trigger_pct:g} %). Multiple of 4, at most record length - 4. The digitizer ignores triggers "
                "until this many samples are stored, so do not fire the magnet earlier than this after INIT.",
                f'PRE_TRIGGER_SAMPLES = {pre}\ninst.write("{acq}")   # same command, see snippet 2'),
        Snippet("7. Configure channels and filters",
                "Per channel: range (+-V, 11 choices), coupling (DC/AC) and a 2-pole Bessel low-pass "
                "(LP_200_KHZ, LP_2_MHZ, LP_20_MHZ). Input impedance is fixed at 1 MOhm || 40 pF (no 50 Ohm). "
                "Ranges <= 2 V trip the input-protection relay above about 10 V - see the Instructions page.",
                chan_lines + f'\ninst.write("{SCPI["prot_off"]}")   # re-close protection relays before every INIT'),
        Snippet("8. Arm the digitizer",
                "INIT moves the digitizer from Idle to Wait-for-Arm (immediately armed with IMMediate arming). "
                "*OPC (non-query) sets the OPC bit when the acquisition has finished, which we poll in snippet 10.",
                f'''{fmt_lines}
inst.write("*ESE 1"); inst.write("*SRE 32")   # OPC -> status byte bit 5
t_init = time.monotonic()
inst.write("INIT")
inst.write("*OPC")'''),
        Snippet("9. Start the acquisition (trigger)",
                "Hardware trigger: fire the magnet / master pulse AFTER the pre-trigger fill time. "
                "Software trigger (bench tests): the TRIG command.",
                f'''time.sleep({t.pre_trigger_time_s + 0.05:.3f})      # pre-trigger fill time + margin
# external trigger: fire the master pulse now ...
# software trigger (bench tests only):
inst.write("{SCPI["trig_sw"]}")'''),
        Snippet("10. Wait for acquisition complete",
                "Poll the status byte (serial poll) - it never blocks the instrument. Bit 5 (ESB) + ESR bit 0 "
                "= OPC = record complete. Then read the error queue.",
                '''while True:
    if time.monotonic() - t_init > TRIGGER_TIMEOUT_S:
        inst.write("ABOR"); raise TimeoutError("no trigger")
    if inst.read_stb() & 0x20 and int(inst.query("*ESR?")) & 1:
        break
    time.sleep(0.05)
print(inst.query("SYST:ERR?"))'''),
        Snippet("11. Read data from all 4 channels",
                "FETCh returns the full record (pre- and post-trigger) as big-endian binary. "
                f"Format now: {cfg.transfer_format}. ADC16 -> volts = code * range / 32767; the code -32768 means "
                "'input-protection relay tripped' and is converted to NaN.",
                read_code),
        Snippet("12. Build the time axis",
                "FETCh sample 0 is the first POST-trigger sample, so the record starts at index -pre-trigger. "
                "t = 0 is the trigger event. The record preamble gives the real pre-trigger count and the "
                "latency between the trigger event and sample 0.",
                f'''rec = inst.query("{SCPI["rec_pre"]}").split(",")
pre = int(float(rec[2])); latency = float(rec[4])
N = len(data[1])
time_s = (np.arange(N) - pre) / {fs} + latency'''),
        Snippet("13. Save to .h5",
                "HDF5 with /data/time, /data/ch1..ch4 and metadata as attributes (needs h5py).",
                '''import h5py, json
with h5py.File("shot.h5", "w") as f:
    f.create_dataset("data/time", data=time_s, compression="gzip")
    for ch, v in data.items():
        f.create_dataset(f"data/ch{ch}", data=v, compression="gzip")
    f.attrs["sample_rate_hz"] = %d
    f.attrs["pre_trigger_samples"] = pre
    f.attrs["config_json"] = json.dumps(CONFIG)''' % fs),
        Snippet("14. Save to .npz",
                "One compressed NumPy archive; metadata as a JSON string.",
                '''np.savez_compressed("shot.npz", time=time_s, ch1=data[1], ch2=data[2], ch3=data[3], ch4=data[4],
                    metadata_json=json.dumps(CONFIG))'''),
        Snippet("15. Save to .csv",
                "One row per sample. CSV cannot hold structured metadata, so it goes into a JSON file next to it.",
                '''table = np.column_stack([time_s, data[1], data[2], data[3], data[4]])
np.savetxt("shot.csv", table, delimiter=",", header="time_s,ch1,ch2,ch3,ch4", comments="")
open("shot_metadata.json", "w").write(json.dumps(CONFIG, indent=2))'''),
        Snippet("16. Plot all channels versus time",
                "Four stacked panels sharing the time axis; the dashed line is the trigger (t = 0).",
                '''import matplotlib.pyplot as plt
fig, axes = plt.subplots(4, 1, sharex=True, figsize=(11, 8))
for ax, ch in zip(axes, (1, 2, 3, 4)):
    ax.plot(time_s * 1e3, data[ch], lw=0.7)
    ax.axvline(0, ls="--", c="k", lw=0.8)
    ax.set_ylabel(f"CH{ch} [V]"); ax.grid(alpha=0.3)
axes[-1].set_xlabel("time relative to trigger [ms]")
plt.show()'''),
    ]


_TEMPLATE = r'''#!/usr/bin/env python3
"""
Standalone acquisition script for the Agilent/Keysight L4534A digitizer.
Generated by @@SOFTWARE@@ on @@DATE@@

Experiment : @@EXPERIMENT@@   (shot @@SHOT@@)
Run        : python @@FILENAME@@             real digitizer
             python @@FILENAME@@ --dry-run   print the SCPI sequence only (no hardware needed)
Needs      : numpy, pyvisa + a VISA library; h5py for .h5; matplotlib for the plot (--no-plot to skip)

Sequence   : configure -> INIT (arm) -> wait for trigger -> FETCh -> time axis -> save -> plot
Every command is documented in the L4532A/34A User's Guide, chapter 6.
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

# ============================== 1. SETTINGS =====================================
VISA_ADDRESS = "@@VISA@@"          # find it with:  python -m pyvisa info   (LAN: TCPIP0::<ip>::inst0::INSTR)

CONFIG = @@CONFIG@@

SAMPLE_RATE = @@FS@@                   # Sa/s
RECORD_SAMPLES = @@N@@                 # samples per channel, incl. pre-trigger
PRE_TRIGGER_SAMPLES = @@PRE@@          # the digitizer ignores triggers until these are stored
TRIGGER_TIMEOUT_S = @@TIMEOUT@@
TRANSFER_FORMAT = "@@FORMAT@@"         # ADC16 (fastest) | REAL32 | REAL64
RANGES = @@RANGES@@                    # V, needed to convert ADC codes to volts
SAVE_DIR = Path(@@SAVEDIR@@)
BASENAME = "@@BASENAME@@"
SAVE_FORMATS = ("h5", "npz")           # any of: h5, npz, csv

# ====================== 2. CONFIGURATION COMMANDS ===============================
# (comment, command, required) - required commands abort the run if the instrument rejects them.
CONFIG_COMMANDS = @@COMMANDS@@

# ============================== 3. HELPERS ======================================
def drain_errors(inst):
    errors = []
    for _ in range(20):
        reply = inst.query("SYST:ERR?").strip()
        if reply.lstrip("+-").startswith("0"):
            break
        errors.append(reply)
    return errors


def send(inst, command, required=True):
    inst.write(command)
    errors = drain_errors(inst)
    if errors and required:
        raise RuntimeError(f"instrument rejected '{command}': {errors}")
    if errors:
        print(f"  warning, optional command rejected: {command}: {errors}")
    return not errors


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--dry-run", action="store_true", help="print the SCPI sequence and exit")
    ap.add_argument("--no-plot", action="store_true")
    args = ap.parse_args()

    if args.dry_run:
        print(f"# connect to {VISA_ADDRESS}")
        for comment, command, required in CONFIG_COMMANDS:
            print(f"{command:<62s} # {comment}{'' if required else ' (optional)'}")
        print("CHAN:ATTR:PROT (@1:4),OFF                                      # re-close protection relays")
        print("INIT ; *OPC                                                    # arm, OPC when record complete")
        print(f"# wait up to {TRIGGER_TIMEOUT_S} s, then FETCh {RECORD_SAMPLES:,} samples x {len(RANGES)} channels")
        return 0

    import pyvisa

    # ---- connect ------------------------------------------------------------
    rm = pyvisa.ResourceManager()
    inst = rm.open_resource(VISA_ADDRESS)
    inst.read_termination = "\n"
    inst.write_termination = "\n"
    inst.timeout = 5000
    print("connected:", inst.query("*IDN?").strip())

    # ---- configure -----------------------------------------------------------
    for comment, command, required in CONFIG_COMMANDS:
        print(f"  {command}")
        send(inst, command, required)

    # ---- arm -----------------------------------------------------------------
    inst.write("*ESE 1")
    inst.write("*SRE 32")                  # OPC -> status byte bit 5
    send(inst, "CHAN:ATTR:PROT (@1:4),OFF")   # a tripped protection relay stays tripped until switched off
    t_init = time.monotonic()
    inst.write("INIT")
    inst.write("*OPC")
    ready_after = PRE_TRIGGER_SAMPLES / SAMPLE_RATE + 0.05
    print(f"ARMED. Do not fire for {ready_after * 1e3:.0f} ms (pre-trigger fill) ...")
    if CONFIG["trigger"]["arm_source"] == "SOFTware":
        inst.write("ARM")
    if CONFIG["trigger"]["trigger_source"] == "SOFTware":
        time.sleep(ready_after)
        inst.write("TRIG")                 # software trigger
    print("waiting for the trigger ...")

    # ---- wait for completion (serial poll: never blocks the instrument) ---------
    limit = TRIGGER_TIMEOUT_S + RECORD_SAMPLES / SAMPLE_RATE
    while True:
        elapsed = time.monotonic() - t_init
        if elapsed > limit:
            inst.write("ABOR")
            raise TimeoutError(f"no trigger within {TRIGGER_TIMEOUT_S} s")
        if inst.read_stb() & 0x20 and int(inst.query("*ESR?")) & 1:
            break
        time.sleep(0.05)
    errors = drain_errors(inst)
    if errors:
        raise RuntimeError(f"instrument errors after INIT: {errors}")
    if elapsed < 0.95 * RECORD_SAMPLES / SAMPLE_RATE:
        raise RuntimeError("*OPC came back before a record could be complete - do not trust the data")
    print(f"acquisition complete after {elapsed:.3f} s")

    # ---- record preamble: real pre-trigger count and trigger latency ---------------
    pre, latency = PRE_TRIGGER_SAMPLES, 0.0
    try:
        rec = inst.query("FETC:WAV:REC:PRE? 1").split(",")
        pre, latency = int(float(rec[2])), float(rec[4])
    except Exception as exc:
        print("  preamble unavailable, using configured values:", exc)
        drain_errors(inst)

    # ---- fetch ---------------------------------------------------------------------
    dtype = {"ADC16": "h", "REAL32": "f", "REAL64": "d"}[TRANSFER_FORMAT]
    inst.timeout = 120_000
    data = {}
    for ch in (1, 2, 3, 4):
        if TRANSFER_FORMAT == "ADC16":
            inst.write(f"FETC:WAV:ADC? (@{ch})")
        else:
            inst.write(f"FETC:WAV:VOLT? (@{ch})")
        raw = inst.read_binary_values(datatype=dtype, is_big_endian=True, container=np.array)
        if TRANSFER_FORMAT == "ADC16":
            volts = raw.astype(np.float32) * np.float32(RANGES[ch] / 32767.0)
            volts[raw == -32768] = np.nan          # input-protection relay tripped
        else:
            volts = raw.astype(np.float32)
            volts[np.abs(raw) > 9e37] = np.nan
        if np.isnan(volts).any():
            print(f"  WARNING CH{ch}: {int(np.isnan(volts).sum())} invalid samples (protection relay tripped)")
        data[ch] = volts
        print(f"  CH{ch}: {len(volts):,} samples")

    # ---- time axis: t = 0 at the trigger event ------------------------------------
    n = len(data[1])
    time_s = (np.arange(n) - pre) / SAMPLE_RATE + latency

    # ---- save ---------------------------------------------------------------------
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    stem = SAVE_DIR / f"{BASENAME}_{datetime.now():%Y%m%d_%H%M%S}"
    meta = dict(CONFIG, pre_trigger_samples=pre, trigger_latency_s=latency, saved=datetime.now().isoformat())
    if "npz" in SAVE_FORMATS:
        np.savez_compressed(f"{stem}.npz", time=time_s, **{f"ch{k}": v for k, v in data.items()},
                            metadata_json=json.dumps(meta))
    if "h5" in SAVE_FORMATS:
        import h5py
        with h5py.File(f"{stem}.h5", "w") as f:
            f.create_dataset("data/time", data=time_s, compression="gzip")
            for k, v in data.items():
                f.create_dataset(f"data/ch{k}", data=v, compression="gzip")
            f.attrs["sample_rate_hz"] = SAMPLE_RATE
            f.attrs["pre_trigger_samples"] = pre
            f.attrs["config_json"] = json.dumps(meta)
    if "csv" in SAVE_FORMATS:
        table = np.column_stack([time_s] + [data[k] for k in (1, 2, 3, 4)])
        np.savetxt(f"{stem}.csv", table, delimiter=",", header="time_s,ch1,ch2,ch3,ch4", comments="")
        Path(f"{stem}_metadata.json").write_text(json.dumps(meta, indent=2))
    print("saved:", stem)

    # ---- plot ---------------------------------------------------------------------
    if not args.no_plot:
        import matplotlib.pyplot as plt
        fig, axes = plt.subplots(4, 1, sharex=True, figsize=(11, 8))
        for ax, ch in zip(axes, (1, 2, 3, 4)):
            ax.plot(time_s * 1e3, data[ch], lw=0.7)
            ax.axvline(0, ls="--", c="k", lw=0.8)
            ax.set_ylabel(f"CH{ch} [V]")
            ax.grid(alpha=0.3)
        axes[-1].set_xlabel("time relative to trigger [ms]")
        plt.show()
    inst.close()
    rm.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def generate_script(cfg: AcquisitionConfig, visa_address: str = "USB0::0x0957::0x1D18::MYXXXXXXXX::0::INSTR",
                    filename: str = "acquire_shot.py") -> str:
    """Return the complete standalone script for `cfg`."""
    t = cfg.timing
    ranges = {c.number: c.range_v for c in cfg.channels}
    base = (cfg.experiment.experiment_name.strip().replace(" ", "_") or "shot") + f"_shot{cfg.experiment.shot_id:03d}"
    repl = {
        "@@SOFTWARE@@": f"{SOFTWARE_NAME} {SOFTWARE_VERSION}",
        "@@DATE@@": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "@@EXPERIMENT@@": cfg.experiment.experiment_name,
        "@@SHOT@@": str(cfg.experiment.shot_id),
        "@@FILENAME@@": filename,
        "@@VISA@@": visa_address,
        "@@CONFIG@@": pprint.pformat(cfg.to_dict(), sort_dicts=False, width=100).replace("\n", "\n        "),
        "@@FS@@": f"{t.sample_rate:_d}",
        "@@N@@": f"{t.record_samples:_d}",
        "@@PRE@@": f"{t.pre_trigger_samples:_d}",
        "@@TIMEOUT@@": f"{cfg.trigger.timeout_s:g}",
        "@@FORMAT@@": cfg.transfer_format,
        "@@RANGES@@": repr(ranges),
        "@@SAVEDIR@@": repr(cfg.save_dir),
        "@@BASENAME@@": base,
        "@@COMMANDS@@": pprint.pformat(build_config_commands(cfg), width=110).replace("\n", "\n    "),
    }
    script = _TEMPLATE
    for k, v in repl.items():
        script = script.replace(k, v)
    return script
