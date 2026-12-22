"""Mix & Master T5: master EQ, saved presets, Master… on existing files
(MIX_AND_MASTER_DESIGN.md §13.15)."""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(
    __file__))))

from engine import eq as E                                  # noqa: E402
from engine import loudness as L                            # noqa: E402
from engine import mastering as M                           # noqa: E402

SR = 24000


def _sine(f, s=1.0, amp=0.1, sr=SR):
    t = np.arange(int(s * sr)) / sr
    return (amp * np.sin(2 * np.pi * f * t)).astype(np.float64)


def _speechish(seconds=6.0, sr=SR, seed=1):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(int(seconds * sr)) * 0.05
    env = 0.6 + 0.4 * np.sin(2 * np.pi * 3 * np.arange(len(x)) / sr)
    return (x * env).astype(np.float32)


def _level(x):
    return 20 * np.log10(np.sqrt(np.mean(np.square(x[SR // 2:]))) + 1e-12)


class TestEq(unittest.TestCase):
    def test_band_centre_matches_response(self):
        eq = E.default_eq()
        eq["bands"][1]["gain"] = 4.0
        eq["bands"][2]["gain"] = -5.0
        eq["bands"][3]["gain"] = 3.0
        for f in (100.0, 1000.0, 3000.0, 9000.0):
            want = float(E.response_db(eq, [f], SR)[0])
            x = _sine(f)
            got = _level(E.apply_eq(x, SR, eq)) - _level(x)
            self.assertAlmostEqual(got, want, delta=0.2, msg=f)

    def test_highpass_minus_3db_at_corner(self):
        eq = E.default_eq()
        self.assertAlmostEqual(float(E.response_db(eq, [80.0], SR)[0]),
                               -3.01, delta=0.05)

    def test_flat_bands_are_skipped_and_disabled_is_identity(self):
        eq = E.default_eq()
        self.assertEqual([b["kind"] for b in E.active_bands(eq)],
                         [E.HIGHPASS])
        eq["enabled"] = False
        x = _sine(1000).astype(np.float32)
        self.assertTrue(np.array_equal(E.apply_eq(x, SR, eq), x))

    def test_chunked_with_context_equals_whole(self):
        eq = E.default_eq()
        eq["bands"][2]["gain"] = 6.0
        x = _speechish(4.0)
        whole = E.apply_eq(x, SR, eq)
        a, b = x[:SR * 2], x[SR * 2:]
        parts = np.concatenate([E.apply_eq(a, SR, eq),
                                E.apply_eq(b, SR, eq, context=a)])
        self.assertLess(float(np.max(np.abs(whole - parts))), 1e-5)

    def test_normalise_clamps_and_repairs(self):
        eq = E.normalise_eq({"enabled": 1, "bands": [
            {"kind": "peak", "freq": 1e9, "gain": 99, "q": -1}]})
        self.assertEqual(len(eq["bands"]), 4)
        peak = [b for b in eq["bands"] if b["kind"] == E.PEAK][0]
        self.assertLessEqual(peak["gain"], E.GAIN_RANGE[1])
        self.assertLessEqual(peak["freq"], E.FREQ_RANGE[E.PEAK][1])
        self.assertGreaterEqual(peak["q"], E.Q_RANGE[0])
        self.assertEqual(E.normalise_eq("junk"), E.default_eq())


class TestPresets(unittest.TestCase):
    def test_every_tone_matches_itself_and_default_is_natural(self):
        for key in E.TONE_ORDER:
            self.assertEqual(E.match_tone(E.tone_eq(key)), key)
            self.assertTrue(E.TONE_PRESETS[key]["note"])
        self.assertEqual(E.match_tone(E.default_eq()), "natural")
        eq = E.tone_eq("warm")
        eq["bands"][2]["gain"] = 0.5
        self.assertEqual(E.match_tone(eq), E.TONE_CUSTOM)

    def test_tones_are_gentle(self):
        freqs = [100, 300, 1000, 3000, 6000, 12000]
        for key in E.TONE_ORDER:
            r = E.response_db(E.tone_eq(key), freqs, 48000)
            self.assertLess(float(np.max(np.abs(r[1:]))), 3.5, key)

    def test_dynamics_presets(self):
        for key, _l, v, _n in M.DYNAMICS_PRESETS:
            self.assertEqual(M.match_dynamics(v), key)
            self.assertEqual(M.dynamics_value(key), v)
        self.assertEqual(M.match_dynamics(0.37), M.DYNAMICS_CUSTOM)
        self.assertEqual(M.match_dynamics(
            M.DEFAULT_MASTER["dramatic_range"]), "natural")


class TestStreamMeter(unittest.TestCase):
    def test_equals_measure(self):
        x = _speechish(20.0)
        m = L.StreamMeter(SR)
        for i in range(0, len(x), 7001):          # odd chunk sizes
            m.add(x[i:i + 7001])
        a, b = m.result(), L.measure(x, SR)
        for k in ("integrated", "short_term_max", "lra", "true_peak",
                  "sample_peak", "rms"):
            self.assertAlmostEqual(a[k], b[k], places=2, msg=k)


class TestMasterChain(unittest.TestCase):
    def test_settings_have_eq_and_off_skips_it(self):
        st = M.master_settings(SimpleNamespace(mix={}))
        self.assertIn("eq", st)
        self.assertIsNotNone(M.master_eq(st))
        st = M.apply_preset(st, "off")
        self.assertIsNone(M.master_eq(st))

    def test_eq_boost_still_reaches_target(self):
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "podcast")
        st["eq"]["bands"][2]["gain"] = 8.0
        y, rep = M.master_finish(_speechish(10.0), SR, st)
        self.assertIn("presence", rep["eq"])
        self.assertAlmostEqual(rep["after"]["integrated"], st["target"],
                               delta=1.0)
        self.assertLessEqual(rep["after"]["true_peak"],
                             st["ceiling_db"] + 0.1)


class TestUserPresets(unittest.TestCase):
    def test_round_trip_and_delete(self):
        with tempfile.TemporaryDirectory() as d:
            path = M.user_presets_path(d)
            st = M.master_settings(SimpleNamespace(mix={}))
            st = M.apply_preset(st, "podcast")
            st["eq"]["bands"][3]["gain"] = 2.5
            st["voice_trims"] = {"Anna": 1.0}
            M.save_user_preset(path, "Warm podcast", st)
            got = M.load_user_presets(path)
            self.assertEqual(list(got), ["Warm podcast"])
            self.assertNotIn("voice_trims", got["Warm podcast"])
            fresh = M.master_settings(SimpleNamespace(mix={}))
            fresh["voice_trims"] = {"Béla": -2.0}
            M.apply_user_preset(fresh, "Warm podcast", got["Warm podcast"])
            self.assertEqual(fresh["preset"], "podcast")
            self.assertEqual(fresh["eq"]["bands"][3]["gain"], 2.5)
            self.assertEqual(fresh["voice_trims"], {"Béla": -2.0})
            self.assertEqual(fresh["user_preset"], "Warm podcast")
            self.assertEqual(M.delete_user_preset(path, "Warm podcast"), {})

    def test_broken_file_is_empty(self):
        with tempfile.TemporaryDirectory() as d:
            path = M.user_presets_path(d)
            os.makedirs(os.path.dirname(path))
            with open(path, "w") as f:
                f.write("{not json")
            self.assertEqual(M.load_user_presets(path), {})
            with self.assertRaises(ValueError):
                M.save_user_preset(path, "  ", {})


def _write(path, x, sr=SR):
    import soundfile as sf
    sf.write(path, x, sr, subtype="PCM_16")


class TestMasterFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)

    def _project(self, delete_one=False):
        from engine.models import Project, Scene
        scenes, sources = [], []
        for i, gain in enumerate((1.0, 0.25)):    # two very different voices
            p = os.path.join(self.tmp, "s{0}.wav".format(i))
            _write(p, _speechish(5.0, seed=i) * gain)
            sc = Scene(name="Ch {0}".format(i + 1))
            scenes.append(sc)
            sources.append({"scene_id": sc.id, "scene_name": sc.name,
                            "audio_path": p, "duration": 5.0})
        combined = os.path.join(self.tmp, "Book_combined_v01.wav")
        _write(combined, np.concatenate([_speechish(5.0, seed=0),
                                         np.zeros(SR),
                                         _speechish(5.0, seed=1) * 0.25]))
        entry = {"id": "abc", "output_path": combined, "duration": 11.0,
                 "scene_count": 2, "silence_ms": 1000,
                 "source_scenes": sources, "created_at": "2026-12-15T10:00"}
        if delete_one:
            os.remove(sources[1]["audio_path"])
        project = Project(name="Book")
        project.scenes = scenes
        project.combined_outputs = [entry]
        return project, entry

    def test_plan_rebuild_or_whole(self):
        from engine import master_file as MF
        project, entry = self._project()
        self.assertEqual(MF.plan_for_entry(entry, project).method,
                         MF.METHOD_REBUILD)
        project, entry = self._project(delete_one=True)
        plan = MF.plan_for_entry(entry, project)
        self.assertEqual(plan.method, MF.METHOD_WHOLE)
        self.assertEqual(plan.missing, ["Ch 2"])

    def test_output_name_is_next_free(self):
        from engine import master_file as MF
        src = os.path.join(self.tmp, "x.wav")
        first = MF.master_output_path(src)
        self.assertTrue(first.endswith("x_Mastered_v01.wav"))
        open(first, "w").close()
        self.assertTrue(MF.master_output_path(first).endswith(
            "x_Mastered_v02.wav"))

    def test_whole_file_meets_ceiling_and_target(self):
        from engine import master_file as MF
        src = os.path.join(self.tmp, "loud.wav")
        _write(src, np.clip(_speechish(70.0) * 12, -1, 1))   # > one chunk
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "podcast")
        res = MF.master_existing(MF.plan_for_file(src), st, self.tmp)
        self.assertTrue(os.path.isfile(res.path))
        self.assertTrue(os.path.isfile(res.report_path))
        self.assertIsNone(res.entry)
        self.assertLessEqual(res.after["true_peak"], st["ceiling_db"] + 0.1)
        self.assertAlmostEqual(res.after["integrated"], st["target"],
                               delta=1.0)
        import soundfile as sf
        self.assertAlmostEqual(sf.info(res.path).duration, 70.0, delta=0.01)
        rep = json.load(open(res.report_path, encoding="utf-8"))
        self.assertEqual(rep["method"], MF.METHOD_WHOLE)

    def test_rebuild_balances_voices_and_makes_entry(self):
        from engine import master_file as MF
        project, entry = self._project()
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "podcast")
        res = MF.master_existing(MF.plan_for_entry(entry, project), st,
                                 self.tmp,
                                 loudness_cache=os.path.join(self.tmp, "l"))
        self.assertEqual(res.method, MF.METHOD_REBUILD)
        ch = json.load(open(res.report_path, encoding="utf-8"))["chapters"]
        self.assertLess(abs(ch[0]["integrated"] - ch[1]["integrated"]), 1.5)
        self.assertEqual(res.entry["mastered_from"], "abc")
        self.assertNotEqual(res.entry["id"], "abc")
        self.assertEqual(res.entry["output_path"], res.path)
        self.assertTrue(os.path.isfile(entry["output_path"]))   # untouched

    def test_cancel_leaves_nothing(self):
        from engine import master_file as MF
        src = os.path.join(self.tmp, "c.wav")
        _write(src, _speechish(40.0))
        st = M.master_settings(SimpleNamespace(mix={}))
        out = os.path.join(self.tmp, "c_out.wav")
        with self.assertRaises(MF.MasterCancelled):
            MF.master_existing(MF.plan_for_file(src), st, self.tmp,
                               out_path=out, cancel=lambda: True)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["c.wav"])


class TestUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_eq_curve_drag_and_reset(self):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtTest import QTest
        from ui.panels.eq_curve_widget import EqCurveWidget
        w = EqCurveWidget()
        w.resize(360, 140)
        got = []
        w.changed.connect(got.append)
        p = w.point(2).toPoint()
        QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=p)
        QTest.mouseMove(w, p - __import__("PySide6.QtCore", fromlist=[
            "QPoint"]).QPoint(0, 30))
        QTest.mouseRelease(w, Qt.MouseButton.LeftButton,
                           pos=p - __import__("PySide6.QtCore", fromlist=[
                               "QPoint"]).QPoint(0, 30))
        self.assertTrue(got)
        self.assertGreater(w.eq()["bands"][2]["gain"], 3.0)
        QTest.mouseDClick(w, Qt.MouseButton.LeftButton,
                          pos=w.point(2).toPoint())
        self.assertEqual(w.eq()["bands"][2], E.DEFAULT_EQ["bands"][2])

    def test_master_page_is_preset_first(self):
        from engine.models import Project
        from ui.panels.mix_master_window import MixMasterWindow
        with tempfile.TemporaryDirectory() as d:
            p = Project(name="P")
            w = MixMasterWindow(p, d, scenes_provider=lambda: [],
                                position_provider=lambda: None)
            self.assertFalse(w._fine_btn.isChecked())
            self.assertTrue(w._fine_box.isHidden())
            self.assertEqual(w._tone_combo.currentData(), "natural")
            self.assertEqual(w._dyn_combo.currentData(), "natural")
            w._tone_combo.setCurrentIndex(w._tone_combo.findData("clear"))
            self.assertEqual(E.match_tone(w._master["eq"]), "clear")
            w._dyn_combo.setCurrentIndex(w._dyn_combo.findData("dramatic"))
            self.assertAlmostEqual(w._master["dramatic_range"], 0.8)
            # a manual curve edit shows "Custom"; Custom opens Fine-tune
            eq = w._eq_curve.eq()
            eq["bands"][3]["gain"] = 4.0
            w._eq_curve.set_eq(eq)
            w._on_eq_finished()
            self.assertEqual(w._tone_combo.currentData(), E.TONE_CUSTOM)
            w._preset_combo.setCurrentIndex(
                w._preset_combo.findData("custom"))
            self.assertTrue(w._fine_btn.isChecked())
            w._save_timer.stop()
            w.deleteLater()

    def test_dialog_plans_and_runs(self):
        from ui.panels.master_file_dialog import MasterFilePanel
        tm = TestMasterFile()
        tm.tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, tm.tmp, True)
        project, entry = tm._project()
        why = ["generating"]
        dlg = MasterFilePanel(project, tm.tmp,
                              lambda: M.master_settings(project),
                              blocked=lambda: why[0], entry_id="abc")
        self.assertFalse(dlg.start())        # chapters may still change
        why[0] = ""
        self.assertEqual(dlg.plan.method, "rebuild")
        dlg._preset.setCurrentIndex(dlg._preset.findData("podcast"))
        self.assertEqual(dlg.chosen_settings()["preset"], "podcast")
        dlg._tone.setCurrentIndex(dlg._tone.findData("warm"))
        self.assertEqual(E.match_tone(dlg.chosen_settings()["eq"]), "warm")
        got = []
        dlg.mastered.connect(lambda p, e: got.append((p, e)))
        self.assertTrue(dlg.start())
        self.assertTrue(dlg.wait(120))
        for _ in range(50):
            self.app.processEvents()
            if got:
                break
        self.assertEqual(len(got), 1)
        self.assertIs(got[0][0], project)
        self.assertEqual(got[0][1]["mastered_from"], "abc")
        self.assertTrue(os.path.isfile(dlg.result.path))


if __name__ == "__main__":
    unittest.main()
