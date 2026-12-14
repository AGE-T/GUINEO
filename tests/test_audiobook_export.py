"""Mix & Master T4 (MIX_AND_MASTER_DESIGN.md §6, §13.14): audiobook
export — names, settings, chapter list, the four profiles through
FFmpeg (chapters, tags, cover, ACX format and room tone), the post-encode
peak check, cancel / error cleanup, the dialog and the project save.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import audiobook_export as X  # noqa: E402
from engine import loudness as L  # noqa: E402
from engine import mastering as M  # noqa: E402

HAS_FFMPEG = bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))
SR = 24000


def _speech(seconds, seed=0, sr=SR):
    """Speech-like: noise bursts with short pauses, around −20 dBFS."""
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    x = rng.standard_normal(n) * 0.12
    env = np.zeros(n)
    t = 0
    while t < n:
        on = int(rng.uniform(0.8, 1.6) * sr)
        env[t:t + on] = 1.0
        t += on + int(0.35 * sr)
    k = np.hanning(int(0.02 * sr))
    env = np.convolve(env, k / k.sum(), mode="same")
    return (x * env).astype(np.float32)


def _ffprobe(path, *entries):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-of", "json"] + list(entries) + [path],
        capture_output=True, check=True)
    return json.loads(out.stdout.decode("utf-8"))


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ss_export_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def chapters(self, n=2, seconds=6.0):
        out = []
        for i in range(n):
            path = os.path.join(self.tmp, "ch{0}.wav".format(i))
            sf.write(path, _speech(seconds, seed=i), SR)
            scene = SimpleNamespace(id="s{0}".format(i),
                                    voice_profile_id="narr_aaaa1111",
                                    audio_assets=[], narration_blocks=[],
                                    music_track={})
            out.append(X.ExportChapter(scene, "Fejezet {0}".format(i + 1),
                                       path, seconds, {}))
        return out

    def opts(self, profile, preset="audiobook", **kw):
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            preset)
        base = dict(profile=profile, book_title="Próba könyv",
                    author="Szerző", narrator="Ferenc", year="2026",
                    chapter_pause_s=1.0, master=st)
        base.update(kw)
        return X.ExportOptions(**base)

    def export(self, chapters, opts, **kw):
        return X.export_audiobook(chapters, opts, self.tmp,
                                  loudness_cache=os.path.join(self.tmp,
                                                              "loud"), **kw)


class TestNamesAndSettings(_Tmp):

    def test_chapter_titles_and_folders(self):
        self.assertEqual(X.chapter_file_title(3, "Bevezető"), "03 – Bevezető")
        self.assertEqual(X.chapter_file_title(1, "07 – Már számozott"),
                         "07 – Már számozott")
        self.assertEqual(X.chapter_file_title(2, "  "), "02 – Chapter")
        f1 = X.export_folder(self.tmp, "Könyv: A/B", "m4b")
        self.assertTrue(f1.endswith("_m4b_v01"))
        self.assertNotIn(":", os.path.basename(f1))
        os.makedirs(f1)
        self.assertTrue(X.export_folder(self.tmp, "Könyv: A/B",
                                        "m4b").endswith("_v02"))

    def test_export_settings_defaults_and_tolerant_read(self):
        p = SimpleNamespace(name="Atomi", mix={})
        st = X.export_settings(p)
        self.assertEqual(st["profile"], X.PROFILE_M4B)
        self.assertEqual(st["book_title"], "Atomi")
        p.mix = {"export": {"profile": "nope", "bitrate_kbps": "abc",
                            "single_format": "flac", "author": "A",
                            "book_title": "Saját cím"}}
        st = X.export_settings(p)
        self.assertEqual((st["profile"], st["bitrate_kbps"],
                          st["single_format"], st["author"],
                          st["book_title"]),
                         (X.PROFILE_M4B, 96, "wav", "A", "Saját cím"))

    def test_chapters_from_layout_skips_chapters_without_audio(self):
        from engine.mix_timeline import STATUS_AUDIO, STATUS_NONE
        path = os.path.join(self.tmp, "a.wav")
        sf.write(path, _speech(1), SR)
        scenes = [SimpleNamespace(id="a"), SimpleNamespace(id="b"),
                  SimpleNamespace(id="c")]
        layout = SimpleNamespace(chapters=[
            SimpleNamespace(scene_id="a", name="01 – A", status=STATUS_AUDIO,
                            audio_path=path, duration_s=1.0, reason="",
                            entry={"silence_ms": 0}),
            SimpleNamespace(scene_id="b", name="02 – B", status=STATUS_NONE,
                            audio_path="", duration_s=5.0, reason="",
                            entry={}),
            SimpleNamespace(scene_id="c", name="03 – C", status=STATUS_AUDIO,
                            audio_path=os.path.join(self.tmp, "gone.wav"),
                            duration_s=2.0, reason="", entry={})])
        chapters, skipped = X.chapters_from_layout(layout, scenes)
        self.assertEqual([c.title for c in chapters], ["01 – A"])
        self.assertIs(chapters[0].scene, scenes[0])
        self.assertEqual([n for n, _r in skipped], ["02 – B", "03 – C"])

    def test_ffmetadata_escapes_and_chapter_marks(self):
        chs = self.chapters(3, seconds=2.0)
        marks = X._chapter_marks(chs, 48000, 1.0)
        self.assertEqual([m[1] for m in marks], [0, 3000, 6000])
        self.assertEqual(marks[-1][2], 8000)
        path = os.path.join(self.tmp, "meta.txt")
        X.write_ffmetadata(path, self.opts("m4b", book_title="A=B; #1"),
                           [("Egy\\kettő", 0, 1000)])
        text = open(path, encoding="utf-8").read()
        self.assertTrue(text.startswith(";FFMETADATA1"))
        self.assertIn("title=A\\=B\\; \\#1", text)
        self.assertIn("title=Egy\\\\kettő", text)
        self.assertIn("TIMEBASE=1/1000", text)

    def test_room_tone_level_and_determinism(self):
        t = X.room_tone(48000 * 3, seed=4)
        rms = 20 * np.log10(np.sqrt(np.mean(t.astype(np.float64) ** 2)))
        self.assertAlmostEqual(rms, X.ROOM_TONE_DB, delta=0.5)
        np.testing.assert_array_equal(t, X.room_tone(48000 * 3, seed=4))
        self.assertEqual(len(X.room_tone(0)), 0)

    def test_codec_margin_and_aac_coder(self):
        self.assertEqual(X.codec_margin(self.opts("single")), 0.0)
        self.assertGreater(X.codec_margin(
            self.opts("single", single_format="mp3")), 0.0)
        self.assertGreater(X.codec_margin(self.opts("m4b")), 0.0)
        # The default "twoloop" coder clicked on real material (§13.14).
        self.assertIn("fast", X.AAC_ARGS)


class TestSingleWav(_Tmp):

    def test_single_wav_without_ffmpeg(self):
        chs = self.chapters(2, seconds=5.0)
        with patch.object(X, "ffmpeg_available", return_value=False):
            res = self.export(chs, self.opts("single", preset="podcast"))
        self.assertEqual(len(res.files), 1)
        y, sr = sf.read(res.files[0])
        self.assertEqual(sr, X.EXPORT_SR)
        self.assertEqual(len(y), int(round((5.0 + 1.0 + 5.0) * sr)))
        rep = json.load(open(os.path.join(res.folder, "export_report.json"),
                             encoding="utf-8"))
        self.assertEqual(len(rep["chapters"]), 2)
        self.assertEqual(rep["resampler"], "linear (no FFmpeg)")
        self.assertEqual(rep["encoded"], [])                # lossless
        for c in rep["chapters"]:
            self.assertAlmostEqual(c["integrated_lufs"], -16.0, delta=0.6)
            self.assertLessEqual(c["true_peak_db"], -0.95)
        self.assertTrue(os.path.isfile(res.report_path))
        self.assertIn("Fejezet 1", open(res.report_path,
                                        encoding="utf-8").read())

    def test_cancel_and_error_leave_nothing(self):
        chs = self.chapters(2, seconds=3.0)
        folder = X.export_folder(self.tmp, "Próba könyv", "single")
        calls = []

        def cancel():
            calls.append(1)
            return len(calls) > 2

        with patch.object(X, "ffmpeg_available", return_value=False):
            with self.assertRaises(X.ExportCancelled):
                self.export(chs, self.opts("single"), cancel=cancel)
        self.assertFalse(os.path.exists(folder))
        bad = [X.ExportChapter(chs[0].scene, "x",
                               os.path.join(self.tmp, "missing.wav"),
                               3.0, {})]
        with patch.object(X, "ffmpeg_available", return_value=False):
            with self.assertRaises(Exception):
                self.export(bad, self.opts("single"))
        self.assertFalse(os.path.exists(folder))


@unittest.skipUnless(HAS_FFMPEG, "FFmpeg not on PATH")
class TestFfmpegProfiles(_Tmp):

    def cover(self):
        from PIL import Image
        path = os.path.join(self.tmp, "cover.png")
        Image.new("RGB", (300, 300), (30, 40, 90)).save(path)
        return path

    def test_m4b_has_chapters_tags_and_cover(self):
        chs = self.chapters(2, seconds=4.0)
        res = self.export(chs, self.opts("m4b", cover_path=self.cover()))
        self.assertEqual(len(res.files), 1)
        self.assertTrue(res.files[0].endswith(".m4b"))
        info = _ffprobe(res.files[0], "-show_chapters", "-show_streams",
                        "-show_format")
        self.assertEqual([c["tags"]["title"] for c in info["chapters"]],
                         ["01 – Fejezet 1", "02 – Fejezet 2"])
        self.assertAlmostEqual(float(info["chapters"][1]["start_time"]),
                               5.0, delta=0.05)
        tags = info["format"]["tags"]
        self.assertEqual(tags["title"], "Próba könyv")
        self.assertEqual(tags["artist"], "Szerző")
        self.assertEqual(tags["genre"], "Audiobook")
        kinds = [s["codec_name"] for s in info["streams"]]
        self.assertIn("aac", kinds)
        self.assertIn("mjpeg", kinds)
        self.assertEqual(len(res.encoded), 1)
        self.assertTrue(res.encoded[0]["ok"])
        self.assertLessEqual(res.encoded[0]["true_peak_db"], -3.0 + 0.05)
        self.assertFalse(os.path.exists(os.path.join(res.folder, ".work")))
        self.assertFalse(any(f.endswith(".ffmeta")
                             for f in os.listdir(res.folder)))

    def test_acx_format_room_tone_and_checks(self):
        chs = self.chapters(2, seconds=5.0)
        res = self.export(chs, self.opts("acx"))
        self.assertEqual([os.path.basename(f) for f in res.files],
                         ["01 – Fejezet 1.mp3", "02 – Fejezet 2.mp3"])
        info = _ffprobe(res.files[0], "-show_streams", "-show_format")
        st = info["streams"][0]
        self.assertEqual((st["codec_name"], st["sample_rate"]),
                         ("mp3", "44100"))
        self.assertAlmostEqual(int(info["format"]["bit_rate"]), 192000,
                               delta=2000)
        self.assertEqual(info["format"]["tags"]["track"], "1/2")
        self.assertAlmostEqual(float(info["format"]["duration"]),
                               5.0 + X.ACX_HEAD_S + X.ACX_TAIL_S, delta=0.1)
        dec = os.path.join(self.tmp, "dec.wav")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", res.files[0],
                        dec], check=True)
        y, sr = sf.read(dec)
        head = y[int(0.1 * sr):int(0.6 * sr)]
        floor = 20 * np.log10(np.sqrt(np.mean(head ** 2)) + 1e-12)
        self.assertLess(floor, -60.0)                   # ACX noise floor
        self.assertGreater(floor, -90.0)                # room tone, not ∅
        for c in res.chapters:
            names = [n for n, _ok, _d in c["checks"]]
            self.assertTrue(names)
        self.assertTrue(all(e["ok"] for e in res.encoded))

    def test_mp3_per_chapter_and_single_mp3(self):
        chs = self.chapters(2, seconds=3.0)
        res = self.export(chs, self.opts("mp3", preset="podcast",
                                         bitrate_kbps=128))
        info = _ffprobe(res.files[1], "-show_streams", "-show_format")
        self.assertEqual(info["streams"][0]["sample_rate"], "48000")
        self.assertEqual(info["format"]["tags"]["title"], "02 – Fejezet 2")
        res2 = self.export(chs, self.opts("single", single_format="mp3"))
        self.assertTrue(res2.files[0].endswith(".mp3"))
        self.assertAlmostEqual(
            float(_ffprobe(res2.files[0], "-show_format")["format"]
                  ["duration"]), 7.0, delta=0.15)

    def test_music_is_resampled_by_ffmpeg(self):
        chs = self.chapters(1, seconds=6.0)
        music = os.path.join(self.tmp, "music.wav")
        t = np.arange(44100 * 8) / 44100.0
        sf.write(music, (0.3 * np.sin(2 * np.pi * 220 * t)).astype(
            np.float32), 44100)
        from engine import music_mix as mm
        track = mm.default_track()
        clip = mm.new_clip(music, "m", 8.0)
        clip["start_s"], clip["length_s"] = 0.0, 6.0
        track["clips"] = [clip]
        chs[0].scene.music_track = track
        res = self.export(chs, self.opts("single", preset="podcast"))
        rep = json.load(open(os.path.join(res.folder, "export_report.json"),
                             encoding="utf-8"))
        self.assertIn("FFmpeg", rep["resampler"])
        y, sr = sf.read(res.files[0])
        self.assertEqual(len(y), 6 * sr)

    def test_decoded_peak(self):
        path = os.path.join(self.tmp, "p.wav")
        x = 0.5 * np.sin(2 * np.pi * 440 * np.arange(48000 * 3) / 48000)
        sf.write(path, x.astype(np.float32), 48000, subtype="FLOAT")
        self.assertAlmostEqual(X.decoded_peak(path, chunk_s=1.0),
                               L.to_db(0.5), delta=0.05)
        self.assertIsNone(X.decoded_peak(os.path.join(self.tmp, "no.m4a")))


class _Qt(_Tmp):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def pump_until(self, cond, seconds=30.0):
        from PySide6.QtWidgets import QApplication
        end = time.time() + seconds
        while time.time() < end and not cond():
            QApplication.processEvents()
            time.sleep(0.01)
        return cond()


class TestDialog(_Qt):

    def dialog(self, chapters, skipped=(), settings=None, ffmpeg=True,
               preset="audiobook"):
        from ui.panels import audiobook_export_dialog as D
        st = X.export_settings(SimpleNamespace(name="Próba", mix={}))
        st.update(settings or {})
        with patch.object(D, "ffmpeg_available", return_value=ffmpeg):
            return D.AudiobookExportDialog(
                chapters, list(skipped), st,
                self.opts("m4b", preset=preset).master,
                self.tmp, os.path.join(self.tmp, "loud"), 1.0)

    def test_fields_follow_the_profile(self):
        d = self.dialog(self.chapters(1, 2.0), skipped=[("02 – B", "x")])
        self.assertEqual(d.profile(), X.PROFILE_M4B)
        self.assertEqual(d._bitrate.currentData(), 96)
        self.assertFalse(d._format.isVisibleTo(d))
        d._radios[X.PROFILE_ACX].setChecked(True)
        self.assertFalse(d._bitrate.isVisibleTo(d))       # ACX: fixed 192
        d._radios[X.PROFILE_SINGLE].setChecked(True)
        self.assertTrue(d._format.isVisibleTo(d))
        self.assertIn("02 – B", d._skip_label.text())
        self.assertEqual(d.settings()["profile"], X.PROFILE_SINGLE)

    def test_without_ffmpeg_only_single_wav(self):
        d = self.dialog(self.chapters(1, 2.0), ffmpeg=False)
        self.assertEqual(d.profile(), X.PROFILE_SINGLE)
        self.assertFalse(d._radios[X.PROFILE_M4B].isEnabled())
        self.assertFalse(d._format.model().item(1).isEnabled())

    def test_no_chapters_disables_export(self):
        d = self.dialog([])
        self.assertFalse(d._export_btn.isEnabled())
        self.assertFalse(d.start_export())

    def test_export_runs_in_background_and_reports(self):
        d = self.dialog(self.chapters(2, 3.0),
                        settings={"profile": X.PROFILE_SINGLE},
                        preset="podcast")
        saved = []
        d.settings_changed.connect(saved.append)
        d._author.setText("Valaki")
        with patch.object(X, "ffmpeg_available", return_value=False):
            self.assertTrue(d.start_export())
            self.assertEqual(d._export_btn.text(), "Cancel")
            self.assertFalse(d._close_btn.isEnabled())
            self.assertTrue(self.pump_until(lambda: d.result is not None))
        self.assertEqual(saved[0]["author"], "Valaki")
        self.assertTrue(os.path.isfile(d.result.files[0]))
        self.assertIn("All checks passed", d._status.text())
        self.assertTrue(d._open_btn.isVisibleTo(d))
        self.assertEqual(d._export_btn.text(), "Export")

    def test_cancel_and_title_required(self):
        d = self.dialog(self.chapters(2, 3.0),
                        settings={"profile": X.PROFILE_SINGLE})
        d._title.setText("")
        self.assertFalse(d.start_export())
        self.assertIn("title", d._status.text())
        d._title.setText("Könyv")
        with patch.object(X, "ffmpeg_available", return_value=False):
            d.start_export()
            d.cancel_export()
            d.reject()                            # ignored while running
            self.assertTrue(self.pump_until(lambda: not d.running))
            self.pump_until(lambda: "Cancelled" in d._status.text(), 5)
        if d.result is None:
            self.assertIn("Cancelled", d._status.text())
            self.assertFalse(os.path.isdir(os.path.join(
                self.tmp, "outputs", "exports", "Könyv_single_v01")))


class TestWindowAndSave(_Qt):

    def test_window_export_button_and_project_save(self):
        from engine.engine import Engine
        from engine.models import Project, Scene
        from ui.main_window import MainWindow
        win = MainWindow(Engine(app_root=self.tmp))
        saved = []
        win._project_manager = type(
            "PM", (), {"save_project": lambda _s, p: saved.append(p),
                       "list_projects": lambda _s: []})()
        project = Project(name="Book")
        project.add_scene(Scene(name="01", sort_order=0, text="Szöveg."))
        win._load_native_project(project)
        saved.clear()
        win._on_open_mix_master()
        mix = win._mix_window
        self.assertEqual(mix._export_btn.text(), "Export…")
        dlg = mix.open_export_dialog(show=False)
        self.assertEqual(dlg._chapters, [])              # nothing generated
        self.assertEqual(len(dlg._skipped), 1)
        self.assertEqual(dlg._title.text(), "Book")
        dlg.settings_changed.emit({"profile": "acx", "author": "A"})
        self.assertEqual(project.mix["export"]["author"], "A")
        self.assertEqual(saved, [project])
        back = Project.from_dict(project.to_dict())
        self.assertEqual(back.mix["export"]["profile"], "acx")
        self.assertEqual(X.export_settings(back)["profile"], "acx")
        dlg.close()
        mix.close()
        win._is_dirty = lambda *a, **k: False
        win.hide()


if __name__ == "__main__":
    unittest.main()
