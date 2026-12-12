"""STEP 1 - parameter selection."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QObject, QSignalBlocker, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

from core.data_models import (
    AcquisitionConfig, ChannelConfig, COUPLINGS, FILTERS, FILTER_LABELS, RANGES_V, RUN_MODES, SAMPLE_RATES,
    TRANSFER_FORMATS,
)
from core.presets import PRESETS
from core.settings import UserSettings
from core.validation import ValidationReport, validate_config
from .workers import FunctionWorker, start_worker
from . import theme

log = logging.getLogger("daq")

ARM_LABELS = {
    "IMMediate": "Immediate (armed right after INIT)",
    "EXTernal": "External pulse on Trig In/Out",
    "SOFTware": "Software (ARM command)",
    "TIMer": "Timer (arms after a delay)",
}
TRIG_LABELS = {
    "EXTernal": "External - master pulse on Trig In/Out",
    "CHANnel": "Channel edge (analog level)",
    "OR": "External OR channel edge",
    "SOFTware": "Software (button) - bench only",
    "IMMediate": "Immediate - bench only",
}
SLOPE_LABELS = {"POSitive": "Rising (+)", "NEGative": "Falling (-)"}


def fmt_rate(fs: int) -> str:
    if fs >= 1_000_000:
        return f"{fs / 1e6:g} MSa/s"
    return f"{fs / 1e3:g} kSa/s"


def config_summary(cfg: AcquisitionConfig) -> str:
    """Human-readable summary of a configuration (shown after locking and in the acquisition step)."""
    t, g, e = cfg.timing, cfg.trigger, cfg.experiment
    lines = [
        f"Experiment : {e.experiment_name}   shot {e.shot_id}   operator: {e.operator or '-'}",
        f"Sample     : {e.sample_name or '-'}   bank voltage: {e.bank_voltage or '-'}",
        f"Mode       : {cfg.run_mode}",
        f"Timing     : {fmt_rate(t.sample_rate)}  dt={1e9 / t.sample_rate:g} ns  record {t.record_samples:,} samples "
        f"({t.actual_duration_s * 1e3:g} ms)",
        f"Pre-trigger: {t.pre_trigger_samples:,} samples ({t.pre_trigger_time_s * 1e3:g} ms, {t.pre_trigger_pct:g} %)   "
        f"window {-t.pre_trigger_time_s * 1e3:g} .. {(t.post_trigger_samples / t.sample_rate) * 1e3:g} ms",
        f"Arm / trig : arm={g.arm_source}  trigger={g.trigger_source}  ext slope={g.ext_slope}  timeout={g.timeout_s:g} s",
    ]
    if g.trigger_source in ("CHANnel", "OR"):
        lines.append(f"Ch. trigger: CH{g.trigger_channel} {g.channel_slope} level {g.level_v:g} V  hysteresis {g.hysteresis_pct:g} %")
    lines.append(f"Transfer   : {cfg.transfer_format}   save dir: {cfg.save_dir}")
    lines.append("Channels   :")
    for c in cfg.channels:
        state = "ON " if c.enabled else "off"
        lines.append(f"  CH{c.number} {state} {c.label:<22s} +-{c.range_v:g} V  {c.coupling}  {FILTER_LABELS[c.filter_name]:<24s}"
                     f" -> {c.scale:g} {c.unit}/V")
    if cfg.pickup.enabled:
        lines.append(f"Pickup     : CH{cfg.pickup.channel}  NA={cfg.pickup.na_m2:g} m^2  polarity {cfg.pickup.polarity:+d}")
    return "\n".join(lines)


class _CallbackProxy(QObject):
    """Lives in the GUI thread; forwards worker signals to plain callables safely."""

    def __init__(self, ok: Any, err: Any, parent: QObject):
        super().__init__(parent)
        self._ok, self._err = ok, err

    @Slot(object)
    def on_ok(self, value: Any) -> None:
        self._ok(value)

    @Slot(str)
    def on_err(self, message: str) -> None:
        self._err(message)

    @Slot()
    def on_done(self) -> None:
        self.deleteLater()


class ParameterPanel(QWidget):
    config_locked = Signal(object)      # AcquisitionConfig
    config_unlocked = Signal()
    instrument_changed = Signal()       # demo mode / address / backend changed
    request_unlock_confirm = Signal()   # (unused hook for the main window)

    def __init__(self, settings: UserSettings, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.settings = settings
        self.locked = False
        self.result_exists = False          # set by the main window: unlocking then needs confirmation
        self._threads: List[Any] = []
        self._build_ui()
        self.write_config(PRESETS["35 T shot - external master trigger"]())
        self._restore_settings()
        self._schedule_update()

    # ------------------------------------------------------------------ UI construction
    @staticmethod
    def _dspin(lo: float, hi: float, dec: int, step: float, suffix: str = "", val: float = 0.0) -> QDoubleSpinBox:
        w = QDoubleSpinBox()
        w.setRange(lo, hi)
        w.setDecimals(dec)
        w.setSingleStep(step)
        w.setSuffix(suffix)
        w.setValue(val)
        w.setKeyboardTracking(False)
        return w

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll, 1)
        page = QWidget()
        scroll.setWidget(page)
        root = QVBoxLayout(page)

        # ---- instrument ---------------------------------------------------------------
        box = QGroupBox("Instrument")
        g = QGridLayout(box)
        self.demo_check = QCheckBox("Demo mode - simulated digitizer, no hardware needed")
        self.demo_check.setChecked(True)
        self.visa_combo = QComboBox()
        self.visa_combo.setEditable(True)
        self.visa_combo.setMinimumWidth(380)
        self.backend_combo = QComboBox()
        self.backend_combo.addItem("default VISA (Keysight IO Libraries / NI-VISA)", "")
        self.backend_combo.addItem("pyvisa-py (pure Python; needs libusb for USB)", "@py")
        self.scan_btn = QPushButton("Scan")
        self.test_btn = QPushButton("Test connection")
        self.conn_label = QLabel("")
        self.conn_label.setWordWrap(True)
        g.addWidget(self.demo_check, 0, 0, 1, 4)
        g.addWidget(QLabel("VISA address"), 1, 0)
        g.addWidget(self.visa_combo, 1, 1)
        g.addWidget(self.scan_btn, 1, 2)
        g.addWidget(self.test_btn, 1, 3)
        g.addWidget(QLabel("VISA backend"), 2, 0)
        g.addWidget(self.backend_combo, 2, 1)
        g.addWidget(self.conn_label, 3, 0, 1, 4)
        root.addWidget(box)

        # ---- everything below is locked together --------------------------------------
        self.form = QWidget()
        form_l = QVBoxLayout(self.form)
        form_l.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.form)

        # experiment
        eb = QGroupBox("Experiment / shot")
        el = QGridLayout(eb)
        self.exp_name = QLineEdit()
        self.shot_id = QSpinBox()
        self.shot_id.setRange(0, 999999)
        self.operator = QLineEdit()
        self.sample_name = QLineEdit()
        self.bank_voltage = QLineEdit()
        self.bank_voltage.setPlaceholderText("e.g. 4.5 kV")
        self.notes = QLineEdit()
        self.save_dir = QLineEdit()
        self.browse_btn = QPushButton("Browse...")
        for r, (label, w) in enumerate([("Experiment name", self.exp_name), ("Shot / run ID", self.shot_id),
                                        ("Operator", self.operator), ("Sample", self.sample_name),
                                        ("Capacitor bank voltage", self.bank_voltage)]):
            el.addWidget(QLabel(label), r // 2, (r % 2) * 2)
            el.addWidget(w, r // 2, (r % 2) * 2 + 1)
        el.addWidget(QLabel("Notes / comments"), 3, 0)
        el.addWidget(self.notes, 3, 1, 1, 3)
        el.addWidget(QLabel("Save directory"), 4, 0)
        el.addWidget(self.save_dir, 4, 1, 1, 2)
        el.addWidget(self.browse_btn, 4, 3)
        form_l.addWidget(eb)

        # timing
        tb = QGroupBox("Mode and timing")
        tl = QGridLayout(tb)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(RUN_MODES)
        self.rate_combo = QComboBox()
        for fs in SAMPLE_RATES:
            self.rate_combo.addItem(fmt_rate(fs), fs)
        self.duration = self._dspin(0.0004, 1_000_000, 3, 1.0, " ms", 50.0)
        self.pre_pct = self._dspin(0.0, 99.9, 1, 1.0, " %", 20.0)
        self.holdoff = self._dspin(0.0, 10.0, 6, 0.001, " s")
        self.delay = self._dspin(0.0, 3600.0, 6, 0.001, " s")
        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("font-family: monospace;")
        for c, (label, w) in enumerate([("Run mode", self.mode_combo), ("Sample rate", self.rate_combo),
                                        ("Record duration", self.duration), ("Pre-trigger", self.pre_pct),
                                        ("Trigger hold-off", self.holdoff), ("Trigger delay", self.delay)]):
            tl.addWidget(QLabel(label), c // 3, (c % 3) * 2)
            tl.addWidget(w, c // 3, (c % 3) * 2 + 1)
        tl.addWidget(self.info_label, 2, 0, 1, 6)
        form_l.addWidget(tb)

        # arm / trigger
        ab = QGroupBox("Arm and trigger")
        al = QGridLayout(ab)
        self.arm_combo = QComboBox()
        for k, v in ARM_LABELS.items():
            self.arm_combo.addItem(v, k)
        self.arm_timer = self._dspin(0.0, 3600.0, 3, 0.1, " s")
        self.trig_combo = QComboBox()
        for k, v in TRIG_LABELS.items():
            self.trig_combo.addItem(v, k)
        self.ext_slope = QComboBox()
        self.ch_slope = QComboBox()
        for k, v in SLOPE_LABELS.items():
            self.ext_slope.addItem(v, k)
            self.ch_slope.addItem(v, k)
        self.trig_ch = QComboBox()
        for n in range(1, 5):
            self.trig_ch.addItem(f"CH{n}", n)
        self.level = self._dspin(-256.0, 256.0, 4, 0.1, " V", 1.0)
        self.hyst = self._dspin(0.0, 100.0, 1, 0.5, " %", 2.0)
        self.timeout = self._dspin(0.1, 86400.0, 1, 10.0, " s", 180.0)
        rows = [("Arm source", self.arm_combo), ("Arm timer", self.arm_timer),
                ("Trigger source", self.trig_combo), ("Ext. slope (arm + trigger)", self.ext_slope),
                ("Trigger channel", self.trig_ch), ("Channel slope", self.ch_slope),
                ("Level (volts at input)", self.level), ("Hysteresis (% of range)", self.hyst),
                ("Trigger timeout", self.timeout)]
        for c, (label, w) in enumerate(rows):
            al.addWidget(QLabel(label), c // 2, (c % 2) * 2)
            al.addWidget(w, c // 2, (c % 2) * 2 + 1)
        al.addWidget(QLabel("Trigger hold-off, trigger delay and the external slope are real L4534A settings. "
                            "Trig In/Out accepts TTL up to 5 Vpp, pulses >= 200 ns; it is configured as input only."),
                     5, 0, 1, 4)
        form_l.addWidget(ab)

        # channels
        cb = QGroupBox("Channels")
        cl = QGridLayout(cb)
        for c, h in enumerate(["Use", "Ch", "Label", "Unit", "Units per volt", "Range (+-V)", "Coupling", "Low-pass filter"]):
            lab = QLabel(f"<b>{h}</b>")
            cl.addWidget(lab, 0, c)
        self.ch_widgets: Dict[int, Dict[str, Any]] = {}
        for n in range(1, 5):
            w: Dict[str, Any] = {
                "use": QCheckBox(), "label": QLineEdit(), "unit": QLineEdit(),
                "scale": self._dspin(-1e9, 1e9, 6, 1.0, "", 1.0), "range": QComboBox(),
                "coupling": QComboBox(), "filter": QComboBox(),
            }
            w["unit"].setMaximumWidth(70)
            for r in RANGES_V:
                w["range"].addItem(f"{r:g}", r)
            w["coupling"].addItems(COUPLINGS)
            for f in FILTERS:
                w["filter"].addItem(FILTER_LABELS[f], f)
            swatch = QLabel(f"<span style='color:{theme.CHANNEL_COLORS[n - 1]}'>&#9632;</span> CH{n}")
            cl.addWidget(w["use"], n, 0)
            cl.addWidget(swatch, n, 1)
            for c, key in enumerate(["label", "unit", "scale", "range", "coupling", "filter"], start=2):
                cl.addWidget(w[key], n, c)
            self.ch_widgets[n] = w
        note = QLabel("L4534A limits: input impedance is fixed 1 MOhm || 40 pF (no 50 Ohm); no high-pass filter "
                      "(AC coupling = -3 dB below 10 Hz); no vertical offset; no averaging mode (one record per shot); "
                      "'Units per volt' only scales the display and analysis - files always store raw volts. "
                      "Ranges <= 2 V: the protection relay trips above about 10 V.")
        note.setWordWrap(True)
        cl.addWidget(note, 5, 0, 1, 8)
        form_l.addWidget(cb)

        # analysis / transfer
        pb = QGroupBox("dB/dt pickup calibration (for B(t) and transport-vs-field plots) and transfer")
        pl = QGridLayout(pb)
        self.pickup_check = QCheckBox("Compute B(t) from a pickup coil")
        self.pickup_ch = QComboBox()
        for n in range(1, 5):
            self.pickup_ch.addItem(f"CH{n}", n)
        self.pickup_na = self._dspin(0.0, 1e6, 8, 1e-4, " m²")
        self.pickup_pol = QComboBox()
        self.pickup_pol.addItem("+1", 1)
        self.pickup_pol.addItem("-1", -1)
        self.transfer = QComboBox()
        self.transfer.addItem("ADC16 - 16-bit codes (fastest, lossless)", "ADC16")
        self.transfer.addItem("REAL32 - float volts", "REAL32")
        self.transfer.addItem("REAL64 - double volts (4x slower)", "REAL64")
        pl.addWidget(self.pickup_check, 0, 0, 1, 2)
        pl.addWidget(QLabel("Pickup channel"), 0, 2)
        pl.addWidget(self.pickup_ch, 0, 3)
        pl.addWidget(QLabel("Effective area x turns (NA)"), 1, 0)
        pl.addWidget(self.pickup_na, 1, 1)
        pl.addWidget(QLabel("Polarity"), 1, 2)
        pl.addWidget(self.pickup_pol, 1, 3)
        pl.addWidget(QLabel("Data transfer format"), 2, 0)
        pl.addWidget(self.transfer, 2, 1, 1, 3)
        form_l.addWidget(pb)

        # ---- validation + buttons (always enabled) ------------------------------------
        vb = QGroupBox("Validation")
        vl = QVBoxLayout(vb)
        self.validation_box = QPlainTextEdit()
        self.validation_box.setReadOnly(True)
        self.validation_box.setMaximumHeight(130)
        vl.addWidget(self.validation_box)
        root.addWidget(vb)

        bl = QHBoxLayout()
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(list(PRESETS))
        self.preset_btn = QPushButton("Apply preset")
        self.load_btn = QPushButton("Load parameters...")
        self.save_btn = QPushButton("Save parameters...")
        bl.addWidget(self.preset_combo)
        bl.addWidget(self.preset_btn)
        bl.addWidget(self.load_btn)
        bl.addWidget(self.save_btn)
        bl.addStretch(1)
        root.addLayout(bl)

        self.summary_box = QPlainTextEdit()
        self.summary_box.setReadOnly(True)
        self.summary_box.setMaximumHeight(240)
        self.summary_box.hide()
        root.addWidget(self.summary_box)
        root.addStretch(1)

        lb = QHBoxLayout()
        self.auto_arm_check = QCheckBox("Arm the digitizer automatically when I lock")
        self.auto_arm_check.setToolTip("Lock -> the digitizer is configured, armed and waits for your trigger. "
                                       "No button to press, no timing needed.")
        self.auto_arm_check.setChecked(True)
        self.unlock_btn = QPushButton("Unlock / Edit Parameters")
        self.unlock_btn.setEnabled(False)
        self.lock_btn = QPushButton("Lock Parameters and Continue")
        self.lock_btn.setObjectName("primary")
        lb.addWidget(self.auto_arm_check)
        lb.addStretch(1)
        lb.addWidget(self.unlock_btn)
        lb.addWidget(self.lock_btn)
        outer.addLayout(lb)

        # ---- wiring --------------------------------------------------------------------
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._refresh_derived)
        for w in self._all_inputs():
            if isinstance(w, QCheckBox):
                w.toggled.connect(self._schedule_update)
            elif isinstance(w, QComboBox):
                w.currentIndexChanged.connect(self._schedule_update)
            elif isinstance(w, QLineEdit):
                w.textChanged.connect(self._schedule_update)
            else:
                w.valueChanged.connect(self._schedule_update)
        self.demo_check.toggled.connect(self._instrument_changed)
        self.visa_combo.currentTextChanged.connect(self._instrument_changed)
        self.backend_combo.currentIndexChanged.connect(self._instrument_changed)
        self.browse_btn.clicked.connect(self._browse)
        self.scan_btn.clicked.connect(self._scan)
        self.test_btn.clicked.connect(self._test_connection)
        self.preset_btn.clicked.connect(self._apply_preset)
        self.load_btn.clicked.connect(self.load_file)
        self.save_btn.clicked.connect(self.save_file)
        self.lock_btn.clicked.connect(self.lock)
        self.unlock_btn.clicked.connect(self.unlock)

    def _all_inputs(self) -> List[QWidget]:
        ws: List[QWidget] = [self.exp_name, self.shot_id, self.operator, self.sample_name, self.bank_voltage,
                             self.notes, self.save_dir, self.mode_combo, self.rate_combo, self.duration, self.pre_pct,
                             self.holdoff, self.delay, self.arm_combo, self.arm_timer, self.trig_combo,
                             self.ext_slope, self.ch_slope, self.trig_ch, self.level, self.hyst, self.timeout,
                             self.pickup_check, self.pickup_ch, self.pickup_na, self.pickup_pol, self.transfer]
        for d in self.ch_widgets.values():
            ws.extend(d.values())
        return ws

    # ------------------------------------------------------------------ config <-> widgets
    def read_config(self) -> AcquisitionConfig:
        cfg = AcquisitionConfig()
        cfg.run_mode = self.mode_combo.currentText()
        e = cfg.experiment
        e.experiment_name = self.exp_name.text().strip() or "shot"
        e.shot_id = self.shot_id.value()
        e.operator = self.operator.text().strip()
        e.sample_name = self.sample_name.text().strip()
        e.bank_voltage = self.bank_voltage.text().strip()
        e.notes = self.notes.text().strip()
        cfg.save_dir = self.save_dir.text().strip() or "data"
        t = cfg.timing
        t.sample_rate = int(self.rate_combo.currentData())
        t.duration_ms = self.duration.value()
        t.pre_trigger_pct = self.pre_pct.value()
        t.holdoff_s = self.holdoff.value()
        t.delay_s = self.delay.value()
        g = cfg.trigger
        g.arm_source = self.arm_combo.currentData()
        g.arm_timer_s = self.arm_timer.value()
        g.trigger_source = self.trig_combo.currentData()
        g.ext_slope = self.ext_slope.currentData()
        g.channel_slope = self.ch_slope.currentData()
        g.trigger_channel = int(self.trig_ch.currentData())
        g.level_v = self.level.value()
        g.hysteresis_pct = self.hyst.value()
        g.timeout_s = self.timeout.value()
        cfg.channels = []
        for n in range(1, 5):
            w = self.ch_widgets[n]
            cfg.channels.append(ChannelConfig(
                n, w["use"].isChecked(), w["label"].text().strip() or f"CH{n}", w["unit"].text().strip() or "V",
                w["scale"].value() or 1.0, float(w["range"].currentData()), w["coupling"].currentText(),
                w["filter"].currentData()))
        p = cfg.pickup
        p.enabled = self.pickup_check.isChecked()
        p.channel = int(self.pickup_ch.currentData())
        p.na_m2 = self.pickup_na.value()
        p.polarity = int(self.pickup_pol.currentData())
        cfg.transfer_format = self.transfer.currentData()
        return cfg

    @staticmethod
    def _set_combo(combo: QComboBox, data: Any) -> None:
        i = combo.findData(data)
        if i >= 0:
            combo.setCurrentIndex(i)

    def write_config(self, cfg: AcquisitionConfig) -> None:
        blockers = [QSignalBlocker(w) for w in self._all_inputs()]
        try:
            self.mode_combo.setCurrentText(cfg.run_mode)
            e = cfg.experiment
            self.exp_name.setText(e.experiment_name)
            self.shot_id.setValue(e.shot_id)
            self.operator.setText(e.operator)
            self.sample_name.setText(e.sample_name)
            self.bank_voltage.setText(e.bank_voltage)
            self.notes.setText(e.notes)
            self.save_dir.setText(cfg.save_dir)
            t = cfg.timing
            self._set_combo(self.rate_combo, t.sample_rate)
            self.duration.setValue(t.duration_ms)
            self.pre_pct.setValue(t.pre_trigger_pct)
            self.holdoff.setValue(t.holdoff_s)
            self.delay.setValue(t.delay_s)
            g = cfg.trigger
            self._set_combo(self.arm_combo, g.arm_source)
            self.arm_timer.setValue(g.arm_timer_s)
            self._set_combo(self.trig_combo, g.trigger_source)
            self._set_combo(self.ext_slope, g.ext_slope)
            self._set_combo(self.ch_slope, g.channel_slope)
            self._set_combo(self.trig_ch, g.trigger_channel)
            self.level.setValue(g.level_v)
            self.hyst.setValue(g.hysteresis_pct)
            self.timeout.setValue(g.timeout_s)
            for c in cfg.channels:
                w = self.ch_widgets[c.number]
                w["use"].setChecked(c.enabled)
                w["label"].setText(c.label)
                w["unit"].setText(c.unit)
                w["scale"].setValue(c.scale)
                self._set_combo(w["range"], c.range_v)
                w["coupling"].setCurrentText(c.coupling)
                self._set_combo(w["filter"], c.filter_name)
            p = cfg.pickup
            self.pickup_check.setChecked(p.enabled)
            self._set_combo(self.pickup_ch, p.channel)
            self.pickup_na.setValue(p.na_m2)
            self._set_combo(self.pickup_pol, p.polarity)
            self._set_combo(self.transfer, cfg.transfer_format)
        finally:
            del blockers
        self._schedule_update()

    # ------------------------------------------------------------------ live feedback
    def _schedule_update(self, *_: Any) -> None:
        self._timer.start(150)

    def _refresh_derived(self) -> None:
        cfg = self.read_config()
        t = cfg.timing
        mb = t.record_samples * {"ADC16": 2, "REAL32": 4, "REAL64": 8}[cfg.transfer_format] * max(len(cfg.enabled_channels), 1) / 1e6
        self.info_label.setText(
            f"{t.record_samples:,} samples/ch | dt = {1e9 / t.sample_rate:g} ns | actual duration {t.actual_duration_s * 1e3:g} ms\n"
            f"pre-trigger {t.pre_trigger_samples:,} samples = {t.pre_trigger_time_s * 1e3:g} ms | "
            f"window {-t.pre_trigger_time_s * 1e3:g} .. {t.post_trigger_samples / t.sample_rate * 1e3:g} ms | "
            f"transfer ~{mb:,.1f} MB | triggers are accepted {t.pre_trigger_time_s * 1e3:.0f} ms after arming (pre-trigger fill)")
        g = cfg.trigger
        self.arm_timer.setEnabled(g.arm_source == "TIMer")
        ch_trig = g.trigger_source in ("CHANnel", "OR")
        for w in (self.trig_ch, self.ch_slope, self.level, self.hyst):
            w.setEnabled(ch_trig)
        self.ext_slope.setEnabled(g.trigger_source in ("EXTernal", "OR") or g.arm_source == "EXTernal")
        for w in (self.pickup_ch, self.pickup_na, self.pickup_pol):
            w.setEnabled(cfg.pickup.enabled)
        for n, w in self.ch_widgets.items():
            for key in ("label", "unit", "scale", "range", "coupling", "filter"):
                w[key].setEnabled(w["use"].isChecked())
        self._show_report(validate_config(cfg))

    def _show_report(self, rep: ValidationReport) -> None:
        self.validation_box.setPlainText(rep.text() or "All parameters valid.")
        self.lock_btn.setEnabled(rep.ok and not self.locked)
        colour = theme.GREEN if rep.ok and not rep.warnings else (theme.YELLOW if rep.ok else theme.RED)
        self.validation_box.setStyleSheet(f"border: 2px solid {colour};")

    # ------------------------------------------------------------------ instrument box
    def instrument_settings(self) -> Dict[str, Any]:
        return {"demo": self.demo_check.isChecked(), "visa_address": self.visa_combo.currentText().strip(),
                "backend": self.backend_combo.currentData() or None}

    def _instrument_changed(self, *_: Any) -> None:
        demo = self.demo_check.isChecked()
        for w in (self.visa_combo, self.backend_combo, self.scan_btn):
            w.setEnabled(not demo)
        self.instrument_changed.emit()

    def _run_async(self, fn: Any, ok: Any, err: Any) -> None:
        """Run fn() in a thread; ok(result) / err(message) are called in the GUI thread (via a proxy QObject -
        connecting a signal straight to a plain function would run it in the worker thread)."""
        worker = FunctionWorker(fn)
        proxy = _CallbackProxy(ok, err, self)
        worker.succeeded.connect(proxy.on_ok)
        worker.errored.connect(proxy.on_err)
        worker.done.connect(proxy.on_done)
        self._threads.append(start_worker(worker, self))
        self._threads = self._threads[-8:]          # keep only recent references

    def _scan(self) -> None:
        backend = self.backend_combo.currentData() or None
        self.conn_label.setText("Scanning VISA resources ...")
        self.scan_btn.setEnabled(False)

        def fn() -> List[str]:
            from digitiser.vendor_digitizer import L4534ADigitizer
            return L4534ADigitizer.list_resources(backend)

        def ok(found: List[str]) -> None:
            self.scan_btn.setEnabled(True)
            keysight = [r for r in found if "0x0957" in r] + [r for r in found if "0x0957" not in r]
            current = self.visa_combo.currentText()
            self.visa_combo.clear()
            self.visa_combo.addItems(keysight)
            if keysight:
                self.visa_combo.setCurrentIndex(0)
            else:
                self.visa_combo.setEditText(current)
            self.conn_label.setText(f"Found {len(found)} VISA resource(s): " + (", ".join(found) or "none") +
                                    ("" if found else "  - check USB/LAN cable, power, IO Libraries / pyvisa-py backend."))
            log.info("VISA scan: %s", found)

        def err(msg: str) -> None:
            self.scan_btn.setEnabled(True)
            self.conn_label.setText(f"VISA scan failed: {msg}")
            log.error("VISA scan failed: %s", msg)

        self._run_async(fn, ok, err)

    def _test_connection(self) -> None:
        s = self.instrument_settings()
        if s["demo"]:
            self.conn_label.setText("Demo mode: the simulated digitizer is always available.")
            return
        self.conn_label.setText(f"Connecting to {s['visa_address']} ...")
        self.test_btn.setEnabled(False)

        def fn() -> str:
            from digitiser import create_digitizer
            dig = create_digitizer("l4534a", visa_address=s["visa_address"], backend=s["backend"])
            try:
                ident = dig.connect()
                errors = dig.read_errors()             # type: ignore[attr-defined]
                return ident + (f"   (error queue: {errors})" if errors else "")
            finally:
                dig.disconnect()

        def ok(text: str) -> None:
            self.test_btn.setEnabled(True)
            self.conn_label.setText(f"Connected OK: {text}")
            self.conn_label.setStyleSheet(f"color: {theme.GREEN};")
            log.info("Test connection OK: %s", text)

        def err(msg: str) -> None:
            self.test_btn.setEnabled(True)
            self.conn_label.setText(f"Connection FAILED: {msg}")
            self.conn_label.setStyleSheet(f"color: {theme.RED};")
            log.error("Test connection failed: %s", msg)

        self._run_async(fn, ok, err)

    # ------------------------------------------------------------------ misc buttons
    def _browse(self) -> None:
        start = self.save_dir.text() or str(Path.cwd())
        d = QFileDialog.getExistingDirectory(self, "Choose save directory", start)
        if d:
            self.save_dir.setText(d)

    def _apply_preset(self) -> None:
        keep = self.read_config()
        cfg = PRESETS[self.preset_combo.currentText()]()
        cfg.experiment = keep.experiment                 # a preset changes settings, not who/what/which shot
        cfg.save_dir = keep.save_dir
        self.write_config(cfg)
        log.info("Preset applied: %s", self.preset_combo.currentText())

    def save_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save parameter set", str(Path(self.settings.get("last_dir", ".")) / "parameters.json"),
                                              "JSON (*.json)")
        if not path:
            return
        try:
            payload = {"format": "l4534a-daq-params", "version": 1, "config": self.read_config().to_dict(),
                       "instrument": self.instrument_settings()}
            Path(path).write_text(json.dumps(payload, indent=2), encoding="utf-8")
            self.settings.set("last_dir", str(Path(path).parent))
            self.settings.set("last_param_file", path)
            log.info("Parameters saved to %s", path)
        except OSError as exc:
            QMessageBox.critical(self, "Cannot save parameters", f"{exc}")
            log.error("Saving parameters failed: %s", exc)

    def load_file(self, path: Optional[str] = None) -> None:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Load parameter set", self.settings.get("last_dir", "."),
                                                  "JSON (*.json)")
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            cfg = AcquisitionConfig.from_dict(data.get("config", data))
            inst = data.get("instrument") or {}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            QMessageBox.critical(self, "Cannot load parameters", f"{path}\n\n{exc}")
            log.error("Loading parameters failed: %s", exc)
            return
        if self.locked:
            self.unlock(confirm=False)
        self.write_config(cfg)
        if inst.get("visa_address"):
            self.visa_combo.setEditText(inst["visa_address"])
        self.settings.set("last_param_file", path)
        log.info("Parameters loaded from %s", path)

    # ------------------------------------------------------------------ lock / unlock
    def lock(self) -> None:
        cfg = self.read_config()
        rep = validate_config(cfg)
        if not rep.ok:
            QMessageBox.warning(self, "Invalid parameters", "Fix these before continuing:\n\n" + "\n".join(rep.errors))
            return
        if rep.warnings:
            ans = QMessageBox.question(self, "Check these warnings",
                                       "\n\n".join(rep.warnings) + "\n\nLock the parameters anyway?",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                return
        self.locked = True
        self.form.setEnabled(False)
        self.lock_btn.setEnabled(False)
        self.unlock_btn.setEnabled(True)
        self.summary_box.setPlainText(config_summary(cfg))
        self.summary_box.show()
        self._save_settings(cfg)
        log.info("Parameters locked: %s shot %d", cfg.experiment.experiment_name, cfg.experiment.shot_id)
        self.config_locked.emit(cfg)

    def unlock(self, confirm: bool = True) -> None:
        if confirm and self.result_exists:
            ans = QMessageBox.question(self, "Unlock parameters",
                                       "A shot has been acquired with these settings.\nUnlock the parameters to prepare "
                                       "the next shot?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                return
        self.locked = False
        self.form.setEnabled(True)
        self.unlock_btn.setEnabled(False)
        self.summary_box.hide()
        self._schedule_update()
        log.info("Parameters unlocked")
        self.config_unlocked.emit()

    def increment_shot(self) -> int:
        """Called after a shot: next shot gets the next ID (also while locked)."""
        self.shot_id.setValue(self.shot_id.value() + 1)
        return self.shot_id.value()

    # ------------------------------------------------------------------ persistence
    def _save_settings(self, cfg: AcquisitionConfig) -> None:
        s = self.settings
        s.set("operator", cfg.experiment.operator)
        s.set("experiment_name", cfg.experiment.experiment_name)
        s.set("save_dir", cfg.save_dir)
        s.set("demo_mode", self.demo_check.isChecked())
        s.set("visa_address", self.visa_combo.currentText().strip())
        s.set("backend", self.backend_combo.currentData() or "")

    def _restore_settings(self) -> None:
        s = self.settings
        self.operator.setText(s.get("operator", ""))
        self.exp_name.setText(s.get("experiment_name", self.exp_name.text()))
        self.save_dir.setText(s.get("save_dir", "data"))
        self.demo_check.setChecked(bool(s.get("demo_mode", True)))
        self.auto_arm_check.setChecked(bool(s.get("auto_arm", True)))
        self.auto_arm_check.toggled.connect(lambda v: self.settings.set("auto_arm", bool(v)))
        self.visa_combo.setEditText(s.get("visa_address", ""))
        self._set_combo(self.backend_combo, s.get("backend", ""))
        self._instrument_changed()
