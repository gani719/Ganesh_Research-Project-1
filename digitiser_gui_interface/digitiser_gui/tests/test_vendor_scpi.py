"""
Tests for L4534ADigitizer against a fake VISA instrument whose command grammar is taken from
the User's Guide. A command that does not match gets -113 "Undefined header" in the error queue,
exactly like the real instrument - so these tests also pin the SCPI strings to the manual syntax.
"""
import re
import time

import numpy as np
import pytest
import pyvisa
from pyvisa import constants
from pyvisa.errors import VisaIOError

from core.presets import preset_bench_immediate
from digitiser import vendor_digitizer as vd
from digitiser.base import (DataIntegrityError, DigitizerError, InstrumentCommandError, State)
from digitiser.vendor_digitizer import L4534ADigitizer

NUM = r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
FLT = r"LP_(?:20_MHZ|2_MHZ|200_KHZ)"
GRAMMAR = [re.compile(p, re.I) for p in [
    r"\*CLS", r"\*RST", r"\*ESE 1", r"\*SRE 32", r"\*OPC",
    rf"CONF:CHAN:ATTR \(@[1-4]\),{NUM},(?:DC|AC),{FLT}",
    rf"CONF:CHAN:FILT \(@[1-4]\),{FLT}",
    r"CHAN:ATTR:PROT \(@1:4\),(?:ON|OFF)",
    rf"CONF:ACQ \d+,\d+,\d+,1,{NUM},{NUM}",
    r"CONF:ARM:SOUR (?:IMMediate|EXTernal|SOFTware|TIMer),1",
    rf"CONF:ARM:SOUR:TIM {NUM}",
    r"CONF:TRIG:SOUR (?:EXTernal|IMMediate|SOFTware|CHANnel|OR)",
    r"CONF:EXT:INP (?:POSitive|NEGative)",
    rf"CONF:TRIG:SOUR:CHAN:EDGE \(@[1-4]\),{NUM},(?:POSitive|NEGative),{NUM}",
    r"CONF:TRIG:SOUR:CHAN:OFF ALL",
    r"CONF:EXT:TRIG:OUTP NONE,OFF",
    r"CONF:TRIG:TIM:MODE INIT",
    r"FORM:INT INT", r"FORM:REAL REAL,(?:32|64)", r"FORM:BORD NORM",
    r"INIT", r"ARM", r"TRIG", r"ABOR",
]]


class FakeInst:
    def __init__(self, n=10_000, pre=1_000, finish_after=0.15, codes=None, max_chunk=10**9, real=False):
        self.chunk_size, self.timeout = 20480, 5000
        self.read_termination = self.write_termination = None
        self.n, self.pre, self.finish_after, self.max_chunk, self.real = n, pre, finish_after, max_chunk, real
        self.codes = codes
        self.sent, self.errq, self.t0, self.last = [], [], None, ""
        self.range_of = {}

    # --- pyvisa-like API --------------------------------------------------------
    def write(self, cmd):
        self.sent.append(cmd)
        if cmd == "INIT":
            self.t0 = time.monotonic()
        m = re.match(r"CONF:CHAN:ATTR \(@(\d)\),(\S+?),", cmd)
        if m:
            self.range_of[int(m.group(1))] = float(m.group(2))
        if cmd.endswith("?") or cmd.startswith("FETC") or cmd.startswith("CONF:ACQ?"):
            self.last = cmd
            return
        if not any(g.fullmatch(cmd) for g in GRAMMAR):
            self.errq.append('-113,"Undefined header"')

    def query(self, cmd):
        self.sent.append(cmd)
        if cmd == "*IDN?":
            return "Agilent Technologies,L4534A,MY00000001,1.0\n"
        if cmd == "SYST:ERR?":
            return (self.errq.pop(0) if self.errq else '+0,"No error"') + "\n"
        if cmd == "*ESR?":
            return "+1\n"
        if cmd == "CONF:ACQ?":
            return f"20000000,{self.n},{self.pre},1,0,0\n"
        if cmd == "FORM:BORD?":
            return "NORM\n"
        if cmd == "FETC:WAV:ACQ:PRE?":
            return f"1,{self.n},{self.n},NORM,0,0,0.0\n"
        if cmd == "FETC:WAV:REC:PRE? 1":
            return f"1,{self.n},{self.pre},1.0E-02,3.0E-08,0,-2\n"
        if cmd.startswith("FETC:WAV:CHAN:ERR?"):
            return '1,"Channel error(s): Overvoltage protection activated."\n'
        self.errq.append('-113,"Undefined header"')
        return "\n"

    def read_stb(self):
        if self.t0 is not None and time.monotonic() - self.t0 >= self.finish_after:
            return 0x20
        return 0

    def read_binary_values(self, datatype, is_big_endian, container):
        if self.chunk_size > self.max_chunk:
            raise VisaIOError(constants.StatusCode.error_allocation)
        assert is_big_endian
        ch = int(re.search(r"\(@(\d)\)", self.last).group(1))
        if self.codes is not None:
            data = self.codes(ch, self.n)
        else:
            data = (np.sin(np.linspace(0, 6, self.n)) * 10000)
        if self.real:
            return container(data / 32767.0 * self.range_of.get(ch, 256.0))
        return container(np.asarray(data, dtype=np.int16))

    def close(self):
        pass


def make(inst, fmt="ADC16", **kw):
    dig = L4534ADigitizer("FAKE::INSTR", **kw)
    dig.inst, dig.state, dig.identity = inst, State.IDLE, "FAKE"
    cfg = preset_bench_immediate()          # 1 MSa/s, 10 ms, 10 % pre-trigger -> 10 000 / 1 000 samples
    cfg.transfer_format = fmt
    cfg.trigger.timeout_s = 5
    for c in cfg.channels:
        c.range_v = 4.0
    return dig, cfg


