# Instructions and concepts

## 1. How to use this program

**Home** has four buttons: *Start Acquisition*, *Instructions and Concepts* (this page), *Code Snippets / Hard-Code Mode* and *Exit*.
Tick **Demo mode** (Step 1, "Instrument") to try everything with a simulated digitizer and no hardware.

### Start Acquisition - three steps

| Step | What you do | What the program does |
|---|---|---|
| **1 Parameters** | Pick a preset (or edit), enter experiment / shot / operator, choose timing, trigger and channel settings. Read the **Validation** box (green = OK, yellow = warnings, red = errors). Press **Lock Parameters and Continue**. | Validates every value against the L4534A limits, shows a summary and locks the form. *Unlock / Edit* re-opens it. |
| **2 Acquisition** | The digitizer arms by itself after Lock (or press **ARM DIGITIZER** if you unticked auto-arm). When the banner is green, fire the magnet (or press SOFTWARE TRIGGER in bench mode). Choose file formats when asked. | Configures the digitizer, arms it, waits for the trigger, transfers the data, writes an automatic backup, then asks where to save. Everything runs in a background thread: the window never freezes. |
| **3 Visualization** | Inspect the four channels, toggle channels, zoom/pan, compute B(t) and Vxx/Vxy versus B, save a PNG, re-open older shots. | Plots the data in the original units with automatic ms / us / s axis. |

### Status colours

* **Green** - ready / configured. **Yellow** - armed, filling the pre-trigger buffer, waiting for the trigger, transferring.
* **Red** - acquiring, error, abort. **Blue** - transfer complete, saved.

### Arming is automatic - no timing needed

With **"Arm the digitizer automatically when I lock"** ticked (default), Lock configures and arms the digitizer; it then waits for your
master trigger (up to the trigger timeout). You press nothing and time nothing: arm first, fire whenever you are ready.

The banner is **yellow** while the digitizer stores the pre-trigger samples (e.g. 10 ms) and **green "READY"** afterwards.
That fill time is a property of the instrument: a trigger edge generated within that many ms *of arming* has no pre-trigger data to show and is
ignored. It only matters if the master pulse is produced right at the moment of arming, never in the normal "arm, wait, then fire" sequence.

### Confirmation dialogs

You are asked before: aborting, overwriting a file, unlocking parameters after a shot, arming again while the last shot is unsaved, and exiting while armed.

### Hard-code mode

*Code Snippets* shows the 16 basic operations as Python with your current numbers and a **Copy** button.
**Generate Standalone Acquisition Script** writes a complete, commented script to `scripts/generated/` that runs without the GUI
(`python acquire_....py`, or `--dry-run` to print the SCPI command sequence without any hardware).

## 2. Parameter reference (L4534A)

| Parameter | Meaning / limits |
|---|---|
| Sample rate | 1, 2, 5, 10, 20, 50, 100, 200, 500 kSa/s and 1, 2, 5, 10, 20 MSa/s (all channels share one rate). |
| Record duration | Samples per channel = duration x rate, rounded **up to a multiple of 4**, minimum 8, at most 32 MSa/channel (128 MSa with the deep-memory option): 1.6 s at 20 MSa/s. |
| Pre-trigger | Percent of the record before the trigger; multiple of 4 samples, at most record length - 4. |
| Hold-off | 0-10 s during which new triggers are ignored after a record (multi-trigger use). |
| Delay | 0-3600 s between the trigger and sample 0 (leave 0 for normal shots). |
| Arm source | When the digitizer starts looking for a trigger: *Immediate* (right after INIT, **use this**), External, Software, Timer. |
| Trigger source | *External* (Trig In/Out BNC), *Channel* (analog level crossing), *External OR channel*, *Software*, *Immediate*. |
| Slope | Rising / falling. One external slope applies to both external arm and external trigger (one BNC). |
| Trigger level / hysteresis | Channel trigger only: level in volts at the input, hysteresis in % of range. Level must stay inside 95 % of the range. |
| Trigger timeout | How long the program waits for the trigger after ARM before it aborts. |
| Range | +-0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128, 256 V. Use the smallest range that never clips. |
| Coupling | DC or AC (AC = -3 dB below about 10 Hz; distorts slow pulses). |
| Filter | 2-pole low-pass before the ADC: 200 kHz, 2 MHz or 20 MHz. |
| Units per volt / unit | Display and analysis scaling only. **Files always store raw volts.** |
| Transfer format | ADC16 (16-bit codes: fastest, lossless), REAL32, REAL64. |

