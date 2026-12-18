"""2026-12-18 Mix & Master fixes (user report):

1. Add music only filled the selected chapter -> "To every chapter".
2. Preview render ran out of memory on a long chapter -> long chapters
   are rendered and mastered in chunks (preview and export).
3. Choppy playback -> the limiter's per-block Python loop (seconds on a
   long chapter, starving the audio callback) is vectorised; the output
   stream has a larger buffer.
4. No way to start the music over -> Clear music (chapter / book, Undo).
"""
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import chapter_stream as CS  # noqa: E402
from engine import loudness as L  # noqa: E402
from engine import mix_timeline as mt  # noqa: E402
from engine import music_mix as mm  # noqa: E402
from tests.test_music_mix import SR, _Qt, _Tmp, _tone  # noqa: E402


def _loop_ramp(g, rel):
    g = g.copy()
    for i in range(1, len(g)):
        if g[i] > g[i - 1] + rel:
            g[i] = g[i - 1] + rel
    return g


def _speech(path, seconds, sr=SR):
    """Speech-like: bursts of a tone with pauses, a few loud peaks."""
    rng = np.random.default_rng(7)
    t = np.arange(int(seconds * sr)) / sr
    env = (np.sin(2 * np.pi * 0.4 * t) > -0.2).astype(np.float32)
    x = 0.3 * np.sin(2 * np.pi * 220 * t) * env
    x += 0.02 * rng.standard_normal(len(t))
    x[::sr * 7] = 0.98                      # peaks for the limiter
    sf.write(path, x.astype(np.float32), sr, subtype="FLOAT")
    return path


MASTER = {"preset": "acx", "target": -20.0, "ceiling_db": -3.0,
          "eq": {"enabled": False}}


class TestReleaseRamp(unittest.TestCase):
    def test_same_as_the_loop(self):
        rng = np.random.default_rng(3)
        for dt in (np.float32, np.float64):
            need = np.minimum(1.0, rng.uniform(0.2, 3.0, 20000)).astype(dt)
            np.testing.assert_allclose(L.release_ramp(need.copy(), 0.01),
                                       _loop_ramp(need, 0.01), atol=2e-6)

    def test_fast_on_a_long_chapter(self):
        need = np.minimum(1.0, np.random.default_rng(1).uniform(
            0.5, 3.0, 1_440_000)).astype(np.float32)   # 24 min of 1 ms
        t = time.perf_counter()
        L.release_ramp(need, 0.01)
        self.assertLess(time.perf_counter() - t, 0.3)


class TestChunkedRender(_Tmp):

    def _compare(self, channels, track=None):
        sp = _speech(os.path.join(self.tmp, "sp.wav"), 95.0)
        y, _ = mm.render_chapter(sp, 95.0, track, self.tmp, 0.0, 95.0,
                                 limit=False, channels=channels)
        from engine.mastering import master_finish
        y, whole = master_finish(y, SR, MASTER)
        dest = os.path.join(self.tmp, "out.wav")
        _mix, rep = CS.render_master_to_file(
            sp, 95.0, track, self.tmp, dest, SR, MASTER, channels=channels,
            subtype="FLOAT", chunk_s=20.0)
        z = CS.read_float(dest)
        self.assertEqual(z.shape, y.shape)
        for k in ("integrated", "rms"):
            self.assertAlmostEqual(rep["after"][k], whole["after"][k],
                                   delta=0.15, msg=k)
        self.assertLessEqual(rep["after"]["true_peak"], -3.0 + 0.1)
        self.assertAlmostEqual(rep["gain_db"], whole["gain_db"], delta=0.15)
        d = (z - y).astype(np.float64)
        rel_db = 10 * np.log10((np.mean(d ** 2) + 1e-30)
                               / np.mean(y.astype(np.float64) ** 2))
        self.assertLess(rel_db, -35.0)
        return rep

    def test_mono_matches_the_whole_chapter_path(self):
        rep = self._compare(1)
        self.assertTrue(rep["chunked"])
        self.assertIn("checks", rep)

    def test_stereo_with_music(self):
        mus = _tone(os.path.join(self.tmp, "m.wav"), 40.0, amp=0.3)
        track = {"gain_db": -12.0, "clips": [{
            "id": "c1", "path": mus, "name": "m", "source_s": 40.0,
            "start_s": 10.0, "length_s": 40.0, "in_s": 0.0, "gain_db": 0.0,
            "fade_in_s": 2.0, "fade_out_s": 2.0, "loop": False}]}
        with patch.object(mm, "abs_path", lambda root, rel: rel):
            self._compare(2, track)

    def test_preview_uses_chunks_for_long_chapters(self):
        sp = _speech(os.path.join(self.tmp, "sp.wav"), 50.0)
        with patch.object(CS, "LONG_CHAPTER_S", 30.0), \
                patch.object(CS, "render_master_to_file",
                             wraps=CS.render_master_to_file) as spy:
            path, report = mm.render_preview_file(
                sp, 50.0, None, self.tmp, os.path.join(self.tmp, "pv"),
                master=MASTER)
        self.assertTrue(spy.called)
        info = sf.info(path)
        self.assertEqual(info.frames, 50 * SR)
        self.assertEqual(info.subtype, "PCM_16")
        self.assertTrue(report["master"]["chunked"])
        # Short chapters keep the whole-array path.
        with patch.object(CS, "render_master_to_file") as spy2:
            mm.render_preview_file(sp, 50.0, None, self.tmp,
                                   os.path.join(self.tmp, "pv2"),
                                   master=MASTER)
        self.assertFalse(spy2.called)

    def test_export_render_final_long_chapter(self):
        from engine import audiobook_export as X
        sp = _speech(os.path.join(self.tmp, "sp.wav"), 50.0)
        scene = SimpleNamespace(id="s1", music_track={})
        ch = X.ExportChapter(scene, "One", sp, 50.0, {})
        with patch.object(CS, "LONG_CHAPTER_S", 30.0):
            y, rep = X.render_final(ch, self.tmp, SR, MASTER, acx=True)
        self.assertTrue(rep["chunked"])
        self.assertGreater(len(y), 50 * SR)        # + ACX head and tail
        self.assertEqual(y.dtype, np.float32)
        self.assertIn("integrated", rep["after"])


