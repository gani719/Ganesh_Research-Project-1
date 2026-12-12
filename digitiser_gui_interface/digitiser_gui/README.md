# L4534A Pulsed-Magnet DAQ

Lab GUI for the **Agilent/Keysight L4534A** 4-channel, 20 MSa/s, 16-bit digitizer, built for **35 T pulsed-magnet transport
measurements** (dB/dt pickup, Vxx, Vxy, current monitor). PySide6 + pyqtgraph, a background acquisition thread (the window never
freezes), a hardware abstraction layer with a **simulated digitizer** for demos and tests, and a "hard-code mode" that generates a
standalone Python script for any parameter set.

The instrument commands (SCPI) come from the *Agilent L4532A/34A User's Guide* (ch. 6). They are checked against a simulated
instrument that enforces the same syntax, but **not yet against your hardware** - see "First run on the real instrument".

## Quick start

```bash
pip install -r requirements.txt        # PySide6, pyqtgraph, numpy, h5py, pyvisa, pytest
python main.py --demo                  # demo mode: simulated digitizer, no hardware
```

1. **Home -> Start Acquisition**. 2. Step 1: apply a preset, **Lock Parameters and Continue**. 3. The digitizer **arms automatically** on lock (checkbox next to the Lock button);
in demo mode a simulated master trigger fires a few seconds after the banner turns green. 4. Choose file formats. 5. Step 3: inspect the waveforms and the *Transport vs field* tab
(enter the pickup NA to get B(t)). Read **docs/user_guide.md** (also inside the GUI under *Instructions*) for the lab procedure.

## Switching from the simulator to the real digitizer

1. Install a VISA library: Keysight IO Libraries Suite (recommended) or NI-VISA; or `pip install pyvisa-py pyusb` (+ libusb) for a pure-Python stack.
2. In Step 1 untick **Demo mode**, press **Scan**, pick the instrument (Keysight vendor ID 0x0957 is listed first) or type a LAN address
   `TCPIP0::<ip>::inst0::INSTR`, press **Test connection**. LAN is recommended for large records.
3. Nothing else changes: the GUI talks only to `DigitizerBase`; `MockDigitizer` and `L4534ADigitizer` implement it.
   In code: `from digitiser import create_digitizer; dig = create_digitizer("l4534a", visa_address="...")`  (or `"mock"`).

## First run on the real instrument (acceptance test - do this once, no magnet)

The places that depend on the exact firmware behaviour are marked **VERIFY-ON-HARDWARE**:

| # | What | Where | How you will see a problem |
|---|---|---|---|
| 1 | Every command string in the table | `digitiser/scpi.py` | `Instrument rejected '<command>': -113 ...` names the command. The instrument's web interface *Command Monitor* shows the accepted form. |
| 2 | `*OPC` after `INIT` marks the end of the record | `vendor_digitizer.wait_acquisition_complete` | "`*OPC` returned after X ms but a Y ms record cannot complete" (the program refuses the data). |
| 3 | Preamble queries `FETC:WAV:ACQ:PRE?`, `FETC:WAV:REC:PRE? 1` (field order, trigger latency) | `_read_preamble` | A warning "preamble not available"; the configured values are used instead. |
| 4 | Channel-error query `FETC:WAV:CHAN:ERR? (@n),1` | `read_channel` | Only the extra error text is missing; overload detection itself uses the -32768 code. |
| 5 | `CHAN:ATTR:PROT (@1:4),OFF` (re-close protection relays) and `CONF:EXT:TRIG:OUTP NONE,OFF` | `arm`, `set_trigger_source` | Rejected command error (both are required commands). |
| 6 | Optional commands: `CONF:TRIG:TIM:MODE INIT`, `CONF:TRIG:SOUR:CHAN:OFF ALL` | `scpi.py` | Only a log warning. |

Then follow **docs/user_guide.md, section 2 (commissioning)**: bench trigger, pulse-generator trigger in the first ms after arming (pre-trigger fill), known DC levels.

## Project layout

