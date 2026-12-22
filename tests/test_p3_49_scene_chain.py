"""P3.49 — Scene chain ("Generate All Scenes").

Design record: docs/design/P3_49_SCENE_CHAIN.md.

Covers: the pure readiness check, the chain controller (order, stop,
stop-and-ask on failures, start failures, foreign runs), the pre-flight
window, the additive BatchSummary.stopped flag, the Scene-row voice icon
and the REAL MainWindow chain (Scene switching, the Scene's own voice,
locks, project save between Scenes, summary).
"""

import io
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

_app = QApplication.instance() or QApplication([])

from ui.scene_chain import (  # noqa: E402
    BLOCK, OK, WARN, VOICE_DELETED, VOICE_MISSING, VOICE_OK, ChainItem,
    RESULT_COMPLETE, RESULT_NOT_STARTED, RESULT_PARTIAL, RESULT_START_FAILED,
    RESULT_STOPPED, SceneChainController, scene_readiness, scene_voice_state,
)


def _process(ms=0):
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


VOICES = {"v1": SimpleNamespace(name="Anna"),
          "v2": SimpleNamespace(name="Bela")}


def _get_voice(vid):
    return VOICES.get(vid)


def _scene(text="Hello there.", voice="v1", blocks=None, **kw):
    from engine.models import Scene
    s = Scene(name=kw.pop("name", "S"), text=text, voice_profile_id=voice)
    s.narration_blocks = blocks or []
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _block(start, end, character_id=None):
    from engine.narration_blocks import PromptBlock
    b = PromptBlock(start_offset=start, end_offset=end)
    b.character_id = character_id
    return b.to_dict()


# ---------------------------------------------------------------------------
class TestReadiness(unittest.TestCase):

    def setUp(self):
        from engine.models import Character, Project
        self.project = Project(name="P")
        self.alive = Character(name="Hero", voice_profile_id="v2")
        self.dead = Character(name="Ghost", voice_profile_id="gone")
        self.novoice = Character(name="Extra", voice_profile_id=None)
        for c in (self.alive, self.dead, self.novoice):
            self.project.add_character(c)

    def test_voice_state(self):
        self.assertEqual(scene_voice_state("v1", _get_voice), VOICE_OK)
        self.assertEqual(scene_voice_state("", _get_voice), VOICE_MISSING)
        self.assertEqual(scene_voice_state(None, _get_voice), VOICE_MISSING)
        self.assertEqual(scene_voice_state("x", _get_voice), VOICE_DELETED)

    def test_ready_scene(self):
        r = scene_readiness(_scene(), self.project, _get_voice)
        self.assertEqual(r.level, OK)
        self.assertTrue(r.runnable)
        self.assertEqual(r.summary, "Ready")

    def test_empty_scene_blocks(self):
        r = scene_readiness(_scene(text="   "), self.project, _get_voice)
        self.assertEqual(r.level, BLOCK)
        self.assertFalse(r.runnable)

    def test_missing_default_voice_warns(self):
        r = scene_readiness(_scene(voice=None), self.project, _get_voice)
        self.assertEqual(r.level, WARN)
        self.assertEqual(r.voice_state, VOICE_MISSING)
        self.assertIn("random voice", r.summary)

    def test_deleted_default_voice_warns(self):
        r = scene_readiness(_scene(voice="gone"), self.project, _get_voice)
        self.assertEqual(r.level, WARN)
        self.assertEqual(r.voice_state, VOICE_DELETED)

    def test_all_blocks_with_character_voices_need_no_default(self):
        text = "One. Two."
        blocks = [_block(0, 4, self.alive.id), _block(5, 9, self.alive.id)]
        r = scene_readiness(_scene(text=text, voice=None, blocks=blocks),
                            self.project, _get_voice)
        self.assertEqual(r.level, OK, r.summary)
        self.assertEqual(r.part_estimate, 2)

    def test_block_without_character_voice_needs_default(self):
        text = "One. Two."
        blocks = [_block(0, 4, self.alive.id), _block(5, 9, self.novoice.id)]
        r = scene_readiness(_scene(text=text, voice=None, blocks=blocks),
                            self.project, _get_voice)
        self.assertEqual(r.level, WARN)

    def test_deleted_character_voice_warns_fail(self):
        text = "One. Two."
        blocks = [_block(0, 4, self.dead.id), _block(5, 9)]
        r = scene_readiness(_scene(text=text, blocks=blocks),
                            self.project, _get_voice)
        self.assertEqual(r.level, WARN)
        self.assertIn("Ghost", r.summary)
        self.assertIn("will fail", r.summary)

    def test_invalid_block_ranges_block(self):
        blocks = [_block(0, 400)]
        r = scene_readiness(_scene(text="short", blocks=blocks),
                            self.project, _get_voice)
        self.assertEqual(r.level, BLOCK)
        self.assertIn("Re-detect", r.summary)

    def test_live_voice_override(self):
        r = scene_readiness(_scene(voice=None), self.project, _get_voice,
                            voice_id="v1")
        self.assertEqual(r.level, OK)


