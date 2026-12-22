"""Apply settings to scenes (SCENE_SETTINGS_APPLY_DESIGN.md): preview,
apply only the chosen groups and Scenes, locks, block overrides and audio
left alone, the "settings changed" marker, exact undo, the dialog, the
menu / right-panel entry points and the project save.
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import scene_settings_apply as A  # noqa: E402
from engine.models import GenerationParameters, Project, Scene  # noqa: E402


def _scene(sid, **kw):
    s = Scene(name="Scene " + sid, text="Szöveg.")
    s.id = sid
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _book():
    src = _scene("src", voice_profile_id="ferenc", emotion="Calm",
                 speed="Slow",
                 parameters=GenerationParameters(temperature=0.8, top_k=60,
                                                 seed=42))
    a = _scene("a", voice_profile_id="anna",
               audio_assets=[{"id": "x", "generated_at": "20261213_184333"}],
               narration_blocks=[{"id": "b1", "character_id": "c1"},
                                 {"id": "b2", "emotion": "Sad"}])
    b = _scene("b")                                  # parameters None
    c = _scene("c", voice_profile_id="ferenc",
               parameters=GenerationParameters(temperature=0.8, top_k=60))
    return src, [src, a, b, c]


class TestPlan(unittest.TestCase):

    def test_preview_lists_changes_and_skips_the_source(self):
        src, scenes = _book()
        plans = A.plan_apply(src, scenes, ["voice", "generation"])
        self.assertEqual([p.scene_id for p in plans], ["a", "b", "c"])
        pa = plans[0]
        self.assertIn(("voice_profile_id", "anna", "ferenc"), pa.changes)
        self.assertIn(("temperature", 1.0, 0.8), pa.changes)
        self.assertTrue(pa.has_audio)
        self.assertEqual(pa.overrides, 1)            # only the Character
        self.assertEqual(plans[2].changes, [])       # c already matches
        self.assertFalse(plans[2].will_change)

    def test_groups_decide_the_fields(self):
        src, scenes = _book()
        p = A.plan_apply(src, scenes, ["delivery"])[0]
        self.assertEqual({f for f, _o, _n in p.changes}, {"emotion", "speed"})
        self.assertEqual(p.overrides, 1)              # the Sad block
        p = A.plan_apply(src, scenes, ["seed"])[0]
        self.assertEqual(p.changes, [("seed", None, 42)])
        self.assertEqual(A.plan_apply(src, scenes, [])[0].changes, [])

    def test_locked_scene_is_shown_but_not_changed(self):
        src, scenes = _book()
        plans = A.plan_apply(src, scenes, ["voice"], {"a": "generating"})
        self.assertTrue(plans[0].locked)
        self.assertFalse(plans[0].will_change)
        snap = A.apply_settings(src, scenes, ["voice"], ["a", "b"],
                                {"a": "generating"})
        self.assertEqual(snap["changed"], ["b"])
        self.assertEqual(scenes[1].voice_profile_id, "anna")

    def test_describe_change(self):
        self.assertEqual(A.describe_change("temperature", 1.0, 0.8),
                         "temp 1 → 0.8")
        self.assertEqual(A.describe_change("seed", None, 7),
                         "seed random → 7")
        self.assertEqual(A.describe_change("voice_profile_id", "", "f_1",
                                           lambda v: v.upper()),
                         "voice none → F_1")


class TestApplyAndUndo(unittest.TestCase):

    def test_apply_copies_only_chosen_and_keeps_the_rest(self):
        src, scenes = _book()
        a, b, c = scenes[1], scenes[2], scenes[3]
        a.parameters = GenerationParameters(max_new_tokens=1024, seed=5)
        blocks = [dict(x) for x in a.narration_blocks]
        assets = list(a.audio_assets)
        snap = A.apply_settings(src, scenes, ["voice", "generation"],
                                ["a", "b", "c"], now="2026-12-15T10:00:00")
        self.assertEqual(snap["changed"], ["a", "b"])        # c matched
        self.assertEqual(a.voice_profile_id, "ferenc")
        self.assertEqual(a.parameters.temperature, 0.8)
        self.assertEqual(a.parameters.top_k, 60)
        self.assertEqual(a.parameters.seed, 5)               # seed not ticked
        self.assertEqual(a.emotion, None)                    # delivery not
        self.assertEqual(a.narration_blocks, blocks)         # untouched
        self.assertEqual(a.audio_assets, assets)
        self.assertEqual(a.settings_changed_at, "2026-12-15T10:00:00")
        self.assertIsNone(b.settings_changed_at)             # no audio
        self.assertIsInstance(b.parameters, GenerationParameters)
        self.assertIsNot(b.parameters, src.parameters)       # own copy
        self.assertEqual(src.parameters.temperature, 0.8)

    def test_undo_restores_exactly(self):
        src, scenes = _book()
        a, b = scenes[1], scenes[2]
        before_a = (a.voice_profile_id, a.emotion, a.speed,
                    a.parameters, a.settings_changed_at)
        snap = A.apply_settings(src, scenes, list(A.GROUP_ORDER),
                                ["a", "b", "c"])
        self.assertEqual(A.undo_apply(scenes, snap), len(snap["changed"]))
        self.assertEqual((a.voice_profile_id, a.emotion, a.speed,
                          a.parameters, a.settings_changed_at), before_a)
        self.assertIsNone(b.parameters)
        self.assertEqual(b.speed, "Normal")

    def test_settings_newer_than_audio(self):
        src, scenes = _book()
        a = scenes[1]
        self.assertFalse(A.settings_newer_than_audio(a))
        A.apply_settings(src, scenes, ["voice"], ["a"],
                         now="2026-12-15T10:00:00")
        self.assertTrue(A.settings_newer_than_audio(a))
        a.audio_assets.append({"id": "y", "generated_at": "20261215_120000"})
        self.assertFalse(A.settings_newer_than_audio(a))      # regenerated
        a.combined_outputs = [{"created_at": "2026-12-16T09:00:00"}]
        self.assertFalse(A.settings_newer_than_audio(a))

    def test_model_round_trip(self):
        s = _scene("r", settings_changed_at="2026-12-15T10:00:00")
        d = s.to_dict()
        self.assertEqual(Scene.from_dict(d).settings_changed_at,
                         "2026-12-15T10:00:00")
        self.assertNotIn("settings_changed_at", _scene("q").to_dict())
        d["settings_changed_at"] = 5
        self.assertIsNone(Scene.from_dict(d).settings_changed_at)


class _Qt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_apply_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestDialog(_Qt):

    def dialog(self, locked=None):
        from ui.panels.apply_scene_settings_dialog import (
            ApplySceneSettingsPanel,
        )
        src, scenes = _book()
        d = ApplySceneSettingsPanel(src, scenes, locked=locked,
                                    voice_name=str.upper)
        return d, src, scenes

    def test_defaults_and_selection(self):
        d, _src, _scenes = self.dialog()
        self.assertEqual(d.groups(), ["voice", "generation"])
        self.assertEqual(d.chosen_ids(), ["a", "b"])
        self.assertEqual(d._apply_btn.text(), "Apply to 2 scenes")
        self.assertIn("1 scene with audio", d._note.text())
        d.select("noaudio")
        self.assertEqual(d.chosen_ids(), ["b"])
        d.select("none")
        self.assertEqual(d.chosen_ids(), [])
        self.assertFalse(d._apply_btn.isEnabled())
        d.select("all")
        for cb in d._group_boxes.values():
            cb.setChecked(False)
        self.assertEqual(d.chosen_ids(), [])
        self.assertIn("Tick at least one", d._note.text())

    def test_row_checkbox_unticks_a_scene(self):
        from PySide6.QtCore import Qt
        d, _src, _scenes = self.dialog()
        d._table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(d.chosen_ids(), ["b"])

    def test_apply_and_undo_emit(self):
        d, _src, scenes = self.dialog(locked={"b": "generating"})
        got = []
        d.applied.connect(lambda s: got.append(("applied", s)))
        d.undone.connect(lambda s: got.append(("undone", s)))
        self.assertEqual(d.chosen_ids(), ["a"])
        snap = d.apply()
        self.assertEqual(snap["changed"], ["a"])
        self.assertEqual(scenes[1].voice_profile_id, "ferenc")
        self.assertTrue(d._undo_btn.isVisibleTo(d))
        self.assertIn("Applied to 1 scene", d._note.text())
        self.assertIsNone(d.apply())                 # only once
        self.assertEqual(d.undo(), 1)
        self.assertEqual(scenes[1].voice_profile_id, "anna")
        self.assertEqual([k for k, _s in got], ["applied", "undone"])
        self.assertTrue(d._apply_btn.isVisibleTo(d))

    def test_another_scene_can_be_the_source(self):
        d, src, scenes = self.dialog()
        other = next(s for s in scenes if s is not src)
        d._source_combo.setCurrentIndex(d._scenes.index(other))
        ids = [p.scene_id for p in d.plans()]
        self.assertNotIn(other.id, ids)
        self.assertIn(src.id, ids)


class TestMainWindow(_Qt):

    def window(self):
        from engine.engine import Engine
        from ui.main_window import MainWindow
        win = MainWindow(Engine(app_root=self.tmp))
        self.saved = []
        win._project_manager = type(
            "PM", (), {"save_project": lambda _s, p: self.saved.append(p),
                       "list_projects": lambda _s: []})()
        project = Project(name="Book")
        for i in range(3):
            project.add_scene(Scene(name="0{0}".format(i), sort_order=i,
                                    text="Szöveg."))
        win._load_native_project(project)
        return win, project

    def close(self, win):
        win._is_dirty = lambda *a, **k: False
        win.hide()

    def test_menu_and_right_panel_open_the_dialog(self):
        win, project = self.window()
        # One window, one menu entry (2026-12-22).
        self.assertIsNone(win._menu_bar.get_action("apply_scene_settings"))
        self.assertIsNotNone(win._menu_bar.get_action("setup_wizard"))
        texts = [a.text() for a in
                 win._top_nav._nav_buttons["Project"].menu().actions()] \
            if hasattr(win, "_top_nav") else []
        if texts:
            self.assertIn("Project Setup…", texts)
        win._control_panel.apply_to_scenes_requested.emit()
        win_dlg = win._setup_wizard
        self.assertEqual(win_dlg.mode, 1)
        dlg = win_dlg.copy_panel
        self.assertIs(dlg._source, win._active_scene)
        self.assertEqual(len(dlg.plans()), 2)
        win_dlg.reject()
        self.close(win)

    def test_apply_saves_and_marks(self):
        win, project = self.window()
        target = [s for s in project.scenes
                  if s is not win._active_scene][0]
        target.audio_assets = [{"id": "x", "generated_at": "20200101_000000"}]
        win._active_scene.parameters = GenerationParameters(temperature=0.7)
        win._control_panel.set_parameters(win._active_scene.parameters)
        win._on_apply_scene_settings()
        win_dlg = win._setup_wizard
        dlg = win_dlg.copy_panel
        self.saved.clear()
        dlg.apply()
        self.assertEqual(target.parameters.temperature, 0.7)
        self.assertEqual(self.saved, [project])
        self.assertTrue(A.settings_newer_than_audio(target))
        state, tip = win._scene_voice_info(target)
        if state:
            self.assertIn("Settings changed", tip)
        dlg.undo()
        self.assertIsNone(target.parameters)
        self.assertEqual(len(self.saved), 2)
        win_dlg.reject()
        self.close(win)

    def test_copy_onto_the_open_scene_reloads_it(self):
        win, project = self.window()
        other = next(s for s in project.scenes if s is not win._active_scene)
        other.parameters = GenerationParameters(temperature=0.6)
        win._on_apply_scene_settings()
        dlg = win._setup_wizard.copy_panel
        dlg._source_combo.setCurrentIndex(dlg._scenes.index(other))
        dlg.apply()
        win._save_current_scene_state()     # must not write the old one back
        self.assertEqual(win._active_scene.parameters.temperature, 0.6)
        win._setup_wizard.reject()
        self.close(win)

    def test_blocked_while_the_chain_runs(self):
        win, _project = self.window()
        win._chain_running = lambda: True
        win._setup_wizard = None
        win._on_apply_scene_settings()
        self.assertIsNone(win._setup_wizard)
        self.close(win)


if __name__ == "__main__":
    unittest.main()
