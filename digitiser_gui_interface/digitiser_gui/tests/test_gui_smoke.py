"""
End-to-end GUI test with the simulated digitizer (offscreen Qt, no display needed).
Skipped automatically when PySide6 / pyqtgraph are not installed.
"""
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("pyqtgraph")

from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox  # noqa: E402

from core.settings import UserSettings  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def pump(app, cond, timeout=25.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture()
def window(app, tmp_path, monkeypatch):
    shown = []
    for name in ("question", "warning", "information"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, _n=name, **k: (shown.append((_n, a[1:3])), QMessageBox.Yes)[1]))
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: shown.append(("critical", a[1:3]))))
    from gui import acquisition_panel, code_snippets_panel
    monkeypatch.setattr(acquisition_panel.SaveDialog, "exec", lambda self: QDialog.Accepted)
    monkeypatch.setattr(code_snippets_panel, "GENERATED_DIR", tmp_path / "generated")
    from gui.main_window import MainWindow
    w = MainWindow(dark=False, force_demo=True, settings=UserSettings(tmp_path / "settings.json"))
    w.params.auto_arm_check.setChecked(False)          # most tests press ARM themselves
    w.show()
    w.params.auto_arm_check.setChecked(False)          # most tests press ARM themselves
    w.shown = shown
    w.tmp = tmp_path
    yield w
    w.acq._unsaved = False
    w.close()


def prepare_fast_shot(w):
    p = w.params
    i = p.rate_combo.findData(1_000_000)
    p.rate_combo.setCurrentIndex(i)
    p.duration.setValue(20.0)
    p.pre_pct.setValue(10.0)
    p.save_dir.setText(str(w.tmp / "data"))
    p.operator.setText("tester")
    for n, rng in ((1, 256.0), (2, 16.0), (3, 16.0), (4, 16.0)):      # CH1 pickup peaks at ~30 V in the simulation
        p.ch_widgets[n]["range"].setCurrentIndex(p.ch_widgets[n]["range"].findData(rng))
    w.acq.demo_fire.setValue(0.3)
    p._refresh_derived()


def test_full_workflow(app, window):
    w = window
    assert w.stack.currentIndex() == w.PAGE_HOME
    assert "DEMO MODE" in w.home.mode_label.text()
    w.home.buttons["start"].click()
    assert w.stack.currentIndex() == w.PAGE_WORK and w.steps.currentIndex() == w.STEP_PARAMS
    assert not w.step_buttons[w.STEP_ACQ].isEnabled()          # locked workflow: step 2 needs parameters

    prepare_fast_shot(w)
    assert "valid" in w.params.validation_box.toPlainText().lower() or "WARNING" in w.params.validation_box.toPlainText()
    w.params.lock_btn.click()
    assert w.params.locked and not w.params.form.isEnabled()
    assert w.steps.currentIndex() == w.STEP_ACQ and w.acq.arm_btn.isEnabled()
    assert not w.acq.abort_btn.isEnabled()

    w.acq.arm_btn.click()
    assert pump(app, lambda: w.acq.busy)
    assert pump(app, lambda: "FILLING" in w.acq.state_label.text() or "WAITING" in w.acq.state_label.text())
    assert w.acq.abort_btn.isEnabled() and not w.acq.arm_btn.isEnabled()
    assert pump(app, lambda: w.acq.result is not None and not w.acq.busy)

    res = w.acq.result
    assert res.success and len(res.time) == 20_000 and sorted(res.channels) == [1, 2, 3, 4]
    backups = list((w.tmp / "data").rglob("*.npz"))
    assert len(backups) == 1                                       # automatic backup
    assert pump(app, lambda: w.steps.currentIndex() == w.STEP_PLOT)
    assert len(w.plot._plots) >= 4                                 # 4 stacked waveform panels
    assert w.params.shot_id.value() == 2 and w.acq.cfg.experiment.shot_id == 2
    assert "Auto-saved" in w.log_view.toPlainText()
    assert w.acq.state_label.text() in ("SAVED", "TRANSFER COMPLETE")

    # layout / x-axis / smoothing / unit options must not raise
    w.plot.layout_combo.setCurrentIndex(1)
    w.plot.xmode_combo.setCurrentIndex(2)
    w.plot.smooth.setValue(5)
    w.plot.ch_checks[2].setChecked(False)
    w.plot.replot()
    w.plot.layout_combo.setCurrentIndex(0)
    w.plot.xmode_combo.setCurrentIndex(0)
    w.plot.smooth.setValue(1)
    w.plot.ch_checks[2].setChecked(True)

    # transport tab: B(t) needs NA
    w.plot.t_na.setValue(5e-3)
    w.plot.replot()
    assert "B_max" in w.plot.t_info.text() and 30 < float(w.plot.t_info.text().split("B_max = ")[1].split(" T")[0]) < 40

    # PNG export
    from PySide6.QtWidgets import QFileDialog as FD
    png = w.tmp / "fig.png"
    FD.getSaveFileName = staticmethod(lambda *a, **k: (str(png), ""))
    w.plot.save_png()
    assert png.exists() and png.stat().st_size > 1000

    # dark mode toggles cleanly
    w.dark_action.setChecked(True)
    assert w.plot.dark
    w.dark_action.setChecked(False)