**Not available on the L4534A** (so not offered): 50 ohm input, high-pass filter, vertical offset, averaging.
The input is 1 Mohm || 40 pF. One record per shot is supported by this GUI.

## 3. Concepts

**Sampling rate.** Samples per second. The sample spacing is dt = 1/fs (20 MSa/s -> 50 ns).

**Nyquist limit and aliasing.** A signal component above fs/2 is folded back to a false lower frequency and cannot be removed afterwards.
The analog low-pass filter acts *before* the ADC, so choose it below fs/2: at 20 MSa/s the 20 MHz filter is *above* Nyquist (the program warns); pick 2 MHz or 200 kHz. At 1 MSa/s use 200 kHz.

**Record length.** Total samples per channel = pre-trigger + post-trigger. Longer records take longer to transfer (ADC16: 2 bytes/sample/channel).

**Pre-trigger / post-trigger.** Samples stored *before* / *after* the trigger event. The trigger event is t = 0.

**Arm versus trigger.** *Arm* = "start watching for a trigger" (here: INIT with immediate arming). *Trigger* = "this is the moment t = 0". The digitizer accepts the trigger only after the pre-trigger samples are stored.

**Software trigger.** A command (the SOFTWARE TRIGGER button) starts the record: bench tests only. **External trigger.** A pulse on the Trig In/Out BNC (TTL, at most 5 Vpp, at least 200 ns wide). In this program the BNC is configured as input only, so the digitizer can never drive your master trigger line.

**Trigger level and slope.** For a channel trigger the record starts when the input crosses the level in the chosen direction. Hysteresis stops noise from retriggering.

**Hold-off.** Time after a record during which triggers are ignored.

**Input range and vertical resolution.** The ADC has 16 bits: one step = range / 32767 (+-2 V: 61 uV, +-16 V: 0.49 mV, +-256 V: 7.8 mV). Too small a range clips; too large a range wastes resolution.

**Input impedance.** 1 Mohm || 40 pF. A long cable plus a high-impedance source forms a low-pass and picks up noise; keep leads short and twisted/shielded.

**Coupling.** DC passes everything. AC blocks DC and slow signals (-3 dB near 10 Hz).

**Filtering.** Lower bandwidth = less noise but slower edges. A 200 kHz filter cannot show events faster than a few microseconds.

**Noise and grounding.** A pulsed magnet radiates strong fields. Use one ground reference, twisted pairs, keep loops small and away from the coil. The digitizer inputs are isolated and floating: each BNC shield may float +-40 Vpk relative to earth, and two shields must never differ by more than +-42 Vpk. Inputs must only connect to circuits isolated from AC mains (CAT I).

**Saturation / clipping.** A sample at the range limit is clipped; the program counts these and warns.

**Input-protection relay (ranges <= +-2 V).** If an input exceeds about +-10 V the relay disconnects the channel and every later sample is stored as an **overload** (code -32768); the program shows it as invalid (NaN) and warns "RELAY TRIPPED". Pulsed-field pick-up can easily reach this. The program re-closes the relays before every ARM, but the data of that shot is lost for that channel: use +-4 V or more when unsure.

**Shot-based acquisition.** One pulse = one record. You cannot repeat a shot, so the program writes an automatic backup right after the transfer, never overwrites files silently and keeps the shot in digitizer memory if the transfer fails (use *Retry data transfer*; do **not** arm again).

**Data storage formats.** `.h5` (HDF5: /data/time, /data/ch1..ch4 + metadata attributes, recommended), `.npz` (NumPy archive with JSON metadata), `.csv` (one row per sample + `_metadata.json`), `.txt` (tab separated, metadata as `#` header). Time is in seconds relative to the trigger; samples are raw volts.

## 4. Why pre-trigger matters in pulsed magnet experiments

A magnet pulse starts from zero field: the interesting physics begins at the trigger, but the **baseline before it** tells you the zero level and noise of every channel. With pre-trigger you can (1) subtract the DC offset of the pickup-coil signal before integrating it to B(t) (an uncorrected offset becomes a large linear drift in B), (2) measure the noise floor and any pick-up from the trigger itself, (3) confirm the sample voltages were stable before the pulse, and (4) see events that precede the trigger edge (switch bounce, relay noise). Without it the first part of the record is lost forever, because the shot cannot be repeated. Typical choice: 10-30 % of the record.
