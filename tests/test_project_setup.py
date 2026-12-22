"""Setup wizard (docs/design/SETUP_WIZARD_DESIGN.md): presets, plan,
apply, undo, the dialog, the MainWindow wiring and the preview sample."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))

from engine import project_setup as PS                     # noqa: E402
from engine.eq import match_tone                           # noqa: E402
from engine.mastering import master_settings               # noqa: E402
from engine.models import (                                # noqa: E402
    Character, GenerationParameters, Project, Scene,
)


def _project():
    p = Project(name="Book")
    for i in range(3):
        p.add_scene(Scene(name="0{0}".format(i), sort_order=i,
                          text="Első mondat. Második mondat."))
    done = p.scenes[2]
    done.audio_assets = [{"path": "x.wav", "generated_at": "20261201_100000"}]
    done.voice_profile_id = "old"
    done.parameters = GenerationParameters(temperature=1.0, top_p=0.95,
                                           top_k=80, max_new_tokens=1234,
                                           append_silence=0.2, seed=7)
    p.add_character(Character(name="Anna", voice_profile_id="anna"))
    p.add_character(Character(name="Béla"))
    return p


VOICES = [{"id": "dori", "name": "Dori", "duration": 34.0,
           "reference_path": ""},
          {"id": "anna", "name": "Anna", "duration": 20.0,
           "reference_path": ""}]


class TestPresets(unittest.TestCase):
    def test_kinds_and_styles_are_complete(self):
        for k in PS.KIND_ORDER:
            d = PS.kind_defaults(k)
            self.assertIn(d["style"], PS.READING_STYLES)
            self.assertTrue(PS.PROJECT_KINDS[k]["note"])
        for k in PS.STYLE_ORDER:
            st = PS.READING_STYLES[k]
            self.assertIn(st["freedom"], PS.FREEDOM)
            self.assertTrue(st["note"])
            self.assertIn(st["delivery"], ("Expressive Low", "Normal",
                                           "Expressive High"))

    def test_style_values_and_fine_tune(self):
        c = PS.SetupChoices(style="bedtime")
        v = PS.style_values(c)
        self.assertEqual((v["speed"], v["emotion"]), ("Slow", "Contentment"))
        self.assertEqual(v["temperature"], 0.8)
        self.assertFalse(PS.style_is_custom(c))
        c.freedom_override = "strict"
        self.assertTrue(PS.style_is_custom(c))
        self.assertEqual(PS.style_values(c)["top_k"], 50)

    def test_kind_sets_defaults_but_keeps_voices(self):
        c = PS.SetupChoices(narrator_voice_id="dori")
        c = PS.choices_for_kind("podcast", c)
        self.assertEqual((c.style, c.loudness, c.tone, c.dynamics),
                         ("conversational", "podcast", "clear", "even"))
        self.assertEqual(c.narrator_voice_id, "dori")


class TestApply(unittest.TestCase):
    def test_default_targets_scenes_without_audio(self):
        p = _project()
        c = PS.choices_from_project(p)
        c.narrator_voice_id = "dori"
        plan = PS.plan_setup(p, c)
        self.assertEqual([r.chosen for r in plan.scenes],
                         [True, True, False])
        snap = PS.apply_setup(p, c, now="2026-12-15T10:00:00")
        self.assertEqual(len(snap["changed"]), 2)
        self.assertEqual(p.scenes[0].voice_profile_id, "dori")
        self.assertEqual(p.scenes[0].parameters.top_k, 100)  # focused
        self.assertEqual(p.scenes[2].voice_profile_id, "old")

    def test_all_scenes_keeps_other_params_and_marks_audio(self):
        p = _project()
        c = PS.choices_for_kind("drama")
        c.narrator_voice_id = "dori"
        c.scene_mode = PS.SCENES_ALL
        PS.apply_setup(p, c, now="2026-12-15T10:00:00")
        done = p.scenes[2]
        self.assertEqual(done.delivery, "Expressive High")
        self.assertEqual(done.parameters.max_new_tokens, 1234)
        self.assertEqual(done.parameters.append_silence, 0.2)
        self.assertEqual(done.parameters.seed, 7)
        self.assertEqual(done.settings_changed_at, "2026-12-15T10:00:00")
        self.assertEqual(done.audio_assets[0]["path"], "x.wav")
        self.assertIsNone(p.scenes[0].settings_changed_at)

    def test_characters_mix_and_setup(self):
        p = _project()
        c = PS.choices_for_kind("story")
        c.narrator_voice_id = "dori"
        c.character_voices = {p.characters[0].id: "",
                              p.characters[1].id: "anna"}
        PS.apply_setup(p, c)
        self.assertEqual([ch.voice_profile_id for ch in p.characters],
                         ["dori", "anna"])
        m = master_settings(p)
        self.assertEqual(m["preset"], "streaming")
        self.assertEqual(match_tone(m["eq"]), "warm")
        self.assertEqual(p.setup["kind"], "story")
        self.assertIn("Short story", PS.project_summary(p))

    def test_locked_scene_untouched(self):
        p = _project()
        c = PS.choices_from_project(p)
        c.narrator_voice_id = "dori"
        locked = {p.scenes[0].id: "being generated"}
        snap = PS.apply_setup(p, c, locked)
        self.assertNotIn(p.scenes[0].id, snap["changed"])
        self.assertIsNone(p.scenes[0].voice_profile_id)

    def test_undo_is_exact(self):
        p = _project()
        before = json.dumps(p.to_dict(), sort_keys=True, default=str)
        c = PS.choices_for_kind("drama")
        c.narrator_voice_id = "dori"
        c.scene_mode = PS.SCENES_ALL
        snap = PS.apply_setup(p, c)
        PS.undo_setup(p, snap)
        self.assertEqual(json.dumps(p.to_dict(), sort_keys=True,
                                    default=str), before)

    def test_prefill_from_previous_setup_and_round_trip(self):
        p = _project()
        c = PS.choices_for_kind("podcast")
        c.narrator_voice_id = "dori"
        PS.apply_setup(p, c)
        p2 = Project.from_dict(json.loads(json.dumps(p.to_dict())))
        c2 = PS.choices_from_project(p2)
        self.assertEqual((c2.kind, c2.style, c2.loudness, c2.tone,
                          c2.narrator_voice_id),
                         ("podcast", "conversational", "podcast", "clear",
                          "dori"))
        self.assertNotIn("setup", Project(name="x").to_dict())


def _configured():
    """Every Scene has audio and its own settings (the FUZES case)."""
    p = _project()
    for i, s in enumerate(p.scenes):
        s.voice_profile_id = ["dori", "anna", "old"][i]
        s.parameters = GenerationParameters(temperature=0.7 + i / 10)
        s.audio_assets = [{"path": "x.wav",
                           "generated_at": "20261201_100000"}]
    p.mix = {"master": {"preset": "podcast", "dramatic_range": 0.44,
                        "user_preset": "Mine"}}
    return p


class TestAlreadyConfigured(unittest.TestCase):
    """2026-12-22: the wizard on Scenes that were set up earlier."""

    def _dump(self, p):
        d = p.to_dict()
        d.pop("setup", None)
        return json.dumps(d, sort_keys=True, default=str)

    def test_untouched_choices_change_nothing(self):
        p = _configured()
        before = self._dump(p)
        c = PS.choices_from_project(p)
        self.assertTrue(c.configured)
        self.assertEqual((c.kind, c.style, c.narrator_voice_id,
                          c.loudness, c.dynamics, c.scene_mode),
                         ("", PS.KEEP, None, PS.KEEP, PS.KEEP,
                          PS.SCENES_ALL))
        plan = PS.plan_setup(p, c)
        self.assertEqual(PS.change_lines(p, c, plan), [])
        snap = PS.apply_setup(p, c)
        self.assertEqual((snap["changed"], snap["characters"],
                          snap["master"]), ([], {}, []))
        self.assertEqual(self._dump(p), before)

    def test_only_the_picked_value_changes(self):
        p = _configured()
        c = PS.choices_from_project(p)
        c.tone = "warm"
        PS.apply_setup(p, c)
        m = master_settings(p)
        self.assertEqual((m["preset"], m["dramatic_range"],
                          match_tone(m["eq"])), ("podcast", 0.44, "warm"))
        c = PS.choices_from_project(p)
        c.style = "bedtime"
        lines = PS.change_lines(p, c, PS.plan_setup(p, c))
        self.assertIn("3 scenes", lines[0])
        self.assertIn("finished audio", lines[1])
        PS.apply_setup(p, c)
        self.assertEqual([s.voice_profile_id for s in p.scenes],
                         ["dori", "anna", "old"])
        self.assertEqual({s.speed for s in p.scenes}, {"Slow"})

    def test_a_shared_style_and_voice_are_recognised(self):
        p = _project()
        c = PS.choices_for_kind("story")
        c.narrator_voice_id = "dori"
        PS.apply_setup(p, c)
        c = PS.choices_from_project(p)
        self.assertEqual((c.kind, c.style, c.narrator_voice_id),
                         ("story", "bedtime", "dori"))
        self.assertEqual(PS.change_lines(p, c, PS.plan_setup(p, c)), [])

    def test_summary_text_with_kept_values(self):
        p = _configured()
        c = PS.choices_from_project(p)
        PS.apply_setup(p, c)
        text = PS.project_summary(p)
        self.assertIn("each scene's own voice", text)
        self.assertIn("own loudness", text)


class _Qt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_setup_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestDialog(_Qt):
    def dialog(self, project=None, **kw):
        from ui.panels.setup_wizard_dialog import SetupWizardDialog
        return SetupWizardDialog(project or _project(), VOICES, **kw)

    def test_walk_apply_undo(self):
        p = _project()
        dlg = self.dialog(p)
        self.assertEqual(dlg.step, 0)
        dlg._kind_cards._on_click("drama")
        self.assertEqual(dlg.choices.style, "lively")
        dlg.next()
        dlg._voice_cards._on_click("anna")
        dlg.next()
        dlg._style_cards._on_click("documentary")
        for _ in range(3):
            dlg.next()
        self.assertEqual(dlg.step, 5)
        self.assertEqual(dlg._next.text(), "Apply")
        got = []
        dlg.applied.connect(got.append)
        dlg.next()
        self.assertEqual(len(got), 1)
        self.assertEqual(p.scenes[0].voice_profile_id, "anna")
        self.assertEqual(p.scenes[0].delivery, "Expressive Low")
        self.assertEqual(dlg._next.text(), "Close")
        self.assertTrue(dlg._batch_btn.isVisibleTo(dlg))
        undone = []
        dlg.undone.connect(undone.append)
        dlg.undo()
        self.assertEqual(len(undone), 1)
        self.assertIsNone(p.scenes[0].voice_profile_id)

    def test_configured_project_walks_through_without_a_change(self):
        p = _configured()
        before = json.dumps(p.to_dict(), sort_keys=True, default=str)
        dlg = self.dialog(p, active_scene=p.scenes[0], model_loaded=True)
        self.assertIsNone(next((c for c in dlg._kind_cards.cards.values()
                                if c.property("selected")), None))
        for _ in range(5):
            dlg.next()
        self.assertIn("Nothing changes", dlg._summary.text())
        self.assertEqual(dlg._next.text(), "Close")
        asked = []
        dlg.sample_requested.connect(lambda *a: asked.append(a))
        dlg.listen(PS.KEEP)                  # the scene's own settings
        self.assertEqual((asked[0][2], asked[0][3]["temperature"]),
                         ("dori", 0.7))
        dlg.next()
        self.assertIsNone(dlg.snapshot)
        self.assertEqual(json.dumps(p.to_dict(), sort_keys=True,
                                    default=str), before)

    def test_one_window_two_modes(self):
        p = _configured()
        dlg = self.dialog(p, active_scene=p.scenes[0])
        self.assertEqual(dlg.mode, 0)
        dlg._modes._on_click("copy")
        self.assertEqual(dlg.mode, 1)
        dlg.copy_panel.apply()
        dlg.set_mode(0)                      # not while a copy is applied
        self.assertEqual(dlg.mode, 1)
        dlg.copy_panel.undo()
        dlg.set_mode(0)
        self.assertEqual(dlg.mode, 0)
        dlg._style_cards._on_click("calm")
        dlg.go_to(5)
        dlg.apply()
        dlg.set_mode(1)
        self.assertEqual(dlg.mode, 0)
        dlg.undo()
        dlg.set_mode(1)
        self.assertEqual(dlg.mode, 1)

    def test_fine_tune_is_folded_and_marks_custom(self):
        dlg = self.dialog()
        dlg.go_to(2)
        self.assertTrue(dlg._fine_box.isHidden())
        dlg.set_fine_tune_open(True)
        dlg._f_speed.setCurrentIndex(dlg._f_speed.findData("Fast"))
        self.assertTrue(PS.style_is_custom(dlg.choices))
        self.assertIn("Fine-tuned", dlg._style_custom.text())
        dlg._style_cards._on_click("calm")
        self.assertFalse(PS.style_is_custom(dlg.choices))

    def test_scene_modes(self):
        p = _project()
        dlg = self.dialog(p)
        dlg.go_to(4)
        self.assertEqual(dlg._table.rowCount(), 3)
        dlg._scene_cards._on_click(PS.SCENES_CHOSEN)
        from PySide6.QtCore import Qt
        dlg._table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
        self.assertEqual(dlg.choices.scene_ids, [p.scenes[0].id])
        self.assertEqual(len(dlg.plan().changed_scenes), 1)

    def test_listen_without_model_and_with_sample(self):
        played = []
        dlg = self.dialog(model_loaded=False, play=played.append)
        dlg.go_to(3)
        self.assertTrue(dlg._load_btn.isVisibleTo(dlg))
        self.assertTrue(dlg._sample_text.text())
        asked = []
        dlg.sample_requested.connect(lambda *a: asked.append(a))
        dlg.listen("calm")
        self.assertEqual(asked, [])
        dlg.set_model_loaded(True)
        dlg.listen("calm")
        self.assertEqual(asked[0][0], "calm")
        self.assertEqual(asked[0][3]["top_k"], 100)
        dlg.sample_ready("calm", __file__)
        self.assertEqual(played, [__file__])
        dlg.listen("calm")                       # cached: plays again
        self.assertEqual(len(asked), 1)


class TestMainWindow(_Qt):
    def window(self):
        from engine.engine import Engine
        from ui.main_window import MainWindow
        win = MainWindow(Engine(app_root=self.tmp))
        self.saved = []
        win._project_manager = type(
            "PM", (), {"save_project": lambda _s, p: self.saved.append(p),
                       "list_projects": lambda _s: []})()
        project = _project()
        win._load_native_project(project)
        return win, project

    def close(self, win):
        win._is_dirty = lambda *a, **k: False
        win.hide()

    def test_entry_points_and_apply_saves(self):
        win, project = self.window()
        self.assertIsNotNone(win._menu_bar.get_action("setup_wizard"))
        win._control_panel.setup_wizard_requested.emit()
        dlg = win._setup_wizard
        dlg.choices.narrator_voice_id = "dori"
        dlg.go_to(5)
        dlg.apply()
        self.assertTrue(self.saved)
        self.assertIn("Audiobook", win._control_panel._controls
                      ._setup_text.text())
        dlg.undo()
        self.assertEqual(len(self.saved), 2)
        dlg.reject()
        self.close(win)

    def test_preview_sample_is_never_registered(self):
        from engine.models import GenerationResult
        win, project = self.window()
        scene = win._active_scene
        before = list(scene.audio_assets or [])
        win._on_generation_finished_ui(GenerationResult(
            success=True, output_path="outputs/_setup_sample_calm_1.wav",
            output_duration=1.0, preview=True))
        win._on_generation_failed_ui(GenerationResult(success=False,
                                                      preview=True))
        self.assertEqual(list(scene.audio_assets or []), before)
        self.close(win)

    def test_only_copy_while_generating(self):
        win, project = self.window()
        from unittest import mock
        with mock.patch.object(type(win._engine), "is_generating",
                               new_callable=mock.PropertyMock,
                               return_value=True):
            dlg = win._on_setup_wizard()
        self.assertEqual(dlg.mode, 1)
        dlg.set_mode(0)
        self.assertEqual(dlg.mode, 1)
        self.assertIn("being generated", dlg._mode_note.text())
        dlg.reject()
        self.close(win)


class TestEnginePreview(unittest.TestCase):
    def test_preview_flag_skips_history(self):
        from engine.models import GenerationRequest, GenerationResult
        self.assertFalse(GenerationRequest(text="x").preview)
        self.assertFalse(GenerationResult(success=True).preview)
        src = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "engine", "engine.py"),
            encoding="utf-8").read()
        self.assertIn("if not result.preview:", src)


if __name__ == "__main__":
    unittest.main()
