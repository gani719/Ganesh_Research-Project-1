# User guide - 35 T pulsed-magnet transport measurements with the L4534A

This is the operating procedure for the GUI. Parameter values below are **starting points**: check ranges, pulse length
and wiring against your own magnet, sample and cryostat before the first real shot.

## 1. One-time setup (per computer)

1. Install Python 3.10+ and the packages: `pip install -r requirements.txt`.
2. Install a VISA library: **Keysight IO Libraries Suite** (recommended, installs with the instrument CD / download) or NI-VISA.
   Alternative without vendor software: `pip install pyvisa-py pyusb` (USB also needs *libusb*) - or simply use LAN.
3. Connect the digitizer by **LAN** (gigabit, fastest for large records; the IP is shown on the front panel when idle)
   or **USB**. Power it on and wait until the front panel shows *Idle*.
4. Start the program: `python main.py`. In Step 1 untick **Demo mode**, press **Scan**, select the instrument, press **Test connection**.
   LAN address form: `TCPIP0::<ip address>::inst0::INSTR`.

## 2. First-time commissioning (do this once, without the magnet)

1. **Test connection** must report the identity `...,L4534A,...` and an empty error queue.
2. Apply preset **Bench test - immediate trigger**, lock, ARM. A short record must arrive and plot.
   If a command is rejected, the message names the exact SCPI command and the instrument's error: send it to the maintainer
   (the command table is `digitiser/scpi.py`).
3. Apply **Bench test - external pulse generator**: connect a TTL pulse generator (<= 5 Vpp, >= 200 ns) to **Trig In/Out**, a 1 kHz sine
   (1 Vpp) to CH2. ARM, wait for *READY*, start the generator: the record must be centred on the pulse (the trigger is t = 0).
   Check that the signal amplitude and frequency are right in the plot.
4. Fire the pulse generator **during the first milliseconds after arming (yellow, pre-trigger fill)**: the trigger is ignored and the program keeps waiting. This proves the pre-trigger behaviour.
5. Measure a known DC voltage (a battery) on every channel and compare with the plot.
6. Repeat with **Generate Standalone Acquisition Script** and run `python <script> --no-plot`: it must produce the same kind of file.

## 3. Wiring and safety

* Master trigger from the pulse controller -> **Trig In/Out** BNC. TTL level, **never more than 5 Vpp**; pulse width at least 200 ns.
  The program configures the connector as an input only.
* CH1 dB/dt pickup coil, CH2 Vxx, CH3 Vxy, CH4 excitation-current monitor / auxiliary (rename in Step 1).
* Allowed input +-250 Vpk (transient +-400 Vpk). Each BNC shield may float +-40 Vpk relative to earth ground; two shields must not differ by more than
  +-42 Vpk. **Only connect to circuits that are isolated from AC mains.**
* Use one ground reference, twisted pairs, small loops, keep the digitizer and its cables away from the coil and the bank.
* Ranges <= +-2 V have an input-protection relay that disconnects the channel above about +-10 V for the rest of the shot. A transport channel on
  +-2 V can therefore be lost to inductive pick-up during the rise of the field. If you are not sure, start with +-8 V and reduce it only after
  looking at a low-field shot.
* Before disconnecting the digitizer from power, put it in its safe state (front-panel standby / `SYSTem:PRESet SAFE`) as described in the User's Guide.

## 4. Parameter recipe for a shot

| Item | Suggested start | Why |
|---|---|---|
| Run mode | **MAGNET SHOT** | Refuses immediate/software trigger so you cannot record before the pulse. |
| Sample rate | 2-20 MSa/s | Pulse features are ms-scale; high rate + a low-pass filter averages noise. 20 MSa/s x 50 ms = 1 M samples/channel. |
| Duration | Longer than the full pulse (rise + decay) plus margin | The pulse must fit inside the record. |
| Pre-trigger | 10-30 % | Baseline for offset and noise (see *Instructions*). |
| Trigger | External, rising, arm immediate | One master pulse = t = 0 for all channels. |
| Filter | 200 kHz or 2 MHz on all channels | Anti-alias and noise (20 MHz at 20 MSa/s violates Nyquist: the program warns). |
| Coupling | DC | AC distorts ms-scale pulses. |
| Ranges | Smallest that never clips; **>= 4 V** if the relay warning applies | Resolution = range/32767. |
| Pickup NA | Your calibrated N x A (m^2) | Needed for B(t). Enter the pickup's attenuator ratio as "units per volt" if you use one. |
| Trigger timeout | Longer than your charge-up time | The program waits this long after ARM. |
| Transfer | ADC16 | Fastest, lossless. |

Always fill **Experiment, Shot ID, Operator, Sample, Bank voltage** - they go into every file.

