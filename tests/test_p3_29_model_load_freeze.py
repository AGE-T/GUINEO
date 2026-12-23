"""Loading the model must never freeze the window (P3.29).

The "Loading Model" dialog used to stand still ("Not Responding") for the
whole load, because ModelManager.status(), called on the GUI thread, waited
for the lock that load() held. Now load() works outside the state lock and
publishes what it is doing on ModelStatus.phase, which the dialog polls.
"""

from __future__ import annotations
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer

_app = QApplication.instance() or QApplication([])

from ui.theme import apply_theme, DEFAULT_THEME
apply_theme(_app, DEFAULT_THEME)


PHASE = "Loading the speech engine..."


class _FakeEngine:
    """Stands in for native_engine.NativeModel; starting takes a while."""

    def __init__(self, delay=0.1, fail=False):
        self.delay, self.fail = delay, fail
        self.starts = 0
        self.finished_at = None

    def __call__(self, app_root):
        self.starts += 1
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("simulated start failure")
        self.finished_at = time.time()
        return types.SimpleNamespace(gpu_name="Fake GPU", close=lambda: None)

    def patches(self):
        return [patch("engine.native_engine.NativeModel", self),
                patch("engine.native_engine.gpu_name",
                      return_value="Fake GPU"),
                patch("engine.native_pin.problems", return_value=[])]


# ---------------------------------------------------------------------------
# Pure ModelManager tests
# ---------------------------------------------------------------------------
class TestModelManagerLoad(unittest.TestCase):
    def manager(self, fake):
        from engine.events import EventBus, EventType
        from engine.model_manager import ModelManager
        for p in fake.patches():
            p.start()
            self.addCleanup(p.stop)
        bus, self.events = EventBus(), []
        for kind in (EventType.ENGINE_STATUS_CHANGED, EventType.MODEL_LOADED):
            bus.subscribe(kind, self.events.append)
        self.loaded = lambda: [e for e in self.events
                               if e.type == EventType.MODEL_LOADED]
        return ModelManager(bus, tempfile.gettempdir())

    def test_readers_never_wait_for_a_running_load(self):
        manager = self.manager(_FakeEngine(delay=1.0))
        worker = threading.Thread(target=manager.load, daemon=True)
        worker.start()
        time.sleep(0.2)
        start = time.time()
        status, loaded = manager.status(), manager.is_loaded
        took = time.time() - start
        worker.join(timeout=10)
        self.assertEqual((status.loading, status.model_loaded, loaded),
                         (True, False, False))
        self.assertLess(took, 0.30)
        self.assertTrue(manager.is_loaded)

    def test_phase_and_events(self):
        fake = _FakeEngine()
        manager = self.manager(fake)
        status = manager.load()
        self.assertIn(PHASE, [e.data.phase for e in self.events])
        self.assertEqual((status.model_loaded, status.loading, status.phase),
                         (True, False, ""))
        manager.load()                    # already loaded: nothing happens
        self.assertEqual((fake.starts, len(self.loaded())), (1, 1))

    def test_a_failed_load_leaves_a_clean_state(self):
        from engine.errors import ModelLoadFailed
        manager = self.manager(_FakeEngine(fail=True))
        with self.assertRaisesRegex(ModelLoadFailed, "simulated"):
            manager.load()
        status = manager.status()
        self.assertEqual((status.model_loaded, status.loading, status.phase,
                          self.loaded()), (False, False, "", []))


