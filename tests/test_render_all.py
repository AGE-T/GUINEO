"""Render all (2026-12-22, MIX_AND_MASTER_DESIGN.md 13.20): finished
chapters kept on disk and reused by the export and the Mixed playback;
after an edit only the chapters it touches are rendered."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import audiobook_export as X  # noqa: E402
from engine import chapter_renders as R  # noqa: E402
from engine import mastering as M  # noqa: E402
from engine import mix_timeline as mt  # noqa: E402
from engine import music_mix as mm  # noqa: E402
from engine.mix_window_preview import SR as PSR, WindowSource  # noqa: E402
from tests.test_music_mix import SR, _Qt, _Tmp, _tone  # noqa: E402


def _speech(path, seconds, seed=0, level=0.2):
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * SR)) / SR
    env = (np.sin(2 * np.pi * 0.5 * t) > -0.3).astype(np.float32)
    x = level * np.sin(2 * np.pi * (200 + 30 * seed) * t) * env
    x += 0.001 * rng.standard_normal(len(t))
    sf.write(path, x.astype(np.float32), SR, subtype="FLOAT")
    return path


class _Book(_Tmp):
    def setUp(self):
        super().setUp()
        self.chapters = []
        for i in range(3):
            path = _speech(os.path.join(self.tmp, "c%d.wav" % i), 5.0, i)
            scene = SimpleNamespace(
                id="s-%d" % i, voice_profile_id="narr_aaaa1111",
                audio_assets=[], narration_blocks=[], music_track={})
            self.chapters.append(X.ExportChapter(
                scene, "Chapter %d" % (i + 1), path, 5.0, {}))
        self.store = R.RenderStore(os.path.join(self.tmp, "renders"))
        self.loud = os.path.join(self.tmp, "loud")

    def opts(self, **kw):
        st = M.apply_preset(M.master_settings(SimpleNamespace(mix={})),
                            "audiobook")
        kw.setdefault("profile", X.PROFILE_SINGLE)
        return X.ExportOptions(book_title="Book", master=st, **kw)

    def render(self, opts=None, **kw):
        return R.render_all(self.chapters, opts or self.opts(), self.tmp,
                            self.store, self.loud, **kw)

    def status(self, opts=None):
        res = R.rendered_scenes(self.chapters, opts or self.opts(), self.tmp,
                                self.store, self.loud)
        return [res["s-%d" % i] for i in range(3)]

    def add_music(self, i):
        tr = mm.default_track()
        tr["clips"] = [mm.new_clip(_tone(os.path.join(
            self.tmp, "m%d.wav" % i), 2.0), "m", 2.0, 1.0)]
        self.chapters[i].scene.music_track = tr


class TestStore(_Book):

    def test_second_run_renders_nothing(self):
        self.assertEqual(self.status(), [False] * 3)
        steps = []
        self.assertEqual(self.render(progress=lambda d, n, s: steps.append(
            (d, n))), {"rendered": 3, "kept": 0})
        self.assertEqual(steps, [(0, 3), (1, 3), (2, 3), (3, 3)])
        self.assertEqual(self.status(), [True] * 3)
        self.assertEqual(self.render(), {"rendered": 0, "kept": 3})
        self.assertFalse(os.path.exists(os.path.join(self.store.dir,
                                                     ".work")))

    def test_only_the_edited_chapter_again(self):
        self.render()
        self.add_music(1)
        self.assertEqual(self.status(), [True, False, True])
        self.assertEqual(self.render(), {"rendered": 1, "kept": 2})
        self.assertEqual(self.status(), [True] * 3)
        flacs = [f for f in os.listdir(self.store.dir) if
                 f.endswith(".flac")]
        self.assertEqual(len(flacs), 3)          # the old one is gone

    def test_new_speech_and_replaced_music_and_master(self):
        self.add_music(2)
        self.render()
        _speech(self.chapters[0].speech_path, 5.0, 0, level=0.19)
        self.assertFalse(self.status()[0])
        _tone(os.path.join(self.tmp, "m2.wav"), 2.5)       # same path
        self.assertFalse(self.status()[2])
        self.render()
        o = self.opts()
        o.master["ceiling_db"] -= 1.0
        self.assertEqual(self.status(o), [False] * 3)
        self.assertEqual(self.status(), [True] * 3)

    def test_gain_tolerance(self):
        y = np.zeros(1000, np.float32)
        self.store.save("s-0", "k" * 20, [(0.0, 5.0, 1.0)], y, SR, {})
        near, far = [(0.0, 5.0, 1.09)], [(0.0, 5.0, 1.12)]
        self.assertIsNotNone(self.store.find("s-0", "k" * 20, near))
        self.assertIsNone(self.store.find("s-0", "k" * 20, far))
        self.assertIsNone(self.store.find("s-0", "j" * 20, near))
        self.assertIsNone(self.store.find("s", "k" * 20, near))

    def test_broken_files_are_not_used(self):
        self.render()
        flac = next(f for f in os.listdir(self.store.dir)
                    if f.startswith("s-1_") and f.endswith(".flac"))
        with open(os.path.join(self.store.dir, flac), "ab") as f:
            f.write(b"x")
        self.assertEqual(self.status(), [True, False, True])
        open(os.path.join(self.store.dir, "s-2_x_y.flac.part"), "w").close()
        self.chapters = self.chapters[:2]
        self.render()
        left = os.listdir(self.store.dir)
        self.assertFalse([f for f in left if f.startswith("s-2")], left)

    def test_cancel_keeps_finished_chapters(self):
        done = []
        with patch.object(X, "EXPORT_WORKERS", 1):
            with self.assertRaises(X.ExportCancelled):
                self.render(progress=lambda d, n, s: done.append(d),
                            cancel=lambda: bool(done and done[-1] >= 1))
        ready = sum(self.status())
        self.assertIn(ready, (1, 2))
        self.assertEqual(self.render()["kept"], ready)

    def test_cancel_inside_a_long_chapter(self):
        calls = []

        def stop():
            calls.append(1)
            return len(calls) > 1
        with patch("engine.chapter_stream.LONG_CHAPTER_S", 1.0), \
                patch("engine.chapter_stream.CHUNK_S", 1.0):
            with self.assertRaises(X.ExportCancelled):
                X.render_final(self.chapters[0], self.tmp, SR,
                               self.opts().master, cancel=stop)

    def test_no_space(self):
        with patch.object(R.shutil, "disk_usage",
                          return_value=SimpleNamespace(free=1000)):
            with self.assertRaises(X.ExportError):
                self.render()


class TestReuse(_Book):

    def _export(self, name, opts, store=None):
        return X.export_audiobook(self.chapters, opts, self.tmp, self.loud,
                                  folder=os.path.join(self.tmp, name),
                                  store=store)

    def test_export_reads_the_store_and_sounds_the_same(self):
        self.add_music(0)
        plain = self._export("a", self.opts())
        self.render()
        with patch.object(X, "_render_chain",
                          side_effect=AssertionError("rendered")):
            fast = self._export("b", self.opts(), self.store)
        a, _ = sf.read(plain.files[0], dtype="int16")
        b, _ = sf.read(fast.files[0], dtype="int16")
        self.assertEqual(a.shape, b.shape)
        self.assertLessEqual(int(np.abs(a.astype(int) - b).max()), 1)
        self.assertEqual(plain.failed_checks, fast.failed_checks)
        self.assertEqual([c["title"] for c in plain.chapters],
                         [c["title"] for c in fast.chapters])

    def test_export_renders_only_what_changed(self):
        self.render()
        self.add_music(1)
        real, seen = X._render_chain, []

        def spy(ch, *a, **k):
            seen.append(ch.scene.id)
            return real(ch, *a, **k)
        with patch.object(X, "_render_chain", spy):
            self._export("c", self.opts(), self.store)
        self.assertEqual(seen, ["s-1"])

    @unittest.skipUnless(X.ffmpeg_available(), "needs FFmpeg")
    def test_acx_room_tone_on_top_of_the_store(self):
        o = self.opts(profile=X.PROFILE_ACX)
        self.render(o)
        plain = self._export("d", o)
        with patch.object(X, "_render_chain",
                          side_effect=AssertionError("rendered")):
            fast = self._export("e", o, self.store)
        for p, q in zip(plain.files, fast.files):
            a, _ = sf.read(p)
            b, _ = sf.read(q)
            self.assertEqual(len(a), len(b))
            self.assertLess(float(np.abs(a - b).max()), 2e-3)

    def test_playback_window_from_the_file(self):
        y = (0.1 * np.sin(np.arange(PSR * 5) / 20)).astype(np.float32)
        path = self.store.save("s-0", "k" * 20, [], y, PSR, {})
        src = WindowSource(self.chapters[0].speech_path, 5.0, None, self.tmp,
                           self.opts().master, rendered_fn=lambda _s: path)
        with patch("engine.music_mix.render_chapter",
                   side_effect=AssertionError("rendered")):
            got = src.render(1.0, 2.0)
        np.testing.assert_allclose(got, y[PSR:3 * PSR], atol=1e-6)
        # A file that cannot be read: rendered live.
        src = WindowSource(self.chapters[0].speech_path, 5.0, None, self.tmp,
                           self.opts().master,
                           rendered_fn=lambda _s: path + ".missing")
        self.assertEqual(len(src.render(1.0, 2.0)), 2 * PSR)
        self.assertIsNone(src.rendered_path)


class TestWindow(_Qt):

    def setUp(self):
        super().setUp()
        from ui.panels import mix_master_window as mw
        self.mw = mw
        speech = _speech(os.path.join(self.tmp, "sp.wav"), 5.0)
        entry = {"duration": 5.0, "sources": []}
        self.scenes = [SimpleNamespace(
            id="s%d" % i, name="0%d" % i, text="x",
            voice_profile_id="narr_aaaaaa11", audio_assets=[],
            narration_blocks=[], combined_outputs=[], selected_output=None,
            music_track={}) for i in (1, 2)]

        def fake(scene, app_root=""):
            return {"path": speech, "label": "Combined v01", "entry": entry}
        for p in (patch("engine.audio_provenance.resolve_scene_output", fake),
                  patch.object(mt, "project_peaks_dir",
                               return_value=os.path.join(self.tmp, "pk")),
                  patch.object(mw.QMessageBox, "warning"),
                  patch.object(mw.QMessageBox, "information")):
            p.start()
            self.addCleanup(p.stop)
        self.win = mw.MixMasterWindow(
            SimpleNamespace(id="p1", name="Book", mix={}), self.tmp,
            scenes_provider=lambda: self.scenes)
        self.addCleanup(self.win.close)

    def label(self):
        return self.win._render_label.text()

    def test_button_renders_and_counts(self):
        self.win._render_btn.click()
        self.assertTrue(self.win.rendering_all)
        self.assertEqual(self.win._render_btn.text(), "Stop render")
        self.assertIsNone(self.win.open_export_dialog(show=False))
        self.assertTrue(self.pump_until(
            lambda: self.label() == "All 2 chapters rendered"))
        self.assertEqual(self.win._render_btn.text(), "Render all")
        # An edit makes one chapter outdated.
        self.win.timeline.select(0)
        self.assertTrue(self.win.add_music_files(
            [_tone(os.path.join(self.tmp, "m.wav"), 2.0)]))
        self.assertTrue(self.pump_until(
            lambda: self.label() == "1 of 2 chapters rendered"))
        src = self.win._window_source(self.win.timeline.timeline.chapters[1])
        src.prepare()
        self.assertTrue(src.rendered_path)
        src = self.win._window_source(self.win.timeline.timeline.chapters[0])
        src.prepare()
        self.assertIsNone(src.rendered_path)
        dlg = self.win.open_export_dialog(show=False)
        self.assertIsNotNone(dlg._render_store)
        dlg.close()

    def test_stop_and_project_switch(self):
        import threading
        gate = threading.Event()

        def slow(*a, **_k):
            cancel = a[6]
            while not cancel():
                gate.wait(0.01)
            raise X.ExportCancelled()
        with patch("engine.chapter_renders.render_all", slow):
            self.win.render_all()
            self.win._render_btn.click()
            self.assertTrue(self.pump_until(
                lambda: not self.win.rendering_all))
            self.assertEqual(self.win._render_btn.text(), "Render all")
            self.win.render_all()
            stop = self.win._render_stop
            self.win.set_project(SimpleNamespace(id="p2", name="B", mix={}))
            self.assertTrue(stop.is_set())
            self.assertFalse(self.win.rendering_all)
        self.mw.QMessageBox.warning.assert_not_called()


if __name__ == "__main__":
    unittest.main()
