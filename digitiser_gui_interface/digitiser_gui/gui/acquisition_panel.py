"""STEP 2 - data acquisition (runs entirely in a worker thread; the GUI never blocks)."""
from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from core import file_io
from core.data_models import AcquisitionConfig, AcquisitionResult
from core.plotting import channel_stats
from core.settings import UserSettings
from digitiser import DigitizerError, MockDigitizer, create_digitizer
from digitiser.base import DigitizerBase
from . import theme
from .parameter_panel import config_summary
from .workers import AcquisitionWorker, start_worker

log = logging.getLogger("daq")


def classify(text: str) -> Tuple[str, str]:
    """Map a status text from the runner/driver to (indicator label, colour)."""
    t = text.upper()
    if "CONNECTING" in t:
        return "CONNECTING", theme.YELLOW
    if "CONFIGURING" in t:
        return "CONFIGURING", theme.YELLOW
    if "CONFIGURED" in t:
        return "CONFIGURED", theme.GREEN
    if "FILLING" in t:
        return "ARMED - FILLING PRE-TRIGGER", theme.YELLOW
    if "READY" in t or "WAITING" in t:
        return "ARMED - WAITING FOR TRIGGER", theme.YELLOW
    if "ACQUIRING" in t:
        return "ACQUIRING", theme.RED
    if "TRANSFER COMPLETE" in t:
        return "TRANSFER COMPLETE", theme.BLUE
    if "COMPLETE" in t or "TRANSFER" in t:
        return "TRANSFERRING DATA", theme.YELLOW
    if "SAVED" in t:
        return "SAVED", theme.BLUE
    if "ERROR" in t or "ABORT" in t or "FAILED" in t:
        return "ERROR", theme.RED
    return text, theme.GREY


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(1, 1000):
        cand = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not cand.exists():
            return cand
    raise FileExistsError(path)


