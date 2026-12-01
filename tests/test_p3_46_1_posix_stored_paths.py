"""P3.46.1 — audit C3: stored paths are POSIX ("/") on every platform.

Before P3.46.1 the writers stored ``os.path.relpath(...)`` verbatim, i.e.
BACKSLASH paths on Windows. Export/import containment (correctly) rejects
a backslash, so on Windows every part, combined output and voice
reference was skipped on export and blanked on re-import.

These tests are deliberately platform-INDEPENDENT: they feed explicit
legacy backslash values instead of relying on ``os.sep``, so the Windows
regression is pinned on Linux CI too.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
import wave

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np  # noqa: E402


def _write_wav(path, seconds=0.2, sr=16000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x00\x00" * int(seconds * sr))


class _TmpRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_p3461_")
        self.app_root = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(self.app_root, "outputs"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 1. Writers store "/" paths
# ---------------------------------------------------------------------------
class TestWritersStorePosixPaths(_TmpRoot):

    def _audio(self):
        from engine.audio_manager import AudioManager
        return AudioManager(os.path.join(self.app_root, "outputs"))

    def test_save_wav_returns_posix_relative_path(self):
        rel = self._audio().save_wav(np.zeros(1600, dtype=np.float32),
                                     16000, filename="part_001.wav")
        self.assertEqual(rel, "outputs/part_001.wav")

    def test_concatenate_returns_posix_relative_path(self):
        a = os.path.join(self.app_root, "outputs", "a.wav")
        b = os.path.join(self.app_root, "outputs", "b.wav")
        _write_wav(a)
        _write_wav(b)
        audio = self._audio()
        out1 = os.path.join(self.app_root, "outputs", "c1.wav")
        out2 = os.path.join(self.app_root, "outputs", "c2.wav")
        rel1 = audio.concatenate([a, b], out1, crossfade_ms=0)
        rel2 = audio.concatenate_with_silence([a, b], silence_ms=100,
                                              output_path=out2)
        self.assertEqual(rel1, "outputs/c1.wav")
        self.assertEqual(rel2, "outputs/c2.wav")

    def test_voice_reference_and_avatar_paths_are_posix(self):
        from engine.voice_manager import VoiceManager
        voices_dir = os.path.join(self.app_root, "voices")
        vm = VoiceManager(voices_dir)
        src = os.path.join(self.tmp, "ref.wav")
        _write_wav(src, seconds=1.0)
        profile = vm.create_profile("Anna")
        profile = vm.import_reference(profile.id, src, transcript="hello")
        self.assertNotIn("\\", profile.reference_audio_path)
        self.assertTrue(profile.reference_audio_path.startswith("voices/"))
        with open(os.path.join(voices_dir, profile.id, "profile.json"),
                  encoding="utf-8") as fh:
            on_disk = json.load(fh)
        self.assertNotIn("\\", on_disk["reference_audio_path"])


# ---------------------------------------------------------------------------
# 2. Loaders migrate legacy backslash values
# ---------------------------------------------------------------------------
class TestLoadersMigrateLegacyPaths(unittest.TestCase):

    def test_scene_assets_and_combined_outputs(self):
        from engine.models import Scene
        scene = Scene.from_dict({
            "name": "S",
            "audio_assets": [{"id": "a1", "output_path": "outputs\\p1.wav"},
                             {"id": "a2", "output_path": "outputs/p2.wav"}],
            "combined_outputs": [{"id": "c1",
                                  "output_path": "outputs\\c.wav",
                                  "mp3_path": "outputs\\c.mp3"}],
        })
        self.assertEqual([a["output_path"] for a in scene.audio_assets],
                         ["outputs/p1.wav", "outputs/p2.wav"])
        self.assertEqual(scene.combined_outputs[0]["output_path"],
                         "outputs/c.wav")
        self.assertEqual(scene.combined_outputs[0]["mp3_path"],
                         "outputs/c.mp3")
        # Other keys are preserved verbatim.
        self.assertEqual(scene.audio_assets[0]["id"], "a1")

    def test_project_combined_outputs(self):
        from engine.models import Project
        project = Project.from_dict({
            "name": "P",
            "combined_outputs": [{"id": "pc", "output_path":
                                  "outputs\\Proj_combined_v01.wav",
                                  "mp3_path": ""}],
        })
        self.assertEqual(project.combined_outputs[0]["output_path"],
                         "outputs/Proj_combined_v01.wav")

    def test_voice_profile_paths(self):
        from engine.models import VoiceProfile
        vp = VoiceProfile.from_dict({
            "id": "anna", "name": "Anna",
            "reference_audio_path": "voices\\anna\\reference.wav",
            "preview_image": "voices\\anna\\avatar.png"})
        self.assertEqual(vp.reference_audio_path, "voices/anna/reference.wav")
        self.assertEqual(vp.preview_image, "voices/anna/avatar.png")

    def test_absolute_paths_are_left_verbatim(self):
        """Absolute (drive / UNC / rooted) paths never take part in the
        app-root containment checks — they are not rewritten."""
        from engine.models import to_posix_path
        for p in (r"C:\Users\x\a.wav", r"\\server\share\a.wav",
                  r"\rooted\a.wav"):
            self.assertEqual(to_posix_path(p), p)
        self.assertEqual(to_posix_path(r"outputs\a.wav"), "outputs/a.wav")
        self.assertEqual(to_posix_path(r"..\a.wav"), "../a.wav")
        self.assertIsNone(to_posix_path(None))

    def test_history_entry_output_path(self):
        from engine.history_manager import HistoryEntry
        entry = HistoryEntry({"id": "h1", "output_path": "outputs\\h1.wav"})
        self.assertEqual(entry.output_path, "outputs/h1.wav")

    def test_round_trip_persists_the_migrated_value(self):
        from engine.models import Project
        legacy = {"name": "P", "scenes": [{
            "name": "S",
            "audio_assets": [{"id": "a1", "output_path": "outputs\\p1.wav"}]}]}
        again = Project.from_dict(Project.from_dict(legacy).to_dict())
        self.assertEqual(again.scenes[0].audio_assets[0]["output_path"],
                         "outputs/p1.wav")


# ---------------------------------------------------------------------------
# 3. End to end: a legacy (Windows-written) project exports its audio
# ---------------------------------------------------------------------------
class TestLegacyProjectExportReimport(_TmpRoot):

    def _legacy_project_on_disk(self):
        """Save a project, then rewrite its JSON with the backslash paths a
        pre-P3.46.1 Windows build stored."""
        from engine.models import Project, Scene
        from engine.project_manager import ProjectManager
        _write_wav(os.path.join(self.app_root, "outputs", "p1.wav"))
        _write_wav(os.path.join(self.app_root, "outputs", "comb.wav"))
        project = Project(name="Legacy")
        scene = Scene(name="S1")
        scene.project_id = project.id
        scene.audio_assets.append({"id": "a1", "scene_id": scene.id,
                                   "output_path": "outputs/p1.wav",
                                   "duration": 0.2})
        scene.combined_outputs.append({"id": "c1",
                                       "output_path": "outputs/comb.wav",
                                       "mp3_path": "", "version": 1})
        project.add_scene(scene)
        projects_dir = os.path.join(self.app_root, "projects")
        ProjectManager(projects_dir).save_project(project)
        pj = os.path.join(projects_dir, project.id, "project.json")
        with open(pj, encoding="utf-8") as fh:
            raw = fh.read()
        raw = raw.replace("outputs/p1.wav", "outputs\\\\p1.wav") \
                 .replace("outputs/comb.wav", "outputs\\\\comb.wav")
        self.assertIn("outputs\\\\p1.wav", raw)   # really legacy now
        with open(pj, "w", encoding="utf-8") as fh:
            fh.write(raw)
        return projects_dir, project.id

    def test_legacy_project_exports_all_audio_and_reimports_links(self):
        from engine.project_exporter import ProjectExporter
        from engine.project_manager import ProjectManager
        projects_dir, pid = self._legacy_project_on_disk()
        loaded = ProjectManager(projects_dir).get_project(pid)
        self.assertEqual(loaded.scenes[0].audio_assets[0]["output_path"],
                         "outputs/p1.wav")

        dest = os.path.join(self.tmp, "exports")
        os.makedirs(dest)
        result = ProjectExporter(self.app_root).export(
            loaded, dest, include_audio=True, include_voice_assets=False)
        self.assertTrue(result.success, result.error)
        self.assertEqual(result.audio_files_copied, 2,
                         "part + scene combined WAV must both be exported; "
                         "warnings: {0}".format(result.warnings))
        self.assertFalse([w for w in result.warnings if "unsafe" in w.lower()])

        reimported = ProjectManager(projects_dir).import_project_dir(
            result.export_dir)
        self.assertIsNotNone(reimported)
        asset_path = reimported.scenes[0].audio_assets[0]["output_path"]
        self.assertTrue(asset_path, "re-import blanked the part path")
        self.assertNotIn("\\", asset_path)

    def test_legacy_traversal_is_still_rejected_after_migration(self):
        """Converting "\\" to "/" must never open a traversal hole."""
        from engine.models import Project, Scene
        from engine.project_exporter import ProjectExporter
        secret = os.path.join(self.tmp, "secret.wav")
        _write_wav(secret)
        scene = Scene.from_dict({"name": "S", "audio_assets": [
            {"id": "evil", "output_path": "..\\secret.wav"}]})
        self.assertEqual(scene.audio_assets[0]["output_path"],
                         "../secret.wav")
        project = Project(name="Evil")
        project.add_scene(scene)
        dest = os.path.join(self.tmp, "exports")
        os.makedirs(dest)
        result = ProjectExporter(self.app_root).export(
            project, dest, include_audio=True, include_voice_assets=False)
        self.assertEqual(result.audio_files_copied, 0)
        for dirpath, _dirs, files in os.walk(result.export_dir):
            self.assertNotIn("secret.wav", files)


if __name__ == "__main__":
    unittest.main()