# ---------------------------------------------------------------------------
# Dialog-level tests
# ---------------------------------------------------------------------------
class TestDialogPhasePolling(unittest.TestCase):

    def test_dialog_poll_updates_status_text(self):
        from ui.panels.model_load_dialog import ModelLoadDialog

        current = {"phase": ""}

        def status_fn():
            return types.SimpleNamespace(phase=current["phase"])

        dlg = ModelLoadDialog(None, status_fn=status_fn)
        try:
            dlg.start()
            dlg._poll_status()
            self.assertEqual(dlg._status.text(), "Initializing...")
            current["phase"] = "Loading model weights..."
            dlg._poll_status()
            self.assertEqual(dlg._status.text(), "Loading model weights...")
            current["phase"] = "Moving model to CUDA..."
            dlg._poll_status()
            self.assertEqual(dlg._status.text(), "Moving model to CUDA...")
        finally:
            dlg.stop()

    def test_dialog_empty_phase_keeps_previous_text(self):
        from ui.panels.model_load_dialog import ModelLoadDialog

        def status_fn():
            return types.SimpleNamespace(phase="")

        dlg = ModelLoadDialog(None, status_fn=status_fn)
        try:
            dlg.start()
            dlg.set_status("Loading model weights...")
            dlg._poll_status()
            self.assertEqual(dlg._status.text(), "Loading model weights...",
                             "empty phase must not clobber the status text")
        finally:
            dlg.stop()

    def test_dialog_status_fn_exception_swallowed(self):
        from ui.panels.model_load_dialog import ModelLoadDialog

        def boom():
            raise RuntimeError("status query failed")

        dlg = ModelLoadDialog(None, status_fn=boom)
        try:
            dlg.start()
            dlg._poll_status()      # must not raise
            self.assertEqual(dlg._status.text(), "Initializing...")
        finally:
            dlg.stop()

    def test_dialog_without_status_fn_still_ticks(self):
        from ui.panels.model_load_dialog import ModelLoadDialog
        dlg = ModelLoadDialog(None)
        try:
            dlg.start()
            dlg._poll_status()
            self.assertEqual(dlg._timer_label.text(), "Elapsed: 00:00")
        finally:
            dlg.stop()


