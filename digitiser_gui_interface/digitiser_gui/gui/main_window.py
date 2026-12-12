"""Main window: Home -> 3-step workflow (Parameters, Acquisition, Visualization), Instructions, Code snippets."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QDockWidget, QHBoxLayout, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)

from core.data_models import AcquisitionConfig, AcquisitionResult, MODEL_NAME, SOFTWARE_NAME, SOFTWARE_VERSION
from core.logging_utils import CallbackHandler, setup_logging
from core.settings import PROJECT_ROOT, UserSettings
from . import theme
from .acquisition_panel import AcquisitionPanel
from .code_snippets_panel import CodeSnippetsPanel
from .home_panel import HomePanel
from .instructions_panel import InstructionsPanel
from .parameter_panel import ParameterPanel
from .plot_panel import PlotPanel

log = logging.getLogger("daq")
LEVEL_COLORS = {"DEBUG": "#7a7f87", "INFO": None, "WARNING": theme.YELLOW, "ERROR": theme.RED, "CRITICAL": theme.RED}


class LogBridge(QObject):
    """Carries log records from any thread to the GUI thread."""
    message = Signal(str, str)


class MainWindow(QMainWindow):
    PAGE_HOME, PAGE_WORK, PAGE_INSTR, PAGE_CODE = range(4)
    STEP_PARAMS, STEP_ACQ, STEP_PLOT = range(3)

    def __init__(self, dark: Optional[bool] = None, force_demo: bool = False, settings: Optional[UserSettings] = None):
        super().__init__()
        self.setWindowTitle(f"{SOFTWARE_NAME} {SOFTWARE_VERSION}")
        self.resize(1320, 900)
        self.settings = settings or UserSettings()
        setup_logging()
        self.locked_cfg: Optional[AcquisitionConfig] = None
        self.result: Optional[AcquisitionResult] = None

        # ---- pages ------------------------------------------------------------------
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.home = HomePanel()
        self.params = ParameterPanel(self.settings)
        if force_demo:
            self.params.demo_check.setChecked(True)
        self.acq = AcquisitionPanel(self.settings, self.params.instrument_settings)
        self.plot = PlotPanel(self.settings)
        self.instructions = InstructionsPanel()
        self.code = CodeSnippetsPanel()

        work = QWidget()
        wl = QVBoxLayout(work)
        bar = QHBoxLayout()
        self.step_group = QButtonGroup(self)
        self.step_buttons = []
        for i, text in enumerate(("1  Parameters", "2  Acquisition", "3  Visualization")):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setMinimumHeight(38)
            self.step_group.addButton(b, i)
            self.step_buttons.append(b)
            bar.addWidget(b)
        self.home_btn = QPushButton("Home")
        bar.addStretch(1)
        bar.addWidget(self.home_btn)
        wl.addLayout(bar)
        self.steps = QStackedWidget()
        for w in (self.params, self.acq, self.plot):
            self.steps.addWidget(w)
        wl.addWidget(self.steps, 1)

        for w in (self.home, work, self.instructions, self.code):
            self.stack.addWidget(w)

        # ---- log dock -------------------------------------------------------------------
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setMinimumHeight(70)
        self.dock = QDockWidget("Log", self)
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(2, 2, 2, 2)
        hl.addWidget(self.log_view)
        row = QHBoxLayout()
        clear = QPushButton("Clear")
        clear.clicked.connect(self.log_view.clear)
        folder = QPushButton("Open log folder")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(PROJECT_ROOT / "logs"))))
        row.addStretch(1)
        row.addWidget(clear)
        row.addWidget(folder)
        hl.addLayout(row)
        self.dock.setWidget(holder)
        self.dock.setFeatures(QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetMovable)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.dock)
        self.bridge = LogBridge()
        self.bridge.message.connect(self._append_log)
        self._handler = CallbackHandler(self.bridge.message.emit)
        logging.getLogger("daq").addHandler(self._handler)

        self._build_menu()
        self._wire()

        dark = bool(self.settings.get("dark_mode", False)) if dark is None else dark
        self.dark_action.setChecked(dark)
        self._apply_theme(dark)
        self._refresh_home()
        self._enable_steps()
        self.stack.setCurrentIndex(self.PAGE_HOME)
        self.resizeDocks([self.dock], [140], Qt.Vertical)      # compact log; drag the splitter to enlarge
        log.info("%s %s started (%s)", SOFTWARE_NAME, SOFTWARE_VERSION, MODEL_NAME)

    # ------------------------------------------------------------------ construction helpers
    def _build_menu(self) -> None:
        mb = self.menuBar()
        fm = mb.addMenu("&File")
        for text, fn in (("Load parameters...", lambda: self.params.load_file()),
                         ("Save parameters...", lambda: self.params.save_file()),
                         ("Open previous shot...", self._open_shot)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            fm.addAction(a)
        fm.addSeparator()
        ex = QAction("Exit", self)
        ex.triggered.connect(self.close)
        fm.addAction(ex)
        vm = mb.addMenu("&View")
        self.dark_action = QAction("Dark mode", self, checkable=True)
        self.dark_action.toggled.connect(self._apply_theme)
        vm.addAction(self.dark_action)
        vm.addAction(self.dock.toggleViewAction())
        hm = mb.addMenu("&Help")
        about = QAction("About", self)
        about.triggered.connect(self._about)
        hm.addAction(about)

    def _wire(self) -> None:
        h = self.home
        h.start_requested.connect(lambda: self._go_work(self.STEP_PARAMS if self.locked_cfg is None else self.STEP_ACQ))
        h.instructions_requested.connect(lambda: self.stack.setCurrentIndex(self.PAGE_INSTR))
        h.snippets_requested.connect(self._go_code)
        h.exit_requested.connect(self.close)
        self.home_btn.clicked.connect(lambda: self.stack.setCurrentIndex(self.PAGE_HOME))
        self.step_group.idClicked.connect(self.steps.setCurrentIndex)
        self.steps.currentChanged.connect(lambda i: self.step_buttons[i].setChecked(True))
        self.params.config_locked.connect(self._on_locked)
        self.params.config_unlocked.connect(self._on_unlocked)
        self.params.instrument_changed.connect(self._refresh_home)
        self.params.instrument_changed.connect(self.acq._update_buttons)
        self.acq.result_ready.connect(self._on_result)
        self.acq.save_finished.connect(lambda _paths: self._show_step(self.STEP_PLOT))
        self.acq.busy_changed.connect(self._on_busy)
        # back buttons inside instructions / code pages
        for page in (self.instructions, self.code):
            page.layout().addWidget(self._back_button())

    def _back_button(self) -> QPushButton:
        b = QPushButton("Back to Home")
        b.clicked.connect(lambda: self.stack.setCurrentIndex(self.PAGE_HOME))
        return b

    # ------------------------------------------------------------------ navigation / state
    def _go_work(self, step: int) -> None:
        self.stack.setCurrentIndex(self.PAGE_WORK)
        self._show_step(step)

    def _show_step(self, step: int) -> None:
        self.stack.setCurrentIndex(self.PAGE_WORK)
        self.steps.setCurrentIndex(step)

    def _go_code(self) -> None:
        cfg = self.locked_cfg or self.params.read_config()
        self.code.refresh(cfg, self.params.instrument_settings().get("visa_address", ""))
        self.stack.setCurrentIndex(self.PAGE_CODE)

    def _refresh_home(self) -> None:
        s = self.params.instrument_settings()
        self.home.set_mode(s["demo"], s["visa_address"])

    def _enable_steps(self) -> None:
        busy = self.acq.busy
        self.step_buttons[self.STEP_PARAMS].setEnabled(not busy)
        self.step_buttons[self.STEP_ACQ].setEnabled(self.locked_cfg is not None)
        self.step_buttons[self.STEP_PLOT].setEnabled(self.result is not None and not busy)
        self.home_btn.setEnabled(not busy)

    def _on_locked(self, cfg: AcquisitionConfig) -> None:
        self.locked_cfg = cfg
        self.acq.set_config(cfg)
        self._enable_steps()
        self._show_step(self.STEP_ACQ)
        if self.params.auto_arm_check.isChecked():
            log.info("Auto-arm: arming right after lock")
            QTimer.singleShot(0, self.acq.arm)          # after the lock dialogs are closed

    def _on_unlocked(self) -> None:
        self.locked_cfg = None
        self.acq.clear_config()
        self._enable_steps()

    def _on_busy(self, busy: bool) -> None:
        self._enable_steps()
        for a in self.menuBar().actions():
            a.setEnabled(not busy or a.text() in ("&View", "&Help"))

    def _on_result(self, res: AcquisitionResult) -> None:
        self.result = res
        self.params.result_exists = True
        self.plot.set_result(res)
        new_id = self.params.increment_shot()
        if self.acq.cfg is not None:
            self.acq.cfg.experiment.shot_id = new_id        # next ARM already uses the next shot ID
        self._enable_steps()

    def _open_shot(self) -> None:
        self._show_step(self.STEP_PLOT)
        self.step_buttons[self.STEP_PLOT].setEnabled(True)
        self.plot.open_file()
        if self.plot.result is not None:
            self.result = self.plot.result
            self._enable_steps()

    # ------------------------------------------------------------------ appearance / log
    def _apply_theme(self, dark: bool) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.DARK if dark else theme.LIGHT)
        self.plot.set_dark(dark)
        self.settings.set("dark_mode", bool(dark))

    def _append_log(self, level: str, text: str) -> None:
        colour = LEVEL_COLORS.get(level)
        safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        tag = f"[{level[:4]}]"
        html = f"<span style='color:{colour}'>{tag} {safe}</span>" if colour else f"{tag} {safe}"
        self.log_view.appendHtml(html)

    def _about(self) -> None:
        QMessageBox.about(self, "About", f"<b>{SOFTWARE_NAME} {SOFTWARE_VERSION}</b><br>{MODEL_NAME} digitizer GUI for pulsed-magnet "
                                         "transport measurements.<br>SCPI syntax from the L4532A/34A User's Guide.")

    # ------------------------------------------------------------------ shutdown
    def closeEvent(self, event: Any) -> None:
        if self.acq.busy:
            ans = QMessageBox.question(self, "Exit while armed",
                                       "An acquisition is running. Abort it and exit?\nA shot that has not been triggered yet will be lost.",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                event.ignore()
                return
            self.acq.request_stop()
        elif self.acq.result is not None and self.acq._unsaved:
            ans = QMessageBox.question(self, "Unsaved data", "The last acquisition has not been saved. Exit anyway?",
                                       QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if ans != QMessageBox.Yes:
                event.ignore()
                return
        try:
            if self.acq.dig is not None:
                self.acq.dig.disconnect()
        except Exception:
            pass
        logging.getLogger("daq").removeHandler(self._handler)
        super().closeEvent(event)
