"""P3.46.1 — audit C4: crash-safe (atomic) JSON persistence.

Before P3.46.1 ``project.json`` (and profile / history / preset / scene
files) were written in place with ``open(path, "w")``. A crash mid-write
left a truncated file and the loader silently dropped the whole project.

Acceptance (plan P3.46.1 / C4): after a save that is interrupted during
the write, the PREVIOUS project is still loadable.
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


def _leftover_tmp(directory):
    return [f for f in os.listdir(directory) if ".tmp-" in f]


class _Tmp(unittest.TestCase):
    def setUp(self):
        from engine.atomic_io import drain_recovered_files
        drain_recovered_files()
        self.tmp = tempfile.mkdtemp(prefix="ss_p3461c4_")

    def tearDown(self):
        from engine.atomic_io import drain_recovered_files
        drain_recovered_files()
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 1. The helper
# ---------------------------------------------------------------------------
class TestAtomicWriteHelper(_Tmp):

    def test_write_replace_and_backup(self):
        from engine.atomic_io import atomic_write_json
        path = os.path.join(self.tmp, "a.json")
        atomic_write_json(path, {"v": 1}, backup=True)
        self.assertFalse(os.path.exists(path + ".bak"),
                         "first write has nothing to back up")
        atomic_write_json(path, {"v": 2}, backup=True)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"v": 2})
        with open(path + ".bak", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"v": 1})
        self.assertEqual(_leftover_tmp(self.tmp), [])

    def test_unicode_round_trip(self):
        from engine.atomic_io import atomic_write_json, load_json_with_backup
        path = os.path.join(self.tmp, "u.json")
        atomic_write_json(path, {"name": "Árvíztűrő tükörfúrógép"})
        data, from_bak = load_json_with_backup(path)
        self.assertEqual(data["name"], "Árvíztűrő tükörfúrógép")
        self.assertFalse(from_bak)

    def test_serialisation_error_leaves_old_file_intact(self):
        from engine.atomic_io import atomic_write_json
        path = os.path.join(self.tmp, "a.json")
        atomic_write_json(path, {"v": 1})
        with self.assertRaises(TypeError):
            atomic_write_json(path, {"v": object()})
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"v": 1})
        self.assertEqual(_leftover_tmp(self.tmp), [])

    def test_crash_during_write_keeps_previous_file(self):
        """fsync failing (disk full / power loss stand-in) must not touch
        the target and must not leave a temp file behind."""
        from engine.atomic_io import atomic_write_json
        path = os.path.join(self.tmp, "a.json")
        atomic_write_json(path, {"v": 1})
        with mock.patch("engine.atomic_io.os.fsync",
                        side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                atomic_write_json(path, {"v": 2})
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"v": 1})

    def test_replace_failure_cleans_temp(self):
        from engine.atomic_io import atomic_write_json
        path = os.path.join(self.tmp, "a.json")
        atomic_write_json(path, {"v": 1})
        with mock.patch("engine.atomic_io.os.replace",
                        side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                atomic_write_json(path, {"v": 2})
        self.assertEqual(_leftover_tmp(self.tmp), [])
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"v": 1})

    def test_transient_permission_error_is_retried(self):
        """Windows: antivirus/indexer briefly holding the target."""
        from engine import atomic_io
        path = os.path.join(self.tmp, "a.json")
        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError(13, "in use")
            return real_replace(src, dst)

        with mock.patch.object(atomic_io, "_REPLACE_RETRY_DELAY_S", 0), \
                mock.patch("engine.atomic_io.os.replace", side_effect=flaky):
            atomic_io.atomic_write_json(path, {"v": 3})
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"v": 3})

    def test_corrupt_current_never_overwrites_good_backup(self):
        from engine.atomic_io import atomic_write_json
        path = os.path.join(self.tmp, "a.json")
        atomic_write_json(path, {"v": 1}, backup=True)
        atomic_write_json(path, {"v": 2}, backup=True)   # .bak = v1
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"v": 2, "trunc')                   # torn legacy write
        atomic_write_json(path, {"v": 3}, backup=True)
        with open(path + ".bak", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"v": 1})

    def test_load_falls_back_to_backup_and_reports_once(self):
        from engine.atomic_io import (atomic_write_json,
                                      drain_recovered_files,
                                      load_json_with_backup)
        path = os.path.join(self.tmp, "a.json")
        atomic_write_json(path, {"v": 1}, backup=True)
        atomic_write_json(path, {"v": 2}, backup=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"v": 2, "trunc')
        data, from_bak = load_json_with_backup(path)
        self.assertEqual(data, {"v": 1})
        self.assertTrue(from_bak)
        self.assertEqual(drain_recovered_files(), [path])
        self.assertEqual(drain_recovered_files(), [])

    def test_load_raises_primary_error_without_usable_backup(self):
        from engine.atomic_io import load_json_with_backup
        path = os.path.join(self.tmp, "a.json")
        with self.assertRaises(FileNotFoundError):
            load_json_with_backup(path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[1, 2]")
        with self.assertRaises(ValueError):
            load_json_with_backup(path)          # expect_dict default
        data, _ = load_json_with_backup(path, expect_dict=False)
        self.assertEqual(data, [1, 2])


# ---------------------------------------------------------------------------
# 2. Acceptance: an interrupted project save keeps the previous project
# ---------------------------------------------------------------------------
class TestProjectSurvivesInterruptedSave(_Tmp):

    def _pm(self):
        from engine.project_manager import ProjectManager
        return ProjectManager(os.path.join(self.tmp, "projects"))

    def _saved_project(self):
        from engine.models import Project, Scene
        project = Project(name="Eden")
        scene = Scene(name="S1", text="first version")
        scene.project_id = project.id
        project.add_scene(scene)
        self._pm().save_project(project)
        return project

    def test_crash_during_save_keeps_previous_project(self):
        project = self._saved_project()
        project.scenes[0].text = "second version"
        with mock.patch("engine.atomic_io.os.fsync",
                        side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self._pm().save_project(project)
        fresh = self._pm()
        loaded = fresh.get_project(project.id)
        self.assertIsNotNone(loaded, "project vanished after interrupted save")
        self.assertEqual(loaded.scenes[0].text, "first version")
        self.assertEqual([p.id for p in fresh.list_projects()], [project.id])

    def test_torn_project_json_is_recovered_from_backup(self):
        from engine.atomic_io import drain_recovered_files
        project = self._saved_project()
        project.scenes[0].text = "second version"
        self._pm().save_project(project)                  # .bak = first
        pj = os.path.join(self.tmp, "projects", project.id, "project.json")
        with open(pj, "r+", encoding="utf-8") as fh:      # simulate a torn
            fh.truncate(40)                               # pre-C4 write
        listed = self._pm().list_projects()
        self.assertEqual([p.id for p in listed], [project.id],
                         "torn project.json must not drop the project")
        self.assertEqual(listed[0].scenes[0].text, "first version")
        self.assertEqual(drain_recovered_files(), [pj])
        loaded = self._pm().get_project(project.id)
        self.assertIsNotNone(loaded)

    def test_scene_file_save_and_recovery(self):
        from engine.models import Scene
        pm = self._pm()
        scene = Scene(name="Solo", text="v1")
        path = pm.save_scene("pid", scene)
        scene.text = "v2"
        pm.save_scene("pid", scene)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{")
        loaded = self._pm().load_scene("pid", scene.id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.text, "v1")

    def test_listing_ignores_backup_and_temp_files(self):
        project = self._saved_project()
        self._pm().save_project(project)
        pdir = os.path.join(self.tmp, "projects", project.id)
        self.assertTrue(os.path.isfile(os.path.join(pdir,
                                                    "project.json.bak")))
        self.assertEqual(_leftover_tmp(pdir), [])
        self.assertEqual(len(self._pm().list_projects()), 1)


# ---------------------------------------------------------------------------
# 3. Other writers
# ---------------------------------------------------------------------------
class TestOtherWriters(_Tmp):

    def test_voice_profile_recovered_from_backup(self):
        from engine.voice_manager import VoiceManager
        voices = os.path.join(self.tmp, "voices")
        vm = VoiceManager(voices)
        profile = vm.create_profile("Anna")
        vm._save_profile(profile)                         # .bak = Anna
        meta = os.path.join(voices, profile.id, "profile.json")
        with open(meta, "w", encoding="utf-8") as fh:
            fh.write('{"name": "An')
        again = VoiceManager(voices).get_profile(profile.id)
        self.assertIsNotNone(again, "torn profile.json lost the voice")
        self.assertEqual(again.name, "Anna")

    def test_history_entries_written_atomically(self):
        from engine.history_manager import HistoryManager
        hdir = os.path.join(self.tmp, "history")
        os.makedirs(hdir)
        hm = HistoryManager(hdir)
        # A stray temp file from a crashed write is never listed.
        with open(os.path.join(hdir, "x.json.tmp-1-abc"), "w",
                  encoding="utf-8") as fh:
            fh.write("{")
        self.assertEqual(hm.list_entries(), [])
        src = open(os.path.join(_ROOT, "engine", "history_manager.py"),
                   encoding="utf-8").read()
        self.assertIn("atomic_write_json(file_path, entry_data)", src)

    def test_preset_save_is_atomic(self):
        from engine.preset_manager import Preset, PresetManager
        pdir = os.path.join(self.tmp, "presets")
        os.makedirs(pdir)
        pm = PresetManager(pdir)
        pm.save(Preset(name="Calm"))
        self.assertEqual(_leftover_tmp(pdir), [])
        self.assertIn("Calm", PresetManager(pdir).load())

    def test_dialogue_scene_save_is_atomic(self):
        from engine.scene_persistence import DialogueScene
        path = os.path.join(self.tmp, "d.scene.json")
        DialogueScene(name="D").save(path)
        self.assertEqual(DialogueScene.load(path).name, "D")
        self.assertEqual(_leftover_tmp(self.tmp), [])
        self.assertFalse(os.path.exists(path + ".bak"),
                         "user-chosen locations get no .bak sibling")

    def test_settings_write_goes_through_helper(self):
        """fsync + unique temp name for settings.json."""
        from engine.settings_manager import SettingsManager
        sdir = os.path.join(self.tmp, "settings")
        with mock.patch("engine.settings_manager.atomic_write_json",
                        wraps=__import__("engine.atomic_io", fromlist=["x"])
                        .atomic_write_json) as spy:
            sm = SettingsManager(sdir)
            sm.set("application", "counter", 7)
        self.assertTrue(spy.called)
        with open(os.path.join(sdir, "settings.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["application"]["counter"], 7)
        SettingsManager._instances.pop(os.path.abspath(sdir), None)

    def test_no_raw_in_place_json_writers_left(self):
        """The persistent stores never write their JSON in place again."""
        targets = {
            "project_manager.py": ['json.dump(data, f', 'json.dump(scene.to_dict(), f'],
            "voice_manager.py": ['json.dump(profile.to_dict()'],
            "history_manager.py": ['json.dump(entry_data'],
            "scene_persistence.py": ['json.dump(self.to_dict()'],
            "preset_manager.py": ['fh.write(payload)'],
        }
        for fname, needles in targets.items():
            src = open(os.path.join(_ROOT, "engine", fname),
                       encoding="utf-8").read()
            for needle in needles:
                self.assertNotIn(needle, src, "{0}: {1}".format(fname, needle))


# ---------------------------------------------------------------------------
# 4. The user is told about a recovery (non-blocking)
# ---------------------------------------------------------------------------
class TestRecoveryNotice(_Tmp):

    def test_notice_is_shown_once_and_does_not_block(self):
        from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
        QApplication.instance() or QApplication([])
        from engine import atomic_io
        from ui.main_window import MainWindow

        host = QWidget()
        host._status_bar = mock.Mock()
        with atomic_io._recovered_lock:
            atomic_io._recovered.append(
                os.path.join(self.tmp, "projects", "p", "project.json"))
        try:
            MainWindow._report_recovered_files(host)    # returns: open()
            box = host._recovery_notice_box
            self.assertIsInstance(box, QMessageBox)
            self.assertIn("project.json", box.text())
            self.assertTrue(host._status_bar.showMessage.called)
            # Drained: a second call shows nothing new.
            host._recovery_notice_box = None
            MainWindow._report_recovered_files(host)
            self.assertIsNone(host._recovery_notice_box)
        finally:
            if getattr(host, "_recovery_notice_box", None) is None:
                box.close()
            host.close()
            host.deleteLater()


if __name__ == "__main__":
    unittest.main()
