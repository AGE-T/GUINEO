"""2026-12-16: Generate All Scenes could not continue after Stop — a
restart generated every part of every Scene again.

"Continue where it stopped" (pre-flight checkbox, on by default): a Scene
whose recorded structure still matches its text generates only the
parts without audio; a complete Scene is skipped; a changed Scene is
generated in full (fail-closed). Off = the original behaviour.
"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import PropertyMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

_app = QApplication.instance() or QApplication([])

from tests.test_p3_49_scene_chain import (  # noqa: E402
    VOICES, _process, _scene, _summary,
)
from ui.scene_chain import (  # noqa: E402
    RESULT_ALREADY_DONE, ChainItem, SceneChainController,
)

TEXT = "First block text.\nSecond block text.\nThird block text."


def _blocks(text):
    from engine.narration_blocks import PromptBlock
    out, pos = [], 0
    for i, line in enumerate(text.split("\n")):
        out.append(PromptBlock(id="blk%d" % (i + 1), start_offset=pos,
                               end_offset=pos + len(line)).to_dict())
        pos += len(line) + 1
    return out


class TestControllerAlreadyDone(unittest.TestCase):
    def test_none_means_already_complete_and_moves_on(self):
        class Host:
            started = []

            def chain_start_scene(self, sid):
                self.started.append(sid)
                if sid == "a":
                    return None, "", "already complete — skipped"
                return True, "run-b", ""

            def chain_save_project(self):
                pass

            def chain_ask_continue(self, item):
                return True

            def chain_finished(self, items, stopped):
                self.items = items

        host = Host()
        chain = SceneChainController(host, [ChainItem("a", "A"),
                                            ChainItem("b", "B")])
        chain.start()
        self.assertEqual(host.started, ["a", "b"])
        self.assertEqual(chain.items[0].result, RESULT_ALREADY_DONE)
        self.assertEqual(chain.current.scene_id, "b")


class TestResumeInMainWindow(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from engine.engine import Engine
        from engine.models import VoiceProfile
        from ui.main_window import MainWindow
        cls.tmp = tempfile.mkdtemp(prefix="guineo_resume_")
        profiles = {vid: VoiceProfile(id=vid, name=v.name)
                    for vid, v in VOICES.items()}
        cls._patchers = [
            patch.object(MainWindow, "_offer_model_load", lambda self: None),
            patch.object(Engine, "is_model_loaded", new_callable=PropertyMock,
                         return_value=True),
            patch.object(Engine, "get_voice",
                         lambda self, vid: profiles.get(vid)),
            patch.object(Engine, "list_voices",
                         lambda self, *a, **k: list(profiles.values())),
        ]
        for p in cls._patchers:
            p.start()
        cls.engine = Engine(app_root=cls.tmp)
        cls.win = MainWindow(cls.engine)
        _process(300)

    @classmethod
    def tearDownClass(cls):
        for p in cls._patchers:
            p.stop()
        cls.win.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        from engine.audio_provenance import materialize_expected_slots
        from engine.models import Project
        win = self.win
        p = Project(name="Resume")
        self.s1 = _scene(name="One", text=TEXT, voice="v1", sort_order=0,
                         blocks=_blocks(TEXT))
        self.s2 = _scene(name="Two", text="Other scene.", voice="v2",
                         sort_order=1)
        for s in (self.s1, self.s2):
            p.add_scene(s)
        win._project_manager.save_project(p)
        win._load_native_project(p)
        _process(50)
        self.starts = []

        def fake_start(mw, parts, voice_id, params, speaker_map=None,
                       review_mode=False, skip_part_indexes=None):
            # The real structure event, without generating audio.
            mw._active_scene.expected_audio_slots = \
                materialize_expected_slots(parts)
            self.starts.append((mw._active_scene.id, len(parts),
                                sorted(skip_part_indexes or ())))
            mw._last_long_run_id = "run-%d" % len(self.starts)
            return True

        self._p = patch.object(type(win), "_start_long_narration", fake_start)
        self._p.start()
        self.addCleanup(self._p.stop)
        self._box = patch.object(QMessageBox, "exec", lambda box: 0)
        self._box.start()
        self.addCleanup(self._box.stop)

    def _audio_for(self, scene, n):
        """Give the first ``n`` recorded slots an asset (= generated)."""
        for slot in scene.expected_audio_slots[:n]:
            scene.audio_assets.append({
                "id": "a-" + slot["slot_id"], "slot_id": slot["slot_id"],
                "part_index": slot["part_index"],
                "block_id": slot["block_id"], "part_version": 1})

    def _run(self, *scenes, resume=True, finish=True, **kw):
        self.win._start_scene_chain([s.id for s in scenes], resume=resume)
        if finish:
            while self.win._chain_running():
                self.win._on_scene_batch_completed(
                    self.win._active_scene.id, _summary(**kw))
                _process(0)

    def test_stop_then_continue_generates_only_missing_parts(self):
        win = self.win
        # First run: stopped after 2 of 3 parts.
        self._run(self.s1, self.s2, finish=False)
        self.assertEqual(self.starts[-1], (self.s1.id, 3, []))
        self._audio_for(self.s1, 2)
        win._on_chain_stop()
        win._on_scene_batch_completed(self.s1.id,
                                      _summary(completed=2, stopped=True))
        _process(0)
        self.assertFalse(win._chain_running())
        self.assertEqual(len(self.starts), 1)
        # Restart: Scene One continues with part 3 only.
        self._run(self.s1, self.s2, finish=False)
        self.assertEqual(self.starts[-1], (self.s1.id, 3, [1, 2]))
        self._audio_for(self.s1, 3)
        win._on_scene_batch_completed(self.s1.id, _summary(completed=1))
        _process(0)
        self.assertEqual(self.starts[-1][0], self.s2.id)
        win._on_scene_batch_completed(self.s2.id, _summary(completed=1))
        _process(0)
        self.assertIn("continued", win._scene_chain_summary.informativeText())
        # Third run: Scene One is complete — skipped, no batch for it.
        n = len(self.starts)
        self._audio_for(self.s2, 1)
        self._run(self.s1, self.s2)
        self.assertEqual([s[0] for s in self.starts[n:]], [])
        self.assertIn("2 of 2", win._scene_chain_summary.text())
        self.assertIn("already complete",
                      win._scene_chain_summary.informativeText())

    def test_changed_text_generates_in_full(self):
        self._run(self.s1)
        self._audio_for(self.s1, 2)
        new = TEXT.replace("Second", "Changed")
        self.s1.text = new
        self.s1.narration_blocks = _blocks(new)
        self.win._load_scene_state(self.s1)
        self._run(self.s1)
        self.assertEqual(self.starts[-1], (self.s1.id, 3, []))
        self.assertIn("text changed",
                      self.win._scene_chain_summary.informativeText())

    def test_option_off_regenerates_everything(self):
        self._run(self.s1)
        self._audio_for(self.s1, 3)
        self._run(self.s1, resume=False)
        self.assertEqual(self.starts[-1], (self.s1.id, 3, []))

    def test_dialog_option_on_by_default(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog
        from ui.scene_chain import Readiness
        dlg = SceneChainDialog([(self.s1, Readiness())])
        self.assertTrue(dlg.resume_enabled())
        dlg.resume_check.setChecked(False)
        self.assertFalse(dlg.resume_enabled())

    def test_generate_long_skip_part_indexes(self):
        """The real _start_long_narration: skipped parts get no job; the
        recorded structure is still the full one."""
        from engine.models import GenerationParameters
        from tests.test_p3_28_audio_provenance import _make_part
        self._p.stop()
        win = self.win
        win._switch_to_scene(self.s1.id)
        parts = [_make_part(text=line, block_id="blk%d" % (i + 1))
                 for i, line in enumerate(TEXT.split("\n"))]
        params = GenerationParameters(seed=None, normalize_output=False,
                                      auto_play=False)
        with patch.object(QMessageBox, "information"), \
                patch.object(QMessageBox, "warning"):
            win._start_long_narration(parts, None, params, {},
                                      review_mode=True,
                                      skip_part_indexes={1, 3})
        try:
            self.assertEqual([j.part_index for j in win._batch_manager.jobs],
                             [2])
            self.assertEqual(len(self.s1.expected_audio_slots), 3)
        finally:
            win._batch_manager.clear_all()
            dlg = getattr(win, "_batch_dialog", None)
            if dlg is not None:
                dlg.hide()


if __name__ == "__main__":
    unittest.main()
