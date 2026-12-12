"""
L4534ADigitizer - Agilent/Keysight L4532A/L4534A driver over VISA (USB, LAN/VXI-11, socket).

The flow follows the acquisition script that is known to work on the user's L4534A:

    open -> device clear -> *RST *CLS -> configure -> INIT -> *OPC? (blocks until the record is complete)
         -> FETCh:WAVeform:VOLTage? per channel (REAL,64, big-endian)

SCPI strings come from the "Agilent L4532A/34A 20 MSa/s Digitizer User's Guide" (ch. 6) and were
confirmed on the instrument where noted in digitiser/scpi.py. Every configuration command is
followed by SYST:ERR?, so a rejected command is reported by name instead of failing later.

Waiting for the shot
  * trigger source EXTernal / CHANnel / OR / IMMediate (real shots): the proven blocking `*OPC?` runs in a
    helper thread while the worker thread tracks time, shows ARMED_FILLING -> WAIT_TRIGGER and handles
    abort / timeout with a device clear. Nothing else talks to the instrument meanwhile.
  * trigger source SOFTware (bench tests): the parser must stay free to accept TRIG, so the status byte
    is serial-polled instead (*OPC + ESE/SRE).

The digitizer only accepts a trigger after the pre-trigger samples have been stored
("Armed" -> "Wait for Trigger", manual p.99); ARMED_FILLING covers that time.

Opening the instrument: a USB digitizer can be opened by one program at a time. `VI_ERROR_ALLOC` at
open_resource almost always means another process (often a second, hidden copy of this program or an
IDE console) still holds it. connect() takes a per-instrument lock so that case is reported precisely,
retries the open once, and explains what to close.
"""
from __future__ import annotations

import errno
import hashlib
import os
import re
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pyvisa
from pyvisa import constants
from pyvisa.errors import VisaIOError

from core.data_models import OVERLOAD_ADC, OVERLOAD_REAL, SAMPLE_RATES, ChannelConfig, TriggerConfig
from core.timebase import make_time_axis
from .scpi import SCPI
try:
    from .scpi import PROT_OFF_ALTERNATIVES
except ImportError:      # drop-in on an older scpi.py: define the relay-reset forms here
    PROT_OFF_ALTERNATIVES = ["CONF:CHAN:PROT (@1:4),OFF", "CONF:CHAN:PROT:REL (@1:4),0",
                             "CONF:CHAN:PROT:REL (@1:4),OFF"]
    SCPI["prot_off"] = PROT_OFF_ALTERNATIVES[0]
# Spelled exactly as in the script that works on the user's unit (the :DATA node is optional in the manual).
SCPI["fmt_real"] = "FORM:DATA:REAL REAL,{bits:d}"
from .base import (AcquisitionAbortedError, DataIntegrityError, DigitizerBase, DigitizerError,
                   InstrumentCommandError, NotConnectedError, State, STATUS_TEXT, StatusCallback,
                   TriggerTimeoutError)

DEFAULT_VISA_ADDRESS = "USB0::0x0957::0x1307::MY48000262::0::INSTR"   # the user's unit; Scan finds others
DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024
PRETRIG_MARGIN_S = 0.05            # added to the pre-trigger fill time before reporting READY (display only)
EARLY_OPC_TOLERANCE = 0.95
MAV_WAIT_S = 3.0                   # how long to wait for a query response before calling it "no response"
FETCH_MAV_WAIT_S = 5.0             # same, for the first (not yet proven) waveform fetch

ALLOC_HINT = (" This almost always means another program or a stuck session already holds the digitizer's USB "
              "connection. Close every other copy of this program (Task Manager > Details > end all pythonw.exe / "
              "python.exe), any Spyder/Jupyter/IDLE console that ran the digitizer, and Keysight Connection "
              "Expert / BenchVue. If it persists, unplug the USB cable for 10 s (or power-cycle the digitizer) and retry.")