# ---------------------------------------------------------------------------
class TestVoiceCoverage(unittest.TestCase):
    """Row icon: Character voices on the blocks count (generation voice
    precedence: Character voice first, then the Scene default)."""

    def setUp(self):
        from engine.models import Character, Project
        self.project = Project(name="P")
        self.hero = Character(name="Hero", voice_profile_id="v2")
        self.ghost = Character(name="Ghost", voice_profile_id="gone")
        self.extra = Character(name="Extra", voice_profile_id=None)
        for c in (self.hero, self.ghost, self.extra):
            self.project.add_character(c)

    def _cov(self, scene, **kw):
        from ui.scene_chain import scene_voice_coverage
        return scene_voice_coverage(scene, self.project, _get_voice, **kw)

    def test_plain_scene_uses_default(self):
        self.assertEqual(self._cov(_scene(voice="v1"))[0], VOICE_OK)
        self.assertIn("Anna", self._cov(_scene(voice="v1"))[1])
        self.assertEqual(self._cov(_scene(voice=None))[0], VOICE_MISSING)
        self.assertEqual(self._cov(_scene(voice="x"))[0], VOICE_DELETED)

    def test_all_blocks_character_voiced_without_default_is_ok(self):
        text = "One. Two."
        blocks = [_block(0, 4, self.hero.id), _block(5, 9, self.hero.id)]
        state, tip = self._cov(_scene(text=text, voice=None, blocks=blocks))
        self.assertEqual(state, VOICE_OK)
        self.assertIn("Hero", tip)
        self.assertNotIn("Default", tip)

    def test_block_without_character_voice_needs_default(self):
        text = "One. Two."
        blocks = [_block(0, 4, self.hero.id), _block(5, 9, self.extra.id)]
        state, tip = self._cov(_scene(text=text, voice=None, blocks=blocks))
        self.assertEqual(state, VOICE_MISSING)
        self.assertIn("Hero", tip)
        state, tip = self._cov(_scene(text=text, voice="v1", blocks=blocks))
        self.assertEqual(state, VOICE_OK)
        self.assertIn("Anna", tip)
        self.assertIn("Hero", tip)

    def test_deleted_character_voice_is_red(self):
        text = "One. Two."
        blocks = [_block(0, 4, self.ghost.id), _block(5, 9)]
        state, tip = self._cov(_scene(text=text, voice="v1", blocks=blocks))
        self.assertEqual(state, VOICE_DELETED)
        self.assertIn("Ghost", tip)

    def test_live_blocks_and_voice_override_saved(self):
        from engine.narration_blocks import PromptBlock
        b = PromptBlock(start_offset=0, end_offset=4)
        b.character_id = self.hero.id
        scene = _scene(text="One.", voice=None)
        self.assertEqual(self._cov(scene)[0], VOICE_MISSING)
        self.assertEqual(self._cov(scene, blocks=[b])[0], VOICE_OK)
        self.assertEqual(self._cov(scene, voice_id="v1")[0], VOICE_OK)


# ---------------------------------------------------------------------------
class _FakeHost:
    def __init__(self, fail_start=(), ask_answer=True):
        self.started = []
        self.saves = 0
        self.asked = []
        self.finished = None
        self.fail_start = set(fail_start)
        self.ask_answer = ask_answer

    def chain_start_scene(self, sid):
        self.started.append(sid)
        if sid in self.fail_start:
            return False, "", "Empty — no text"
        return True, "run-" + sid, ""

    def chain_save_project(self):
        self.saves += 1

    def chain_ask_continue(self, item):
        self.asked.append(item.scene_id)
        return self.ask_answer

    def chain_finished(self, items, stopped):
        self.finished = ([i.result for i in items], stopped)


def _summary(completed=3, failed=0, skipped=0, stopped=False):
    return SimpleNamespace(completed=completed, failed=failed,
                           skipped=skipped, stopped=stopped)


def _items(*ids):
    return [ChainItem(scene_id=i, name=i.upper()) for i in ids]


