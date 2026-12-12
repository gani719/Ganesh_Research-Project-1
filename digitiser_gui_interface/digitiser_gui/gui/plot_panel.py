"""STEP 3 - visualization (pyqtgraph: zoom/pan, min/max decimation so 1M+ points stay fluid)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from core import file_io
from core.data_models import AcquisitionConfig, AcquisitionResult
from core.plotting import auto_time_unit, integrate_pickup, moving_average, split_up_down
from core.settings import UserSettings
from . import theme

log = logging.getLogger("daq")
MAX_SCATTER_POINTS = 150_000


class PlotPanel(QWidget):
    def __init__(self, settings: UserSettings, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.settings = settings
        self.result: Optional[AcquisitionResult] = None
        self.cfg = AcquisitionConfig()
        self.dark = False
        self._plots: List[pg.PlotItem] = []
        self._proxy: Any = None
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.replot)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        side = QWidget()
        side.setFixedWidth(270)
        sl = QVBoxLayout(side)
        root.addWidget(side)

        gb = QGroupBox("Channels")
        gl = QVBoxLayout(gb)
        self.ch_checks: Dict[int, QCheckBox] = {}
        for n in range(1, 5):
            cb = QCheckBox(f"CH{n}")
            cb.setStyleSheet(f"color:{theme.CHANNEL_COLORS[n - 1]}; font-weight:bold;")
            cb.setChecked(True)
            cb.toggled.connect(self._schedule)
            self.ch_checks[n] = cb
            gl.addWidget(cb)
        sl.addWidget(gb)

        vb = QGroupBox("Display")
        vl = QFormLayout(vb)
        self.layout_combo = QComboBox()
        self.layout_combo.addItems(["Stacked (one panel per channel)", "Overlaid (single axis)"])
        self.xmode_combo = QComboBox()
        self.xmode_combo.addItems(["Time relative to trigger", "Time from record start", "Sample index"])
        self.units_check = QCheckBox("Apply channel scale / units")
        self.units_check.setChecked(True)
        self.marker_check = QCheckBox("Show trigger marker")
        self.marker_check.setChecked(True)
        self.smooth = QSpinBox()
        self.smooth.setRange(1, 100001)
        self.smooth.setSingleStep(2)
        self.smooth.setSuffix(" samples")
        vl.addRow("Layout", self.layout_combo)
        vl.addRow("X axis", self.xmode_combo)
        vl.addRow("Smoothing", self.smooth)
        vl.addRow(self.units_check)
        vl.addRow(self.marker_check)
        for w in (self.layout_combo, self.xmode_combo):
            w.currentIndexChanged.connect(self._schedule)
        for w in (self.units_check, self.marker_check):
            w.toggled.connect(self._schedule)
        self.smooth.valueChanged.connect(self._schedule)
        sl.addWidget(vb)

        self.readout = QLabel("cursor: -")
        self.readout.setWordWrap(True)
        self.readout.setStyleSheet("font-family: monospace;")
        sl.addWidget(self.readout)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        sl.addWidget(self.info)

        for text, fn in (("Replot", self.replot), ("Auto-range", self.autorange), ("Save figure as PNG...", self.save_png),
                         ("Open previous shot...", self.open_file)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            sl.addWidget(b)
        sl.addStretch(1)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.glw = pg.GraphicsLayoutWidget()
        self.tabs.addTab(self.glw, "Waveforms")

        tw = QWidget()
        tl = QVBoxLayout(tw)
        ctl = QHBoxLayout()
        self.t_pick = QComboBox()
        self.t_vxx = QComboBox()
        self.t_vxy = QComboBox()
        for n in range(1, 5):
            self.t_pick.addItem(f"CH{n}", n)
            self.t_vxx.addItem(f"CH{n}", n)
            self.t_vxy.addItem(f"CH{n}", n)
        self.t_vxy.insertItem(0, "none", 0)
        self.t_na = QDoubleSpinBox()
        self.t_na.setRange(0.0, 1e6)
        self.t_na.setDecimals(8)
        self.t_na.setSingleStep(1e-4)
        self.t_na.setSuffix(" m²")
        self.t_pol = QComboBox()
        self.t_pol.addItem("+1", 1)
        self.t_pol.addItem("-1", -1)
        for label, w in (("dB/dt pickup", self.t_pick), ("NA", self.t_na), ("polarity", self.t_pol),
                         ("Vxx", self.t_vxx), ("Vxy", self.t_vxy)):
            ctl.addWidget(QLabel(label))
            ctl.addWidget(w)
            if isinstance(w, QComboBox):
                w.currentIndexChanged.connect(self._schedule)
            else:
                w.valueChanged.connect(self._schedule)
        ctl.addStretch(1)
        tl.addLayout(ctl)
        self.t_info = QLabel("")
        self.t_info.setWordWrap(True)
        tl.addWidget(self.t_info)
        self.glw_t = pg.GraphicsLayoutWidget()
        tl.addWidget(self.glw_t, 1)
        self.tabs.addTab(tw, "Transport vs field")
        self.tabs.currentChanged.connect(self._schedule)

    # ------------------------------------------------------------------ public API
    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        self._schedule()

    def set_result(self, res: AcquisitionResult) -> None:
        self.result = res
        self.cfg = AcquisitionConfig.from_dict(res.metadata.get("config", {}))
        for n, cb in self.ch_checks.items():
            has = len(res.channel(n)) > 0
            cb.setEnabled(has)
            cb.setChecked(has)
            cb.setText(f"CH{n}  {self.cfg.channel(n).label}" if has else f"CH{n}  (not acquired)")
        p = self.cfg.pickup
        for w in (self.t_na, self.t_pick, self.t_pol, self.t_vxx, self.t_vxy):
            w.blockSignals(True)
        self.t_na.setValue(p.na_m2)
        self.t_pick.setCurrentIndex(max(0, p.channel - 1))
        self.t_pol.setCurrentIndex(0 if p.polarity >= 0 else 1)
        self.t_vxx.setCurrentIndex(1)
        self.t_vxy.setCurrentIndex(3)          # "none" + CH1..4 -> index 3 = CH3
        for w in (self.t_na, self.t_pick, self.t_pol, self.t_vxx, self.t_vxy):
            w.blockSignals(False)
        tb = res.metadata.get("timebase", {})
        self.info.setText(f"{len(res.time):,} samples, {tb.get('sample_rate_hz', 0) / 1e6:g} MSa/s\n"
                          f"shot {self.cfg.experiment.shot_id}  {res.timestamp:%Y-%m-%d %H:%M:%S}\n" +
                          ("\n".join(res.warnings) if res.warnings else ""))
        self.replot()

    def _schedule(self, *_: Any) -> None:
        self._timer.start(120)

    def autorange(self) -> None:
        for p in self._plots:
            p.enableAutoRange()

    # ------------------------------------------------------------------ helpers
    def _style(self) -> None:
        bg, fg = ("#1f2329", "#e3e6ea") if self.dark else ("#ffffff", "#1d2025")
        for g in (self.glw, self.glw_t):
            g.setBackground(bg)
        pg.setConfigOption("foreground", fg)
        self._fg = fg

    def _xaxis(self, t: np.ndarray, pre: int) -> Any:
        mode = self.xmode_combo.currentIndex()
        if mode == 2:
            return np.arange(len(t), dtype=np.float64), "sample index", float(pre)
        mult, unit = auto_time_unit(t)
        if mode == 1:
            return (t - t[0]) * mult, f"time from record start [{unit}]", float(-t[0] * mult)
        return t * mult, f"time relative to trigger [{unit}]", 0.0

    def _channel_y(self, n: int) -> Any:
        assert self.result is not None
        c = self.cfg.channel(n)
        y = np.asarray(self.result.channel(n), dtype=np.float64)
        if self.units_check.isChecked():
            y = y * c.scale
            unit = c.unit
        else:
            unit = "V"
        k = self.smooth.value()
        if k > 1:
            y = moving_average(y, k | 1)
        return y, unit

    def _make_curve(self, plot: pg.PlotItem, x: np.ndarray, y: np.ndarray, color: str, name: Optional[str] = None) -> None:
        curve = plot.plot(x, y, pen=pg.mkPen(color, width=1), name=name, connect="finite")
        curve.setDownsampling(auto=True, method="peak")
        curve.setClipToView(True)

    # ------------------------------------------------------------------ waveforms
    def replot(self) -> None:
        self._style()
        self.glw.clear()
        self.glw_t.clear()
        self._plots = []
        if self.result is None or len(self.result.time) == 0:
            return
        res = self.result
        pre = int(res.metadata.get("timebase", {}).get("pre_trigger_samples", 0))
        x, xlabel, xmark = self._xaxis(res.time, pre)
        chans = [n for n in range(1, 5) if self.ch_checks[n].isChecked() and len(res.channel(n))]
        stacked = self.layout_combo.currentIndex() == 0
        marker_pen = pg.mkPen(self._fg, style=Qt.DashLine, width=1)
        first: Optional[pg.PlotItem] = None
        overlay: Optional[pg.PlotItem] = None
        if not stacked and chans:
            overlay = self.glw.addPlot(row=0, col=0)
            overlay.addLegend(offset=(10, 10))
            overlay.showGrid(x=True, y=True, alpha=0.3)
            overlay.setLabel("bottom", xlabel)
            overlay.setLabel("left", "signal (per-channel units)")
            self._plots.append(overlay)
        for i, n in enumerate(chans):
            y, unit = self._channel_y(n)
            c = self.cfg.channel(n)
            color = theme.CHANNEL_COLORS[n - 1]
            if stacked:
                p = self.glw.addPlot(row=i, col=0)
                p.showGrid(x=True, y=True, alpha=0.3)
                p.setLabel("left", f"CH{n}", units=unit)
                p.addLegend(offset=(60, 4), labelTextColor=self._fg)
                if first is None:
                    first = p
                else:
                    p.setXLink(first)
                if i == len(chans) - 1:
                    p.setLabel("bottom", xlabel)
                self._plots.append(p)
            else:
                p = overlay
            self._make_curve(p, x, y, color, name=f"CH{n} {c.label} [{unit}]")
            if self.marker_check.isChecked() and (stacked or i == 0):
                p.addItem(pg.InfiniteLine(pos=xmark, angle=90, pen=marker_pen,
                                          label="Trigger" if (not stacked or i == 0) else None,
                                          labelOpts={"position": 0.92, "color": self._fg}))
        self._proxy = pg.SignalProxy(self.glw.scene().sigMouseMoved, rateLimit=30, slot=self._on_mouse)
        self._transport()

    def _on_mouse(self, evt: Any) -> None:
        pos = evt[0]
        for p in self._plots:
            if p.sceneBoundingRect().contains(pos):
                pt = p.vb.mapSceneToView(pos)
                self.readout.setText(f"cursor:\nx = {pt.x():.6g}\ny = {pt.y():.6g}")
                return

    # ------------------------------------------------------------------ transport vs B
    def _transport(self) -> None:
        res = self.result
        assert res is not None
        na = self.t_na.value()
        pick = int(self.t_pick.currentData())
        if na <= 0 or len(res.channel(pick)) == 0:
            self.t_info.setText("Enter the pickup coil calibration NA (effective area x turns, m²) to compute B(t) = "
                                "(1/NA) ∫ V dt and to plot Vxx and Vxy against the field.")
            return
        pre = int(res.metadata.get("timebase", {}).get("pre_trigger_samples", 0))
        scale = self.cfg.channel(pick).scale if self.units_check.isChecked() else 1.0
        v = np.asarray(res.channel(pick), dtype=np.float64) * scale
        b = integrate_pickup(res.time, v, na, int(self.t_pol.currentData()), pre)
        up, down = split_up_down(b)
        mult, unit = auto_time_unit(res.time)
        bmax = float(np.nanmax(b))
        self.t_info.setText(f"B_max = {bmax:.3f} T at t = {res.time[int(np.argmax(b))] * 1e3:.3f} ms. "
                            "The pre-trigger mean is subtracted before integrating. Colour = rising field, grey = falling field.")
        pt = self.glw_t.addPlot(row=0, col=0, colspan=2)
        pt.showGrid(x=True, y=True, alpha=0.3)
        pt.setLabel("left", "B", units="T")
        pt.setLabel("bottom", f"time relative to trigger [{unit}]")
        self._make_curve(pt, res.time * mult, b, "#8e44ad", "B(t)")
        self._plots.append(pt)
        col = 0
        for key, combo in (("Vxx", self.t_vxx), ("Vxy", self.t_vxy)):
            ch = int(combo.currentData())
            if ch == 0 or len(res.channel(ch)) == 0:
                continue
            c = self.cfg.channel(ch)
            y = np.asarray(res.channel(ch), dtype=np.float64) * (c.scale if self.units_check.isChecked() else 1.0)
            p = self.glw_t.addPlot(row=1, col=col)
            col += 1
            p.showGrid(x=True, y=True, alpha=0.3)
            p.setLabel("bottom", "B", units="T")
            p.setLabel("left", f"{key} (CH{ch})", units=c.unit if self.units_check.isChecked() else "V")
            for sl, color, nm in ((up, theme.CHANNEL_COLORS[ch - 1], "rising"), (down, "#8a8f96", "falling")):
                bb, yy = b[sl], y[sl]
                step = max(1, len(bb) // MAX_SCATTER_POINTS)
                p.plot(bb[::step], yy[::step], pen=pg.mkPen(color, width=1), connect="finite", name=nm)
            self._plots.append(p)

    # ------------------------------------------------------------------ files
    def save_png(self) -> None:
        if self.result is None:
            return
        start = str(Path(self.settings.get("save_dir", ".")) / "figure.png")
        path, _ = QFileDialog.getSaveFileName(self, "Save figure", start, "PNG (*.png)")
        if not path:
            return
        widget = self.glw if self.tabs.currentIndex() == 0 else self.glw_t
        if widget.grab().save(path, "PNG"):
            log.info("Figure saved: %s", path)
        else:
            QMessageBox.critical(self, "Cannot save figure", f"Could not write {path}")

    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open previous shot", self.settings.get("save_dir", "."),
                                              "Shot files (*.h5 *.npz)")
        if not path:
            return
        try:
            res = file_io.load_result(Path(path))
        except Exception as exc:
            QMessageBox.critical(self, "Cannot open file", f"{path}\n\n{exc}")
            log.error("Opening %s failed: %s", path, exc)
            return
        log.info("Opened %s", path)
        self.set_result(res)