# ---------------------------------------------------------------------------
# Full MainWindow runtime — the golden regression (the user's scenario)
# ---------------------------------------------------------------------------
class TestMainWindowLoadAlive(unittest.TestCase):
    """Real Engine + real MainWindow; a slow fake model load; the GUI
    event loop must stay ALIVE for the whole load (pre-fix: one blocked
    processEvents() covering the entire load => "(Not Responding)")."""

    @classmethod
    def setUpClass(cls):
        import logging
        logging.disable(logging.WARNING)
        from engine.engine import Engine
        from ui.main_window import MainWindow

        cls.tmpdir = tempfile.mkdtemp(prefix="ss_p329_rt_")
        cls.fake = _FakeEngine(delay=1.8)
        cls._patches = cls.fake.patches()
        for p in cls._patches:
            p.start()
        # Fresh Engine in a fresh tmpdir: nothing is loaded yet.
        cls.engine = Engine(app_root=cls.tmpdir)
        cls.win = MainWindow(cls.engine)
        # Neutralise the startup "load model?" offer (a modal would
        # corrupt the timing loop).
        cls.win._offer_model_load = lambda: None

    @classmethod
    def tearDownClass(cls):
        import logging
        try:
            d = getattr(cls.win, "_model_load_dialog", None)
            if d is not None:
                d.stop()
                cls.win._model_load_dialog = None
            cls.win.close()
        except Exception:
            pass
        for p in cls._patches:
            p.stop()
        logging.disable(logging.NOTSET)
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_gui_alive_for_whole_load(self):
        """THE user scenario: during the simulated load the watchdog
        QTimer must keep firing (healthy event loop), the dialog elapsed
        timer must advance, load phases must become visible, and the
        dialog must close with the model loaded at the end."""
        win = self.win
        ticks = []
        watchdog = QTimer(win)
        watchdog.setInterval(50)
        watchdog.timeout.connect(lambda: ticks.append(time.time()))
        watchdog.start()

        t_start = time.time()
        win._load_model()
        dlg = win._model_load_dialog
        self.assertIsNotNone(dlg)
        self.assertIsNotNone(dlg._status_fn,
                             "MainWindow must wire the dialog's phase poll")

        max_block = 0.0
        phase_texts = set()
        last_elapsed = None
        elapsed_changes = 0
        deadline = t_start + 15.0
        while time.time() < deadline:
            if win._model_load_dialog is None:
                break
            p0 = time.time()
            _app.processEvents()
            max_block = max(max_block, time.time() - p0)
            if win._model_load_dialog is None:
                break
            phase_texts.add(dlg._status.text())
            txt = dlg._timer_label.text()
            if txt != last_elapsed:
                elapsed_changes += 1
                last_elapsed = txt
            time.sleep(0.01)
        watchdog.stop()

        t_worker_end = (self.fake.finished_at or time.time()) + 0.5
        ticks_during_load = [t for t in ticks if t <= t_worker_end]

        # 1. The dialog closed and the model is loaded ("eltűnik" — only
        #    AFTER the load, never before).
        self.assertIsNone(win._model_load_dialog,
                          "dialog did not close after the load")
        self.assertTrue(self.engine._model.is_loaded)

        # 2. The GUI thread stayed alive for the whole load: the watchdog
        #    (50 ms) fired at a healthy rate while the worker was loading
        #    (pre-fix: 0 ticks — one blocked call for the entire load).
        load_window = t_worker_end - t_start
        healthy = int(load_window / 0.05)
        self.assertGreaterEqual(
            len(ticks_during_load), max(3, int(healthy * 0.5)),
            "only %d watchdog ticks in a %.2fs load (healthy ~%d) — the "
            "frozen Loading-Model-dialog regression"
            % (len(ticks_during_load), load_window, healthy))

        # 3. No single event-loop block over 0.5s (pre-fix: ~the whole
        #    load; Windows shows "(Not Responding)" after ~5s).
        self.assertLess(max_block, 0.5,
                        "a single processEvents() call blocked %.2fs"
                        % max_block)

        # 4. The dialog elapsed timer advanced DURING the load (the
        #    screenshot symptom: the timer never ticked).
        self.assertGreaterEqual(elapsed_changes, 2,
                                "dialog elapsed timer never advanced during "
                                "the load")

        # 5. Load phases became visible (screenshot symptom: stuck at
        #    "Initializing...").
        self.assertIn(PHASE, phase_texts)

    def test_stale_deferred_close_spares_newer_dialog(self):
        """P3.29 (found by ss/e2e/e2e_p329.py S7): a deferred close
        scheduled for load #1 (whose dialog the user CANCELLED — the
        background load continues) must NOT kill a NEWER load's dialog
        when it fires. Pre-fix sequence: the stale singleShot(0) close
        ran inside the new dialog's start() event pump and closed the
        NEW dialog — the load continued invisibly and the
        generate-after-load chain never fired."""
        from ui.panels.model_load_dialog import ModelLoadDialog
        from engine.models import ModelStatus
        win = self.win

        dlg1 = ModelLoadDialog(win, status_fn=lambda: None)
        win._model_load_dialog = dlg1
        dlg1.start()
        # Load #1's worker completes -> the close is scheduled FOR dlg1.
        win._close_model_load_dialog(ModelStatus(model_loaded=True))
        # ... but the user had meanwhile cancelled dlg1 and started
        # load #2 (a NEW dialog is current):
        dlg2 = ModelLoadDialog(win, status_fn=lambda: None)
        win._model_load_dialog = dlg2
        dlg2.start()      # its internal event pump delivers the stale close
        _app.processEvents()
        _app.processEvents()
        try:
            self.assertIs(win._model_load_dialog, dlg2,
                          "a stale deferred close killed the NEWER load's "
                          "dialog")
            self.assertTrue(dlg2.isVisible(),
                            "the newer load's dialog was hidden by a stale "
                            "close")
        finally:
            dlg2.stop()
            win._model_load_dialog = None
            dlg1.stop()

    def test_matching_deferred_close_still_works(self):
        """The identity guard must not break the NORMAL close: a close
        scheduled for the CURRENT dialog still closes it."""
        from ui.panels.model_load_dialog import ModelLoadDialog
        from engine.models import ModelStatus
        win = self.win

        dlg = ModelLoadDialog(win, status_fn=lambda: None)
        win._model_load_dialog = dlg
        dlg.start()
        win._close_model_load_dialog(ModelStatus(model_loaded=True))
        _app.processEvents()
        _app.processEvents()
        try:
            self.assertIsNone(win._model_load_dialog,
                              "the matching close did not close the dialog")
        finally:
            d = getattr(win, "_model_load_dialog", None)
            if d is not None:
                d.stop()
                win._model_load_dialog = None
            dlg.stop()

    def test_generate_path_wires_status_fn_too(self):
        """_load_model_and_generate uses the same phase-poll wiring."""
        win = self.win
        seen = {}

        def fake_load(callback=None):
            dlg = win._model_load_dialog
            seen["status_fn"] = getattr(dlg, "_status_fn", None)
            return None

        with patch.object(self.engine, "load_model", side_effect=fake_load):
            win._load_model_and_generate("hello")
        try:
            # bound methods: compare by == (same __self__ + __func__),
            # not by identity (each access creates a new bound object)
            self.assertEqual(seen.get("status_fn"),
                             self.engine.get_model_status)
            self.assertIsNotNone(seen.get("status_fn"))
        finally:
            d = getattr(win, "_model_load_dialog", None)
            if d is not None:
                d.stop()
                win._model_load_dialog = None


if __name__ == "__main__":
    unittest.main(verbosity=2)