class TestController(unittest.TestCase):

    def _finish_current(self, chain, host, **kw):
        sid = chain.current.scene_id
        chain.on_scene_finished(sid, "run-" + sid, _summary(**kw))
        _process(0)

    def test_runs_scenes_in_order_and_saves_between(self):
        host = _FakeHost()
        chain = SceneChainController(host, _items("a", "b", "c"))
        progress = []
        chain.progress_changed.connect(lambda i, n, name:
                                       progress.append((i, n, name)))
        chain.start()
        self.assertEqual(host.started, ["a"])
        self._finish_current(chain, host)
        self.assertEqual(host.started, ["a", "b"])
        self._finish_current(chain, host)
        self._finish_current(chain, host)
        self.assertEqual(host.started, ["a", "b", "c"])
        self.assertEqual(host.saves, 3)
        self.assertEqual(host.finished, ([RESULT_COMPLETE] * 3, False))
        self.assertEqual(progress, [(1, 3, "A"), (2, 3, "B"), (3, 3, "C")])
        self.assertFalse(chain.is_running)

    def test_next_scene_starts_on_a_later_event_loop_turn(self):
        host = _FakeHost()
        chain = SceneChainController(host, _items("a", "b"))
        chain.start()
        chain.on_scene_finished("a", "run-a", _summary())
        self.assertEqual(host.started, ["a"],
                         "never re-enter the batch finish path")
        _process(0)
        self.assertEqual(host.started, ["a", "b"])

    def test_stop_request_ends_after_current(self):
        host = _FakeHost()
        chain = SceneChainController(host, _items("a", "b", "c"))
        chain.start()
        chain.request_stop()
        self._finish_current(chain, host, completed=1, stopped=True)
        self.assertEqual(host.started, ["a"])
        self.assertEqual(host.finished,
                         ([RESULT_STOPPED, RESULT_NOT_STARTED,
                           RESULT_NOT_STARTED], True))

    def test_batch_window_stop_ends_chain(self):
        host = _FakeHost()
        chain = SceneChainController(host, _items("a", "b"))
        chain.start()
        self._finish_current(chain, host, completed=1, skipped=2,
                             stopped=True)
        self.assertEqual(host.started, ["a"])
        self.assertTrue(host.finished[1])

    def test_failures_ask_and_continue(self):
        host = _FakeHost(ask_answer=True)
        chain = SceneChainController(host, _items("a", "b"))
        chain.start()
        self._finish_current(chain, host, completed=2, failed=1)
        self.assertEqual(host.asked, ["a"])
        self.assertEqual(host.started, ["a", "b"])
        self._finish_current(chain, host)
        self.assertEqual(host.finished,
                         ([RESULT_PARTIAL, RESULT_COMPLETE], False))

    def test_failures_ask_and_stop(self):
        host = _FakeHost(ask_answer=False)
        chain = SceneChainController(host, _items("a", "b"))
        chain.start()
        self._finish_current(chain, host, completed=2, failed=1)
        self.assertEqual(host.started, ["a"])
        self.assertEqual(host.finished,
                         ([RESULT_PARTIAL, RESULT_NOT_STARTED], True))

    def test_no_question_after_the_last_scene(self):
        host = _FakeHost()
        chain = SceneChainController(host, _items("a"))
        chain.start()
        self._finish_current(chain, host, completed=2, failed=1)
        self.assertEqual(host.asked, [])
        self.assertEqual(host.finished, ([RESULT_PARTIAL], False))

    def test_start_failure_is_reported_and_chain_goes_on(self):
        host = _FakeHost(fail_start={"b"})
        chain = SceneChainController(host, _items("a", "b", "c"))
        chain.start()
        self._finish_current(chain, host)
        self.assertEqual(host.started, ["a", "b", "c"])
        self.assertEqual(chain.current.scene_id, "c")
        self._finish_current(chain, host)
        self.assertEqual(host.finished[0],
                         [RESULT_COMPLETE, RESULT_START_FAILED,
                          RESULT_COMPLETE])
        self.assertIn("Empty", chain.items[1].note)

    def test_foreign_runs_are_ignored(self):
        host = _FakeHost()
        chain = SceneChainController(host, _items("a", "b"))
        chain.start()
        chain.on_scene_finished("zzz", "run-a", _summary())
        chain.on_scene_finished("a", "other-run", _summary())
        _process(0)
        self.assertEqual(host.started, ["a"])
        self._finish_current(chain, host)
        self.assertEqual(host.started, ["a", "b"])


# ---------------------------------------------------------------------------
class TestBatchSummaryStopped(unittest.TestCase):

    def _bm(self):
        from engine.batch_manager import BatchManager
        return BatchManager(submit_fn=lambda req: None,
                            cancel_fn=lambda: True,
                            marshal_to_ui=lambda fn: fn())

    def test_default_false(self):
        from engine.batch_manager import BatchSummary
        self.assertFalse(BatchSummary().stopped)

    def test_finish_after_stop_sets_flag(self):
        from engine.batch_manager import BatchJob
        bm = self._bm()
        got = []
        bm.set_on_batch_completed(got.append)
        bm.add_job(BatchJob(name="j1", prompt="x"))
        bm._running = True
        bm._stop_requested = True
        bm._finish_batch()
        self.assertTrue(got and got[-1].stopped)

    def test_normal_finish_not_stopped(self):
        from engine.batch_manager import BatchJob
        bm = self._bm()
        got = []
        bm.set_on_batch_completed(got.append)
        bm.add_job(BatchJob(name="j1", prompt="x"))
        bm._running = True
        bm._finish_batch()
        self.assertTrue(got)
        self.assertFalse(got[-1].stopped)


