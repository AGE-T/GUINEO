"""Mix & Master T3 (MIX_AND_MASTER_DESIGN.md §4, §4.1, §5): BS.1770
loudness, true peak and the true-peak limiter; presets, voice balance,
the master step; the window's Master / Voices tabs and the save.
"""
import math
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

from engine import loudness as L  # noqa: E402
from engine import mastering as M  # noqa: E402
from engine import mix_timeline as mt  # noqa: E402
from engine import music_mix as mm  # noqa: E402

SR = 48000


def _sine(seconds, dbfs, freq=1000.0, sr=SR, phase=0.0):
    t = np.arange(int(seconds * sr)) / sr
    return 10 ** (dbfs / 20.0) * np.sin(2 * np.pi * freq * t + phase)


class TestLoudness(unittest.TestCase):

    def test_reference_sine(self):
        # BS.1770: a 1 kHz sine at −23 dBFS reads −23 LUFS in stereo,
        # i.e. −26.0 LUFS in mono.
        for sr in (48000, 44100, 24000):
            self.assertAlmostEqual(
                L.integrated_loudness(_sine(10, -23, sr=sr), sr), -26.0,
                delta=0.1)

    def test_fir_equals_recursive_filter(self):
        x = np.random.default_rng(3).standard_normal(SR) * 0.1
        s1, s2 = L._k_biquads(SR)
        iir = L._biquad_impulse(*s2, L._biquad_impulse(*s1, x))
        np.testing.assert_allclose(L.k_weight(x, SR), iir, atol=1e-6)

    def test_gating_ignores_silence(self):
        tone = _sine(5, -20)
        padded = np.concatenate([tone, np.zeros(SR * 20)])
        # Only the blocks overlapping the end of the tone count in
        # addition (as BS.1770 defines it): a fraction of a LU.
        self.assertAlmostEqual(L.integrated_loudness(padded, SR),
                               L.integrated_loudness(tone, SR), delta=0.2)
        self.assertEqual(L.integrated_loudness(np.zeros(SR * 2), SR),
                         float("-inf"))

    def test_true_peak_finds_inter_sample_peak(self):
        x = 0.9 * np.sin(2 * np.pi * 12000 * np.arange(SR) / SR
                         + np.pi / 4)
        self.assertLess(L.sample_peak_db(x), -3.5)
        self.assertGreater(L.true_peak_db(x), -1.2)

    def test_limiter_holds_the_ceiling(self):
        noise = np.random.default_rng(1).standard_normal(SR * 5) * 0.4
        for x, ceiling in ((noise, -1.0), (_sine(3, 0.0, 3000), -3.0)):
            y, gr = L.true_peak_limit(x, SR, ceiling)
            self.assertGreater(gr, 0.0)
            self.assertLessEqual(L.true_peak_db(y), ceiling + 0.02)

    def test_limiter_leaves_quiet_audio_alone(self):
        x = _sine(1, -12).astype(np.float32)
        y, gr = L.true_peak_limit(x, SR, -1.0)
        self.assertEqual(gr, 0.0)
        np.testing.assert_array_equal(x, y)

    def test_meters(self):
        self.assertLess(L.measure(_sine(8, -20), SR)["lra"], 0.1)
        x = np.concatenate([_sine(6, -20), np.zeros(SR)])
        m = L.measure(x, SR)
        self.assertAlmostEqual(m["rms"], 10 * math.log10(
            (0.5 * 10 ** (-2) * 6) / 7), delta=0.05)
        self.assertEqual(m["noise_floor"], float("-inf"))


def _scene(**kw):
    base = dict(id="s1", voice_profile_id="narrator_aaaaaa11",
                audio_assets=[{"id": "a1", "voice_profile_id": "anna_bbbb22"},
                              {"id": "a2"}],
                narration_blocks=[{"id": "b2", "style": "Whispering"},
                                  {"id": "b3", "style": "Sad"}])
    base.update(kw)
    return SimpleNamespace(**base)