class SaveDialog(QDialog):
    """Ask for storage formats and a file name (never overwrites without asking)."""

    def __init__(self, default_base: Path, formats: List[str], rows: int, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("Save acquisition")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>Storage format(s)</b>"))
        self.boxes: Dict[str, QCheckBox] = {}
        for fmt, text in (("h5", ".h5  HDF5 (recommended: structured data + metadata)"),
                          ("npz", ".npz  NumPy compressed archive"),
                          ("csv", ".csv  one row per sample + <name>_metadata.json"),
                          ("txt", ".txt  tab-separated with metadata header")):
            cb = QCheckBox(text)
            cb.setChecked(fmt in formats)
            self.boxes[fmt] = cb
            lay.addWidget(cb)
        if rows > 2_000_000:
            warn = QLabel(f"Note: CSV/TXT with {rows:,} rows is large and slow to write; prefer .h5 or .npz.")
            warn.setStyleSheet(f"color: {theme.YELLOW};")
            lay.addWidget(warn)
        row = QHBoxLayout()
        self.path_edit = QLineEdit(str(default_base))
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        row.addWidget(QLabel("File name (without extension)"))
        row.addWidget(self.path_edit, 1)
        row.addWidget(browse)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _browse(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Choose file name", self.path_edit.text())
        if path:
            self.path_edit.setText(str(Path(path).with_suffix("")))

    def selected(self) -> Tuple[Path, List[str]]:
        return Path(self.path_edit.text().strip()), [f for f, cb in self.boxes.items() if cb.isChecked()]


class AcquisitionPanel(QWidget):
    result_ready = Signal(object)        # AcquisitionResult (data is in memory and autosaved)
    save_finished = Signal(list)         # list of saved paths (empty if the user skipped saving)
    busy_changed = Signal(bool)

    def __init__(self, settings: UserSettings, get_instrument: Callable[[], Dict[str, Any]],
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.settings = settings
        self.get_instrument = get_instrument
        self.cfg: Optional[AcquisitionConfig] = None
        self.result: Optional[AcquisitionResult] = None
        self.dig: Optional[DigitizerBase] = None
        self._dig_key: Tuple[Any, ...] = ()
        self._thread: Any = None
        self._worker: Any = None
        self._busy = False
        self._armed = False
        self._unsaved = False
        self._t_arm = 0.0
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._set_state("IDLE - lock the parameters first", theme.GREY)
        self._update_buttons()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        self.state_label = QLabel()
        self.state_label.setAlignment(Qt.AlignCenter)
        self.state_label.setMinimumHeight(54)
        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.banner = QLabel("")
        self.banner.setAlignment(Qt.AlignCenter)
        self.banner.setMinimumHeight(70)
        self.banner.hide()
        self.wait_label = QLabel("")
        lay.addWidget(self.state_label)
        lay.addWidget(self.banner)
        lay.addWidget(self.detail_label)
        lay.addWidget(self.wait_label)

        btns = QHBoxLayout()
        self.arm_btn = QPushButton("ARM DIGITIZER")
        self.arm_btn.setObjectName("primary")
        self.soft_btn = QPushButton("SOFTWARE TRIGGER")
        self.abort_btn = QPushButton("ABORT")
        self.abort_btn.setObjectName("danger")
        self.retry_btn = QPushButton("Retry data transfer")
        self.save_btn = QPushButton("Save data...")
        for b in (self.arm_btn, self.soft_btn, self.abort_btn, self.retry_btn, self.save_btn):
            btns.addWidget(b)
        lay.addLayout(btns)
        self.progress = QProgressBar()
        self.progress.setRange(0, 4)
        self.progress.setFormat("data transfer: %v / %m channels")
        lay.addWidget(self.progress)

        opt = QGroupBox("Options")
        ol = QGridLayout(opt)
        self.autosave = QCheckBox("Auto-save a backup (.npz) right after every shot, before anything else can go wrong")
        self.autosave.setChecked(bool(self.settings.get("autosave", True)))
        self.autosave.toggled.connect(lambda v: self.settings.set("autosave", bool(v)))
        self.demo_fire = QDoubleSpinBox()
        self.demo_fire.setRange(0.2, 600)
        self.demo_fire.setValue(3.0)
        self.demo_fire.setSuffix(" s")
        self.demo_overload = QCheckBox("Demo: simulate input-protection-relay trip on the +-2 V channels")
        self.demo_label = QLabel("Demo: simulated master trigger fires after READY +")
        ol.addWidget(self.autosave, 0, 0, 1, 3)
        ol.addWidget(self.demo_label, 1, 0)
        ol.addWidget(self.demo_fire, 1, 1)
        ol.addWidget(self.demo_overload, 2, 0, 1, 3)
        lay.addWidget(opt)

        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        lay.addWidget(self.summary, 1)

        self.arm_btn.clicked.connect(self.arm)
        self.soft_btn.clicked.connect(self.software_trigger)
        self.abort_btn.clicked.connect(self.abort)
        self.retry_btn.clicked.connect(self.retry_transfer)
        self.save_btn.clicked.connect(self.prompt_save)

    # ------------------------------------------------------------------ state display
    def _set_state(self, text: str, colour: str, detail: str = "") -> None:
        self.state_label.setText(text)
        self.state_label.setStyleSheet(
            f"background:{colour}; color:white; font-size:18pt; font-weight:bold; border-radius:8px; padding:6px;")
        if detail:
            self.detail_label.setText(detail)

    def _set_banner(self, text: str, colour: str) -> None:
        if not text:
            self.banner.hide()
            return
        self.banner.setText(text)
        self.banner.setStyleSheet(
            f"background:{colour}; color:white; font-size:22pt; font-weight:bold; border-radius:8px; padding:8px;")
        self.banner.show()

    def _update_buttons(self) -> None:
        have = self.cfg is not None
        soft_ok = bool(have and self._armed and (self.cfg.trigger.trigger_source == "SOFTware"
                                                 or self.cfg.run_mode == "BENCH TEST"))
        self.arm_btn.setEnabled(have and not self._busy)
        self.abort_btn.setEnabled(self._busy)
        self.soft_btn.setEnabled(soft_ok)
        self.save_btn.setEnabled(self.result is not None and not self._busy)
        demo = bool(self.get_instrument().get("demo", True))
        for w in (self.demo_fire, self.demo_overload, self.demo_label):
            w.setVisible(demo)

    # ------------------------------------------------------------------ configuration from step 1
    def set_config(self, cfg: AcquisitionConfig) -> None:
        self.cfg = cfg
        self.summary.setPlainText(config_summary(cfg))
        self._set_state("CONFIGURED - ready to arm", theme.GREEN,
                        "Parameters are locked. Press ARM DIGITIZER when the experiment is ready.")
        self.retry_btn.hide()
        self._set_banner("", theme.GREY)
        self._update_buttons()

    def clear_config(self) -> None:
        self.cfg = None
        self._set_state("IDLE - lock the parameters first", theme.GREY)
        self._update_buttons()

    @property
    def busy(self) -> bool:
        return self._busy

    # ------------------------------------------------------------------ digitizer factory
    def _digitizer(self) -> DigitizerBase:
        inst = self.get_instrument()
        if inst.get("demo", True):
            return MockDigitizer(auto_fire_s=self.demo_fire.value(),
                                 simulate_overload=self.demo_overload.isChecked())
        key = (inst.get("visa_address"), inst.get("backend"))
        if self.dig is not None and self._dig_key == key and self.dig.connected:
            return self.dig
        if self.dig is not None:
            try:
                self.dig.disconnect()
            except Exception:
                pass
        self._dig_key = key
        return create_digitizer("l4534a", visa_address=inst.get("visa_address", ""), backend=inst.get("backend"))

    # ------------------------------------------------------------------ run control
    def arm(self) -> None:
        if self.cfg is None or self._busy:
            return
        if self.result is not None and self._unsaved:
            ans = QMessageBox.question(self, "Previous shot not saved",
                                       "The last acquisition has not been saved. Arm again and discard it?",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                return
        try:
            self.dig = self._digitizer()
        except (DigitizerError, ValueError) as exc:
            self._error(f"{exc}")
            return
        self._start("acquire")

    def _start(self, mode: str) -> None:
        assert self.cfg is not None and self.dig is not None
        self.progress.setValue(0)
        self.retry_btn.hide()
        self._set_banner("", theme.GREY)
        self._busy = True
        self._armed = False
        self._t_arm = time.monotonic()
        self._worker = AcquisitionWorker(self.dig, self.cfg, mode)
        self._worker.status.connect(self._on_status)
        # NOTE: connect to bound methods of this QObject (queued into the GUI thread). A lambda would run
        # in the worker thread and touching widgets from there crashes Qt.
        self._worker.log_line.connect(self._on_log_line)
        self._worker.progress.connect(self._on_progress)
        self._worker.result_ready.connect(self._on_result)
        self._worker.failed.connect(self._on_failed)
        self._worker.done.connect(self._on_done)
        self._thread = start_worker(self._worker, self)[0]
        self._timer.start(250)
        self.busy_changed.emit(True)
        log.info("%s started (%s, shot %d)", "Acquisition" if mode == "acquire" else "Transfer",
                 "demo" if self.get_instrument().get("demo", True) else "hardware", self.cfg.experiment.shot_id)
        self._update_buttons()

    def retry_transfer(self) -> None:
        if self.cfg is not None and self.dig is not None and not self._busy:
            self._start("transfer")

    def software_trigger(self) -> None:
        if self.dig is not None and self._armed:
            try:
                self.dig.start()
                log.info("Software trigger sent")
            except Exception as exc:
                self._error(f"Software trigger failed: {exc}")

    def abort(self) -> None:
        if not self._busy or self.dig is None:
            return
        ans = QMessageBox.question(self, "Abort acquisition",
                                   "Abort the acquisition now?\nIf the magnet pulse has not happened yet, no data will be recorded.",
                                   QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ans == QMessageBox.Yes:
            log.warning("Abort requested by operator")
            self.dig.abort()

    def request_stop(self, timeout_ms: int = 5000) -> None:
        """Abort and wait for the worker (used when the application closes)."""
        if self._busy and self.dig is not None:
            self.dig.abort()
        if self._thread is not None and self._thread.isRunning():
            self._thread.quit()
            self._thread.wait(timeout_ms)

    # ------------------------------------------------------------------ worker slots
    @Slot(str)
    def _on_log_line(self, message: str) -> None:
        log.info(message)

    @Slot(int, int)
    def _on_progress(self, done: int, total: int) -> None:
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    @Slot(str)
    def _on_status(self, text: str) -> None:
        label, colour = classify(text)
        self._set_state(label, colour, text)
        up = text.upper()
        self._armed = ("FILLING" in up) or ("READY" in up) or ("WAITING" in up)
        if "FILLING" in up:
            self._set_banner("ARMED\nfilling the pre-trigger buffer ...", theme.YELLOW)
        elif "READY" in up or "WAITING" in up:
            self._set_banner("READY - FIRE NOW", theme.GREEN)
        elif "ACQUIRING" in up:
            self._set_banner("TRIGGERED - ACQUIRING", theme.RED)
        elif "COMPLETE" in up or "TRANSFER" in up:
            self._set_banner("", theme.GREY)
        self._update_buttons()

    def _tick(self) -> None:
        if self._busy and self._armed and self.cfg is not None:
            el = time.monotonic() - self._t_arm
            self.wait_label.setText(f"Armed for {el:5.1f} s   (trigger timeout {self.cfg.trigger.timeout_s:g} s)")
        elif not self._busy:
            self.wait_label.setText("")

    @Slot(object)
    def _on_result(self, res: AcquisitionResult) -> None:
        self.result = res
        self._unsaved = True
        self._set_state("TRANSFER COMPLETE", theme.BLUE, f"{len(res.time):,} samples x {len(res.channels)} channels acquired")
        self._set_banner("", theme.GREY)
        self._show_summary(res)
        if self.autosave.isChecked():
            self._autosave(res)
        if res.warnings:
            QMessageBox.warning(self, "Data-quality warnings", "\n\n".join(res.warnings))
        self.result_ready.emit(res)
        self.prompt_save()

    @Slot(str, str, bool)
    def _on_failed(self, message: str, stage: str, can_retry: bool) -> None:
        self._armed = False
        self._set_banner("", theme.GREY)
        aborted = "abort" in message.lower()
        self._set_state("ABORTED" if aborted else "ERROR", theme.RED, message)
        self.retry_btn.setVisible(can_retry)
        title = {"configure": "Digitizer configuration failed", "arm": "Could not arm the digitizer",
                 "wait": "Acquisition did not complete", "transfer": "Data transfer failed",
                 "connect": "Could not connect to the digitizer"}.get(stage, "Acquisition error")
        extra = ""
        if can_retry:
            extra = "\n\nThe shot is still in the digitizer's memory: press 'Retry data transfer' (do NOT arm again)."
        if stage == "connect":
            extra = "\n\nCheck cable, power, VISA address (Scan) and that no other program holds the instrument."
        log.error("%s: %s", title, message)
        if not aborted:
            QMessageBox.critical(self, title, message + extra)

    @Slot()
    def _on_done(self) -> None:
        self._busy = False
        self._armed = False
        self._thread = None
        self.busy_changed.emit(False)
        self._update_buttons()
        if self.cfg is not None and self.state_label.text() in ("CONFIGURING", "CONNECTING"):
            self._set_state("CONFIGURED - ready to arm", theme.GREEN)

    def _error(self, message: str) -> None:
        self._set_state("ERROR", theme.RED, message)
        log.error(message)
        QMessageBox.critical(self, "Error", message)

    # ------------------------------------------------------------------ results / saving
    def _show_summary(self, res: AcquisitionResult) -> None:
        assert self.cfg is not None
        lines = [config_summary(self.cfg), "", "Result:"]
        for n, arr in res.channels.items():
            st = channel_stats(arr, self.cfg.channel(n).range_v)
            lines.append(f"  CH{n}: min {st.get('min', float('nan')):+.4g} V  max {st.get('max', float('nan')):+.4g} V  "
                         f"rms {st.get('rms', float('nan')):.4g} V  invalid {int(st['nan']):,}  clipped {int(st.get('clipped', 0)):,}")
        for w in res.warnings:
            lines.append(f"  !! {w}")
        self.summary.setPlainText("\n".join(lines))

    def _autosave(self, res: AcquisitionResult) -> None:
        assert self.cfg is not None
        try:
            folder = Path(self.cfg.save_dir) / res.timestamp.strftime("%Y%m%d")
            path = unique_path(folder / (file_io.default_basename(res) + ".npz"))
            (written,) = file_io.save_result(res, path, "npz")
            self._unsaved = False
            log.info("Auto-saved backup: %s", written)
            self.detail_label.setText(f"Backup written: {written}")
        except Exception as exc:
            log.error("Auto-save failed: %s", exc)
            QMessageBox.warning(self, "Auto-save failed",
                                f"Could not write the backup file:\n{exc}\n\nSave the data manually now.")

    def prompt_save(self) -> None:
        res = self.result
        if res is None or self.cfg is None:
            return
        formats = self.settings.get("save_formats", ["h5"])
        base = Path(self.cfg.save_dir) / res.timestamp.strftime("%Y%m%d") / file_io.default_basename(res)
        dlg = SaveDialog(base, formats, len(res.time), self)
        if dlg.exec() != QDialog.Accepted:
            self.save_finished.emit([])
            return
        path, fmts = dlg.selected()
        if not fmts:
            self.save_finished.emit([])
            return
        self.settings.set("save_formats", fmts)
        saved: List[str] = []
        errors: List[str] = []
        for fmt in fmts:
            target = path.with_name(path.name + f".{fmt}")
            overwrite = False
            if target.exists():
                ans = QMessageBox.question(self, "File exists", f"{target}\nalready exists. Overwrite it?",
                                           QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if ans != QMessageBox.Yes:
                    errors.append(f"{target.name}: skipped (not overwritten)")
                    continue
                overwrite = True
            try:
                saved += [str(p) for p in file_io.save_result(res, target, fmt, overwrite)]
            except PermissionError as exc:
                errors.append(f"{target.name}: no permission to write there ({exc})")
            except ImportError as exc:
                errors.append(f"{target.name}: missing dependency ({exc}) - pip install h5py")
            except Exception as exc:
                errors.append(f"{target.name}: {exc}")
        for e in errors:
            log.error("Save: %s", e)
        if saved:
            self._unsaved = False
            self.settings.set("save_dir", self.cfg.save_dir)
            log.info("Saved: %s", ", ".join(saved))
            self._set_state("SAVED", theme.BLUE, "Saved:\n" + "\n".join(saved))
        if errors:
            QMessageBox.critical(self, "Problems while saving", "\n".join(errors) +
                                 "\n\nUse 'Save data...' to try again with another location.")
        self.save_finished.emit(saved)
