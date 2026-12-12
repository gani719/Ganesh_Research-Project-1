"""
Background workers. All instrument I/O happens in a QThread - never in the GUI thread.
Signals are the only channel back to the GUI (they are delivered queued, so thread-safe).
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Tuple

from PySide6.QtCore import QObject, QThread, Signal, Slot

from core.acquisition_runner import AcquisitionFailed, run_acquisition, transfer_only
from core.data_models import AcquisitionConfig
from digitiser.base import DigitizerBase, State

log = logging.getLogger("daq")


class AcquisitionWorker(QObject):
    """Runs one shot (mode="acquire") or re-reads the record (mode="transfer")."""

    status = Signal(str)
    log_line = Signal(str)
    progress = Signal(int, int)
    result_ready = Signal(object)            # AcquisitionResult
    failed = Signal(str, str, bool)          # message, stage, can_retry_transfer
    done = Signal()                          # always emitted last

    def __init__(self, digitizer: DigitizerBase, cfg: AcquisitionConfig, mode: str = "acquire"):
        super().__init__()
        self.dig, self.cfg, self.mode = digitizer, cfg, mode
        self.dig.log_callback = self.log_line.emit

    @Slot()
    def run(self) -> None:
        try:
            if not self.dig.connected:
                self.status.emit("CONNECTING")
                self.dig.connect()                     # the driver logs the identity itself
            if self.mode == "transfer":
                res = transfer_only(self.dig, self.cfg, self.status.emit, self.log_line.emit, self.progress.emit)
            else:
                res = run_acquisition(self.dig, self.cfg, self.status.emit, self.log_line.emit, self.progress.emit)
            self.result_ready.emit(res)
        except AcquisitionFailed as exc:
            log.error("Acquisition failed at stage '%s': %s", exc.stage, exc)
            retry = exc.stage == "transfer" and self.dig.state is State.COMPLETE
            self.failed.emit(str(exc), exc.stage, retry)
        except Exception as exc:             # connect errors, unexpected bugs
            log.exception("Unexpected error in acquisition worker")
            self.failed.emit(str(exc), "connect", False)
        finally:
            self.done.emit()


class FunctionWorker(QObject):
    """Runs `fn()` once in a thread (e.g. Test Connection, VISA scan)."""

    succeeded = Signal(object)
    errored = Signal(str)
    done = Signal()

    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self.fn = fn

    @Slot()
    def run(self) -> None:
        try:
            self.succeeded.emit(self.fn())
        except Exception as exc:
            self.errored.emit(f"{exc}")
        finally:
            self.done.emit()


def start_worker(worker: QObject, parent: QObject) -> Tuple[QThread, QObject]:
    """Move `worker` to a new QThread and start it. The thread cleans itself up when the worker
    emits done(). Keep the returned references alive while the thread runs."""
    thread = QThread(parent)
    worker.moveToThread(thread)
    thread.started.connect(worker.run)          # type: ignore[attr-defined]
    worker.done.connect(thread.quit)            # type: ignore[attr-defined]
    thread.finished.connect(worker.deleteLater)
    thread.finished.connect(thread.deleteLater)
    thread.start()
    return thread, worker