class _InstrumentLock:
    """One holder per instrument address on this PC. The OS drops the lock when the process dies, so a crashed
    copy can never leave a stale lock. Contention is reported precisely; any other problem with the lock
    file is ignored (the lock is a diagnostic aid, it must never block a legitimate connection)."""

    def __init__(self, address: str):
        key = hashlib.md5(address.encode("utf-8")).hexdigest()[:12]
        self.path = os.path.join(tempfile.gettempdir(), f"l4534a_daq_{key}.lock")
        self._fh: Any = None

    def acquire(self) -> None:
        try:
            fh = open(self.path, "a+b")
        except OSError:
            return
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            holder = ""
            try:
                fh.seek(16)
                holder = fh.read(16).decode("ascii", "ignore").strip().strip("\x00")
            except OSError:
                pass
            fh.close()
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK, getattr(errno, "EDEADLOCK", errno.EDEADLK)):
                who = f"process {holder}" if holder else "another process"
                mine = holder == str(os.getpid())
                raise DigitizerError(
                    ("This program already has the digitizer open (disconnect it first)." if mine else
                     f"Another copy of this program ({who}) already has the digitizer open. Close it first "
                     "(Task Manager > Details > pythonw.exe / python.exe).")) from exc
            return                                    # some other lock problem: carry on without a lock
        try:
            fh.seek(16)
            fh.truncate(16)
            fh.write(str(os.getpid()).encode("ascii"))
            fh.flush()
        except OSError:
            pass
        self._fh = fh

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fh.close()
        except OSError:
            pass


