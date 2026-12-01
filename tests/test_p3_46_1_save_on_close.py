"""P3.46.1 — audit C1: unsaved work is never lost silently on close.

Before P3.46.1:
* ``closeEvent`` saved only the layout — no project save, no prompt;
* a Scene switch captured the previous Scene in MEMORY only, yet the
  ProjectSceneBar was set to "Changes Saved" (also on project load);
* ``_scene_unsaved`` was written but never read.

Scenario from the audit: edit Scene A, switch to Scene B ("Saved"), close
the window -> the edits to A were gone.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


# ---------------------------------------------------------------------------
# 1. ProjectManager dirty tracking
# ---------------------------------------------------------------------------
class TestProjectManagerDirtyTracking(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_p3461c1_pm_")
        from engine.project_manager import ProjectManager
        self.dir = os.path.join(self.tmp, "projects")
        self.PM = ProjectManager

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _saved(self):
        from engine.models import Project, Scene
        project = Project(name="Eden")
        scene = Scene(name="S1", text="hello")
        scene.project_id = project.id
        project.add_scene(scene)
        self.PM(self.dir).save_project(project)
        return project

    def test_save_load_edit_cycle(self):
        project = self._saved()
        pm = self.PM(self.dir)
        loaded = pm.get_project(project.id)
        self.assertFalse(pm.is_dirty(loaded))
        loaded.scenes[0].text = "hello world"
        self.assertTrue(pm.is_dirty(loaded))
        self.assertEqual(pm.dirty_projects(), [loaded])
        pm.save_project(loaded)
        self.assertFalse(pm.is_dirty(loaded))
        self.assertEqual(pm.dirty_projects(), [])

    def test_listed_projects_start_clean(self):
        self._saved()
        pm = self.PM(self.dir)
        listed = pm.list_projects()
        self.assertEqual(len(listed), 1)
        self.assertFalse(pm.is_dirty(listed[0]))

    def test_view_state_and_derived_fields_are_not_unsaved_work(self):
        project = self._saved()
        pm = self.PM(self.dir)
        loaded = pm.get_project(project.id)
        scene = loaded.scenes[0]
        scene.editor_mode = "preview"
        scene.selected_block_id = "blk1"
        scene.status = "complete"
        scene.modified_at = "2099-01-01T00:00:00"
        loaded.modified_at = "2099-01-01T00:00:00"
        self.assertFalse(pm.is_dirty(loaded))

    def test_structural_changes_are_dirty(self):
        from engine.models import Character, Scene
        project = self._saved()
        pm = self.PM(self.dir)
        for mutate in (
                lambda p: setattr(p.scenes[0], "name", "Renamed"),
                lambda p: p.add_scene(Scene(name="S2")),
                lambda p: p.add_character(Character(name="Guide")),
                lambda p: p.scenes[0].narration_blocks.append(
                    {"id": "b1", "start": 0, "end": 5}),
                lambda p: p.scenes[0].audio_assets.append(
                    {"id": "a1", "output_path": "outputs/a.wav"}),
        ):
            loaded = pm.reload_project(project.id)
            self.assertFalse(pm.is_dirty(loaded))
            mutate(loaded)
            self.assertTrue(pm.is_dirty(loaded))

    def test_unknown_project_dirty_only_with_user_work(self):
        from engine.models import Project, Scene
        pm = self.PM(self.dir)
        phantom = Project(name="Default")
        phantom.add_scene(Scene(name="01 Untitled", text="   "))
        self.assertFalse(pm.is_dirty(phantom),
                         "an untouched first-run default must not prompt")
        phantom.scenes[0].text = "typed something"
        self.assertTrue(pm.is_dirty(phantom))

    def test_c3_load_migration_does_not_count_as_edit(self):
        """A legacy "\\" path migrated on load is not user work."""
        project = self._saved()
        pj = os.path.join(self.dir, project.id, "project.json")
        with open(pj, encoding="utf-8") as fh:
            data = json.load(fh)
        data["scenes"][0]["audio_assets"] = [
            {"id": "a1", "output_path": "outputs\\a.wav"}]
        with open(pj, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        pm = self.PM(self.dir)
        self.assertFalse(pm.is_dirty(pm.get_project(project.id)))

    def test_delete_forgets_baseline(self):
        project = self._saved()
        pm = self.PM(self.dir)
        pm.get_project(project.id)
        self.assertTrue(pm.delete_project(project.id))
        self.assertNotIn(project.id, pm._clean)


# ---------------------------------------------------------------------------
# 2. MainWindow: honest indicator + Save / Discard / Cancel on close
# ---------------------------------------------------------------------------
class _WindowHarness(unittest.TestCase):

    def setUp(self):
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        from engine.engine import Engine
        from engine.models import Project, Scene
        from engine.project_manager import ProjectManager
        from ui.main_window import MainWindow
        self.tmp = tempfile.mkdtemp(prefix="ss_p3461c1_win_")
        self.engine = Engine(app_root=self.tmp)
        self.pm_dir = os.path.join(self.tmp, "projects")
        self.pm = ProjectManager(self.pm_dir)

        self.project = Project(name="Eden")
        self.scene_a = Scene(name="01 Scene A", text="Alpha text.")
        self.scene_b = Scene(name="02 Scene B", text="Beta text.")
        for s in (self.scene_a, self.scene_b):
            s.project_id = self.project.id
            self.project.add_scene(s)
        self.pm.save_project(self.project)

        self.win = MainWindow(self.engine)
        self.win._project_manager = self.pm
        self.ask = mock.Mock(return_value="cancel")
        self.win._ask_unsaved_changes = self.ask
        self.failed = mock.Mock()
        self.win._show_close_save_failed = self.failed
        self.win._load_native_project(self.pm.get_project(self.project.id))
        self.app.processEvents()

    def tearDown(self):
        self.win._ask_unsaved_changes = lambda names: "discard"
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def _bar_text(self):
        return self.win._project_scene_bar._save_label.text()

    def _disk_scene_text(self, scene_id, project_id=None):
        pj = os.path.join(self.pm_dir, project_id or self.project.id,
                          "project.json")
        with open(pj, encoding="utf-8") as fh:
            data = json.load(fh)
        for s in data["scenes"]:
            if s["id"] == scene_id:
                return s["text"]
        raise AssertionError("scene not on disk")

    def _edit_scene_a(self, text="Alpha text EDITED."):
        self.win._editor.set_text(text)
        self.app.processEvents()


class TestIndicatorIsHonest(_WindowHarness):

    def test_fresh_load_is_saved_and_not_dirty(self):
        """Capturing the editor right after a load is idempotent — no
        phantom "unsaved" state, no prompt on an untouched close."""
        self.assertEqual(self._bar_text(), "Changes Saved")
        self.assertEqual(self.win._unsaved_projects(), [])

    def test_blocks_mode_scene_load_is_not_dirty(self):
        self.win._editor.set_editor_mode("blocks")
        self.win._editor.set_text("First sentence. Second sentence.")
        self.app.processEvents()
        self.win._save_current_scene_state()
        self.assertTrue(self.win._active_scene.narration_blocks,
                        "precondition: the Scene has Narration Blocks")
        self.pm.save_project(self.win._active_project)
        self.win._switch_to_scene(self.scene_b.id)
        self.win._switch_to_scene(self.scene_a.id)
        self.app.processEvents()
        self.assertEqual(self.win._unsaved_projects(), [],
                         "round-tripping a blocks-mode Scene through the "
                         "editor must not invent changes")

    def test_text_edit_marks_unsaved_immediately(self):
        self._edit_scene_a()
        self.assertEqual(self._bar_text(), "Unsaved Changes")

    def test_scene_switch_no_longer_claims_saved(self):
        """The audit scenario: edit A, switch to B -> still UNSAVED."""
        self._edit_scene_a()
        self.win._switch_to_scene(self.scene_b.id)
        self.app.processEvents()
        self.assertEqual(self._bar_text(), "Unsaved Changes")
        self.assertEqual(self._disk_scene_text(self.scene_a.id),
                         "Alpha text.", "switch must not write to disk")

    def test_switch_without_edits_shows_saved(self):
        self.win._switch_to_scene(self.scene_b.id)
        self.app.processEvents()
        self.assertEqual(self._bar_text(), "Changes Saved")


class TestCloseEvent(_WindowHarness):

    def test_untouched_close_does_not_prompt(self):
        self.assertTrue(self.win._confirm_close_with_unsaved_work())
        self.ask.assert_not_called()

    def test_cancel_keeps_window_open_and_disk_untouched(self):
        self.win.show()
        self._edit_scene_a()
        self.win._switch_to_scene(self.scene_b.id)
        self.ask.return_value = "cancel"
        self.assertFalse(self.win.close(), "Cancel must veto the close")
        self.assertTrue(self.win.isVisible())
        self.ask.assert_called_once()
        self.assertEqual(self.ask.call_args[0][0], ["Eden"])
        self.assertEqual(self._disk_scene_text(self.scene_a.id),
                         "Alpha text.")

    def test_save_writes_the_edits_then_closes(self):
        self.win.show()
        self._edit_scene_a()
        self.win._switch_to_scene(self.scene_b.id)
        self.ask.return_value = "save"
        self.assertTrue(self.win.close())
        self.assertEqual(self._disk_scene_text(self.scene_a.id),
                         "Alpha text EDITED.")

    def test_save_captures_the_editor_of_the_active_scene(self):
        """Edits still only in the editor (no switch) are saved too."""
        self._edit_scene_a("Typed but never switched.")
        self.ask.return_value = "save"
        self.assertTrue(self.win._confirm_close_with_unsaved_work())
        self.assertEqual(self._disk_scene_text(self.scene_a.id),
                         "Typed but never switched.")

    def test_discard_closes_without_writing(self):
        self.win.show()
        self._edit_scene_a()
        self.ask.return_value = "discard"
        self.assertTrue(self.win.close())
        self.assertEqual(self._disk_scene_text(self.scene_a.id),
                         "Alpha text.")

    def test_save_failure_keeps_window_open(self):
        self._edit_scene_a()
        self.ask.return_value = "save"
        with mock.patch.object(self.pm, "save_project",
                               side_effect=OSError(28, "disk full")):
            self.assertFalse(self.win._confirm_close_with_unsaved_work())
        self.failed.assert_called_once()
        self.assertIn("disk full", self.failed.call_args[0][0])

    def test_every_unsaved_project_is_offered_and_saved(self):
        """Edits survive project switches (P3.44.1 live cache), so a
        project left behind with edits must be saved too."""
        from engine.models import Project, Scene
        other = Project(name="Second")
        o_scene = Scene(name="01 Other", text="Other text.")
        o_scene.project_id = other.id
        other.add_scene(o_scene)
        self.pm.save_project(other)

        self._edit_scene_a()
        self.win._load_native_project(self.pm.get_project(other.id))
        self.win._editor.set_text("Other text EDITED.")
        self.app.processEvents()
        self.ask.return_value = "save"
        self.assertTrue(self.win._confirm_close_with_unsaved_work())
        self.assertEqual(sorted(self.ask.call_args[0][0]),
                         ["Eden", "Second"])
        self.assertEqual(self._disk_scene_text(self.scene_a.id),
                         "Alpha text EDITED.")
        self.assertEqual(self._disk_scene_text(o_scene.id, other.id),
                         "Other text EDITED.")

    def test_close_event_vetoes_on_cancel(self):
        """closeEvent itself ignores the event (not only the helper)."""
        from PySide6.QtGui import QCloseEvent
        self._edit_scene_a()
        self.ask.return_value = "cancel"
        event = QCloseEvent()
        self.win.closeEvent(event)
        self.assertFalse(event.isAccepted())


if __name__ == "__main__":
    unittest.main()