```
digitiser_gui/
  main.py                    entry point (--demo, --dark, --light)
  requirements.txt  README.md
  config/   default_config.json  limits.json (memory option, thresholds)  user_settings.json (created at run time)
  digitiser/
    base.py                  DigitizerBase, exceptions, State enum, shared status texts
    scpi.py                  SCPI command table + build_config_commands()   (pyvisa-free, single source of truth)
    mock_digitizer.py        simulated shot: 35 T pulse, noise, 16-bit quantization, relay-trip simulation
    vendor_digitizer.py      L4534ADigitizer (pyvisa): connect, configure, arm, wait, fetch ADC16/REAL32/REAL64
  core/
    data_models.py           AcquisitionConfig (+ nested), AcquisitionResult, instrument constants
    validation.py            limits + lab-safety warnings (relay, Nyquist, memory, trigger)
    timebase.py              t = (i - pre)/fs + latency
    acquisition_runner.py    configure -> arm -> wait -> transfer -> result (Qt-free; stage-aware failures, transfer retry)
    file_io.py               .h5 .npz .csv .txt, atomic writes, overwrite guard, loaders
    plotting.py              time units, smoothing, baseline, B(t) integration (Qt-free)
    presets.py settings.py logging_utils.py
    snippets.py              16 code snippets + standalone script generator
  gui/
    main_window.py home_panel.py parameter_panel.py acquisition_panel.py plot_panel.py
    instructions_panel.py code_snippets_panel.py workers.py theme.py
  docs/     instructions.md (concepts, shown in the GUI)   user_guide.md (35 T procedure, troubleshooting)
  scripts/generated/         generated standalone scripts (example_acquire_shot.py included)
  examples/run_mock_acquisition.py
  tests/    unit + end-to-end tests (54)
  logs/ data/
```

## Architecture in one paragraph

The GUI (Qt main thread) never touches the instrument. `AcquisitionWorker` (QThread) runs `core.acquisition_runner.run_acquisition`, which drives a
`DigitizerBase`: `configure` -> `arm` (INIT) -> `wait_acquisition_complete` (serial-poll of the status byte, no SCPI query while INIT runs) -> `read_all_channels`.
Results come back by Qt signals. The same runner works headless (see `examples/run_mock_acquisition.py`). Safety behaviours: pre-trigger fill tracking
(yellow filling / green READY; auto-arm on lock), protection-relay re-arm before each INIT and overload flagging, Trig In/Out forced to input-only, automatic `.npz` backup,
atomic file writes, transfer retry without re-arming, confirmation dialogs (abort, overwrite, unlock after a shot, exit while armed).

## Hard-code mode

*Code Snippets* shows 16 snippets built from your current parameters. **Generate Standalone Acquisition Script** writes `scripts/generated/acquire_<experiment>_shot###_<time>.py`:
`python acquire_....py` (real hardware) or `python acquire_....py --dry-run` (prints the SCPI sequence only). An example is in `scripts/generated/example_acquire_shot.py`.

## Tests and test plan

Automated (`python -m pytest tests -q`, 54 tests, no hardware needed): time axis, validation, file I/O round trips and atomic writes, simulated shots (trigger, timeout, abort,
relay trip, transfer retry), the L4534A driver against a grammar-enforcing fake instrument (command order, ADC scaling, overload, chunk-size fallback, early-OPC guard),
generator output equals driver commands, the generated script end-to-end, and a headless GUI workflow (lock, arm, trigger, auto-save, save dialog, plots, abort, snippets, dark mode).

Manual test plan (once per installation): 1) demo shot, check files open (`.h5` in HDFView/h5py); 2) *Test connection*; 3) bench immediate-trigger shot; 4) pulse-generator trigger,
fired during and after the pre-trigger phase; 5) known DC levels and a 1 kHz sine on every channel (amplitude, units, time axis); 6) abort while armed, trigger timeout,
unplug the cable during a transfer (error + retry behaviour); 7) a low-field magnet shot with +-8 V ranges before the 35 T shot; 8) run the generated standalone script.

## Limits

Single-record shots only; no averaging, vertical offset, 50 ohm input or high-pass filter (the L4534A has none). The "READY" time is computed from the settings, not polled from the instrument.
Channel scale/unit and the pickup NA only affect display and analysis; files store raw volts plus all settings.