def test_unlock_parameters_json_and_snippets(app, window, monkeypatch):
    w = window
    prepare_fast_shot(w)
    w.params.lock_btn.click()
    w.acq.result = object()                                        # pretend a shot exists -> unlock asks to confirm
    w.params.result_exists = True
    w.params.unlock_btn.click()
    assert not w.params.locked and any(n == "question" for n, _ in w.shown)

    f = w.tmp / "params.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(f), "")))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(f), "")))
    w.params.operator.setText("someone")
    w.params.save_file()
    w.params.operator.setText("changed")
    w.params.load_file()
    assert w.params.operator.text() == "someone" and w.params.duration.value() == 20.0

    w.acq.result = None
    w._go_code()
    assert w.stack.currentIndex() == w.PAGE_CODE and w.code.listw.count() == 16
    w.code.generate()
    script = next((w.tmp / "generated").glob("acquire_*.py"))
    compile(script.read_text(), str(script), "exec")
    assert w.code.listw.count() == 17 and "Generated" in w.code.title.text()


def test_abort_while_armed(app, window):
    w = window
    prepare_fast_shot(w)
    w.acq.demo_fire.setValue(600)                                  # the "magnet" never fires
    w.params.lock_btn.click()
    w.acq.arm_btn.click()
    assert pump(app, lambda: "WAITING" in w.acq.state_label.text())
    assert "READY" in w.acq.banner.text()
    w.acq.abort_btn.click()
    assert pump(app, lambda: not w.acq.busy)
    assert w.acq.state_label.text() == "ABORTED" and w.acq.result is None


def test_relay_trip_is_reported(app, window):
    w = window
    prepare_fast_shot(w)
    for n in (2, 3):
        w.params.ch_widgets[n]["range"].setCurrentIndex(w.params.ch_widgets[n]["range"].findData(2.0))
    w.acq.demo_overload.setChecked(True)
    w.params.lock_btn.click()
    w.acq.arm_btn.click()
    assert pump(app, lambda: w.acq.result is not None and not w.acq.busy)
    assert any("RELAY TRIPPED" in w_ for w_ in w.acq.result.warnings)
    assert any(n == "warning" and "RELAY" in str(a) for n, a in w.shown)


def test_auto_arm_on_lock(app, window):
    """Lock alone arms the digitizer; it then waits for the trigger and acquires - no button pressed."""
    w = window
    prepare_fast_shot(w)
    w.params.auto_arm_check.setChecked(True)
    w.params.lock_btn.click()
    assert pump(app, lambda: w.acq.busy)
    assert pump(app, lambda: "WAITING" in w.acq.state_label.text())
    assert "READY" in w.acq.banner.text()
    assert pump(app, lambda: w.acq.result is not None and not w.acq.busy)
    assert w.acq.result.success and len(w.acq.result.time) == 20_000
    assert "Auto-arm" in w.log_view.toPlainText()


def test_lock_arms_automatically(app, window):
    w = window
    prepare_fast_shot(w)
    w.params.auto_arm_check.setChecked(True)
    w.params.lock_btn.click()                                      # no ARM click
    assert pump(app, lambda: w.acq.busy)
    assert pump(app, lambda: "WAITING" in w.acq.state_label.text())
    assert "READY" in w.acq.banner.text()
    assert pump(app, lambda: w.acq.result is not None and not w.acq.busy)
    assert w.acq.result.success and w.params.shot_id.value() == 2
