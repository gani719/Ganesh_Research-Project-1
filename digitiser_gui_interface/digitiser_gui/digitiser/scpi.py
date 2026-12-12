"""
SCPI command table for the Agilent/Keysight L4532A/L4534A (pyvisa-free so the GUI, the script
generator and the tests can all import it).

Page numbers refer to the "Agilent L4532A/34A 20 MSa/s Digitizer User's Guide" (L4534-90001),
chapter 6. These strings are the ONLY place command syntax lives; fix them here if your firmware
differs. `build_config_commands()` returns the whole configuration as an ordered command list -
the same list the generated hard-code script contains.
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from core.data_models import AcquisitionConfig

SCPI: Dict[str, str] = {
    # p.147  CONFigure:CHANnel[:ATTRibutes] (@list),range[,coupling[,filter]]
    "chan": "CONF:CHAN:ATTR (@{ch}),{rng:g},{coupling},{filt}",
    "chan_filter": "CONF:CHAN:FILT (@{ch}),{filt}",
    # p.147  overvoltage relay: ON/OFF (default OFF). Re-closed before every INIT.
    "prot_off": "CHAN:ATTR:PROT (@1:4),OFF",
    # p.148  CONFigure:ACQuisition rate,samples,pre,records,holdoff,delay
    "acq": "CONF:ACQ {rate:d},{samples:d},{pre:d},{records:d},{holdoff:g},{delay:g}",
    "acq_q": "CONF:ACQ?",
    # p.149  CONFigure:ARM:SOURce <source>[,<triggers per arm>]  (+ :TIMer <seconds>)
    "arm_src": "CONF:ARM:SOUR {src},1",
    "arm_timer": "CONF:ARM:SOUR:TIM {t:g}",
    # p.150  CONFigure:TRIGger:SOURce <source>
    "trig_src": "CONF:TRIG:SOUR {src}",
    # p.149/150  CONFigure:EXTernal[:INPut] <slope>   (one slope for external arm AND trigger)
    "ext_slope": "CONF:EXT:INP {slope}",
    # p.151  CONFigure:TRIGger:SOURce:CHANnel:EDGE (@ch),level[,slope[,hysteresis %]]
    "ch_edge": "CONF:TRIG:SOUR:CHAN:EDGE (@{ch}),{level:g},{slope},{hyst:g}",
    # p.153  CONFigure:TRIGger:SOURce:CHANnel:OFF ALL
    "ch_off": "CONF:TRIG:SOUR:CHAN:OFF ALL",
    # p.155  Trig In/Out: NONE,OFF = never drive the BNC, high-impedance input (case 1/2 table)
    "trig_out": "CONF:EXT:TRIG:OUTP NONE,OFF",
    # p.157  timestamp counter zeroed by every INITiate
    "ts_mode": "CONF:TRIG:TIM:MODE INIT",
    # p.133-135  data formats
    "fmt_int": "FORM:INT INT",
    "fmt_real": "FORM:REAL REAL,{bits:d}",
    "fmt_bord": "FORM:BORD NORM",
    "fmt_bord_q": "FORM:BORD?",
    # p.112-116  states: INITiate, ARM, TRIGger[:IMMediate], ABORt
    "init": "INIT",
    "arm_sw": "ARM",
    "trig_sw": "TRIG",
    "abort": "ABOR",
    # p.162-166  FETCh queries. Default <start> = first sample of the record, default
    # <count> = whole record, default record = 1  =>  full record incl. pre-trigger samples.
    "fetch_adc": "FETC:WAV:ADC? (@{ch})",
    "fetch_volt": "FETC:WAV:VOLT? (@{ch})",
    "acq_pre": "FETC:WAV:ACQ:PRE?",
    "rec_pre": "FETC:WAV:REC:PRE? 1",
    "chan_err": "FETC:WAV:CHAN:ERR? (@{ch}),1",
}




def build_config_commands(cfg: AcquisitionConfig) -> List[Tuple[str, str, bool]]:
    """Ordered (comment, command, required) tuples that configure the digitizer for `cfg`.
    `required=False` commands only log a warning if the instrument rejects them."""
    t, g = cfg.timing, cfg.trigger
    out: List[Tuple[str, str, bool]] = [("clear status and error queue", "*CLS", True)]
    for ch in cfg.channels:
        if ch.enabled:
            rng, coup, filt = ch.range_v, ch.coupling, ch.filter_name
            note = f"CH{ch.number} '{ch.label}': range, coupling, low-pass filter"
        else:
            rng, coup, filt = 256.0, "DC", "LP_20_MHZ"
            note = f"CH{ch.number} unused: parked on the safest settings"
        out.append((note, SCPI["chan"].format(ch=ch.number, rng=rng, coupling=coup, filt=filt), True))
    out.append(("arm source (triggers per arm = 1)", SCPI["arm_src"].format(src=g.arm_source), True))
    if g.arm_source == "TIMer":
        out.append(("arm timer", SCPI["arm_timer"].format(t=g.arm_timer_s), True))
    out.append(("trigger source", SCPI["trig_src"].format(src=g.trigger_source), True))
    if g.trigger_source in ("EXTernal", "OR") or g.arm_source == "EXTernal":
        out.append(("external slope (arm and trigger)", SCPI["ext_slope"].format(slope=g.ext_slope), True))
    out.append(("Trig In/Out: never drive the BNC (high-Z input)", SCPI["trig_out"], True))
    if g.trigger_source not in ("CHANnel", "OR"):
        out.append(("disable channel triggers", SCPI["ch_off"], False))
    else:
        out.append((f"channel edge trigger on CH{g.trigger_channel}",
                    SCPI["ch_edge"].format(ch=g.trigger_channel, level=g.level_v, slope=g.channel_slope,
                                           hyst=g.hysteresis_pct), True))
    if cfg.transfer_format == "ADC16":
        out.append(("data format: 16-bit integer ADC codes (fastest)", SCPI["fmt_int"], True))
    else:
        out.append(("data format: IEEE-754 float volts", SCPI["fmt_real"].format(bits=int(cfg.transfer_format[-2:])), True))
    out.append(("byte order: big-endian (NORMal)", SCPI["fmt_bord"], True))
    out.append(("sample rate, record length, pre-trigger, records, hold-off, delay",
                SCPI["acq"].format(rate=t.sample_rate, samples=t.record_samples, pre=t.pre_trigger_samples,
                                   records=1, holdoff=t.holdoff_s, delay=t.delay_s), True))
    out.append(("timestamp counter zeroed by every INIT", SCPI["ts_mode"], False))
    return out