# ---------------------------------------------------------------------------
class TestPreflightDialog(unittest.TestCase):

    def _rows(self):
        from engine.models import Project
        p = Project(name="P")
        scenes = [_scene(name="Ready"), _scene(name="NoVoice", voice=None),
                  _scene(name="Empty", text=""),
                  _scene(name="Done", status="complete")]
        return [(s, scene_readiness(s, p, _get_voice)) for s in scenes]

    def test_defaults(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog
        rows = self._rows()
        dlg = SceneChainDialog(rows)
        self.addCleanup(dlg.deleteLater)
        ids = dlg.selected_scene_ids()
        self.assertEqual(ids, [rows[0][0].id, rows[1][0].id, rows[3][0].id],
                         "empty unchecked; COMPLETE checked (user decision)")
        empty_flags = dlg.table.item(2, dlg.COL_CHECK).flags()
        self.assertFalse(empty_flags & Qt.ItemFlag.ItemIsEnabled)
        self.assertIn("3 Scene(s)", dlg.summary_label.text())
        self.assertIn("1 with warnings", dlg.summary_label.text())

    def test_uncheck_all_disables_start(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog
        dlg = SceneChainDialog(self._rows())
        self.addCleanup(dlg.deleteLater)
        dlg._set_all(False)
        self.assertEqual(dlg.selected_scene_ids(), [])
        self.assertFalse(dlg.start_btn.isEnabled())
        dlg._set_all(True)
        self.assertEqual(len(dlg.selected_scene_ids()), 3)

    def test_warning_confirm_no_keeps_dialog_open(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog
        dlg = SceneChainDialog(self._rows())
        self.addCleanup(dlg.deleteLater)
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No) as q:
            dlg._on_start()
        self.assertTrue(q.called)
        self.assertIn("NoVoice", q.call_args[0][2])
        self.assertNotEqual(dlg.result(), dlg.DialogCode.Accepted)
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            dlg._on_start()
        self.assertEqual(dlg.result(), dlg.DialogCode.Accepted)

    def test_no_warning_no_question(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog
        rows = self._rows()
        dlg = SceneChainDialog(rows)
        self.addCleanup(dlg.deleteLater)
        dlg.table.item(1, dlg.COL_CHECK).setCheckState(Qt.CheckState.Unchecked)
        with patch.object(QMessageBox, "question") as q:
            dlg._on_start()
        self.assertFalse(q.called)
        self.assertEqual(dlg.result(), dlg.DialogCode.Accepted)


# ---------------------------------------------------------------------------
class TestSceneRowVoiceIcon(unittest.TestCase):

    def test_states(self):
        from ui.panels.project_scene_sidebar import _SceneRow
        for state, needle in (("ok", "Anna"), ("missing", "No default"),
                              ("deleted", "no longer exists")):
            row = _SceneRow("s1", "Scene", status="draft",
                            voice_state=state, voice_name="Anna")
            self.addCleanup(row.deleteLater)
            self.assertIsNotNone(row._voice_icon, state)
            self.assertIn(needle, row._voice_icon.toolTip())
            self.assertFalse(row._voice_icon.pixmap().isNull())

    def test_no_state_no_icon(self):
        from ui.panels.project_scene_sidebar import _SceneRow
        row = _SceneRow("s1", "Scene", status="draft")
        self.addCleanup(row.deleteLater)
        self.assertIsNone(row._voice_icon)

    def test_sidebar_passes_voice_state(self):
        from ui.panels.project_scene_sidebar import Sidebar as ProjectSceneSidebar
        sb = ProjectSceneSidebar()
        self.addCleanup(sb.deleteLater)
        sb.set_scenes([{"id": "a", "name": "A", "status": "draft",
                        "voice_state": "missing"}])
        sb._current_recents_context = "Scenes"
        sb.set_context_list([{"id": "a", "name": "A", "status": "draft",
                              "voice_state": "deleted"}])
        from ui.panels.project_scene_sidebar import _SceneRow
        rows = sb.findChildren(_SceneRow)
        states = {r._voice_state for r in rows}
        self.assertTrue({"missing", "deleted"} <= states, states)


# ---------------------------------------------------------------------------
class TestMainWindowChain(unittest.TestCase):
    """The REAL MainWindow host: Scene switching, the Scene's own voice,
    locks, save between Scenes and the summary."""

    @classmethod
    def setUpClass(cls):
        from engine.engine import Engine
        from ui.main_window import MainWindow
        cls.tmp = tempfile.mkdtemp(prefix="guineo_p349_")
        from engine.models import VoiceProfile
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
        from engine.models import Project
        win = self.win
        p = Project(name="Chain")
        self.s1 = _scene(name="One", text="First scene text.", voice="v1",
                         sort_order=0)
        self.s2 = _scene(name="Two", text="Second scene text.", voice="v2",
                         sort_order=1)
        self.s3 = _scene(name="Three", text="Third scene.", voice=None,
                         sort_order=2)
        for s in (self.s1, self.s2, self.s3):
            p.add_scene(s)
        win._project_manager.save_project(p)
        win._load_native_project(p)
        _process(50)
        self.project = p
        self.starts = []

        def fake_start(mw, parts, voice_id, params, speaker_map=None,
                       review_mode=False):
            self.starts.append((mw._active_scene.id, voice_id, len(parts),
                                review_mode))
            mw._last_long_run_id = "run-%d" % len(self.starts)
            return True

        self._p = patch.object(type(win), "_start_long_narration", fake_start)
        self._p.start()
        self.addCleanup(self._p.stop)
        self._box = patch.object(QMessageBox, "exec", lambda box: 0)
        self._box.start()
        self.addCleanup(self._box.stop)

    def _finish(self, scene, **kw):
        self.win._on_scene_batch_completed(scene.id, _summary(**kw))
        _process(0)

    def test_full_chain(self):
        win = self.win
        saves = []
        orig_save = win._project_manager.save_project
        with patch.object(win._project_manager, "save_project",
                          side_effect=lambda p: saves.append(p.id)
                          or orig_save(p)):
            win._start_scene_chain([self.s1.id, self.s2.id, self.s3.id])
            self.assertTrue(win._chain_running())
            self.assertEqual(self.starts[-1][:2], (self.s1.id, "v1"))
            self.assertFalse(self.starts[-1][3], "never review_mode")
            self.assertTrue(win._editor._editor.isReadOnly())
            self.assertFalse(win._editor._generate_long_btn.isEnabled())
            self.assertTrue(win._chain_strip.isVisible()
                            or not win.isVisible())
            self._finish(self.s1)
            self.assertEqual(win._active_scene.id, self.s2.id)
            self.assertEqual(self.starts[-1][:2], (self.s2.id, "v2"))
            self._finish(self.s2)
            self.assertEqual(self.starts[-1][:2], (self.s3.id, None))
            self._finish(self.s3)
        self.assertFalse(win._chain_running())
        self.assertEqual(len(saves), 3, "saved after every Scene")
        self.assertFalse(win._editor._editor.isReadOnly())
        self.assertTrue(win._editor._generate_long_btn.isEnabled())
        self.assertIn("3 of 3", win._scene_chain_summary.text())

    def test_scene_own_voice_not_the_character_display_override(self):
        win = self.win
        win._control_panel.set_selected_voice_id("v2")
        win._voice_display_overridden = True
        try:
            win._start_scene_chain([self.s1.id])
            self.assertEqual(self.starts[-1][1], "v1")
            self._finish(self.s1)
        finally:
            win._voice_display_overridden = False

    def test_deleted_scene_voice_starts_with_none(self):
        self.s2.voice_profile_id = "gone"
        self.win._start_scene_chain([self.s2.id])
        self.assertEqual(self.starts[-1][:2], (self.s2.id, None))
        self._finish(self.s2)

    def test_locks_while_running(self):
        win = self.win
        win._start_scene_chain([self.s1.id, self.s2.id])
        active = win._active_scene.id
        win._switch_to_scene(self.s3.id)
        self.assertEqual(win._active_scene.id, active, "manual switch locked")
        with patch.object(QMessageBox, "warning") as warn:
            win._on_generate_long_narration()
            win._on_generate()
        self.assertEqual(len(self.starts), 1)
        self.assertFalse(warn.called)
        win._on_chain_stop()
        self._finish(self.s1, completed=1, stopped=True)
        self.assertFalse(win._chain_running())
        self.assertEqual(len(self.starts), 1, "Stop ends the chain")
        self.assertIn("stopped", win._scene_chain_summary.text())

    def test_failures_ask(self):
        win = self.win
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.No) as q:
            win._start_scene_chain([self.s1.id, self.s2.id])
            self._finish(self.s1, completed=1, failed=2)
        self.assertTrue(q.called)
        self.assertFalse(win._chain_running())
        self.assertEqual(len(self.starts), 1)

    def test_empty_scene_reported_not_started(self):
        self.s2.text = ""
        self.win._start_scene_chain([self.s2.id, self.s3.id])
        self.assertEqual(self.starts[-1][0], self.s3.id)
        self._finish(self.s3)
        self.assertIn("2 Scene", self.win._scene_chain_summary.text())
        self.assertIn("not started",
                      self.win._scene_chain_summary.informativeText())

    def test_preflight_cancel_starts_nothing(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog
        with patch.object(SceneChainDialog, "exec", lambda d: 0):
            self.win._on_generate_all_scenes()
        self.assertEqual(self.starts, [])
        self.assertFalse(self.win._chain_running())

    def test_preflight_accept_starts_checked(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog

        def accept(dlg):
            dlg._set_all(False)
            dlg.table.item(1, dlg.COL_CHECK).setCheckState(
                Qt.CheckState.Checked)
            return dlg.DialogCode.Accepted
        with patch.object(SceneChainDialog, "exec", accept):
            self.win._on_generate_all_scenes()
        self.assertEqual([s[0] for s in self.starts], [self.s2.id])
        self._finish(self.s2)

    def test_refuses_while_batch_running(self):
        from ui.panels.scene_chain_dialog import SceneChainDialog
        with patch.object(type(self.win._batch_manager), "is_running",
                          new_callable=PropertyMock, return_value=True), \
                patch.object(QMessageBox, "information") as info, \
                patch.object(SceneChainDialog, "exec") as ex:
            self.win._on_generate_all_scenes()
        self.assertTrue(info.called)
        self.assertFalse(ex.called)

    def test_menu_and_button(self):
        act = self.win._menu_bar.get_action("generate_all_scenes")
        self.assertIsNotNone(act)
        self.assertEqual(act.shortcut().toString(), "Ctrl+Shift+G")
        self.assertIn("All Scenes", self.win._editor._generate_all_btn.text())

    def test_sidebar_voice_states(self):
        win = self.win
        entries = {e["id"]: e for e in
                   win._build_context_list_entries("Scenes")}
        self.assertEqual(entries[self.s3.id]["voice_state"], "missing")
        self.assertEqual(entries[self.s2.id]["voice_state"], "ok")
        self.assertIn("Bela", entries[self.s2.id]["voice_tip"])

    def test_active_scene_character_blocks_turn_icon_green(self):
        """User report 2026-12-13: blocks voiced by Characters, no
        default voice → the row stayed amber."""
        from engine.models import Character
        from engine.narration_blocks import PromptBlock
        win = self.win
        hero = Character(name="Hero", voice_profile_id="v2")
        self.project.add_character(hero)
        win._switch_to_scene(self.s3.id)        # no default voice
        _process(20)
        self.assertEqual(win._scene_voice_info(self.s3)[0], "missing")
        text = win._editor.get_text()
        b = PromptBlock(start_offset=0, end_offset=len(text))
        b.character_id = hero.id
        with patch.object(type(win._editor.block_manager), "blocks",
                          new_callable=PropertyMock, return_value=[b]):
            state, tip = win._scene_voice_info(self.s3)
        self.assertEqual(state, "ok")
        self.assertIn("Hero", tip)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
class TestSamplingDefaultsAndLimits(unittest.TestCase):
    """P3.49 (user, 2026-12-13): defaults = top of the recommended range;
    maxima where larger values no longer change anything useful."""

    def test_defaults(self):
        from engine.models import GenerationParameters
        p = GenerationParameters()
        self.assertEqual((p.temperature, p.top_p, p.top_k, p.max_new_tokens,
                          p.append_silence), (1.0, 0.95, 80, 2048, 0.5))
        self.assertEqual(p.validate(), [])

    def test_limits(self):
        from engine.models import PARAM_LIMITS
        self.assertEqual(PARAM_LIMITS["temperature"], (0.1, 1.5))
        self.assertEqual(PARAM_LIMITS["top_k"], (1, 300))
        self.assertEqual(PARAM_LIMITS["max_new_tokens"], (128, 4096))
        self.assertEqual(PARAM_LIMITS["top_p"], (0.1, 1.0))

    def test_old_saved_values_are_clamped_in_range_kept(self):
        from engine.models import GenerationParameters
        p = GenerationParameters.from_dict(
            {"temperature": 2.0, "top_k": 500, "max_new_tokens": 8192,
             "top_p": 0.9})
        self.assertEqual((p.temperature, p.top_k, p.max_new_tokens, p.top_p),
                         (1.5, 300, 4096, 0.9))
        kept = GenerationParameters.from_dict(
            {"temperature": 1.05, "top_k": 120, "max_new_tokens": 3000})
        self.assertEqual((kept.temperature, kept.top_k, kept.max_new_tokens),
                         (1.05, 120, 3000))
        self.assertEqual(GenerationParameters.from_dict({}).top_k, 80)

    def test_validate_reports_out_of_range(self):
        from engine.models import GenerationParameters
        bad = GenerationParameters(temperature=1.8, top_k=400,
                                   max_new_tokens=8192)
        text = " ".join(bad.validate())
        for key in ("temperature", "top_k", "max_new_tokens"):
            self.assertIn(key, text)

    def test_ui_spinboxes_follow_limits(self):
        """The Generation section the app shows (Advanced panel) and the
        Settings dialog use PARAM_LIMITS and start at the new defaults."""
        from engine.models import PARAM_LIMITS
        from ui.panels.control_panel import GenerationSection
        gen = GenerationSection()
        self.addCleanup(gen.deleteLater)
        boxes = {"temperature": gen._temperature, "top_p": gen._top_p,
                 "top_k": gen._top_k, "max_new_tokens": gen._max_tokens}
        for key, box in boxes.items():
            lo, hi = PARAM_LIMITS[key]
            self.assertAlmostEqual(box.minimum(), lo, msg=key)
            self.assertAlmostEqual(box.maximum(), hi, msg=key)
        self.assertAlmostEqual(gen._temperature.value(), 1.0)
        self.assertAlmostEqual(gen._top_p.value(), 0.95)
        self.assertEqual(gen._top_k.value(), 80)
        self.assertEqual(gen._max_tokens.value(), 2048)
        gen._top_k.setValue(500)
        self.assertEqual(gen._top_k.value(), 300, "clamped to the maximum")
        src = io.open(os.path.join(os.path.dirname(__file__), "..", "ui",
                                   "panels", "settings_dialog.py"),
                      encoding="utf-8").read()
        for key in ("temperature", "top_p", "top_k", "max_new_tokens"):
            self.assertIn('PARAM_LIMITS["{0}"]'.format(key), src)

    def test_ai_freedom_levels_within_limits(self):
        from engine.models import PARAM_LIMITS
        from ui.panels.control_panel import GenerationSection
        for label, t, p, k, _n in GenerationSection.FREEDOM_LEVELS:
            self.assertLessEqual(t, PARAM_LIMITS["temperature"][1], label)
            self.assertLessEqual(k, PARAM_LIMITS["top_k"][1], label)


# ---------------------------------------------------------------------------
class TestCpuModeWarning(unittest.TestCase):
    """User, 2026-12-13: the CPU fallback must not be silent."""

    def _bar(self):
        from ui.panels.status_bar import StatusBar
        bar = StatusBar()
        self.addCleanup(bar.deleteLater)
        return bar

    def test_visible_when_model_runs_on_cpu(self):
        from engine.models import ModelStatus
        bar = self._bar()
        bar.update_model_status(ModelStatus(model_loaded=True,
                                            cuda_available=False,
                                            device="cpu"))
        self.assertFalse(bar._cpu_warning.isHidden())
        self.assertIn("CPU", bar._cpu_warning.text())
        self.assertIn("bootstrap.log", bar._cpu_warning.toolTip())

    def test_hidden_on_gpu_and_when_not_loaded(self):
        from engine.models import ModelStatus
        bar = self._bar()
        bar.update_model_status(ModelStatus(model_loaded=True,
                                            cuda_available=True,
                                            gpu_name="RTX", device="cuda"))
        self.assertTrue(bar._cpu_warning.isHidden())
        bar.update_model_status(ModelStatus(model_loaded=False))
        self.assertTrue(bar._cpu_warning.isHidden())

    def test_model_manager_reports_device(self):
        from engine.model_manager import ModelManager
        import inspect
        src = inspect.getsource(ModelManager)
        self.assertIn("device=(device or \"\")", src)


# ---------------------------------------------------------------------------
def _load_bootstrap():
    import importlib.util
    saved = dict(os.environ)
    try:
        spec = importlib.util.spec_from_file_location(
            "guineo_bootstrap_p349", os.path.join(
                os.path.dirname(__file__), "..", "bootstrap.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        os.environ.clear()
        os.environ.update(saved)


class TestBootstrapGpuDetection(unittest.TestCase):
    """2026-12-13: driver 621.14 prints a new nvidia-smi header; the old
    parser found nothing and the CPU build of PyTorch was installed on an
    RTX 5070 machine."""

    NEW = ("| NVIDIA-SMI 621.14                 KMD Version: 621.14        "
           "CUDA UMD Version: 13.5     |\n")
    OLD = ("| NVIDIA-SMI 545.84       Driver Version: 545.84       "
           "CUDA Version: 12.3     |\n")

    @classmethod
    def setUpClass(cls):
        import logging
        cls.b = _load_bootstrap()
        cls.log = logging.getLogger("p349-bootstrap-test")

    def test_parse_new_and_old_header(self):
        self.assertEqual(self.b._parse_nvidia_smi_header(self.NEW),
                         ("621.14", (13, 5)))
        self.assertEqual(self.b._parse_nvidia_smi_header(self.OLD),
                         ("545.84", (12, 3)))
        self.assertEqual(self.b._parse_nvidia_smi_header("garbage"),
                         (None, None))

    def _detect(self, header, query_rows=None):
        def fake_run(cmd, **kw):
            if cmd == ["nvidia-smi"]:
                return SimpleNamespace(returncode=0, stdout=header)
            field = cmd[1].split("=", 1)[1]
            row = (query_rows or {}).get(field)
            return SimpleNamespace(returncode=0 if row else 1,
                                   stdout=(row or "") + "\n")
        with patch.object(self.b.subprocess, "run", fake_run):
            return (self.b._detect_driver_cuda_version(self.log),
                    self.b._detect_compute_capability(self.log))

    def test_new_driver_selects_cu132(self):
        cuda, cap = self._detect(self.NEW, {"compute_cap": "12.0"})
        self.assertEqual(cuda, (13, 5))
        self.assertEqual(
            self.b._select_pytorch_cuda_index(cuda, self.log, cap), "cu132")

    def test_old_gpu_on_cuda13_driver_stays_on_cuda12_wheels(self):
        self.assertEqual(
            self.b._select_pytorch_cuda_index((13, 5), self.log, (6, 1)),
            "cu128")

    def test_cuda_12_drivers_unchanged(self):
        sel = self.b._select_pytorch_cuda_index
        self.assertEqual(sel((12, 8), self.log), "cu128")
        self.assertEqual(sel((12, 6), self.log), "cu126")
        # Audit H5: cu121 / cu124 have no torch >= 2.7 wheels.
        self.assertEqual(sel((12, 5), self.log), "cu118")
        self.assertEqual(sel((12, 3), self.log), "cu118")
        self.assertIsNone(sel(None, self.log))

    def test_header_without_cuda_uses_query_and_driver_map(self):
        cuda, _ = self._detect("| NVIDIA-SMI something odd |\n",
                               {"driver_version": "575.10"})
        self.assertEqual(cuda, (12, 8))

    def test_unrecognised_output_never_means_cpu(self):
        cuda, _ = self._detect("| NVIDIA-SMI ??? |\n")
        self.assertIsNotNone(cuda, "nvidia-smi ran: never fall back to CPU")

    def test_no_nvidia_smi_means_cpu(self):
        def missing(cmd, **kw):
            raise FileNotFoundError
        with patch.object(self.b.subprocess, "run", missing):
            self.assertIsNone(self.b._detect_driver_cuda_version(self.log))


# ---------------------------------------------------------------------------
class TestRoundedCornersAndStatusMessage(unittest.TestCase):
    """User report 2026-12-13: a status message drawn under the status
    labels, and square content poking out of rounded panels."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_status_message_has_own_label_and_hides_nothing(self):
        from ui.panels.status_bar import StatusBar
        from engine.models import ModelStatus
        bar = StatusBar(); bar.resize(1200, 30); bar.show()
        bar.showMessage("Generating part 3 / 12", 0)
        bar.update_model_status(ModelStatus(model_loaded=True,
                                            cuda_available=True))
        self.app.processEvents()
        self.assertEqual(bar.currentMessage(), "Generating part 3 / 12")
        self.assertTrue(bar._message_label.isVisible())
        self.assertTrue(bar._model_label.isVisible())
        msg_x = bar._message_label.geometry().left()
        self.assertGreaterEqual(msg_x, bar._voice_label.geometry().right())
        bar.clearMessage(); self.app.processEvents()
        self.assertEqual(bar.currentMessage(), "")
        self.assertFalse(bar._message_label.isVisible())
        bar.close()

    def test_status_message_timeout_clears(self):
        from ui.panels.status_bar import StatusBar
        bar = StatusBar()
        bar.showMessage("short", 1)
        self.assertTrue(bar._message_timer.isActive())
        bar._message_timer.timeout.emit()
        self.assertEqual(bar.currentMessage(), "")

    def test_right_panel_keeps_off_the_rounded_bottom(self):
        from ui.panels.right_panel import RightPanel
        m = RightPanel().layout().contentsMargins()
        self.assertGreaterEqual(m.bottom(), 6)
        self.assertGreaterEqual(min(m.left(), m.right()), 1)

    def test_block_properties_panel_is_rounded(self):
        from ui.panels.narration_editor import NarrationEditor
        panel = NarrationEditor()._properties_panel
        self.assertEqual(panel.objectName(), "BlockPropertiesPanel")
        self.assertIn("#BlockPropertiesPanel", panel.styleSheet())
        self.assertIn("border-radius: 12px", panel.styleSheet())

    def test_table_header_and_padding_follow_rounded_frame(self):
        from ui.theme import generate_qss, THEMES
        qss = generate_qss(THEMES["modern-dark"])
        self.assertIn("QHeaderView::section:horizontal:first", qss)
        self.assertIn("border-top-left-radius: 11px", qss)
        self.assertIn("padding: 0px 1px 8px 1px", qss)