class TestWindowMusicScope(_Qt):

    def setUp(self):
        super().setUp()
        from ui.panels import mix_master_window as mw
        self.mw = mw
        speech = _speech(os.path.join(self.tmp, "sp.wav"), 20.0)
        self.scenes = [SimpleNamespace(
            id="s%d" % i, name="0%d" % i, text="x", audio_assets=[],
            combined_outputs=[], selected_output=None, music_track={})
            for i in (1, 2, 3)]

        def fake(scene, app_root=""):
            return {"path": speech, "label": "Combined v01",
                    "entry": {"duration": 20.0}}
        for p in (patch("engine.audio_provenance.resolve_scene_output", fake),
                  patch.object(mt, "project_peaks_dir",
                               return_value=os.path.join(self.tmp, "pk")),
                  patch.object(mw, "project_preview_dir",
                               return_value=os.path.join(self.tmp, "mix")),
                  patch.object(mw.QMessageBox, "information"),
                  patch.object(mw.QMessageBox, "warning")):
            p.start()
            self.addCleanup(p.stop)
        self.project = SimpleNamespace(id="p1", name="Book", mix={})
        self.win = mw.MixMasterWindow(self.project, self.tmp,
                                      scenes_provider=lambda: self.scenes)
        self.addCleanup(self.win.close)
        self.win.timeline.select(0)
        self.saved = []
        self.win.music_changed.connect(self.saved.append)

    def test_add_to_every_chapter(self):
        m = _tone(os.path.join(self.tmp, "m.wav"), 5.0)
        self.assertEqual(self.win.add_music_to_all([m]), 3)
        for s in self.scenes:
            self.assertEqual(len(s.music_track["clips"]), 1, s.id)
        self.win._flush_music_changes()
        self.assertEqual(sorted(self.saved), ["s1", "s2", "s3"])
        # The menu names the selected chapter.
        self.win._update_music_menus()
        self.assertIn("01", self.win._add_here_action.text())

    def test_no_room_is_reported_and_others_still_get_music(self):
        self.scenes[1].music_track = {"gain_db": -18.0, "clips": [{
            "id": "x", "path": "m.wav", "name": "m", "source_s": 19.0,
            "start_s": 0.5, "length_s": 19.0, "in_s": 0.0, "gain_db": 0.0,
            "fade_in_s": 0.0, "fade_out_s": 0.0, "loop": False}]}
        m = _tone(os.path.join(self.tmp, "m.wav"), 18.0)
        self.assertEqual(self.win.add_music_to_all([m]), 2)
        self.assertEqual(len(self.scenes[1].music_track["clips"]), 1)
        self.assertTrue(self.mw.QMessageBox.information.called)

    def test_clear_chapter_book_and_undo(self):
        Yes = self.mw.QMessageBox.StandardButton.Yes
        No = self.mw.QMessageBox.StandardButton.No
        m = _tone(os.path.join(self.tmp, "m.wav"), 5.0)
        self.win.add_music_to_all([m])
        self.win._flush_music_changes()
        with patch.object(self.mw.QMessageBox, "question", return_value=No):
            self.assertEqual(self.win.clear_music("book"), 0)
        self.assertTrue(self.scenes[0].music_track)
        with patch.object(self.mw.QMessageBox, "question", return_value=Yes):
            self.assertEqual(self.win.clear_music("chapter"), 1)
        self.assertEqual(self.scenes[0].music_track, {})
        self.assertTrue(self.scenes[1].music_track)
        self.assertTrue(self.win.undo_clear_music())
        self.assertEqual(len(self.scenes[0].music_track["clips"]), 1)
        with patch.object(self.mw.QMessageBox, "question", return_value=Yes):
            self.assertEqual(self.win.clear_music("book"), 3)
        self.assertTrue(all(s.music_track == {} for s in self.scenes))
        self.win._flush_music_changes()
        self.assertIn("s3", self.saved)
        self.win._update_music_menus()
        self.assertFalse(self.win._clear_all_action.isEnabled())
        self.assertTrue(self.win._undo_clear_action.isEnabled())
        self.win.undo_clear_music()
        self.assertTrue(all(s.music_track for s in self.scenes))


class TestPlaybackBuffer(unittest.TestCase):
    def test_output_stream_asks_for_a_large_buffer(self):
        import inspect
        from engine import audio_manager
        src = inspect.getsource(audio_manager._PlaybackHandle)
        self.assertEqual(src.count("latency='high'"), 2)


if __name__ == "__main__":
    unittest.main()
