"""Mix & Master T2 (MIX_AND_MASTER_DESIGN.md §13): Scene music —
model, placement, import, ducking, the mix renderer and preview cache,
the Music lane, the window's music editing and the main-window save.
"""
import copy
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
from engine import music_mix as mm  # noqa: E402

SR = 48000


def _tone(path, seconds, amp=0.5, freq=220.0, sr=SR):
    t = np.arange(int(seconds * sr)) / sr
    sf.write(path, (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32),
             sr, subtype="FLOAT")
    return path


def _speech_with_gap(path, sr=SR):
    """2 s speech, 3 s silence, 2 s speech."""
    t = np.arange(2 * sr) / sr
    s = (0.5 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    data = np.concatenate([s, np.zeros(3 * sr, np.float32), s])
    sf.write(path, data, sr, subtype="FLOAT")
    return path


def _clip(start, length, source=None, **kw):
    c = {"id": "c{0}".format(start), "path": "m.wav", "name": "m",
         "source_s": source or length, "start_s": start, "length_s": length,
         "in_s": 0.0, "gain_db": 0.0, "fade_in_s": 0.0, "fade_out_s": 0.0,
         "loop": False}
    c.update(kw)
    return c


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_music_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestModel(unittest.TestCase):

    def test_scene_music_track_round_trip(self):
        from engine.models import Scene
        s = Scene(name="A")
        self.assertNotIn("music_track", s.to_dict())
        s.music_track = mm.default_track()
        s.music_track["clips"].append(_clip(1.0, 5.0))
        back = Scene.from_dict(s.to_dict())
        self.assertEqual(back.music_track["clips"][0]["start_s"], 1.0)
        self.assertEqual(back.music_track["gain_db"], -14.0)
        self.assertEqual(Scene.from_dict({"name": "x",
                                          "music_track": [1]}).music_track,
                         {})


class TestPlacement(unittest.TestCase):

    def test_equal_gaps(self):
        clips = [_clip(0, 10), _clip(0, 20)]
        mm.auto_place(clips, 60.0, mm.PLACE_EQUAL)
        # free 30 s -> three gaps of 10 s
        self.assertEqual([c["start_s"] for c in clips], [10.0, 30.0])

    def test_snap_to_blocks_keeps_order_and_room(self):
        clips = [_clip(0, 10), _clip(0, 20)]
        mm.auto_place(clips, 60.0, mm.PLACE_BLOCKS, [0.0, 12.0, 29.0, 55.0])
        self.assertEqual([c["start_s"] for c in clips], [12.0, 29.0])
        self.assertFalse(mm.overlaps(clips))
        # 55 would not leave room for a 20 s clip -> not chosen
        clips = [_clip(0, 20)]
        mm.auto_place(clips, 60.0, mm.PLACE_BLOCKS, [55.0])
        self.assertEqual(clips[0]["start_s"], 20.0)

    def test_too_long_raises_and_changes_nothing(self):
        clips = [_clip(3, 40), _clip(50, 40)]
        with self.assertRaises(mm.PlacementError):
            mm.auto_place(clips, 60.0)
        self.assertEqual([c["start_s"] for c in clips], [3, 50])

    def test_move_clip_stops_at_neighbours_and_edges(self):
        a, b = _clip(0, 10), _clip(30, 10)
        clips = [a, b]
        self.assertEqual(mm.move_clip(clips, a, 25.0, 60.0), 20.0)
        self.assertEqual(mm.move_clip(clips, b, 100.0, 60.0), 50.0)
        self.assertEqual(mm.move_clip(clips, b, -5.0, 60.0), 30.0)

    def test_clamp_clip(self):
        c = mm.clamp_clip(_clip(50, 30, source=30, fade_in_s=20), 40.0)
        self.assertEqual((c["start_s"], c["length_s"]), (10.0, 30.0))
        self.assertEqual(c["fade_in_s"], 15.0)
        looped = mm.clamp_clip(_clip(0, 100, source=10, loop=True), 60.0)
        self.assertEqual(looped["length_s"], 60.0)

    def test_snap_time(self):
        self.assertEqual(mm.snap_time(10.3, [10.0, 20.0], 0.5), 10.0)
        self.assertEqual(mm.snap_time(11.0, [10.0, 20.0], 0.5), 11.0)


class TestImport(_Tmp):

    def test_copy_reuse_and_numbering(self):
        project = SimpleNamespace(id="p1")
        src = _tone(os.path.join(self.tmp, "song.wav"), 1.0)
        rel, dur = mm.import_music(src, self.tmp, project)
        self.assertEqual(rel, "projects/p1/music/song.wav")
        self.assertAlmostEqual(dur, 1.0, places=3)
        self.assertEqual(mm.import_music(src, self.tmp, project)[0], rel)
        other_dir = os.path.join(self.tmp, "o")
        os.makedirs(other_dir)
        other = _tone(os.path.join(other_dir, "song.wav"), 2.0)
        self.assertEqual(mm.import_music(other, self.tmp, project)[0],
                         "projects/p1/music/song (2).wav")
        bad = os.path.join(self.tmp, "notes.txt")
        open(bad, "w").close()
        with self.assertRaises(ValueError):
            mm.import_music(bad, self.tmp, project)


class TestDucking(unittest.TestCase):

    def test_ramps_to_depth_and_back(self):
        act = np.array([False] * 10 + [True] * 50 + [False] * 60)
        g = mm.duck_gain_db(act, depth_db=-12, attack_ms=100,
                            release_ms=400)
        self.assertEqual(g[0], 0.0)
        self.assertAlmostEqual(float(g[10 + 5]), -12.0)     # 5 frames attack
        self.assertAlmostEqual(float(g[59]), -12.0)
        self.assertAlmostEqual(float(g[60 + 9]), -6.0, places=4)
        self.assertEqual(float(g[-1]), 0.0)
        self.assertTrue(np.all(mm.duck_gain_db(act, depth_db=0) == 0))

    def test_activity_hangover_and_lookahead(self):
        amp = np.zeros(100)
        amp[50] = 0.5
        act = mm.speech_activity(amp, -35, hangover_s=0.1, lookahead_s=0.1)
        self.assertEqual(list(np.flatnonzero(act)), list(range(45, 56)))


class TestRender(_Tmp):

    def setUp(self):
        super().setUp()
        self.speech = _speech_with_gap(os.path.join(self.tmp, "sp.wav"))
        self.music = _tone(os.path.join(self.tmp, "m.wav"), 7.0, amp=0.5,
                           freq=1000.0)

    def track(self, **clip_kw):
        tr = mm.default_track()
        tr["clips"] = [_clip(0.0, 7.0, path=self.music, **clip_kw)]
        return tr

    def test_without_music_speech_is_unchanged(self):
        y, rep = mm.render_chapter(self.speech, 7.0, None, self.tmp, 0, 7.0)
        x, _ = sf.read(self.speech, dtype="float32")
        np.testing.assert_allclose(y, x, atol=1e-6)
        self.assertFalse(rep["limiter"])

    def test_music_level_and_ducking(self):
        y, rep = mm.render_chapter(self.speech, 7.0, self.track(), self.tmp,
                                   0, 7.0)
        x, _ = sf.read(self.speech, dtype="float32")
        music = y - x
        # In the middle of the gap the music is at −14 dB (0.5 * 0.2 = 0.1).
        mid = music[int(3.4 * SR):int(3.6 * SR)]
        self.assertAlmostEqual(float(np.abs(mid).max()), 0.5 * 10 ** (-14 / 20),
                               places=2)
        # Under speech it is ducked a further 12 dB.
        under = music[int(0.8 * SR):int(1.0 * SR)]
        self.assertAlmostEqual(float(np.abs(under).max()),
                               0.5 * 10 ** (-26 / 20), places=3)
        self.assertEqual(rep["clips"], 1)

    def test_window_render_matches_full_render(self):
        full, _ = mm.render_chapter(self.speech, 7.0, self.track(), self.tmp,
                                    0, 7.0)
        part, _ = mm.render_chapter(self.speech, 7.0, self.track(), self.tmp,
                                    3.0, 2.0)
        np.testing.assert_allclose(part, full[3 * SR:5 * SR], atol=2e-3)

    def test_loop_fills_and_fades(self):
        short = _tone(os.path.join(self.tmp, "s.wav"), 1.0, freq=1000.0)
        tr = mm.default_track()
        tr["duck"]["depth_db"] = 0.0
        tr["clips"] = [_clip(0.0, 7.0, source=1.0, path=short, loop=True,
                             fade_out_s=1.0)]
        y, _ = mm.render_chapter(None, 7.0, tr, self.tmp, 0, 7.0)
        self.assertGreater(float(np.abs(y[int(5.2 * SR):int(5.4 * SR)]).max()),
                           0.05)                         # looped
        self.assertLess(float(np.abs(y[-200:]).max()), 0.01)   # faded out

    def test_limiter_and_speech_over_flag(self):
        loud = os.path.join(self.tmp, "loud.wav")
        sf.write(loud, np.full(SR, 1.2, np.float32), SR, subtype="FLOAT")
        y, rep = mm.render_chapter(loud, 1.0, None, self.tmp, 0, 1.0)
        self.assertLessEqual(float(np.abs(y).max()), mm.LIMIT_CEILING + 1e-6)
        self.assertTrue(rep["limiter"] and rep["speech_over"])

    def test_preview_cache_and_prune(self):
        cache = os.path.join(self.tmp, "cache")
        p1, r1 = mm.render_preview_file(self.speech, 7.0, self.track(),
                                        self.tmp, cache)
        self.assertFalse(r1["cached"])
        p2, r2 = mm.render_preview_file(self.speech, 7.0, self.track(),
                                        self.tmp, cache)
        self.assertEqual((p1, r2["cached"]), (p2, True))
        for g in range(6):
            mm.render_preview_file(self.speech, 7.0,
                                   self.track(gain_db=float(-g)),
                                   self.tmp, cache)
        wavs = [f for f in os.listdir(cache) if f.endswith(".wav")]
        self.assertEqual(len(wavs), mm.PREVIEW_KEEP)
        self.assertEqual(sf.info(p1 if os.path.exists(p1) else
                                 os.path.join(cache, os.listdir(cache)[0])
                                 ).samplerate, 48000)


class _Qt(_Tmp):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def pump_until(self, cond, seconds=10.0):
        from PySide6.QtWidgets import QApplication
        end = time.time() + seconds
        while time.time() < end and not cond():
            QApplication.processEvents()
            time.sleep(0.01)
        return cond()


class _FakeOutput:
    """Stands in for sounddevice.OutputStream: no sound, the test pulls the
    audio through the player's callback."""

    def __init__(self, channels=1, callback=None, **_kw):
        self.channels, self.callback = channels, callback

    def start(self):
        pass

    stop = close = start


def _pull(player, seconds):
    """What the player sends to the device in the next ``seconds``."""
    from engine.mix_window_preview import SR as PSR
    out = np.zeros((int(seconds * PSR), player._stream.channels), np.float32)
    player._callback(out, len(out), None, None)
    return out


class TestMusicLane(_Qt):

    def test_drag_moves_clip_with_snap_and_emits(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from ui.panels.mix_timeline_widget import MixTimelineWidget
        w = MixTimelineWidget()
        w.resize(1100, w.height())
        lay = mt.TimelineLayout(chapters=[mt.TimelineChapter(
            "s1", "A", 0.0, 100.0, status=mt.STATUS_AUDIO, audio_path="a",
            blocks=[mt.BlockMark(0.0, "Block 1"),
                    mt.BlockMark(40.0, "Block 2")])])
        w.set_layout(lay)
        track = mm.default_track()
        track["clips"] = [_clip(10.0, 20.0)]
        w.set_music({"s1": track})
        music_y = w._lane_rects()[3].center().y()
        moved, selected = [], []
        w.clip_moved.connect(lambda s, c: moved.append((s, c)))
        w.clip_selected.connect(lambda s, c: selected.append((s, c)))

        def ev(kind, t, buttons=Qt.MouseButton.LeftButton):
            x = w.x_of(t)
            return QMouseEvent(kind, QPointF(x, music_y), QPointF(x, music_y),
                               Qt.MouseButton.LeftButton, buttons,
                               Qt.KeyboardModifier.NoModifier)
        w.mousePressEvent(ev(QEvent.Type.MouseButtonPress, 15.0))
        self.assertEqual(selected[-1], ("s1", "c10.0"))
        w.mouseMoveEvent(ev(QEvent.Type.MouseMove, 44.6))   # start ≈ 39.6
        self.assertEqual(track["clips"][0]["start_s"], 40.0)  # snapped
        w.mouseReleaseEvent(ev(QEvent.Type.MouseButtonRelease, 44.6,
                               Qt.MouseButton.NoButton))
        self.assertEqual(moved, [("s1", "c10.0")])
        w.grab()


class TestWindowMusic(_Qt):

    def setUp(self):
        super().setUp()
        from ui.panels import mix_master_window as mw
        self.speech = _speech_with_gap(os.path.join(self.tmp, "sp.wav"))
        self.scene = SimpleNamespace(id="s1", name="01", text="x",
                                     audio_assets=[], combined_outputs=[],
                                     selected_output=None, music_track={})
        speech = self.speech
        self.duration = 7.0

        def fake(scene, app_root=""):
            return {"path": speech, "label": "Combined v01",
                    "entry": {"duration": self.duration}}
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
                                      scenes_provider=lambda: [self.scene])
        self.addCleanup(self.win.close)
        self.win.timeline.select(0)
        self.saved = []
        self.win.music_changed.connect(self.saved.append)

    def test_add_place_edit_remove_and_save(self):
        m1 = _tone(os.path.join(self.tmp, "one.wav"), 2.0)
        m2 = _tone(os.path.join(self.tmp, "two.wav"), 2.0)
        self.assertTrue(self.win.add_music_files([m1, m2]))
        clips = self.scene.music_track["clips"]
        self.assertEqual([c["name"] for c in clips], ["one", "two"])
        self.assertTrue(clips[0]["path"].startswith("projects/p1/music/"))
        self.assertFalse(mm.overlaps(clips))
        # No block marks in this chapter: equal gaps (7 - 4) / 3 = 1 s.
        self.assertAlmostEqual(clips[0]["start_s"], 1.0)
        self.assertAlmostEqual(clips[1]["start_s"], 4.0)
        self.win._flush_music_changes()
        self.assertEqual(self.saved, ["s1"])
        # Editing the length so it would overlap the next clip is undone.
        sel = self.win.timeline.selected_clip
        self.assertEqual(sel[1], clips[1]["id"])
        self.win.timeline.select_clip("s1", clips[0]["id"])
        before = clips[0]["length_s"]
        self.win._clip_len.setValue(6.5)
        self.assertEqual(clips[0]["length_s"], before)
        self.win._clip_gain.setValue(-3.0)
        self.assertEqual(clips[0]["gain_db"], -3.0)
        self.win.remove_selected_clip()
        self.assertEqual(len(self.scene.music_track["clips"]), 1)
        self.win.timeline.select_clip("s1", clips[1]["id"]
                                      if len(clips) > 1 else
                                      self.scene.music_track["clips"][0]["id"])
        self.win.remove_selected_clip()
        self.assertEqual(self.scene.music_track, {})

    def test_too_much_music_is_shortened_or_refused(self):
        self.duration = 30.0
        self.win.refresh(force=True)
        self.win.timeline.select(0)
        long_ = _tone(os.path.join(self.tmp, "long.wav"), 20.0)
        self.assertTrue(self.win.add_music_files([long_, long_]))
        lengths = [c["length_s"] for c in self.scene.music_track["clips"]]
        self.assertAlmostEqual(sum(lengths), 30.0 * 0.9, places=3)
        self.assertFalse(self.win.add_music_files([long_]))   # no room
        self.assertEqual(len(self.scene.music_track["clips"]), 2)

    def test_ab_preview_paths(self):
        m1 = _tone(os.path.join(self.tmp, "one.wav"), 3.0)
        self.win.add_music_files([m1])
        p = patch("sounddevice.OutputStream", _FakeOutput)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.win._stop_window_player)
        plays = []
        self.win.play_requested.connect(lambda p, o: plays.append((p, o)))
        # Mixed: the window player, from the playhead.
        self.win.play_from(1.0)
        player = self.win._wplayer
        self.assertEqual(player.offset, 1.0)
        self.assertTrue(player.source.track["clips"])
        self.assertTrue(self.pump_until(lambda: player._done_rendering))
        self.assertGreater(float(np.abs(_pull(player, 0.5)).max()), 0.01)
        self.assertEqual(plays, [])
        self.win.stop()
        self.assertIsNone(self.win._wplayer)
        self.assertEqual(player.state, "stopped")
        # Speech only: the file itself through the bottom player.
        self.win._with_music.setChecked(False)
        self.win.play_from(1.0)
        self.assertEqual(plays[-1], (self.speech, 1.0))


def _drop_window(win):
    """Delete a MainWindow with its pending startup timer: the modal "Load
    the model now?" question would block a later test's event loop when the
    model is on disk."""
    from PySide6.QtCore import QCoreApplication, QEvent
    win.close()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class TestMainWindowSave(_Qt):

    def test_music_change_saves_project(self):
        from engine.engine import Engine
        from engine.models import Project, Scene
        from ui.main_window import MainWindow
        win = MainWindow(Engine(app_root=self.tmp))
        self.addCleanup(_drop_window, win)
        saved = []
        win._project_manager = type(
            "PM", (), {"save_project": lambda _s, p: saved.append(p),
                       "list_projects": lambda _s: []})()
        project = Project(name="Book")
        project.add_scene(Scene(name="01", sort_order=0, text="Szöveg."))
        win._load_native_project(project)
        saved.clear()
        win._on_open_mix_master()
        sid = project.scenes[0].id
        project.scenes[0].music_track = mm.default_track()
        win._mix_window.music_changed.emit(sid)
        self.assertEqual(saved, [project])
        win._mix_window.close()
        win._is_dirty = lambda *a, **k: False
        win.hide()


if __name__ == "__main__":
    unittest.main()
