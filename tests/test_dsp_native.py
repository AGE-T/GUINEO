"""guineo_dsp.dll gives the same audio and the same meters as the NumPy code
it replaces, which stays the reference."""

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "tools", "dsp"))

import build as dsp_build                                     # noqa: E402
from engine import dsp_native, loudness as L, mastering as M  # noqa: E402
from engine import music_mix as X                             # noqa: E402
from engine.chapter_stream import render_master_to_file       # noqa: E402
from engine.eq import apply_eq, tone_eq                       # noqa: E402


def signal(seconds, sr, channels=1, gain=1.0, seed=1):
    """Speech-like: level changes, pauses, hiss, sharp peaks."""
    r = np.random.default_rng(seed)
    n = int(seconds * sr)
    t = np.arange(n) / sr
    env = np.clip(1.6 * np.sin(2 * np.pi * 0.35 * t), 0, 1)
    cols = []
    for c in range(channels):
        x = env * (0.4 * np.sin(2 * np.pi * (140 + 60 * c) * t)
                   + 0.2 * np.sin(2 * np.pi * 0.23 * sr * t + c)
                   + 0.15 * r.standard_normal(n))
        x[r.integers(0, n, 40)] *= 3.0
        cols.append(x + 1e-4 * r.standard_normal(n))
    y = (gain * np.stack(cols, 1)).astype(np.float32)
    return y[:, 0] if channels == 1 else y


def numpy_only():
    return mock.patch.object(dsp_native, "lib", None)


def both(function):
    """(native result, NumPy result)."""
    native = function()
    with numpy_only():
        return native, function()


