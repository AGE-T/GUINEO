"""P3.51: what is locked while audio is generated, projects open only with
Open / double click, and the player keeps what is being listened to
(docs/design/P3_51_GENERATION_LOCKS.md)."""
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from test_p3_39_token_integrity import _MWHarness, process


class _Base(_MWHarness):
    @classmethod
    def setUpClass(cls):
        cls._boot()

    @classmethod
    def tearDownClass(cls):
        cls._shutdown()

    def setUp(self):
        from engine.models import Project, Scene
        w = self.win
        pm = w._project_manager
        self.a = Project(name="Alpha")
        self.b = Project(name="Beta")
        for p in (self.a, self.b):
            p.scenes[:] = [Scene(name="01 One", project_id=p.id,
                                 text="First text."),
                           Scene(name="02 Two", project_id=p.id,
                                 text="Second text.")]
            pm.save_project(p)
        w._load_native_project(self.a)
        process()
        self.release = threading.Event()
        self.addCleanup(self._end)
        self._gen = patch.object(self.engine, "_execute_generation",
                                 self._fake_generation)
        self._gen.start()

    def _fake_generation(self, request):
        from engine.models import GenerationResult
        self.release.wait(20)
        return GenerationResult(
            success=False, output_path="", output_duration=0.0,
            output_sample_rate=24000, generation_time=0.0,
            realtime_factor=0.0, parameters=None, voice_profile=None,
            prompt=request.text, timestamp="", warnings=[], errors=[])

    def _end(self):
        self.release.set()
        self.win._batch_manager.stop()
        self.until(lambda: not self.win._generation_state()[0])
        self.win._refresh_generation_lock()
        self._gen.stop()

    def until(self, cond, timeout=8.0):
        end = time.time() + timeout
        while time.time() < end:
            process()
            if cond():
                return
            time.sleep(0.01)
        self.fail("timeout")

    def single(self, scene, preview=False):
        from engine.models import GenerationParameters, GenerationRequest
        req = GenerationRequest(text="x", parameters=GenerationParameters())
        req.scene_id = scene.id if scene else None
        req.preview = preview
        self.engine.generate(req)
        process()

    def batch(self, scene, n=2):
        from engine.batch_manager import BatchJob
        from engine.models import GenerationParameters
        bm = self.win._batch_manager
        bm.clear_finished()
        for i in range(n):
            bm.add_job(BatchJob(prompt="p%d" % i, voice_id=None,
                                parameters=GenerationParameters(),
                                name="j%d" % i, scene_id=scene.id))
        self.assertTrue(bm.start())
        self.until(lambda: self.win._lock_key[0] == "batch")

    def act(self, name):
        return self.win._menu_bar.get_action(name)

    @property
    def banner(self):
        return self.win._project_scene_bar.generation_banner