class TestVoiceBalance(unittest.TestCase):

    def test_parts_from_lineage(self):
        entry = {"silence_ms": 500, "sources": [
            {"block_id": "b1", "asset_id": "a1", "duration": 2.0,
             "block_label": "Block 1", "part_index": 1},
            {"block_id": "b2", "asset_id": "a2", "duration": 3.0},
            {"block_id": "b3", "asset_id": "zz", "duration": 1.0}]}
        parts = M.chapter_parts(_scene(), entry, 7.0)
        self.assertEqual([p["start_s"] for p in parts], [0.0, 2.5, 6.0])
        self.assertEqual([p["voice"] for p in parts],
                         ["anna_bbbb22", "narrator_aaaaaa11",
                          "narrator_aaaaaa11"])
        self.assertEqual([p["tag"] for p in parts], ["", "Whispering", ""])
        whole = M.chapter_parts(_scene(), {}, 30.0)
        self.assertEqual((len(whole), whole[0]["dur_s"]), (1, 30.0))

    def test_voice_table_median_untagged_clamp_and_trim(self):
        parts = [{"voice": "a", "tag": ""}, {"voice": "a", "tag": ""},
                 {"voice": "a", "tag": "Whispering"},
                 {"voice": "b", "tag": "Shouting"},
                 {"voice": "c", "tag": ""}]
        values = [-20.0, -22.0, -35.0, -14.0, -40.0]
        st = M.master_settings(SimpleNamespace(mix={}))
        st["voice_trims"] = {"a": 1.5}
        table = M.voice_table([(parts, values)], st)
        self.assertEqual(table["a"]["median"], -21.0)        # whisper ignored
        self.assertEqual(table["a"]["gain"], 3.0 + 1.5)
        self.assertEqual(table["b"]["median"], -14.0)        # only tagged
        self.assertEqual(table["c"]["gain"], 12.0)           # clamped
        self.assertGreater(M.voice_spread(table), 0.0)

    def test_part_gain_formula_keeps_acting(self):
        parts = [{"voice": "a", "tag": ""}, {"voice": "a",
                                              "tag": "Whispering"}]
        table = {"a": {"median": -20.0, "gain": 2.0}}
        st = {"dramatic_range": 0.5, "tag_offsets": M.DEFAULT_TAG_OFFSETS}
        # untagged part 2 LU loud: half pulled back; whisper intended −26,
        # measured −30: half pulled up.
        g = M.part_gains(parts, [-18.0, -30.0], table, st)
        self.assertEqual(g, [2.0 - 1.0, 2.0 + 2.0])
        st["dramatic_range"] = 1.0
        self.assertEqual(M.part_gains(parts, [-18.0, -30.0], table, st),
                         [2.0, 2.0])
        self.assertEqual(M.part_gains(parts, [None, None], table, st),
                         [2.0, 2.0])

    def test_segments_and_envelope(self):
        parts = [{"start_s": 0.0}, {"start_s": 2.5}]
        segs = M.gain_segments(parts, [0.0, -6.0], 5.0)
        self.assertEqual(segs, [(0.0, 2.5, 0.0), (2.5, 5.0, -6.0)])
        env = M.segment_envelope(segs, 0.0, 5 * 100, 100)
        self.assertAlmostEqual(float(env[100]), 1.0)
        self.assertAlmostEqual(float(env[400]), 10 ** (-6 / 20), places=4)

    def test_settings_defaults_and_presets(self):
        st = M.master_settings(SimpleNamespace(
            mix={"master": {"preset": "nope", "voice_trims": 3}}))
        self.assertEqual(st["preset"], M.DEFAULT_PRESET)
        self.assertEqual(st["voice_trims"], {})
        M.apply_preset(st, "podcast")
        self.assertEqual((st["target"], st["ceiling_db"]), (-16.0, -1.0))
        st["target"] = -19.0
        M.apply_preset(st, "custom")
        self.assertEqual(st["target"], -19.0)