## 5. Shot procedure (checklist)

1. Step 1: apply the **35 T shot** preset (or load your saved parameters), set ranges / NA, read the **Validation** box and resolve every red item and every yellow warning you do not accept.
2. Check cables, trigger cable, grounding, sample and magnet status, **then** press **Lock Parameters and Continue**. Read the warnings dialog; this is your last parameter check.
3. The digitizer **arms by itself** (auto-arm is on by default; untick it next to the Lock button to arm with the ARM button instead). Status *ARMED*, banner yellow for the few ms of pre-trigger fill, then **green READY**.
4. Send the master trigger whenever you are ready, within the trigger timeout. There is nothing to time: arm first, fire after.
6. The master pulse arrives: *TRIGGERED - ACQUIRING* (red), then *TRANSFERRING DATA*, then *TRANSFER COMPLETE* (blue).
7. A backup `.npz` is written automatically to `<save dir>/<date>/`. Then choose the final formats (.h5 recommended) and the file name.
8. **Read any data-quality warning** (relay tripped, clipped samples). A tripped channel is lost for that shot.
9. Step 3: check the traces. The pickup signal should be quiet before t = 0 and the transport signals plausible. Use *Transport vs field* with your NA for B(t) and Vxx(B), Vxy(B).
10. Next shot: **Unlock / Edit Parameters**, adjust (the shot ID has already incremented), lock again.

**If the shot was missed** (trigger timeout, abort): nothing is stored; fix the cause and ARM again.
**If the transfer fails after the pulse**: the record is still in the digitizer. Press **Retry data transfer** - do **not** ARM again (INIT clears the memory).

## 6. Analysis hints

* **B(t)** = (1/NA) x integral of the pickup voltage dt. The program subtracts the pre-trigger mean first; an offset estimated from too few baseline samples causes drift.
  Compare the peak with the expected field (and with a calibrated reference) before trusting the number.
* **Vxx(B), Vxy(B)**: solid line = rising field, dashed = falling field. Differences between the two are inductive pick-up (proportional to dB/dt), eddy-current heating or sample heating.
  Symmetrising Vxy(B) and Vxx(B) (Vxy odd, Vxx even in B) is done in your own analysis, not here.
* Raw volts are stored. Divide by your excitation current (CH4 monitor) in your analysis.
* Files re-open in *Visualization -> Open previous shot* (.h5 / .npz).

## 7. Troubleshooting

| Message / symptom | Meaning and action |
|---|---|
| `Connect failed at [open_resource(...)]` | Wrong VISA address or the instrument is held by another program (close Keysight Connection Expert, web interface sessions). Use **Scan**. |
| `Connect failed at [*IDN? query]` ... `VI_ERROR_ALLOC` | USBTMC cannot allocate a large read buffer. This program does not use one for control queries. If it persists: use LAN or the `pyvisa-py` backend. |
| `Instrument rejected '<command>': -113,"Undefined header"` | That SCPI command is not understood by the firmware. Edit it in `digitiser/scpi.py`; the instrument's own Command Monitor (web interface) shows the accepted form. |
| `Trigger/acquisition timeout` | No trigger within the timeout. Check the master pulse level (TTL), slope, cable, and that you waited for READY. |
| Fired but nothing happened | You fired during the yellow phase: triggers are ignored until the pre-trigger buffer is full. Wait for READY. |
| `*OPC returned after ... ms but a ... record cannot complete` | INIT did not start an acquisition; do not trust data. Re-arm and report. |
| `INPUT-PROTECTION RELAY TRIPPED` | An input exceeded about +-10 V on a +-2 V (or smaller) range. Raise the range or reduce pick-up; data after the trip is NaN. |
| `samples at full scale (clipped)` | Range too small: raise it. |
| Data transfer failed, *Retry data transfer* visible | The shot is still in the digitizer: retry the transfer. |
| Windows blocks .h5 save: `missing dependency` | `pip install h5py`. |
| Plot is empty / flat | Channel not enabled in Step 1, or its toggle is off in Step 3. |

## 8. Limits of this software (read once)

* The SCPI strings are taken from the L4532A/34A User's Guide and tested against a simulated instrument that enforces the same syntax, **but not yet against your hardware**.
  Treat the first run (section 2) as the acceptance test.
* The pre-trigger "ready" time is computed from the settings (the instrument state is not polled); a margin of 50 ms is added.
* Single-record shots only; no averaging, no multi-record sequences, no vertical offset, no 50 ohm input (not features of this instrument).
* Time axis: t = (i - pre-trigger samples) / fs + trigger latency, where the latency (trigger event to sample 0) is read from the record preamble.
  The 20 MSa/s clock gives 50 ns granularity; absolute timing relative to your master pulse also depends on cable and trigger-comparator delays.