@unittest.skipIf(dsp_native.lib is None, "guineo_dsp.dll not loaded")
class TestSameAsNumpy(unittest.TestCase):
    CASES = [(sr, ch) for sr in (22050, 24000, 44100, 48000)
             for ch in (1, 2)]

    def near(self, pair, limit_db=-110.0):
        a, b = (np.asarray(v, dtype=np.float64) for v in pair)
        self.assertEqual(a.shape, b.shape)
        worst = float(np.max(np.abs(a - b))) if a.size else 0.0
        self.assertLess(20 * np.log10(max(worst, 1e-15)), limit_db)

    def meters(self, pair, tolerance=0.001):
        native, reference = pair
        self.assertEqual(set(native), set(reference))
        for key, value in reference.items():
            if np.isfinite(value):
                self.assertAlmostEqual(native[key], value, delta=tolerance,
                                       msg=key)
            else:
                self.assertEqual(native[key], value, key)

    def test_meters(self):
        for sr, ch in self.CASES:
            for x in (signal(7, sr, ch), signal(0.2, sr, ch),
                      signal(7, sr, ch) * 0, signal(7, sr, ch, 0.001)):
                with self.subTest(sr=sr, ch=ch, n=len(x)):
                    self.meters(both(lambda: L.measure(x, sr)))

    def test_streaming_meter_in_uneven_chunks(self):
        for sr, ch in self.CASES:
            x = signal(9, sr, ch)
            cuts = [0, 10, 11, 5000, 5000, 70001, 70100, len(x)]

            def run():
                m = L.StreamMeter(sr)
                for a, b in zip(cuts, cuts[1:]):
                    m.add(x[a:b])
                return m.result()
            with self.subTest(sr=sr, ch=ch):
                self.meters(both(run))

    def test_limiter(self):
        for sr, ch in self.CASES:
            for gain in (0.2, 1.0, 4.0):
                x = signal(4, sr, ch, gain)
                (a, ga), (b, gb) = both(
                    lambda: L.true_peak_limit(x, sr, -1.0))
                with self.subTest(sr=sr, ch=ch, gain=gain):
                    self.near((a, b))
                    self.assertAlmostEqual(ga, gb, delta=0.001)
                    self.assertEqual(a.dtype, np.float32)
                    self.assertLessEqual(L.true_peak_db(a), -0.9)

    def test_safety_limiter(self):
        for ch in (1, 2):
            for gain in (0.2, 1.0, 4.0):
                x = signal(3, 48000, ch, gain)
                (a, acted), (b, reference) = both(
                    lambda: X.safety_limit(x, 48000))
                self.assertEqual(acted, reference)
                self.near((a, b))

    def test_plain_c_equals_avx2(self):
        x = signal(3, 48000, 2, 2.0)
        fast = L.true_peak_db(x), L.true_peak_limit(x, 48000)[0]
        with mock.patch.object(dsp_native, "simd", 0):
            plain = L.true_peak_db(x), L.true_peak_limit(x, 48000)[0]
        self.assertAlmostEqual(fast[0], plain[0], places=9)
        self.near((fast[1], plain[1]), -130)

    def test_eq_whole_and_in_chunks(self):
        for sr, ch in self.CASES:
            x = signal(4, sr, ch)
            for tone in ("warm", "broadcast", "none"):
                eq = tone_eq(tone)
                with self.subTest(sr=sr, ch=ch, tone=tone):
                    self.near(both(lambda: apply_eq(x, sr, eq)))
                    k = 2 * sr
                    tail = apply_eq(x[k:], sr, eq, context=x[k - sr:k])
                    self.near((tail, apply_eq(x, sr, eq)[k:]), -100)

    def test_resampling_is_identical(self):
        for ch in (1, 2):
            x = signal(1, 24000, ch)
            for data in (x, x.astype(np.float64)):
                for out in (48000, 44100, 22050):
                    a, b = both(lambda: X._resample(data, 24000, out))
                    np.testing.assert_array_equal(a, b)

    def test_ducking_is_identical(self):
        x = signal(20, 24000)
        a, b = both(lambda: X.frame_amplitude(x, 24000))
        np.testing.assert_array_equal(a, b)
        active = X.speech_activity(a)
        for depth in (-12.0, 0.0, 6.0):
            np.testing.assert_array_equal(
                *both(lambda: X.duck_gain_db(active, depth)))

    def test_chapter_with_music_and_master(self):
        with tempfile.TemporaryDirectory() as d:
            speech, music = os.path.join(d, "s.wav"), os.path.join(d, "m.wav")
            sf.write(speech, signal(12, 24000), 24000)
            sf.write(music, signal(5, 44100, 2, 0.5, seed=3), 44100)
            track = {"gain_db": -10.0, "duck": {}, "clips": [
                {"path": music, "start_s": 1.3, "length_s": 9.0,
                 "source_s": 5.0, "in_s": 0.4, "loop": True,
                 "fade_in_s": 1.0, "fade_out_s": 2.0, "gain_db": -2.0},
                {"path": music, "start_s": 8.0, "length_s": 3.0,
                 "source_s": 5.0, "in_s": 0.0}]}
            master = dict(M.DEFAULT_MASTER, preset="podcast", target=-7.0,
                          ceiling_db=-1.0, eq=tone_eq("clear"))
            for ch in (1, 2):
                def whole():
                    y, rep = X.render_chapter(
                        speech, 12.0, track, d, 0.7, 11.0, out_sr=48000,
                        channels=ch, limit=False)
                    self.assertEqual(rep["clips"], 2)
                    return y, M.master_finish(y, 48000, master)

                def chunked():
                    out = os.path.join(d, "o.wav")
                    rep = render_master_to_file(
                        speech, 12.0, track, d, out, 48000, master,
                        channels=ch, subtype="FLOAT", chunk_s=3.0)[1]
                    return sf.read(out)[0], rep
                (mix, (y, rep)), (mix2, (y2, rep2)) = both(whole)
                with self.subTest(channels=ch):
                    self.assertGreater(rep["limiter_db"], 0.5)
                    self.near((mix, mix2))
                    self.near((y, y2), -100)
                    self.meters((rep["after"], rep2["after"]), 0.005)
                    (z, r), (z2, r2) = both(chunked)
                    self.near((z, z2), -100)
                    self.meters((r["after"], r2["after"]), 0.005)

    def test_from_several_threads(self):
        x = signal(4, 48000, 2, 2.0)
        expected, out = L.true_peak_limit(x, 48000)[0], [None] * 6

        def run(i):
            out[i] = L.true_peak_limit(x, 48000)[0]
        threads = [threading.Thread(target=run, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for y in out:
            np.testing.assert_array_equal(y, expected)

    def test_strided_and_empty_input(self):
        x = signal(2, 48000, 2)
        self.assertAlmostEqual(L.true_peak_db(x[:, 1]),
                               L.true_peak_db(x[:, 1].copy()), places=12)
        self.assertEqual(L.true_peak_db(np.zeros(0)), L.NEG_INF)
        self.assertEqual(len(L.true_peak_limit(np.zeros(0), 48000)[0]), 0)
        self.assertEqual(len(apply_eq(np.zeros(0, np.float32), 48000,
                                      tone_eq("warm"))), 0)


class TestLibrary(unittest.TestCase):
    def test_built_from_the_current_source(self):
        with open(dsp_native.PATH, "rb") as f:
            self.assertIn(dsp_build.source_hash().encode(), f.read(),
                          "run tools/dsp/build.py")

    def test_can_be_switched_off(self):
        out = subprocess.run(
            [sys.executable, "-c", "from engine import dsp_native, loudness; "
             "import numpy as np; print(dsp_native.lib, "
             "loudness.true_peak_db(np.ones(9)))"],
            cwd=_ROOT, env=dict(os.environ, GUINEO_DSP="numpy"),
            capture_output=True, text=True, check=True).stdout
        self.assertIn("None ", out)


if __name__ == "__main__":
    unittest.main()
