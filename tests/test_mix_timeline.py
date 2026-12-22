"""Mix & Master T1 (MIX_AND_MASTER_DESIGN.md §13): timeline layout,
peaks cache, timeline widget, the non-modal window, the main-window
wiring and the bottom-player file name.

Scene output resolution itself (``resolve_scene_output``) is covered by
the P3.28/P3.31 suites; here it is patched so each case states exactly
which audio a Scene resolves to.
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import mix_timeline as mt  # noqa: E402

SR = 24000


def _wav(path, seconds, amp=0.5):
    n = int(seconds * SR)
    t = np.arange(n) / SR
    sf.write(path, (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32),
             SR, subtype="FLOAT")
    return path


def _scene(sid, name, text="Egy rövid mondat a teszthez.", assets=None):
    return SimpleNamespace(id=sid, name=name, text=text,
                           audio_assets=assets or [], combined_outputs=[],
                           selected_output=None)


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_mix_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def resolver(self, mapping):
        """Patch resolve_scene_output: scene id -> (path, entry) or
        'review' or None."""
        def fake(scene, app_root=""):
            v = mapping.get(scene.id)
            if v == "review":
                return {"requires_review": True, "reason": "stale"}
            if v is None:
                return {"requires_review": True,
                        "reason": "This Scene has no generated audio yet."}
            path, entry = v
            return {"path": path, "label": "Combined v01", "entry": entry}
        return patch("engine.audio_provenance.resolve_scene_output", fake)


class TestLayout(_Tmp):

    def test_chapters_end_to_end_with_pause_and_estimates(self):
        a = _wav(os.path.join(self.tmp, "a.wav"), 3.0)
        b = _wav(os.path.join(self.tmp, "b.wav"), 2.0)
        scenes = [_scene("s1", "01"), _scene("s2", "02"),
                  _scene("s3", "03", text="Szó " * 300)]
        with self.resolver({"s1": (a, {"duration": 3.0}),
                            "s2": (b, {})}):
            lay = mt.build_layout(scenes, self.tmp, chapter_pause_s=2.0)
        c1, c2, c3 = lay.chapters
        self.assertEqual((c1.start_s, c1.duration_s), (0.0, 3.0))
        self.assertAlmostEqual(c2.start_s, 5.0)
        self.assertAlmostEqual(c2.duration_s, 2.0, places=3)   # from file
        self.assertAlmostEqual(c3.start_s, 9.0, places=3)
        self.assertEqual(c3.status, mt.STATUS_NONE)
        self.assertGreater(c3.duration_s, 30)                  # estimated
        self.assertTrue(c1.has_audio and not c3.has_audio)
        self.assertAlmostEqual(lay.total_s, c3.end_s)

    def test_review_only_when_scene_has_audio(self):
        scenes = [_scene("s1", "01", assets=[{"id": "x"}]), _scene("s2", "02")]
        with self.resolver({"s1": "review", "s2": None}):
            lay = mt.build_layout(scenes, self.tmp)
        self.assertEqual(lay.chapters[0].status, mt.STATUS_REVIEW)
        self.assertEqual(lay.chapters[1].status, mt.STATUS_NONE)

    def test_chapter_at_and_pause(self):
        lay = mt.TimelineLayout(chapters=[
            mt.TimelineChapter("a", "A", 0.0, 10.0),
            mt.TimelineChapter("b", "B", 12.0, 5.0)], chapter_pause_s=2.0)
        self.assertEqual(lay.chapter_at(4.0), (0, 4.0))
        self.assertEqual(lay.chapter_at(11.0), (1, 0.0))   # inside the pause
        self.assertEqual(lay.chapter_at(13.5), (1, 1.5))
        self.assertEqual(lay.chapter_at(99.0), (1, 5.0))

    def test_block_marks_from_combined_lineage(self):
        entry = {"silence_ms": 300, "sources": [
            {"block_id": "b1", "block_label": "Block 1", "duration": 4.0},
            {"block_id": "b1", "block_label": "Block 1", "duration": 3.0},
            {"block_id": "b2", "block_label": "Block 2", "duration": 2.0}]}
        marks = mt._block_marks(entry)
        self.assertEqual([(m.time_s, m.label) for m in marks],
                         [(0.0, "Block 1"), (7.6, "Block 2")])

    def test_chapter_pause_of_project(self):
        self.assertEqual(mt.chapter_pause_of(SimpleNamespace(mix={})), 2.0)
        self.assertEqual(mt.chapter_pause_of(
            SimpleNamespace(mix={"chapter_pause_s": 3.5})), 3.5)
        self.assertEqual(mt.chapter_pause_of(
            SimpleNamespace(mix={"chapter_pause_s": "x"})), 2.0)


class TestPeaks(_Tmp):

    def test_peaks_values_and_length(self):
        p = _wav(os.path.join(self.tmp, "a.wav"), 2.0, amp=0.5)
        peaks = mt.compute_peaks(p)
        self.assertEqual(peaks.shape, (100, 2))
        self.assertAlmostEqual(float(peaks[:, 1].max()), 0.5, places=2)
        self.assertAlmostEqual(float(peaks[:, 0].min()), -0.5, places=2)

    def test_stereo_is_mixed_to_mono(self):
        p = os.path.join(self.tmp, "st.wav")
        data = np.zeros((SR, 2), dtype=np.float32)
        data[:, 0] = 0.8
        sf.write(p, data, SR)
        self.assertAlmostEqual(float(mt.compute_peaks(p)[:, 1].max()), 0.4,
                               places=3)

    def test_cache_hit_and_invalidation(self):
        p = _wav(os.path.join(self.tmp, "a.wav"), 1.0)
        cache = os.path.join(self.tmp, "cache")
        first = mt.load_or_compute_peaks(p, cache)
        self.assertEqual(len(os.listdir(cache)), 1)
        with patch.object(mt, "compute_peaks",
                          side_effect=AssertionError("cache missed")):
            again = mt.load_or_compute_peaks(p, cache)
        np.testing.assert_array_equal(first, again)
        time.sleep(0.01)
        _wav(p, 2.0)                                   # file changed
        changed = mt.load_or_compute_peaks(p, cache)
        self.assertEqual(len(changed), 100)
        self.assertEqual(len(os.listdir(cache)), 2)

    def test_reduce_peaks(self):
        peaks = np.stack([-np.arange(1000) / 1000.0,
                          np.arange(1000) / 1000.0], axis=1).astype(np.float32)
        red = mt.reduce_peaks(peaks, 0, 1000, 10)
        self.assertEqual(red.shape, (10, 2))
        self.assertAlmostEqual(float(red[-1, 1]), 0.999, places=3)
        self.assertEqual(len(mt.reduce_peaks(peaks, 500, 400, 10)), 0)


class TestProjectMix(unittest.TestCase):

    def test_round_trip_and_absent_key(self):
        from engine.models import Project
        p = Project(name="P")
        self.assertNotIn("mix", p.to_dict())
        p.mix["chapter_pause_s"] = 3.0
        q = Project.from_dict(p.to_dict())
        self.assertEqual(q.mix, {"chapter_pause_s": 3.0})
        self.assertEqual(Project.from_dict({"name": "x", "mix": 5}).mix, {})


class _Qt(_Tmp):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def pump(self, ms=100):
        from PySide6.QtWidgets import QApplication
        end = time.time() + ms / 1000.0
        while time.time() < end:
            QApplication.processEvents()
            time.sleep(0.005)


def _layout():
    return mt.TimelineLayout(chapters=[
        mt.TimelineChapter("a", "A", 0.0, 100.0, status=mt.STATUS_AUDIO,
                           audio_path="A.wav"),
        mt.TimelineChapter("b", "B", 102.0, 50.0),
        mt.TimelineChapter("c", "C", 154.0, 40.0, status=mt.STATUS_AUDIO,
                           audio_path="C.wav")], chapter_pause_s=2.0)


class TestTimelineWidget(_Qt):

    def test_fit_zoom_click_and_keys(self):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent, QKeyEvent
        from PySide6.QtCore import QEvent
        from ui.panels.mix_timeline_widget import LABEL_W, MixTimelineWidget
        w = MixTimelineWidget()
        w.resize(1000, w.height())
        w.set_layout(_layout())
        self.assertAlmostEqual(w.view_span, 194.0, places=3)
        w.zoom(2.0, 100.0)
        self.assertAlmostEqual(w.view_span, 97.0, places=3)
        self.assertAlmostEqual(w.x_of(100.0), w.x_of(100.0))
        got = []
        w.playhead_changed.connect(got.append)
        x = w.x_of(160.0)
        w.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, QPointF(x, 60), QPointF(x, 60),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier))
        self.assertAlmostEqual(got[-1], 160.0, places=3)
        self.assertEqual(w.selected_index, 2)
        w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_PageUp,
                                  Qt.KeyboardModifier.NoModifier))
        self.assertEqual(w.selected_index, 1)
        self.assertAlmostEqual(w.playhead, 102.0)
        w.fit()
        self.assertGreaterEqual(LABEL_W, 0)
        w.grab()                                       # paints without error


class TestWindow(_Qt):

    def make(self, scenes, mapping, positions=None):
        from ui.panels.mix_master_window import MixMasterWindow
        self.project = SimpleNamespace(id="p1", name="Book", mix={})
        self.positions = positions if positions is not None else []
        self.patcher = self.resolver(mapping)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        with patch.object(mt, "project_peaks_dir",
                          return_value=os.path.join(self.tmp, "peaks")):
            win = MixMasterWindow(
                self.project, self.tmp, scenes_provider=lambda: scenes,
                position_provider=lambda: self.positions[-1])
        self.addCleanup(win.close)
        # T1 cases play the raw speech (A/B "Mixed" off; the mixed
        # chain is covered by test_music_mix / test_mastering).
        win._with_music.setChecked(False)
        return win

    def test_play_skips_unrendered_and_continues(self):
        a = _wav(os.path.join(self.tmp, "a.wav"), 3.0)
        c = _wav(os.path.join(self.tmp, "c.wav"), 2.0)
        scenes = [_scene("s1", "01"), _scene("s2", "02"), _scene("s3", "03")]
        win = self.make(scenes, {"s1": (a, {"duration": 3.0}), "s2": None,
                                 "s3": (c, {"duration": 2.0})})
        plays = []
        win.play_requested.connect(lambda p, o: plays.append((p, o)))
        tl = win.timeline.timeline
        # A point inside the unrendered chapter starts the next one.
        self.assertTrue(win.play_from(tl.chapters[1].start_s + 1.0))
        self.assertEqual(plays[-1], (c, 0.0))
        # Chapter 1 from 1.5 s, then it ends -> chapter 3 (2 is skipped).
        win.stop()
        win.play_from(1.5)
        self.assertEqual(plays[-1], (a, 1.5))
        self.positions.append((a, 2.95, "playing"))
        win._poll_position()
        self.assertAlmostEqual(win.timeline.playhead, 2.95, places=2)
        self.positions.append((a, 2.95, "stopped"))
        win._poll_position()
        self.assertEqual(plays[-1], (c, 0.0))

    def test_takeover_by_other_audio_stops_following(self):
        a = _wav(os.path.join(self.tmp, "a.wav"), 3.0)
        win = self.make([_scene("s1", "01")], {"s1": (a, {"duration": 3.0})})
        win.play_from(0.0)
        self.positions.append(("other.wav", 1.0, "playing"))
        win._poll_position()
        self.assertIsNone(win._playing_index)

    def test_pause_change_relayouts_and_emits(self):
        a = _wav(os.path.join(self.tmp, "a.wav"), 3.0)
        scenes = [_scene("s1", "01"), _scene("s2", "02")]
        win = self.make(scenes, {"s1": (a, {"duration": 3.0}), "s2": None})
        got = []
        win.chapter_pause_changed.connect(got.append)
        win._pause_spin.setValue(5.0)
        self.assertEqual(got, [5.0])
        self.assertAlmostEqual(win.timeline.timeline.chapters[1].start_s, 8.0)

    def test_peaks_arrive_in_background(self):
        a = _wav(os.path.join(self.tmp, "a.wav"), 3.0)
        win = self.make([_scene("s1", "01")], {"s1": (a, {"duration": 3.0})})
        for _ in range(50):
            if win.timeline.peaks_for("s1") is not None:
                break
            self.pump(40)
        self.assertEqual(len(win.timeline.peaks_for("s1")), 150)


def _drop_window(win):
    """Delete a MainWindow with its pending startup timer: the modal "Load
    the model now?" question would block a later test's event loop when the
    model is on disk."""
    from PySide6.QtCore import QCoreApplication, QEvent
    win.close()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class TestMainWindowWiring(_Qt):

    def setUp(self):
        super().setUp()
        from engine.engine import Engine
        from ui.main_window import MainWindow
        self.win = MainWindow(Engine(app_root=self.tmp))
        self.saved = []
        saved = self.saved
        self.win._project_manager = type(
            "PM", (), {"save_project": lambda _s, p: saved.append(p),
                       "list_projects": lambda _s: []})()
        from engine.models import Project, Scene
        self.project = Project(name="Book")
        self.project.add_scene(Scene(name="01 – A", sort_order=0,
                                     text="Szöveg."))
        self.win._load_native_project(self.project)
        self.addCleanup(_drop_window, self.win)

    def tearDown(self):
        mw = getattr(self.win, "_mix_window", None)
        if mw is not None:
            mw.close()
        self.win._is_dirty = lambda *a, **k: False
        self.win.hide()
        super().tearDown()

    def test_menu_opens_one_window_and_pause_persists(self):
        self.assertIn("mix_master", self.win._menu_bar._actions)
        self.win._on_open_mix_master()
        first = self.win._mix_window
        self.assertTrue(first.isVisible())
        self.assertFalse(first.isModal())
        self.win._on_open_mix_master()
        self.assertIs(self.win._mix_window, first)
        first._pause_spin.setValue(3.5)
        self.assertEqual(self.project.mix["chapter_pause_s"], 3.5)
        self.assertIs(self.saved[-1], self.project)

    def test_combined_output_loads_into_player_with_name(self):
        p = _wav(os.path.join(self.tmp, "Book_Combined_v01.wav"), 1.0)
        self.win._after_combined_output(p)
        self.assertEqual(self.win._waveform.current_path, p)
        self.assertEqual(self.win._waveform._island.waveform._caption,
                         "Book_Combined_v01.wav")
        self.win._waveform.clear()
        self.assertEqual(self.win._waveform._island.waveform._caption, "")


if __name__ == "__main__":
    unittest.main()


class TestVisibleMenus(TestMainWindowWiring):
    """The native menu bar is hidden; the visible TopNavigation menus
    must list both new entries (user report 2026-12-14)."""

    def test_new_items_in_top_navigation(self):
        nav = self.win.findChild(type(self.win._top_nav)) \
            if hasattr(self.win, "_top_nav") else None
        from ui.panels.top_navigation import TopNavigation
        nav = nav or self.win.findChild(TopNavigation)
        mb = self.win._menu_bar
        file_actions = nav._nav_buttons["File"].menu().actions()
        project_actions = nav._nav_buttons["Project"].menu().actions()
        self.assertIn(mb.get_action("import_book"), file_actions)
        self.assertIn(mb.get_action("mix_master"), project_actions)
        self.assertEqual(mb.get_action("mix_master").text(),
                         "Mix && Master\u2026")
