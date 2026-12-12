"""
MockDigitizer - simulates an L4534A shot with no hardware attached.

Behaves like the real instrument where it matters to the GUI:
  * arm -> pre-trigger fill (triggers ignored) -> wait for trigger -> acquire -> complete
  * a simulated "master trigger" fires `auto_fire_s` after the digitizer becomes ready
    (or call start() / press SOFTWARE TRIGGER for a software trigger)
  * 16-bit quantization per channel range, +-range clipping
  * optional input-protection-relay trip on ranges <= 2 V (samples after the trip -> NaN)

Signal model (all values are illustrative, not a calibration):
  B(t)   : 35 T pulse, B = Bpk * u^2 * exp(2(1-u)), u = t/tp, peak at tp = 9 ms (dB/dt starts at 0)
  CH1    : pickup, V = NA * dB/dt
  CH2    : Vxx  = I * (R0 + magnetoresistance(B)) + inductive pickup
  CH3    : Vxy  = I * RH * B + inductive pickup
  CH4    : excitation-current monitor with small ripple
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Dict, Optional

import numpy as np

from core.data_models import ChannelConfig, TriggerConfig
from core.timebase import make_time_axis
from .base import (AcquisitionAbortedError, DigitizerBase, DigitizerError, NotConnectedError,
                   State, STATUS_TEXT, StatusCallback, TriggerTimeoutError)


class MockDigitizer(DigitizerBase):
    model = "Mock L4534A (simulation)"

    def __init__(self, log_callback: Optional[Callable[[str], None]] = None, *,
                 auto_fire_s: Optional[float] = 2.0, time_scale: float = 1.0,
                 simulate_overload: bool = False, seed: Optional[int] = None,
                 peak_field_t: float = 35.0):
        super().__init__(log_callback)
        self.auto_fire_s = auto_fire_s
        self.time_scale = max(time_scale, 1e-3)
        self.simulate_overload = simulate_overload
        self.peak_field_t = peak_field_t
        self._rng = np.random.default_rng(seed)
        self._p: Dict[str, object] = {}
        self._channels: Dict[int, ChannelConfig] = {}
        self._soft = threading.Event()
        self._t_init = 0.0
        self._data: Dict[int, np.ndarray] = {}

    # ---- connection ----------------------------------------------------------
    def connect(self) -> str:
        self.identity = "MOCK,L4534A-SIMULATOR,0,1.0"
        self.state = State.IDLE
        self._log(f"Connected to {self.identity}")
        return self.identity

    def disconnect(self) -> None:
        self.state = State.DISCONNECTED

    def _require(self) -> None:
        if self.state is State.DISCONNECTED:
            raise NotConnectedError("Digitizer is not connected.")

    # ---- configuration ---------------------------------------------------------
    def set_sample_rate(self, sample_rate: int) -> None:
        self._p["fs"] = int(sample_rate)

    def set_record_length(self, record_samples: int) -> None:
        self._p["n"] = int(record_samples)

    def set_pre_trigger(self, pre_trigger_samples: int) -> None:
        self._p["pre"] = int(pre_trigger_samples)

    def set_trigger_mode(self, arm_source: str, trigger_source: str, arm_timer_s: float = 0.0) -> None:
        self._p["arm"], self._p["trig"] = arm_source, trigger_source

    def set_trigger_source(self, trigger: TriggerConfig) -> None:
        self._p["slope"] = trigger.ext_slope

    def set_trigger_level(self, channel: int, level_v: float, slope: str, hysteresis_pct: float) -> None:
        self._p["trig_ch"] = (channel, level_v, slope, hysteresis_pct)

    def set_filter(self, channel: int, filter_name: str) -> None:
        self._channels[channel].filter_name = filter_name

    def set_channel_settings(self, channel: ChannelConfig) -> None:
        self._channels[channel.number] = channel

    def set_transfer_format(self, fmt: str) -> None:
        self._p["fmt"] = fmt

    def apply_configuration(self) -> None:
        self._log(f"  mock config: fs={self._p['fs']:,} Sa/s, N={self._p['n']:,}, "
                  f"pre={self._p['pre']:,}, trigger={self._p['trig']}")

    # ---- acquisition -----------------------------------------------------------
    def arm(self) -> None:
        self._require()
        if not self._p:
            raise DigitizerError("configure() must be called before arm()")
        self.abort_event.clear()
        self._soft.clear()
        self._data = {}
        self._t_init = time.monotonic()
        self.state = State.ARMED_FILLING
        self._log("INIT (mock): armed, filling pre-trigger buffer")

    def start(self) -> None:
        """Software trigger. Accepted only once the pre-trigger buffer is full (like the instrument)."""
        self._require()
        self._soft.set()

    def abort(self) -> None:
        self.abort_event.set()
        if self.state not in (State.DISCONNECTED, State.COMPLETE):
            self.state = State.ABORTED

    def _sim_time(self) -> float:
        return (time.monotonic() - self._t_init) * self.time_scale

    def wait_acquisition_complete(self, timeout_s: float, status_callback: Optional[StatusCallback] = None) -> None:
        self._require()
        fs, n, pre = self._p["fs"], self._p["n"], self._p["pre"]
        t_ready = pre / fs + 0.05
        post = (n - pre) / fs
        trig = self._p["trig"]
        t_trig: Optional[float] = None
        last_state: Optional[State] = None

        def report(st: State) -> None:
            nonlocal last_state
            self.state = st
            if st is not last_state and status_callback:
                status_callback(STATUS_TEXT[st])
            last_state = st

        while True:
            if self.abort_event.is_set():
                self.state = State.ABORTED
                raise AcquisitionAbortedError("Acquisition aborted by user.")
            now = self._sim_time()
            if t_trig is None:
                if now < t_ready:
                    report(State.ARMED_FILLING)
                else:
                    report(State.WAIT_TRIGGER)
                    if trig == "IMMediate":
                        t_trig = now
                    elif trig == "SOFTware":
                        if self._soft.is_set():
                            t_trig = now
                    elif self.auto_fire_s is not None and now >= t_ready + self.auto_fire_s:
                        t_trig = now               # simulated master pulse / channel crossing
                    if self._soft.is_set() and t_trig is None:
                        t_trig = now               # software trigger overrides any source
                if t_trig is None and (time.monotonic() - self._t_init) > timeout_s:
                    self.abort()
                    raise TriggerTimeoutError(f"No trigger within {timeout_s:g} s.")
            else:
                report(State.ACQUIRING)
                if now >= t_trig + post:
                    break
            time.sleep(0.02)
        self.state = State.COMPLETE
        self.actual_record_samples, self.actual_pre_trigger_samples = n, pre
        self.trigger_latency_s = 0.0
        self.preamble = {"completion_status": "NORM", "channels_with_error": 0,
                         "samples_completed": n, "pre_trigger_samples": pre,
                         "trigger_source": trig, "simulated": True}
        self._synthesize()
        if status_callback:
            status_callback(STATUS_TEXT[State.COMPLETE])

    # ---- data -------------------------------------------------------------------
    def get_timebase(self) -> np.ndarray:
        return make_time_axis(self.actual_record_samples, self.actual_pre_trigger_samples,
                              self._p["fs"], self.trigger_latency_s)

    def _synthesize(self) -> None:
        n = self._p["n"]
        t = self.get_timebase()
        bpk, tp = self.peak_field_t, 9e-3
        on = t >= 0
        u = t[on] / tp
        b = np.zeros_like(t)
        db = np.zeros_like(t)
        b[on] = bpk * u ** 2 * np.exp(2.0 * (1.0 - u))
        db[on] = (bpk / tp) * 2.0 * u * (1.0 - u) * np.exp(2.0 * (1.0 - u))
        ind = 5e-3 if self.simulate_overload else 1e-4       # inductive pick-up in the sample leads
        i_exc, r0 = 1e-3, 100.0
        raw = {
            1: 5e-3 * db,                                                         # NA = 5e-3 m^2
            2: i_exc * r0 * (1 + 0.4 * (b / 35.0) ** 2) + ind * db,
            3: i_exc * 2.0 * b + ind * db,
            4: 1.0 * (1 + 2e-3 * np.sin(2 * np.pi * 5e3 * t)),
        }
        noise = {1: 2e-2, 2: 2e-4, 3: 2e-4, 4: 5e-4}
        for ch, v in raw.items():
            cfg = self._channels.get(ch)
            rng_v = cfg.range_v if cfg else 256.0
            v = v + self._rng.normal(0.0, noise[ch], size=n)
            flag = {"overload_samples": 0, "clipped_samples": 0, "error_mask": 0}
            if rng_v <= 2.0:                               # input-protection relay (ranges <= 2 V)
                over = np.flatnonzero(np.abs(v) > 10.0)
                if len(over):
                    k = int(over[0])
                    flag["overload_samples"] = n - k
                    flag["error_mask"] = 1
                    v = v.copy()
                    v[k:] = np.nan
            clipped = np.abs(v) >= rng_v
            flag["clipped_samples"] = int(np.count_nonzero(clipped))
            v = np.clip(v, -rng_v, rng_v)
            codes = np.round(np.nan_to_num(v) / rng_v * 32767.0)           # 16-bit quantization
            out = (codes * (rng_v / 32767.0)).astype(np.float32)
            out[~np.isfinite(v)] = np.nan
            self._data[ch] = out
            self.channel_flags[ch] = flag

    def read_channel(self, channel_number: int) -> np.ndarray:
        if self.state is not State.COMPLETE or channel_number not in self._data:
            raise DigitizerError("No completed acquisition to read from.")
        time.sleep(0.02 / self.time_scale)                 # mimic a short bus transfer
        return self._data[channel_number].copy()
