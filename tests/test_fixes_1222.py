"""2026-12-22: the audit's scene ownership bugs (H7, H8, H9), the start-up
and background fixes (H10, H13), and the merged / new windows' wiring."""
from __future__ import annotations

import os
import sys
import tempfile
import shutil
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))

from PySide6.QtWidgets import QApplication, QWidget        # noqa: E402

from engine.models import (                                # noqa: E402
    GenerationRequest, GenerationResult, Project, Scene,
)


def _project(name):
    p = Project(name=name)
    for i in range(2):
        p.add_scene(Scene(name="{0} {1}".format(name, i), sort_order=i,
                          text="Szöveg."))
    return p


class _Win(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        from engine.engine import Engine
        from ui.main_window import MainWindow
        self.tmp = tempfile.mkdtemp(prefix="ss_1222_")
        self.win = MainWindow(Engine(app_root=self.tmp))
        self.saved = []
        self.a, self.b = _project("A"), _project("B")
        live = {self.a.id: self.a, self.b.id: self.b}
        self.win._project_manager = type("PM", (), {
            "save_project": lambda _s, p: self.saved.append(p),
            "load_project": lambda _s, pid: live.get(pid),
            "list_projects": lambda _s: []})()
        self.win._load_native_project(self.a)

    def tearDown(self):
        self.win._is_dirty = lambda *a, **k: False
        self.win.hide()
        self.win.deleteLater()
        self.app.processEvents()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def batch(self, scene):
        """A scene-mode Batch window bound to ``scene``."""
        dlg = mock.MagicMock()
        dlg.scene = scene
        self.win._alive_batch_dialog = lambda: dlg
        self.win._batch_dialog = dlg
        return dlg


class TestBatchWindowFollowsItsScene(_Win):
    def test_target_is_the_windows_scene(self):
        w = self.win
        self.assertIs(w._batch_target()[1], w._active_scene)
        other = next(s for s in self.a.scenes if s is not w._active_scene)
        self.batch(other)
        self.assertEqual(w._batch_target(), (self.a, other))

    def test_combine_uses_the_bound_scene(self):
        w = self.win
        other = next(s for s in self.a.scenes if s is not w._active_scene)
        self.batch(other)
        with mock.patch.object(w, "_combine_scene") as comb:
            w._on_combine_scene_requested()
        comb.assert_called_once_with(other)

    def test_readd_missing_needs_the_scene_open(self):
        w = self.win
        other = next(s for s in self.a.scenes if s is not w._active_scene)
        self.batch(other)
        with mock.patch("ui.main_window.QMessageBox.information") as info:
            w._on_readd_missing_parts()
        self.assertIn(other.name, info.call_args[0][2])

    def test_deleted_scene_is_reported(self):
        self.batch(Scene(name="gone", text="x"))
        with mock.patch("ui.main_window.QMessageBox.information") as info, \
                mock.patch.object(self.win, "_combine_scene") as comb:
            self.win._on_combine_scene_requested()
        comb.assert_not_called()
        self.assertIn("deleted", info.call_args[0][2])


class TestDeletedSceneOwnsNothing(_Win):
    def test_no_fallback_for_a_known_scene_id(self):
        w = self.win
        active = w._active_scene
        _p, s = w._scene_owner("no-such-scene", self.a, active)
        self.assertIsNone(s)
        _p, s = w._scene_owner(None, self.a, active)
        self.assertIs(s, active)

    def test_result_is_not_registered_on_another_scene(self):
        from engine.audio_provenance import register_generation_result
        path = os.path.join(self.tmp, "x.wav")
        open(path, "wb").write(b"RIFF")
        scene = self.a.scenes[0]
        out = register_generation_result(
            self.a, GenerationResult(success=True, output_path=path,
                                     scene_id="deleted"),
            scene_fallback=scene)
        self.assertIsNone(out)
        self.assertEqual(scene.audio_assets or [], [])

    def test_delete_refused_while_its_audio_is_generated(self):
        w = self.win
        scene = w._active_scene
        other = next(s for s in self.a.scenes if s is not scene)
        job = mock.Mock(scene_id=other.id)
        job.status.value = "generating"
        bm = mock.Mock(is_running=True, jobs=[job])
        real, w._batch_manager = w._batch_manager, bm
        try:
            self.assertFalse(w._generation_uses([scene]))
            self.assertTrue(w._generation_uses([other]))
            self.assertIn(other.id, w._apply_settings_locks())
            job.scene_id = scene.id
            with mock.patch("ui.main_window.QMessageBox.information") as i, \
                    mock.patch("ui.main_window.QMessageBox.question") as q:
                w._on_delete_scene()
                w._on_delete_project()
            self.assertEqual(i.call_count, 2)
            q.assert_not_called()
            self.assertIn(scene, self.a.scenes)
        finally:
            w._batch_manager = real


class TestRegenerateAfterProjectSwitch(_Win):
    def test_the_owning_scene_gives_the_new_version(self):
        """H9: the job's Scene is in project A, project B is open."""
        w = self.win
        scene = self.a.scenes[0]
        self.batch(scene)
        w._load_native_project(self.b)
        self.assertIsNone(self.b.get_scene(scene.id))
        with mock.patch.object(w, "_scene_owner",
                               return_value=(self.a, scene)) as owner:
            self.assertEqual(w._batch_target(), (self.a, scene))
        owner.assert_called_with(scene.id)

    def test_parts_of_a_deleted_scene_are_not_generated(self):
        from engine.batch_manager import JobStatus
        w = self.win
        job = mock.Mock(scene_id="deleted", part_index=1,
                        status=JobStatus.COMPLETED,
                        output_filename="old_v01.wav",
                        request=GenerationRequest(text="x"))
        bm = mock.MagicMock(is_running=False, jobs=[job])
        real, w._batch_manager = w._batch_manager, bm
        w._scene_owner = lambda *a, **k: (None, None)
        try:
            with mock.patch.object(type(w._engine), "is_model_loaded",
                                   new_callable=mock.PropertyMock,
                                   return_value=True), \
                    mock.patch("ui.main_window.QMessageBox") as box:
                w._on_generate_selected([0])
            self.assertIn("no longer", box.information.call_args[0][2])
            self.assertEqual(job.output_filename, "old_v01.wav")
            self.assertEqual(job.status, JobStatus.COMPLETED)
            bm.start.assert_not_called()
        finally:
            w._batch_manager = real


class TestWindowsAndButtons(_Win):
    def test_mix_button_sits_right_above_assemble(self):
        sb = self.win._sidebar
        lay = sb._assemble_btn.parentWidget().layout()
        self.assertEqual(lay.indexOf(sb._mix_btn) + 1,
                         lay.indexOf(sb._assemble_btn))
        self.assertEqual(sb._mix_btn.styleSheet(),
                         sb._assemble_btn.styleSheet())
        sb._mix_btn.click()
        mix = self.win._mix_window
        self.assertTrue(mix.isVisible())
        self.assertEqual(mix._views.currentIndex(), 0)
        self.assertIsNone(
            self.win._menu_bar.get_action("master_existing"))
        self.win._on_master_existing()          # Assemble window's button
        self.assertEqual(mix._views.currentIndex(), 1)
        got = {"id": "n", "output_path": "x.wav"}
        mix.file_mastered.emit(self.b, got)     # started for another one
        self.assertEqual((self.b.combined_outputs, self.saved[-1]),
                         ([got], self.b))
        mix.close()

    def test_master_page_never_wider_than_the_panel(self):
        self.win._on_open_mix_master()
        mix = self.win._mix_window
        mix._tabs.setCurrentIndex(1)
        mix.set_fine_tune_open(True)
        self.app.processEvents()
        from PySide6.QtWidgets import QScrollArea
        areas = [a for a in mix._inspector.findChildren(QScrollArea)
                 if a.isAncestorOf(mix._preset_combo)]
        self.assertTrue(areas)
        page = areas[0].widget()
        self.assertLessEqual(page.minimumSizeHint().width(),
                             areas[0].viewport().width())
        mix.close()

    def test_voices_icon_opens_voice_profiles(self):
        nav = self.win._top_nav
        self.assertIn("Voice Profiles", nav._voices_btn.toolTip())
        self.assertFalse(nav._voices_btn.icon().isNull())
        with mock.patch.object(self.win, "_on_open_voice_library") as op:
            nav._voices_btn.click()
        op.assert_called_once()

    def test_background_falls_back_when_opengl_fails_later(self):
        from PySide6.QtCore import Signal

        class Broken(QWidget):
            init_failed = Signal()
            stop = pause = resume = lambda self: None

        old = self.win._ambient_bg
        if old is not None:
            old.stop()
        self.win._ambient_bg = Broken(self.win)
        self.win._on_ambient_failed()
        from ui.panels.ambient_cpu_static import AmbientBackgroundCPUStatic
        self.assertIsInstance(self.win._ambient_bg,
                              AmbientBackgroundCPUStatic)


class TestVoiceProfilesWindow(_Win):
    def test_search_and_hidden_unknown_facts(self):
        from ui.panels.voice_library import VoiceLibraryDialog
        eng = self.win._engine
        anna = eng.create_voice("Anna")
        eng.create_voice("Béla")
        d = VoiceLibraryDialog(eng, None)
        self.assertEqual(d._count_label.text(), "2")
        d._search.setText("ann")
        self.assertEqual(d._count_label.text(), "1 of 2")
        d._show_voice_info(anna.id)
        self.assertTrue(d._facts[d._gender_label].isHidden())
        self.assertFalse(d._play_btn.isEnabled())
        d.reject()

    def test_stop_turns_back_when_the_sample_ends(self):
        from ui.panels.voice_library import VoiceLibraryDialog
        d = VoiceLibraryDialog(self.win._engine, None)
        d._playing_id = "x"
        d._set_play_button(True)
        d._play_ticks = 10
        d._on_play_poll()                       # the player is stopped
        self.assertIsNone(d._playing_id)
        self.assertEqual(d._play_btn.text(), "Play sample")
        d.reject()


class TestStart(unittest.TestCase):
    def test_gui_does_not_share_the_launcher_console(self):
        import logging
        import bootstrap
        tmp = tempfile.mkdtemp(prefix="ss_boot_")
        os.makedirs(os.path.join(tmp, "logs"))
        try:
            with mock.patch.object(bootstrap, "APP_ROOT", tmp), \
                    mock.patch.object(bootstrap, "is_windows",
                                      return_value=True), \
                    mock.patch.object(bootstrap.subprocess, "Popen") as po:
                bootstrap.start_application(logging.getLogger("t"))
            kw = po.call_args.kwargs
            self.assertTrue(kw["creationflags"] & 0x08000000)
            self.assertEqual(kw["stdin"], bootstrap.subprocess.DEVNULL)
            self.assertTrue(os.path.isfile(
                os.path.join(tmp, "logs", "startup.log")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