class L4534ADigitizer(DigitizerBase):
    model = "Agilent/Keysight L4534A"

    def __init__(self, visa_address: str = DEFAULT_VISA_ADDRESS, *, backend: Optional[str] = None,
                 chunk_size: int = DEFAULT_CHUNK_SIZE, reset_on_connect: bool = False,
                 log_callback: Optional[Callable[[str], None]] = None):
        super().__init__(log_callback)
        self.visa_address = visa_address
        self.backend = backend or os.environ.get("L4534A_VISA_BACKEND") or None
        self.chunk_size = chunk_size
        self.reset_on_connect = reset_on_connect
        self.rm: Any = None
        self.inst: Any = None
        self._default_chunk = 20 * 1024
        self._lock = threading.RLock()
        self._instrument_lock = _InstrumentLock(visa_address)
        self._acq: Dict[str, int] = {}
        self._t_init = 0.0
        self._ready_after_s = 0.0
        self._min_complete_s = 0.0
        self._soft_sent = False
        self._fmt = "ADC16"
        self._prot_cmd: Optional[str] = None      # relay-reset form the firmware accepted
        self._blocking = True
        self._opc_thread: Optional[threading.Thread] = None
        self._opc_done = threading.Event()
        self._opc_error: Optional[BaseException] = None

    # ====================================================================== connection
    @staticmethod
    def list_resources(backend: Optional[str] = None) -> List[str]:
        backend = backend or os.environ.get("L4534A_VISA_BACKEND") or None
        rm = pyvisa.ResourceManager(backend) if backend else pyvisa.ResourceManager()
        try:
            return list(rm.list_resources())
        finally:
            rm.close()

    def _new_rm(self) -> Any:
        return pyvisa.ResourceManager(self.backend) if self.backend else pyvisa.ResourceManager()

    def _open_resource(self) -> Any:
        """open_resource with one retry on VI_ERROR_ALLOC (a stale session often clears after a moment)."""
        try:
            return self.rm.open_resource(self.visa_address)
        except VisaIOError as exc:
            if exc.error_code != constants.StatusCode.error_allocation:
                raise
        self._log("  open_resource: VI_ERROR_ALLOC - retrying once with a fresh VISA session ...")
        time.sleep(1.5)
        try:
            self.rm.close()
        except Exception:
            pass
        self.rm = self._new_rm()
        return self.rm.open_resource(self.visa_address)

    def connect(self) -> str:
        if self.state is not State.DISCONNECTED:
            return self.identity
        step = "instrument lock"
        try:
            self._instrument_lock.acquire()
        except DigitizerError:
            raise
        try:
            step = "ResourceManager"
            self.rm = self._new_rm()
            step = f"open_resource({self.visa_address})"
            self.inst = self._open_resource()
            step = "device clear"
            try:
                self.inst.clear()        # as in the proven script: flushes a stuck USB FIFO left by an earlier timeout
            except Exception as exc:
                self._log(f"  (device clear not performed: {exc.__class__.__name__})")
            step = "set termination/timeout"
            # NOTE: the large chunk size is applied for waveform reads only (see _read_block).
            self._default_chunk = self.inst.chunk_size
            self.inst.read_termination = "\n"
            self.inst.write_termination = "\n"
            self.inst.timeout = 5000
            step = "*IDN? query"
            self.identity = self.inst.query("*IDN?").strip()
        except Exception as exc:
            lib = repr(getattr(self.rm, "visalib", self.backend))
            self.disconnect()
            hint = ALLOC_HINT if ("VI_ERROR_ALLOC" in str(exc) and step.startswith("open_resource")) else ""
            raise DigitizerError(f"Connect failed at [{step}] using VISA backend {lib}: {exc}.{hint}") from exc
        self.state = State.IDLE
        if not re.search(r"L453[24]A", self.identity):
            self._log(f"WARNING: unexpected instrument identity: {self.identity}")
        if self.reset_on_connect:
            self._reset_instrument()
        else:
            self._write("*CLS")
        self._log(f"Connected: {self.identity}")
        return self.identity

    def disconnect(self) -> None:
        for obj in (self.inst, self.rm):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        self.inst = self.rm = None
        self.state = State.DISCONNECTED
        self._instrument_lock.release()

    # ====================================================================== raw I/O
    def _require(self) -> None:
        if self.inst is None or self.state is State.DISCONNECTED:
            raise NotConnectedError("Digitizer is not connected.")

    def _write(self, cmd: str) -> None:
        with self._lock:
            self._require()
            self.inst.write(cmd)

    def _query(self, cmd: str) -> str:
        with self._lock:
            self._require()
            return self.inst.query(cmd).strip()

    def _query_checked(self, cmd: str, wait_s: Optional[float] = None) -> str:
        """Query that cannot time out: after the write, wait for the 'message available' bit (status byte
        bit 4) before reading. A query the firmware does not understand therefore raises
        InstrumentCommandError at once instead of freezing the USB pipe for the VISA timeout."""
        wait_s = MAV_WAIT_S if wait_s is None else wait_s
        with self._lock:
            self._require()
            self.inst.write(cmd)
            t0 = time.monotonic()
            while True:
                if self.inst.read_stb() & 0x10:
                    return self.inst.read().strip()
                if time.monotonic() - t0 > wait_s:
                    break
                time.sleep(0.02)
        errors = self.read_errors()
        raise InstrumentCommandError(f"no response to '{cmd}'" + (f": {' | '.join(errors)}" if errors else ""))

    @staticmethod
    def _is_no_error(resp: str) -> bool:
        return re.match(r"\s*[+-]?0\s*(,|$)", resp) is not None

    def read_errors(self, limit: int = 20) -> List[str]:
        """Drain SYST:ERR?; returns real errors only."""
        errors: List[str] = []
        for _ in range(limit):
            try:
                resp = self._query("SYST:ERR?")
            except Exception as exc:
                errors.append(f'-999,"SYST:ERR? failed: {exc.__class__.__name__}"')
                break
            if self._is_no_error(resp):
                break
            errors.append(resp)
        return errors

    def _send(self, cmd: str, required: bool = True) -> bool:
        """Write a command, then check the error queue."""
        self._write(cmd)
        errors = self.read_errors()
        if errors:
            text = " | ".join(errors)
            if required:
                raise InstrumentCommandError(f"Instrument rejected '{cmd}': {text}")
            self._log(f"  WARNING optional command '{cmd}' rejected: {text}")
            return False
        self._log(f"  {cmd}")
        return True

    def _reset_instrument(self) -> None:
        """*RST + *CLS and wait for completion: a known starting state, exactly like the proven script."""
        with self._lock:
            self._require()
            old = self.inst.timeout
            self.inst.timeout = 20000
            try:
                self.inst.write("*RST")
                self.inst.write("*CLS")
                self.inst.query("*OPC?")
            finally:
                self.inst.timeout = old
        self._log("  *RST, *CLS (known starting state)")

    # ====================================================================== configuration
    def configure(self, cfg) -> None:
        self._require()
        self._reset_instrument()
        super().configure(cfg)

    def set_sample_rate(self, sample_rate: int) -> None:
        if sample_rate not in SAMPLE_RATES:
            raise DigitizerError(f"Unsupported sample rate {sample_rate}")
        self._acq["rate"] = int(sample_rate)

    def set_record_length(self, record_samples: int) -> None:
        if record_samples < 8 or record_samples % 4:
            raise DigitizerError("Record length must be a multiple of 4 and >= 8 samples")
        self._acq["samples"] = int(record_samples)

    def set_pre_trigger(self, pre_trigger_samples: int) -> None:
        if pre_trigger_samples < 0 or pre_trigger_samples % 4:
            raise DigitizerError("Pre-trigger samples must be a multiple of 4 and >= 0")
        self._acq["pre"] = int(pre_trigger_samples)

    def set_channel_settings(self, channel: ChannelConfig) -> None:
        if channel.enabled:
            rng, coup, filt = channel.range_v, channel.coupling, channel.filter_name
        else:                                   # unused channel: parked on the safest settings
            rng, coup, filt = 256.0, "DC", "LP_20_MHZ"
        self._send(SCPI["chan"].format(ch=channel.number, rng=rng, coupling=coup, filt=filt))

    def set_filter(self, channel: int, filter_name: str) -> None:
        self._send(SCPI["chan_filter"].format(ch=channel, filt=filter_name))

    def set_trigger_mode(self, arm_source: str, trigger_source: str, arm_timer_s: float = 0.0) -> None:
        self._send(SCPI["arm_src"].format(src=arm_source))
        if arm_source == "TIMer":
            self._send(SCPI["arm_timer"].format(t=arm_timer_s))
        self._send(SCPI["trig_src"].format(src=trigger_source))

    def set_trigger_source(self, trigger: TriggerConfig) -> None:
        ext_used = trigger.trigger_source in ("EXTernal", "OR") or trigger.arm_source == "EXTernal"
        if ext_used:
            self._send(SCPI["ext_slope"].format(slope=trigger.ext_slope))
        # Trig In/Out is ONE bidirectional BNC: make sure the digitizer never drives it.
        self._send(SCPI["trig_out"])
        if trigger.trigger_source not in ("CHANnel", "OR"):
            self._send(SCPI["ch_off"], required=False)

    def set_trigger_level(self, channel: int, level_v: float, slope: str, hysteresis_pct: float) -> None:
        self._send(SCPI["ch_edge"].format(ch=channel, level=level_v, slope=slope, hyst=hysteresis_pct))

    def set_transfer_format(self, fmt: str) -> None:
        self._fmt = fmt
        if fmt == "ADC16":
            self._send(SCPI["fmt_int"])
        elif fmt in ("REAL32", "REAL64"):
            self._send(SCPI["fmt_real"].format(bits=int(fmt[-2:])))
        else:
            raise DigitizerError(f"Unknown transfer format {fmt}")
        self._send(SCPI["fmt_bord"])

    def apply_configuration(self) -> None:
        t = self.cfg.timing if self.cfg else None
        self._send(SCPI["acq"].format(
            rate=self._acq["rate"], samples=self._acq["samples"], pre=self._acq["pre"],
            records=1, holdoff=t.holdoff_s if t else 0, delay=t.delay_s if t else 0))
        self._send(SCPI["ts_mode"], required=False)
        self._readback()

    def _readback(self) -> None:
        """Log what the instrument actually holds (never fatal, never blocks)."""
        for label, q in (("acquisition", SCPI["acq_q"]), ("byte order", SCPI["fmt_bord_q"])):
            try:
                self._log(f"  {label}: {self._query_checked(q)}")
            except Exception as exc:
                self._log(f"  {label}: <not available: {exc}>")

    # ====================================================================== acquisition
    def arm(self) -> None:
        self._require()
        cfg = self.cfg
        if cfg is None or not self._acq:
            raise DigitizerError("configure() must be called before arm()")
        self.abort_event.clear()
        self._soft_sent = False
        n, pre, fs = self._acq["samples"], self._acq["pre"], self._acq["rate"]
        self._ready_after_s = pre / fs + PRETRIG_MARGIN_S
        self._min_complete_s = n / fs
        self.channel_flags = {}
        self._blocking = cfg.trigger.trigger_source != "SOFTware"
        self._opc_error = None
        self._opc_done = threading.Event()
        self._opc_thread = None
        with self._lock:
            self.inst.timeout = 5000
            self._write("*CLS")
            if not self._blocking:
                self._write("*ESE 1")           # polling path: ESR bit 0 (OPC) -> STB bit 5 (ESB)
                self._write("*SRE 32")
            # A tripped input-protection relay stays tripped until switched OFF again (p.111).
            self._reset_protection_relays()
            self._t_init = time.monotonic()
            self._write(SCPI["init"])
            if not self._blocking:
                self._write("*OPC")
            if cfg.trigger.arm_source == "SOFTware":
                self._write(SCPI["arm_sw"])
        if self._blocking:
            self._start_opc_thread()
        self.state = State.ARMED_FILLING
        self._log("INIT sent: armed, filling pre-trigger buffer" +
                  (" (waiting with *OPC?)" if self._blocking else " (polling status byte)"))

    def _start_opc_thread(self) -> None:
        """The proven wait: `*OPC?` returns once the record is complete. It blocks, so it runs in a thread."""
        assert self.cfg is not None
        self.inst.timeout = int((self.cfg.trigger.timeout_s + self._min_complete_s + 15) * 1000)

        def run() -> None:
            try:
                self.inst.query("*OPC?")
            except BaseException as exc:          # noqa: BLE001 - reported by the waiting thread
                self._opc_error = exc
            finally:
                self._opc_done.set()

        self._opc_thread = threading.Thread(target=run, name="l4534a-opc", daemon=True)
        self._opc_thread.start()

    def _reset_protection_relays(self) -> None:
        """Switch the input-protection relays OFF (= inputs connected). Tries the documented forms in turn
        and remembers the one that works. Never blocks arming: if none is accepted a loud warning is logged
        (a channel that tripped earlier would then show up as overloaded after the shot)."""
        forms = ([self._prot_cmd] if self._prot_cmd else []) + [c for c in PROT_OFF_ALTERNATIVES if c != self._prot_cmd]
        rejected = []
        for cmd in forms:
            self._write(cmd)
            errors = self.read_errors()
            if not errors:
                if cmd != self._prot_cmd:
                    self._log(f"  {cmd}   (protection relays re-closed)")
                self._prot_cmd = cmd
                return
            rejected.append(f"{cmd} -> {' | '.join(errors)}")
        self._prot_cmd = None
        self._log("WARNING: could not re-close the input-protection relays; commands rejected: " + "; ".join(rejected)
                  + ". If a channel reads as overloaded after the shot, reset the relays from the instrument's "
                    "web interface or power-cycle it.")

    def start(self) -> None:
        """Software trigger (TRIGger[:IMMediate]); also forces an implicit arm (p.116)."""
        if self._blocking and self._opc_thread is not None and self._opc_thread.is_alive():
            raise DigitizerError("Software trigger is only available with trigger source = SOFTware: the digitizer is "
                                 "waiting for the hardware trigger and cannot accept commands now.")
        self._write(SCPI["trig_sw"])
        self._soft_sent = True
        self._log("Software trigger sent")

    def abort(self) -> None:
        self.abort_event.set()
        if self._opc_thread is not None and self._opc_thread.is_alive():
            return                       # the waiting worker thread cancels it with a device clear
        try:
            if self.inst is not None:
                self._write(SCPI["abort"])
        except Exception:
            pass
        if self.state not in (State.DISCONNECTED, State.COMPLETE):
            self.state = State.ABORTED

    def _state_now(self, elapsed: float) -> State:
        if elapsed < self._ready_after_s:
            return State.ARMED_FILLING
        trig = self.cfg.trigger.trigger_source if self.cfg else "EXTernal"
        if trig == "IMMediate" or self._soft_sent:
            return State.ACQUIRING
        return State.WAIT_TRIGGER

    def wait_acquisition_complete(self, timeout_s: float, status_callback: Optional[StatusCallback] = None) -> None:
        self._require()
        if self._blocking:
            self._wait_blocking(timeout_s, status_callback)
        else:
            self._wait_polling(timeout_s, status_callback)
        elapsed = time.monotonic() - self._t_init
        errors = self.read_errors()              # safe now: the instrument is idle
        if errors:
            raise InstrumentCommandError("Instrument reported errors after INIT: " + " | ".join(errors))
        if elapsed < EARLY_OPC_TOLERANCE * self._min_complete_s:
            raise DataIntegrityError(
                f"The instrument reported completion after {elapsed * 1e3:.1f} ms, but a {self._min_complete_s * 1e3:.1f} ms "
                "record cannot finish that fast: INIT probably did not start an acquisition. "
                "Do not trust the data.")
        self._read_preamble()
        self.state = State.COMPLETE
        if status_callback:
            status_callback(STATUS_TEXT[State.COMPLETE])

    def _announce(self, elapsed: float, last: Optional[State], cb: Optional[StatusCallback]) -> State:
        st = self._state_now(elapsed)
        if st is not last:
            self.state = st
            if cb:
                cb(STATUS_TEXT[st])
        return st

    def _wait_blocking(self, timeout_s: float, cb: Optional[StatusCallback]) -> None:
        limit = timeout_s + self._min_complete_s
        last: Optional[State] = None
        while not self._opc_done.wait(0.05):
            if self.abort_event.is_set():
                self._cancel_blocking()
                raise AcquisitionAbortedError("Acquisition aborted by user.")
            elapsed = time.monotonic() - self._t_init
            if elapsed > limit:
                self._cancel_blocking()
                raise TriggerTimeoutError(f"No trigger within {timeout_s:g} s of arming.")
            last = self._announce(elapsed, last, cb)
        self.inst.timeout = 5000
        err = self._opc_error
        if err is not None:
            if self.abort_event.is_set():
                self.state = State.ABORTED
                raise AcquisitionAbortedError("Acquisition aborted by user.")
            if isinstance(err, VisaIOError) and err.error_code == constants.StatusCode.error_timeout:
                self._cancel_blocking()
                raise TriggerTimeoutError(f"No trigger within {timeout_s:g} s of arming (VISA timeout).")
            raise DigitizerError(f"Waiting for completion (*OPC?) failed: {err}")

    def _cancel_blocking(self) -> None:
        """Abort a pending *OPC? the only way that works while the parser is blocked: device clear, then ABORt."""
        try:
            self.inst.clear()
        except Exception:
            pass
        self._opc_done.wait(3.0)
        try:
            self.inst.timeout = 5000
            self._write(SCPI["abort"])
        except Exception:
            pass
        self.disconnect()                        # release the session (state DISCONNECTED); the next ARM reconnects

    def _wait_polling(self, timeout_s: float, cb: Optional[StatusCallback]) -> None:
        last: Optional[State] = None
        limit = timeout_s + self._min_complete_s
        while True:
            if self.abort_event.is_set():
                self.state = State.ABORTED
                raise AcquisitionAbortedError("Acquisition aborted by user.")
            elapsed = time.monotonic() - self._t_init
            if elapsed > limit:
                self.abort()
                raise TriggerTimeoutError(f"No trigger / no completion within {timeout_s:g} s of arming.")
            with self._lock:                      # serial poll: no SCPI query while INIT runs
                stb = self.inst.read_stb()
                done = False
                if stb & 0x20:                    # ESB
                    done = bool(int(self.inst.query("*ESR?")) & 0x01)
            if done:
                return
            last = self._announce(elapsed, last, cb)
            time.sleep(0.05)

    # ---------------------------------------------------------------- preambles
    @staticmethod
    def _split(resp: str) -> List[str]:
        return [p.strip().strip('"') for p in resp.split(",")]

    def _read_preamble(self) -> None:
        """Acquisition + record preamble (p.164): completion status, errors, real pre-trigger count,
        trigger latency. Never fatal: if a query form differs we use the configured values."""
        n, pre = self._acq["samples"], self._acq["pre"]
        self.actual_record_samples, self.actual_pre_trigger_samples = n, pre
        self.trigger_latency_s = 0.0
        pre_info: Dict[str, Any] = {}
        try:
            a = self._split(self._query_checked(SCPI["acq_pre"]))
            pre_info.update(raw_acquisition=a, completion_status=a[3].upper() if len(a) > 3 else "?",
                            channels_with_error=int(float(a[5])) if len(a) > 5 else 0)
            r = self._split(self._query_checked(SCPI["rec_pre"]))
            pre_info["raw_record"] = r
            if len(r) >= 5:
                self.actual_record_samples = int(float(r[1]))
                self.actual_pre_trigger_samples = int(float(r[2]))
                self.trigger_latency_s = float(r[4])
                pre_info["trigger_source"] = r[6] if len(r) > 6 else None
        except Exception as exc:
            self._log(f"  WARNING: preamble not available ({exc}); using configured values")
        self.preamble = pre_info
        status = str(pre_info.get("completion_status", "NORM"))
        if status.startswith("ABOR") or status.startswith("NOIN"):
            raise DataIntegrityError(f"Acquisition did not complete normally (completion status: {status}).")
        if self.actual_record_samples != n:
            self._log(f"  WARNING: record holds {self.actual_record_samples:,} samples, expected {n:,}")
        self._log(f"  preamble: samples={self.actual_record_samples:,} pre={self.actual_pre_trigger_samples:,} "
                  f"latency={self.trigger_latency_s:.3e} s status={status}")

    # ====================================================================== data
    def get_timebase(self) -> np.ndarray:
        return make_time_axis(self.actual_record_samples, self.actual_pre_trigger_samples,
                              self._acq["rate"], self.trigger_latency_s)

    def _transfer_timeout_ms(self) -> int:
        bytes_per = {"ADC16": 2, "REAL32": 4, "REAL64": 8}[self._fmt]
        secs = 20 + self.actual_record_samples * bytes_per / 2e6        # >= 2 MB/s assumed worst case
        return int(min(max(secs, 30), 900) * 1000)

    def _read_block(self, command: str, datatype: str, gate: bool = False) -> np.ndarray:
        """Send a FETCh query and read the binary block. Starts at the configured chunk size and steps
        down on VI_ERROR_ALLOC (USBTMC). The query is written once; the allocation fails before any
        byte is consumed, so retrying only the read is safe. With gate=True the read starts only after the
        instrument signals a response (MAV); a command the firmware rejects then fails fast instead of timing out."""
        sizes = [s for s in dict.fromkeys((self.chunk_size, 1 << 20, 256 << 10, 64 << 10, self._default_chunk))
                 if s <= self.chunk_size]
        with self._lock:
            self._require()
            old_timeout = self.inst.timeout
            self.inst.timeout = self._transfer_timeout_ms()
            try:
                self.inst.write(command)
                if gate:
                    t0 = time.monotonic()
                    while not (self.inst.read_stb() & 0x10):
                        if time.monotonic() - t0 > FETCH_MAV_WAIT_S:
                            errors = self.read_errors()
                            raise InstrumentCommandError(f"no response to '{command}'" +
                                                         (f": {' | '.join(errors)}" if errors else ""))
                        time.sleep(0.02)
                last: Optional[Exception] = None
                for size in sizes:
                    self.inst.chunk_size = size
                    try:
                        values = self.inst.read_binary_values(datatype=datatype, is_big_endian=True,
                                                              container=np.array)
                    except VisaIOError as exc:
                        if exc.error_code != constants.StatusCode.error_allocation:
                            raise
                        self._log(f"  chunk_size {size:,} rejected (VI_ERROR_ALLOC), trying smaller")
                        last = exc
                        continue
                    if size != self.chunk_size:
                        self.chunk_size = size
                        self._log(f"  using chunk_size {size:,}")
                    return values
                raise last  # type: ignore[misc]
            finally:
                self.inst.chunk_size = self._default_chunk
                self.inst.timeout = old_timeout

    def read_all_channels(self, progress_callback=None):
        """Read every enabled channel, then close the VISA session - as the proven script does after every shot
        ("release VISA session handles even on error"). A failed transfer raises before this point, so the
        session stays open and the shot can still be read again (Retry data transfer)."""
        data = super().read_all_channels(progress_callback)
        self._log("  data transferred; closing the VISA session (reopened automatically for the next shot)")
        self.disconnect()
        return data

    def read_channel(self, channel_number: int) -> np.ndarray:
        self._require()
        if self._fmt == "ADC16":
            try:
                return self._fetch(channel_number, gate=True)
            except InstrumentCommandError as exc:
                # ADC16 fetch is not proven on this unit; REAL64 is (the user's working script uses it).
                self._log(f"  WARNING: ADC16 fetch not accepted ({exc}); switching to REAL64 for this session")
                self.set_transfer_format("REAL64")
                self.preamble["transfer_format_used"] = "REAL64 (ADC16 was not accepted)"
        return self._fetch(channel_number, gate=False)

    def _fetch(self, channel_number: int, gate: bool) -> np.ndarray:
        cfg_ch = self.cfg.channel(channel_number) if self.cfg else None
        rng = cfg_ch.range_v if cfg_ch else 256.0
        try:
            if self._fmt == "ADC16":
                codes = np.asarray(self._read_block(SCPI["fetch_adc"].format(ch=channel_number), "h", gate))
                overload = codes == OVERLOAD_ADC
                clipped = int(np.count_nonzero(np.abs(codes) >= 32767))
                volts = (codes.astype(np.float32) * np.float32(rng / 32767.0))
            else:
                dt = "f" if self._fmt == "REAL32" else "d"
                raw = np.asarray(self._read_block(SCPI["fetch_volt"].format(ch=channel_number), dt, gate))
                overload = ~np.isfinite(raw) | (np.abs(raw) >= 0.9 * OVERLOAD_REAL)
                volts = raw.astype(np.float32)
                clipped = int(np.count_nonzero(np.abs(volts[~overload]) >= 0.999 * rng))
                if np.any(~overload) and float(np.max(np.abs(volts[~overload]))) > 1e3:
                    raise DataIntegrityError(f"CH{channel_number}: values are not plausible volts - "
                                             "wrong byte order or data format (FORM:BORD / FORM:REAL).")
        except VisaIOError as exc:
            raise DigitizerError(f"CH{channel_number}: transfer failed ({exc}). Instrument errors: "
                                 f"{self.read_errors() or 'none'}") from exc
        volts[overload] = np.nan
        if len(volts) != self.actual_record_samples:
            raise DataIntegrityError(f"CH{channel_number}: received {len(volts):,} samples, expected "
                                     f"{self.actual_record_samples:,}.")
        flag: Dict[str, Any] = {"overload_samples": int(np.count_nonzero(overload)),
                                "clipped_samples": clipped, "error_mask": 0, "error_text": ""}
        if flag["overload_samples"] or (int(self.preamble.get("channels_with_error", 0)) >> (channel_number - 1)) & 1:
            try:
                parts = self._split(self._query_checked(SCPI["chan_err"].format(ch=channel_number)))
                flag["error_mask"] = int(float(parts[0]))
                flag["error_text"] = ",".join(parts[1:])
            except Exception:
                pass
        self.channel_flags[channel_number] = flag
        return volts