class TestLocks(_Base, unittest.TestCase):
    def test_batch_locks_projects_and_its_own_scene_only(self):
        w = self.win
        one, two = self.a.scenes
        self.batch(one)
        for name in ("new_project", "open_project", "import_book",
                     "assemble_scenes", "export_project", "setup_wizard",
                     "generate_all_scenes", "clear"):
            self.assertFalse(self.act(name).isEnabled(), name)
            self.assertIn("being generated", self.act(name).toolTip())
        self.assertTrue(self.act("new_scene").isEnabled())
        self.assertTrue(self.act("voice_library").isEnabled())
        self.assertTrue(w._editor._editor.isReadOnly())
        self.assertFalse(w._control_panel._controls.isEnabled())
        self.assertFalse(w._sidebar._assemble_btn.isEnabled())
        self.assertIn("01 One", self.banner.label.text())
        self.assertIn("part 1 of 2", self.banner.label.text())
        # No way into another project.
        w._on_project_switch(self.b.id)
        w._on_recent_project_clicked(self.b.id)
        w._on_recent_scene_clicked(self.b.scenes[0].id)
        self.assertIs(w._active_project, self.a)
        # The other Scene is free.
        w._switch_to_scene(two.id)
        self.assertIs(w._active_scene, two)
        self.assertFalse(w._editor._editor.isReadOnly())
        self.assertTrue(w._control_panel._controls.isEnabled())
        self.assertTrue(self.act("clear").isEnabled())
        self.assertFalse(w._editor._generate_long_btn.isEnabled())
        w._switch_to_scene(one.id)
        self.assertTrue(w._editor._editor.isReadOnly())
        self.assertEqual(w._editor.get_text(), "First text.")
        # Everything comes back, with the old tooltips.
        self.release.set()
        self.until(lambda: not w._lock_key[0])
        self.assertFalse(w._editor._editor.isReadOnly())
        self.assertTrue(self.act("new_project").isEnabled())
        self.assertNotIn("generated", self.act("new_project").toolTip())
        self.assertTrue(w._editor._generate_long_btn.isEnabled())
        self.assertTrue(w._sidebar._assemble_btn.isEnabled())
        self.assertTrue(self.banner.isHidden())
        self.assertFalse(w._lock_timer.isActive())

    def test_stop_in_the_strip(self):
        self.batch(self.a.scenes[0])
        self.banner.stop_btn.click()
        self.assertFalse(self.banner.stop_btn.isEnabled())
        self.release.set()
        self.until(lambda: not self.win._lock_key[0])
        self.batch(self.a.scenes[0])
        self.assertTrue(self.banner.stop_btn.isEnabled())

    def test_paused_batch_stays_locked(self):
        self.batch(self.a.scenes[0])
        self.win._batch_manager.pause()
        self.win._refresh_generation_lock()
        self.assertIn("paused", self.banner.label.text())
        self.assertFalse(self.act("open_project").isEnabled())

    def test_single_generation(self):
        self.single(self.a.scenes[0])
        self.assertEqual(self.win._lock_key, ("single", True))
        with patch.object(self.win._sidebar, "refresh_character_rows_voices"):
            before = self.win._editor.get_text()
            self.win._on_clear()
            self.assertEqual(self.win._editor.get_text(), before)

    def test_a_voice_sample_locks_nothing(self):
        self.single(None, preview=True)
        self.assertEqual(self.win._generation_state()[0], "")
        self.assertTrue(self.act("open_project").isEnabled())

    def test_chain_locks_scenes_too(self):
        w = self.win
        with patch.object(type(w), "_chain_running", lambda s: True):
            w._set_chain_lock(True)
            w._on_chain_progress(1, 2, "01 One")
            self.assertIn("All Scenes 1 / 2", self.banner.label.text())
            for name in ("new_scene", "pronunciation", "open_project"):
                self.assertFalse(self.act(name).isEnabled(), name)
            one = w._active_scene
            w._switch_to_scene(self.a.scenes[1].id)
            w._on_project_switch(self.b.id)
            w._on_new_scene()
            self.assertIs(w._active_scene, one)
            self.assertIs(w._active_project, self.a)
            self.assertEqual(len(self.a.scenes), 2)
            self.assertTrue(w._editor._editor.isReadOnly())
        w._set_chain_lock(False)
        self.assertTrue(self.act("new_scene").isEnabled())
        self.assertFalse(w._editor._editor.isReadOnly())

    def test_locked_editor_refuses_block_edits(self):
        ed = self.win._editor
        ed.set_locked("why")
        self.addCleanup(ed.set_locked, "")
        ed._on_replace_all("First", "Other", False)
        self.assertEqual(ed.get_text(), "First text.")
        self.assertFalse(ed._properties_panel.isEnabled())
        self.assertEqual(ed._blocks_btn.toolTip(), "why")