def run(dig, cfg):
    dig.configure(cfg)
    dig.arm()
    dig.wait_acquisition_complete(cfg.trigger.timeout_s)
    return dig.read_all_channels()


def test_every_command_matches_the_manual_grammar():
    inst = FakeInst()
    dig, cfg = make(inst)
    for src, extra in (("EXTernal", {}), ("CHANnel", {"trigger_channel": 2, "level_v": 0.5}), ("IMMediate", {})):
        cfg.trigger.trigger_source = src
        for k, v in extra.items():
            setattr(cfg.trigger, k, v)
        dig.configure(cfg)                      # raises InstrumentCommandError on any -113
    assert not inst.errq


def test_full_adc16_shot_scaling_timebase_and_command_order():
    inst = FakeInst()
    dig, cfg = make(inst)
    data = run(dig, cfg)
    assert sorted(data) == [1, 2, 3, 4] and len(data[1]) == 10_000
    # volts = code * range / 32767
    assert data[1][0] == pytest.approx(0.0, abs=1e-3)
    assert data[1].max() == pytest.approx(10000 * 4.0 / 32767.0, rel=2e-2)
    t = dig.get_timebase()
    assert t[1000] == pytest.approx(3e-8)                 # trigger latency from the record preamble
    assert t[1] - t[0] == pytest.approx(1e-6)
    sent = inst.sent
    assert "CONF:ACQ 1000000,10000,1000,1,0,0" in sent
    assert "CONF:EXT:TRIG:OUTP NONE,OFF" in sent          # Trig In/Out never driven
    assert "FORM:INT INT" in sent and "FORM:BORD NORM" in sent
    assert sent.index("CHAN:ATTR:PROT (@1:4),OFF") < sent.index("INIT")   # relay re-closed before INIT


def test_wrong_command_is_named_in_the_error():
    inst = FakeInst()
    dig, cfg = make(inst)
    cfg.transfer_format = "REAL64"
    old = vd.SCPI["fmt_real"]
    vd.SCPI["fmt_real"] = "FORM:DATA REAL,{bits:d}"       # the form the old driver used (invalid)
    try:
        with pytest.raises(InstrumentCommandError, match="FORM:DATA REAL,64"):
            dig.configure(cfg)
    finally:
        vd.SCPI["fmt_real"] = old


def test_overload_codes_become_nan_and_are_flagged():
    def codes(ch, n):
        a = np.full(n, 100.0)
        if ch == 2:
            a[6000:] = -32768
        return a
    inst = FakeInst(codes=codes)
    dig, cfg = make(inst)
    data = run(dig, cfg)
    assert np.isnan(data[2][6000:]).all() and not np.isnan(data[2][:6000]).any()
    f = dig.channel_flags[2]
    assert f["overload_samples"] == 4000 and f["error_mask"] == 1 and "Overvoltage" in f["error_text"]
    assert dig.channel_flags[1]["overload_samples"] == 0


def test_real32_path_and_overload_sentinel():
    def codes(ch, n):
        a = np.full(n, 1000.0)
        a[-10:] = 9.91e37 * 32767.0 / 4.0 if ch == 3 else 1000.0
        return a
    inst = FakeInst(codes=codes, real=True)
    dig, cfg = make(inst, fmt="REAL32")
    data = run(dig, cfg)
    assert "FORM:REAL REAL,32" in inst.sent
    assert np.isnan(data[3][-10:]).all() and dig.channel_flags[3]["overload_samples"] == 10


def test_early_opc_is_rejected():
    inst = FakeInst(finish_after=0.0)                     # OPC "completes" instantly: impossible for 10 ms
    dig, cfg = make(inst)
    cfg.timing.duration_ms = 100.0                        # 100 000 samples
    inst.n, inst.pre = 100_000, 10_000
    dig.configure(cfg)
    dig.arm()
    with pytest.raises(DataIntegrityError, match="did not start"):
        dig.wait_acquisition_complete(5)


def test_chunk_size_falls_back_on_alloc_error():
    inst = FakeInst(max_chunk=256 * 1024)
    dig, cfg = make(inst, chunk_size=4 * 1024 * 1024)
    data = run(dig, cfg)
    assert len(data[1]) == 10_000 and dig.chunk_size == 256 * 1024
    assert inst.chunk_size == 20480                       # restored for short queries


def test_software_trigger_command():
    inst = FakeInst()
    dig, cfg = make(inst)
    dig.start()
    assert inst.sent[-1] == "TRIG"


def test_connect_failure_names_the_step(monkeypatch):
    class RM:
        def open_resource(self, addr):
            raise VisaIOError(constants.StatusCode.error_resource_not_found)
        def close(self):
            pass
    monkeypatch.setattr(pyvisa, "ResourceManager", lambda *a, **k: RM())
    dig = L4534ADigitizer("USB0::BAD::INSTR")
    with pytest.raises(DigitizerError, match=r"Connect failed at \[open_resource"):
        dig.connect()
    assert dig.state is State.DISCONNECTED


def test_connect_does_not_apply_large_chunk(monkeypatch):
    inst = FakeInst()
    class RM:
        def open_resource(self, addr):
            return inst
        def close(self):
            pass
    monkeypatch.setattr(pyvisa, "ResourceManager", lambda *a, **k: RM())
    dig = L4534ADigitizer("X::INSTR", chunk_size=4 * 1024 * 1024)
    assert "L4534A" in dig.connect()
    assert inst.chunk_size == 20480 and inst.timeout == 5000 and inst.read_termination == "\n"