class TestMasterFinish(unittest.TestCase):

    def speech_like(self):
        rng = np.random.default_rng(7)
        # 0.6 s phrases and pauses (pauses = digital silence).
        env = np.repeat(np.arange(20) % 3 != 2, int(SR * 0.6))
        return (rng.standard_normal(len(env)) * 0.08 * env).astype(
            np.float32)

    def test_podcast_and_audiobook_targets(self):
        x = self.speech_like()
        for preset, key, target, ceiling in (
                ("podcast", "integrated", -16.0, -1.0),
                ("audiobook", "rms", -20.0, -3.0)):
            st = M.apply_preset(M.master_settings(
                SimpleNamespace(mix={})), preset)
            y, rep = M.master_finish(x, SR, st)
            self.assertAlmostEqual(rep["after"][key], target, delta=0.5)
            self.assertLessEqual(rep["after"]["true_peak"], ceiling + 0.05)
            self.assertTrue(all(ok for _n, ok, _d in rep["checks"]),
                            rep["checks"])

    def test_off_only_guards_the_peak(self):
        x = self.speech_like()
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})), "off")
        y, rep = M.master_finish(x, SR, st)
        self.assertEqual(rep["gain_db"], 0.0)
        self.assertEqual(rep["checks"], [])


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_master_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestAnalysisAndPreview(_Tmp):

    def test_analysis_is_cached(self):
        path = os.path.join(self.tmp, "sp.wav")
        sf.write(path, np.concatenate([_sine(3, -20), np.zeros(SR // 2),
                                       _sine(0.5, -10)]).astype(np.float32),
                 SR)
        parts = [{"start_s": 0.0, "dur_s": 3.0},
                 {"start_s": 3.5, "dur_s": 0.5}]
        cache = os.path.join(self.tmp, "loud")
        res = M.analyse_chapter(path, parts, cache)
        self.assertAlmostEqual(res["parts"][0], -23.0, delta=0.15)
        self.assertIsNone(res["parts"][1])                 # < 1 s of speech
        with patch("soundfile.read", side_effect=AssertionError("re-read")):
            again = M.analyse_chapter(path, parts, cache)
        self.assertEqual(again["parts"][1], None)
        self.assertAlmostEqual(again["parts"][0], res["parts"][0])

    def test_preview_with_master_keeps_report(self):
        path = os.path.join(self.tmp, "sp.wav")
        sf.write(path, _sine(4, -30).astype(np.float32), SR)
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "podcast")
        cache = os.path.join(self.tmp, "mix")
        segs = [(0.0, 4.0, 3.0)]
        f1, r1 = mm.render_preview_file(path, 4.0, None, self.tmp, cache,
                                        speech_segments=segs, master=st)
        self.assertAlmostEqual(r1["master"]["after"]["integrated"], -16.0,
                               delta=0.5)
        f2, r2 = mm.render_preview_file(path, 4.0, None, self.tmp, cache,
                                        speech_segments=segs, master=st)
        self.assertEqual(f1, f2)
        self.assertTrue(r2["cached"])
        self.assertIn("master", r2)
        f3, _ = mm.render_preview_file(path, 4.0, None, self.tmp, cache,
                                       speech_segments=[(0.0, 4.0, 0.0)],
                                       master=st)
        self.assertNotEqual(f1, f3)                        # balance changed


class _Qt(_Tmp):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def pump_until(self, cond, seconds=15.0):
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