class TestOpenProjects(_Base, unittest.TestCase):
    def rows(self):
        w = self.win
        w._on_nav_context_changed("Projects")
        process()
        lay = w._sidebar._context_list_layout
        out = {}
        for i in range(lay.count()):
            r = lay.itemAt(i).widget()
            if r is not None and hasattr(r, "_openable"):
                out[r._scene_id] = r
        return out

    def test_click_selects_open_switches(self):
        rows = self.rows()
        row = rows[self.b.id]
        QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(20, 10))
        self.assertIs(self.win._active_project, self.a)
        self.assertFalse(row._open_btn.isHidden())
        row._open_btn.click()
        self.assertIs(self.win._active_project, self.b)

    def test_double_click_and_enter(self):
        row = self.rows()[self.b.id]
        QTest.mouseDClick(row, Qt.MouseButton.LeftButton, pos=QPoint(20, 10))
        self.assertIs(self.win._active_project, self.b)
        row = self.rows()[self.a.id]
        QTest.keyClick(row, Qt.Key.Key_Space)
        self.assertIs(self.win._active_project, self.b)
        QTest.keyClick(row, Qt.Key.Key_Return)
        self.assertIs(self.win._active_project, self.a)

    def test_the_open_project_is_not_reloaded(self):
        w = self.win
        w._switch_to_scene(self.a.scenes[1].id)
        row = self.rows()[self.a.id]
        QTest.mouseDClick(row, Qt.MouseButton.LeftButton, pos=QPoint(20, 10))
        self.assertIs(w._active_scene, self.a.scenes[1])
        self.assertTrue(row._open_btn.isHidden())

    def test_recent_scene_of_another_project_needs_open(self):
        w = self.win
        w._load_native_project(self.b)
        w._switch_to_scene(self.b.scenes[1].id)
        w._load_native_project(self.a)
        w._on_nav_context_changed("Scenes")
        process()
        lay = w._sidebar._scene_list_layout
        rows = {r._scene_id: r for r in
                (lay.itemAt(i).widget() for i in range(lay.count()))
                if hasattr(r, "_openable")}
        self.assertTrue(rows[self.b.scenes[1].id]._openable)
        for s in self.a.scenes:
            if s.id in rows:
                self.assertFalse(rows[s.id]._openable)

    def test_top_list(self):
        bar = self.win._project_scene_bar
        self.win._update_recents()
        menu = bar._project_label.menu()
        act = next(a for a in menu.actions() if a.text() == "Beta")
        row = act.defaultWidget()
        QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(40, 10))
        self.assertIs(self.win._active_project, self.a)
        self.assertFalse(row.open_btn.isHidden())
        row.open_btn.click()
        process()
        self.assertIs(self.win._active_project, self.b)

    def test_top_list_locked(self):
        self.batch(self.a.scenes[0])
        menu = self.win._project_scene_bar._project_label.menu()
        acts = {a.text(): a for a in menu.actions()}
        self.assertFalse(acts["Beta"].defaultWidget().open_btn.isEnabled())
        self.assertFalse(acts["New Project"].isEnabled())
        self.assertFalse(acts["Delete Project"].isEnabled())


class TestPlayerKeepsPlaying(_Base, unittest.TestCase):
    def show(self, state, path):
        with patch.object(self.engine, "get_playback_state",
                          return_value=state):
            return self.win._show_new_audio(3.0, 24000, path)

    def test_offer_while_listening(self):
        wf = self.win._waveform
        btn = wf._island.new_audio
        self.assertTrue(self.show("stopped", "one.wav"))
        self.assertEqual(wf.current_path, "one.wav")
        for state in ("playing", "paused"):
            self.assertFalse(self.show(state, "two.wav"))
            self.assertEqual(wf.current_path, "one.wav")
            self.assertFalse(btn.isHidden())
        self.assertFalse(self.show("playing", "three.wav"))
        btn.click()
        self.assertEqual(wf.current_path, "three.wav")
        self.assertTrue(btn.isHidden())

    def test_playing_the_offered_file_elsewhere_drops_the_offer(self):
        wf = self.win._waveform
        self.show("stopped", "one.wav")
        self.show("playing", "two.wav")
        wf.set_audio_info(3.0, 24000, "two.wav")
        self.assertTrue(wf._island.new_audio.isHidden())


if __name__ == "__main__":
    unittest.main()
