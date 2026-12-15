"""Stereo music (MIX_AND_MASTER_DESIGN.md §15): the meters, the linked
limiter and the EQ take (n, 2) input with the mono path unchanged; the
chapter mix puts the voice in the centre and keeps the music's stereo;
Auto / Mono / Stereo resolve from the music files; the export and the
"Master…" rebuild write stereo files; the preview cache key of a mono
preview is unchanged.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import audiobook_export as X  # noqa: E402
from engine import eq as E  # noqa: E402
from engine import loudness as L  # noqa: E402
from engine import mastering as M  # noqa: E402
from engine import music_mix as mm  # noqa: E402

SR = 48000
HAS_FFMPEG = bool(shutil.which("ffmpeg"))


def _noise(seconds, seed=0, level=0.1, sr=SR):
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(int(seconds * sr)) * level).astype(
        np.float32)


class TestMeters(unittest.TestCase):
    def test_dual_mono_reads_like_bs1770(self):
        x = _noise(12)
        m1, m2 = L.measure(x, SR), L.measure(np.stack([x, x], 1), SR)
        # Two identical channels: +3.01 LU integrated (energies add);
        # the per-sample meters (RMS, floor, peaks) read the same.
        self.assertAlmostEqual(m2["integrated"] - m1["integrated"], 3.01,
                               delta=0.01)
        for k in ("rms", "noise_floor", "true_peak", "sample_peak"):
            self.assertAlmostEqual(m2[k], m1[k], places=6)

    def test_stream_meter_matches_measure_in_stereo(self):
        x = np.stack([_noise(10, 1), _noise(10, 2, 0.05)], 1)
        ref = L.measure(x, SR)
        st = L.StreamMeter(SR)
        for i in range(0, len(x), 70001):
            st.add(x[i:i + 70001])
        got = st.result()
        for k in ref:
            self.assertAlmostEqual(got[k], ref[k], places=4, msg=k)

    def test_stream_meter_mono_unchanged(self):
        x = _noise(8, 3)
        st = L.StreamMeter(SR)
        st.add(x[:100000])
        st.add(x[100000:])
        ref = L.measure(x, SR)
        for k, v in st.result().items():
            self.assertAlmostEqual(v, ref[k], places=6, msg=k)

    def test_true_peak_is_the_louder_channel(self):
        a, b = _noise(2, 4, 0.05), _noise(2, 5, 0.3)
        self.assertAlmostEqual(L.true_peak_db(np.stack([a, b], 1)),
                               L.true_peak_db(b), places=9)


class TestLimiterAndEq(unittest.TestCase):
    def test_linked_limiter_keeps_the_image(self):
        x = _noise(3, 6, 0.4)
        st = np.stack([x, x * 0.25], 1)
        y, gr = L.true_peak_limit(st, SR, -1.0)
        self.assertGreater(gr, 3.0)
        self.assertLessEqual(L.true_peak_db(y), -0.95)
        # The same gain on both sides: the ratio stays 4:1.
        big = np.abs(y[:, 0]) > 1e-3
        np.testing.assert_allclose(y[big, 1] / y[big, 0], 0.25, atol=2e-3)

    def test_limiter_mono_bit_identical(self):
        x = _noise(3, 7, 0.4)
        y1, g1 = L.true_peak_limit(x, SR, -1.0)
        y2, g2 = L.true_peak_limit(np.stack([x, x], 1), SR, -1.0)
        np.testing.assert_array_equal(y2[:, 0], y1)
        self.assertEqual(g1, g2)

    def test_eq_per_channel(self):
        eq = E.tone_eq("warm") if hasattr(E, "tone_eq") else None
        if eq is None:
            self.skipTest("no tone presets")
        a, b = _noise(1, 8), _noise(1, 9)
        y = E.apply_eq(np.stack([a, b], 1), SR, eq)
        np.testing.assert_allclose(y[:, 0], E.apply_eq(a, SR, eq), atol=1e-6)
        np.testing.assert_allclose(y[:, 1], E.apply_eq(b, SR, eq), atol=1e-6)

    def test_master_finish_stereo(self):
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "audiobook")
        x = np.stack([_noise(8, 10, 0.08), _noise(8, 11, 0.08)], 1)
        y, rep = M.master_finish(x, SR, st)
        self.assertEqual(y.shape, x.shape)
        self.assertLessEqual(rep["after"]["true_peak"],
                             float(st["ceiling_db"]) + 0.05)


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_stereo_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def music(self, name, stereo=True, seconds=8.0, sr=SR):
        t = np.arange(int(seconds * sr)) / sr
        left = 0.3 * np.sin(2 * np.pi * 220 * t)
        data = np.stack([left, 0.1 * np.sin(2 * np.pi * 330 * t)], 1) \
            if stereo else left
        path = os.path.join(self.tmp, name)
        sf.write(path, data.astype(np.float32), sr)
        return path

    def track(self, path, length=6.0):
        track = mm.default_track()
        clip = mm.new_clip(path, "m", 8.0)
        clip["start_s"], clip["length_s"] = 0.0, length
        track["clips"] = [clip]
        return track

    def speech(self, seconds=6.0):
        path = os.path.join(self.tmp, "speech.wav")
        sf.write(path, _noise(seconds, 12, 0.1), SR)
        return path


class TestChapterMix(_Tmp):
    def test_resolve_channels(self):
        st = self.track(self.music("st.wav", True))
        mo = self.track(self.music("mo.wav", False))
        r = lambda m, ts: mm.resolve_channels(m, ts, self.tmp)  # noqa: E731
        self.assertEqual(r("auto", [st]), 2)
        self.assertEqual(r("auto", [mo, None]), 1)
        self.assertEqual(r("auto", [None]), 1)
        self.assertEqual(r("mono", [st]), 1)
        self.assertEqual(r("stereo", [mo]), 2)

    def test_voice_centred_music_stereo(self):
        speech = self.speech()
        track = self.track(self.music("st.wav", True))
        mono, _ = mm.render_chapter(speech, 6.0, track, self.tmp, 0.0, 6.0,
                                    out_sr=SR, limit=False)
        st, _ = mm.render_chapter(speech, 6.0, track, self.tmp, 0.0, 6.0,
                                  out_sr=SR, limit=False, channels=2)
        self.assertEqual(st.shape, (len(mono), 2))
        sp, _ = mm.render_chapter(speech, 6.0, None, self.tmp, 0.0, 6.0,
                                  out_sr=SR, limit=False, channels=2)
        # No music: the voice is the same on both sides (centred).
        np.testing.assert_array_equal(sp[:, 0], sp[:, 1])
        # With stereo music the sides differ, and their average is the
        # mono mix (the mono path averages the music's channels).
        self.assertGreater(float(np.max(np.abs(st[:, 0] - st[:, 1]))), 0.01)
        np.testing.assert_allclose(st.mean(axis=1), mono, atol=1e-5)

    def test_mono_music_in_stereo_goes_to_both_sides(self):
        st, _ = mm.render_chapter(self.speech(), 6.0,
                                  self.track(self.music("mo.wav", False)),
                                  self.tmp, 0.0, 6.0, out_sr=SR,
                                  limit=False, channels=2)
        np.testing.assert_array_equal(st[:, 0], st[:, 1])

    def test_safety_limit_linked(self):
        x = np.stack([_noise(1, 13, 0.6), _noise(1, 13, 0.6) * 0.5], 1)
        y, hit = mm.safety_limit(x, SR)
        self.assertTrue(hit)
        big = np.abs(y[:, 0]) > 1e-3
        np.testing.assert_allclose(y[big, 1] / y[big, 0], 0.5, atol=2e-3)

    def test_preview_key_mono_unchanged_and_stereo_cached_apart(self):
        speech = self.speech()
        track = self.track(self.music("st.wav", True))
        cache = os.path.join(self.tmp, "cache")
        p1, _ = mm.render_preview_file(speech, 6.0, track, self.tmp, cache)
        p2, _ = mm.render_preview_file(speech, 6.0, track, self.tmp, cache,
                                       channels=2)
        key = mm.preview_key(speech, 6.0, track, [[], None])
        self.assertEqual(os.path.splitext(os.path.basename(p1))[0], key)
        self.assertNotEqual(p1, p2)
        self.assertEqual(sf.info(p1).channels, 1)
        self.assertEqual(sf.info(p2).channels, 2)


class TestExport(_Tmp):
    def chapter(self, music_stereo=True):
        scene = SimpleNamespace(id="s0", voice_profile_id="narr_aaaa1111",
                                audio_assets=[], narration_blocks=[],
                                music_track=self.track(
                                    self.music("m.wav", music_stereo)))
        return X.ExportChapter(scene, "Fejezet 1", self.speech(), 6.0, {})

    def opts(self, profile="single", **kw):
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "audiobook")
        base = dict(profile=profile, book_title="Sztereó",
                    chapter_pause_s=1.0, master=st)
        base.update(kw)
        return X.ExportOptions(**base)

    def export(self, chapters, opts):
        return X.export_audiobook(chapters, opts, self.tmp,
                                  loudness_cache=os.path.join(self.tmp,
                                                              "loud"))

    def test_settings_channels(self):
        p = SimpleNamespace(mix={"export": {"channels": "stereo"}}, name="x")
        self.assertEqual(X.export_settings(p)["channels"], "stereo")
        p = SimpleNamespace(mix={"export": {"channels": "5.1"}}, name="x")
        self.assertEqual(X.export_settings(p)["channels"], "auto")

    def test_single_wav_auto_stereo_without_ffmpeg(self):
        with patch.object(X, "ffmpeg_available", return_value=False):
            res = self.export([self.chapter(True)], self.opts())
        info = sf.info(res.files[0])
        self.assertEqual(info.channels, 2)
        rep = json.load(open(os.path.join(res.folder, "export_report.json"),
                             encoding="utf-8"))
        self.assertEqual(rep["channels"], "stereo")
        c = rep["chapters"][0]
        # The Audiobook preset levels by RMS (-20 dB): a stereo file reads
        # the same RMS as the mono one (and +3 LU, the BS.1770 sum).
        self.assertAlmostEqual(c["rms_db"], -20.0, delta=0.3)
        self.assertLessEqual(c["true_peak_db"], -0.95)

    def test_auto_mono_music_stays_mono_and_mono_forced(self):
        with patch.object(X, "ffmpeg_available", return_value=False):
            a = self.export([self.chapter(False)], self.opts())
            b = self.export([self.chapter(True)],
                            self.opts(channels="mono"))
        self.assertEqual(sf.info(a.files[0]).channels, 1)
        self.assertEqual(sf.info(b.files[0]).channels, 1)

    @unittest.skipUnless(HAS_FFMPEG, "needs FFmpeg")
    def test_mp3_and_m4b_stereo_with_ffmpeg(self):
        import subprocess
        for prof in ("mp3", "m4b"):
            res = self.export([self.chapter(True)], self.opts(prof))
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=channels", "-of", "csv=p=0",
                 res.files[0]], capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), "2", prof)
            self.assertTrue(all(e["ok"] for e in res.encoded), prof)

    def test_master_rebuild_stereo(self):
        from engine import master_file as MF
        ch = self.chapter(True)
        plan = MF.MasterPlan(method=MF.METHOD_REBUILD,
                             source_path=ch.speech_path, chapters=[ch],
                             label="b", silence_s=0.5)
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "audiobook")
        out = os.path.join(self.tmp, "mastered.wav")
        with patch.object(X, "ffmpeg_available", return_value=False):
            res = MF.master_existing(plan, st, self.tmp, out_path=out)
        self.assertEqual(sf.info(res.path).channels, 2)

    def test_master_whole_keeps_stereo_source(self):
        from engine import master_file as MF
        src = os.path.join(self.tmp, "book.wav")
        sf.write(src, np.stack([_noise(6, 20, 0.05), _noise(6, 21, 0.02)],
                               1), SR)
        plan = MF.MasterPlan(method=MF.METHOD_WHOLE, source_path=src,
                             label="b", silence_s=0.0)
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "audiobook")
        res = MF.master_existing(plan, st, self.tmp,
                                 out_path=os.path.join(self.tmp, "o.wav"))
        y, _ = sf.read(res.path)
        self.assertEqual(y.shape[1], 2)
        # The sides keep their balance (linked gain, no downmix).
        self.assertGreater(L.rms_db(y[:, 0]) - L.rms_db(y[:, 1]), 6.0)


if __name__ == "__main__":
    unittest.main()