class TestWindowMaster(_Qt):

    def setUp(self):
        super().setUp()
        from ui.panels import mix_master_window as mw
        self.speech = os.path.join(self.tmp, "sp.wav")
        sf.write(self.speech, np.concatenate(
            [_sine(3, -24), np.zeros(SR // 2), _sine(3, -14)]).astype(
                np.float32), SR)
        entry = {"duration": 6.5, "silence_ms": 500, "sources": [
            {"block_id": "b1", "asset_id": "a1", "duration": 3.0},
            {"block_id": "b2", "asset_id": "a2", "duration": 3.0}]}
        self.scene = SimpleNamespace(
            id="s1", name="01", text="x", voice_profile_id="narr_aaaaaa11",
            audio_assets=[{"id": "a1", "voice_profile_id": "quiet_cccc33"},
                          {"id": "a2", "voice_profile_id": "loud_dddd44"}],
            narration_blocks=[], combined_outputs=[], selected_output=None,
            music_track={})
        speech = self.speech

        def fake(scene, app_root=""):
            return {"path": speech, "label": "Combined v01", "entry": entry}
        for p in (patch("engine.audio_provenance.resolve_scene_output", fake),
                  patch.object(mt, "project_peaks_dir",
                               return_value=os.path.join(self.tmp, "pk")),
                  patch.object(mw, "project_preview_dir",
                               return_value=os.path.join(self.tmp, "mix")),
                  patch.object(mw, "project_loudness_dir",
                               return_value=os.path.join(self.tmp, "loud")),
                  patch.object(mw.QMessageBox, "warning")):
            p.start()
            self.addCleanup(p.stop)
        self.project = SimpleNamespace(id="p1", name="Book", mix={})
        self.win = mw.MixMasterWindow(self.project, self.tmp,
                                      scenes_provider=lambda: [self.scene])
        self.addCleanup(self.win.close)
        self.win.timeline.select(0)

    def test_voice_table_fills_and_trim_saves(self):
        self.assertTrue(self.pump_until(lambda: len(self.win.voice_rows())
                                        == 2))
        rows = self.win.voice_rows()
        self.assertAlmostEqual(rows["quiet_cccc33"]["median"], -27.0,
                               delta=0.2)
        self.assertAlmostEqual(rows["loud_dddd44"]["gain"], -18.0 + 17.0,
                               delta=0.2)
        self.assertEqual(self.win._voices_table.rowCount(), 2)
        got = []
        self.win.master_changed.connect(got.append)
        self.win._on_trim("quiet_cccc33", 1.5)
        self.win._flush_music_changes()
        self.assertEqual(got[-1]["voice_trims"], {"quiet_cccc33": 1.5})

    def test_preset_change_and_measure(self):
        got = []
        self.win.master_changed.connect(got.append)
        idx = self.win._preset_combo.findData("podcast")
        self.win._preset_combo.setCurrentIndex(idx)
        self.win._flush_music_changes()
        self.assertEqual(got[-1]["preset"], "podcast")
        self.assertEqual(got[-1]["target"], -16.0)
        self.win.measure_selected()
        self.assertTrue(self.pump_until(lambda: "s1" in self.win._reports))
        rep = self.win._reports["s1"]
        self.assertAlmostEqual(rep["after"]["integrated"], -16.0, delta=0.5)
        self.assertIn("True peak", self.win._meters.text())

    def test_mixed_play_streams_balanced_preview(self):
        from engine.mix_window_preview import SR as sr
        p = patch("sounddevice.OutputStream", _FakeOutput)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.win._stop_window_player)
        plays = []
        self.win.play_requested.connect(lambda p, o: plays.append((p, o)))
        self.assertTrue(self.win.play_from(0.0))
        player = self.win._wplayer
        self.assertTrue(self.pump_until(lambda: player._done_rendering))
        y = _pull(player, 6.5)[:, 0]
        self.assertEqual(player.state, "playing", player.error)
        self.assertAlmostEqual(player.position_s, 6.5, places=3)
        # Short windows only: no whole-chapter file, nothing for the
        # bottom player.
        self.assertEqual(plays, [])
        self.assertFalse(os.path.isdir(os.path.join(self.tmp, "mix")))
        # Voice balance: both voices end up close to each other.
        a = L.integrated_loudness(y[:3 * sr], sr)
        b = L.integrated_loudness(y[int(3.5 * sr):], sr)
        self.assertLess(abs(a - b), 1.0)


def _drop_window(win):
    """Delete a MainWindow with its pending startup timer: the modal "Load
    the model now?" question would block a later test's event loop when the
    model is on disk."""
    from PySide6.QtCore import QCoreApplication, QEvent
    win.close()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class TestMainWindowMasterSave(_Qt):

    def test_master_settings_saved_in_project(self):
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
        win._mix_window.master_changed.emit({"preset": "podcast"})
        self.assertEqual(project.mix["master"], {"preset": "podcast"})
        self.assertEqual(saved, [project])
        back = Project.from_dict(project.to_dict())
        self.assertEqual(back.mix["master"]["preset"], "podcast")
        win._mix_window.close()
        win._is_dirty = lambda *a, **k: False
        win.hide()


if __name__ == "__main__":
    unittest.main()
