"""
GUINEO P3.48 — Workflow round 2
================================

#8  Playback output device: listing (one clean entry per device), choice
    stored by name + host API, persistence, next-playback semantics,
    missing-device fallback with a user notice, open-failure fallback.
Audit fixes in the Settings dialog: Save keeps seed / Allow SFX / output
format; the never-read Output Directory field is read-only and points
at the real outputs folder; Reset clears the device choice.

No real audio hardware is touched: sounddevice is replaced by a fake.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])

from engine.audio_manager import AudioManager  # noqa: E402

_HOSTAPIS = [{"name": "MME"}, {"name": "Windows DirectSound"},
             {"name": "Windows WASAPI"}]


def _dev(name, api, outs=2):
    return {"name": name, "hostapi": api, "max_output_channels": outs}


# Windows-like layout: each device under several host APIs, MME names cut
# at 31 characters, one input-only device.
_DEVICES = [
    _dev("Microsoft Sound Mapper - Output", 0),
    _dev("Speakers (MixPre Audio 2.9.96.2", 0),        # 1 default (MME)
    _dev("LG ULTRAGEAR (NVIDIA High Defin", 0),
    _dev("Microphone (USB)", 0, outs=0),
    _dev("Primary Sound Driver", 1),
    _dev("Speakers (MixPre Audio 2.9.96.2)", 1),       # 5
    _dev("LG ULTRAGEAR (NVIDIA High Definition Audio)", 1),  # 6
    _dev("Speakers (MixPre Audio 2.9.96.2)", 2),
    _dev("LG ULTRAGEAR (NVIDIA High Definition Audio)", 2),
]


class _FakeStream:
    opened = []
    fail_on = set()

    def __init__(self, samplerate, channels, dtype, callback, device=None,
                 latency=None):
        if device in _FakeStream.fail_on:
            raise RuntimeError("device busy")
        _FakeStream.opened.append(device)
        self.device = device

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


def _fake_sd(devices=None):
    devices = _DEVICES if devices is None else devices
    sd = types.ModuleType("sounddevice")
    sd.query_devices = lambda: list(devices)
    sd.query_hostapis = lambda: list(_HOSTAPIS)
    sd.default = types.SimpleNamespace(device=(-1, 1))
    sd.OutputStream = _FakeStream
    return sd


class _AudioCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="guineo_p348_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        _FakeStream.opened = []
        _FakeStream.fail_on = set()
        self.sd = _fake_sd()
        p = patch.dict(sys.modules, {"sounddevice": self.sd})
        p.start()
        self.addCleanup(p.stop)
        self.audio = AudioManager(os.path.join(self.tmp, "outputs"))
        self.notices = []
        self.audio.set_device_notice_callback(self.notices.append)

    def play(self):
        import numpy as np
        self.audio.play(np.zeros(240, dtype=np.float32), 24000)
        self.addCleanup(self.audio.stop_playback)


class TestDeviceList(_AudioCase):
    def test_one_clean_entry_per_device(self):
        devs = self.audio.list_output_devices()
        names = [d["name"] for d in devs]
        self.assertEqual(names, ["Speakers (MixPre Audio 2.9.96.2)",
                                 "LG ULTRAGEAR (NVIDIA High Definition Audio)"],
                         "DirectSound only, full names, no aliases/inputs")
        self.assertTrue(all(d["hostapi"] == "Windows DirectSound" for d in devs))

    def test_default_marked_despite_truncated_mme_name(self):
        devs = self.audio.list_output_devices()
        self.assertEqual([d["is_default"] for d in devs], [True, False])

    def test_without_directsound_uses_default_hostapi(self):
        sd = _fake_sd([_dev("Built-in Output", 2), _dev("USB DAC", 2),
                       _dev("Other", 0)])
        sd.default = types.SimpleNamespace(device=(-1, 0))
        with patch.dict(sys.modules, {"sounddevice": sd}):
            names = [d["name"] for d in self.audio.list_output_devices()]
        self.assertEqual(names, ["Built-in Output", "USB DAC"])

    def test_query_failure_is_an_empty_list(self):
        def boom():
            raise RuntimeError("PortAudio not initialised")
        self.sd.query_devices = boom
        self.assertEqual(self.audio.list_output_devices(), [])


class TestPlaybackDevice(_AudioCase):
    def test_default_device_when_nothing_chosen(self):
        self.play()
        self.assertEqual(_FakeStream.opened, [None])
        self.assertEqual(self.notices, [])

    def test_chosen_device_is_opened_by_name(self):
        self.audio.set_output_device(
            {"name": "LG ULTRAGEAR (NVIDIA High Definition Audio)",
             "hostapi": "Windows DirectSound"})
        self.play()
        self.assertEqual(_FakeStream.opened, [6])

    def test_index_change_after_restart_still_finds_device(self):
        moved = [_DEVICES[0]] + [_dev("New HDMI", 1)] + _DEVICES[1:]
        with patch.dict(sys.modules, {"sounddevice": _fake_sd(moved)}):
            self.audio.set_output_device(
                {"name": "LG ULTRAGEAR (NVIDIA High Definition Audio)",
                 "hostapi": "Windows DirectSound"})
            self.play()
        self.assertEqual(_FakeStream.opened, [7])

    def test_missing_device_falls_back_with_notice(self):
        self.audio.set_output_device({"name": "USB Headset",
                                      "hostapi": "Windows DirectSound"})
        self.play()
        self.assertEqual(_FakeStream.opened, [None])
        self.assertEqual(len(self.notices), 1)
        self.assertIn("USB Headset", self.notices[0])
        self.assertEqual(self.audio.get_playback_state(), "playing")

    def test_open_failure_falls_back_to_default(self):
        _FakeStream.fail_on = {6}
        self.audio.set_output_device(
            {"name": "LG ULTRAGEAR (NVIDIA High Definition Audio)",
             "hostapi": "Windows DirectSound"})
        self.play()
        self.assertEqual(_FakeStream.opened, [None])
        self.assertIn("could not be opened", self.notices[0])
        self.assertEqual(self.audio.get_playback_state(), "playing")

    def test_resume_reopens_the_same_device(self):
        self.audio.set_output_device(
            {"name": "LG ULTRAGEAR (NVIDIA High Definition Audio)",
             "hostapi": "Windows DirectSound"})
        self.play()
        handle = self.audio._current_playback
        handle._stream = None
        handle._state = "paused"
        handle.resume()
        self.assertEqual(_FakeStream.opened, [6, 6])


class _SettingsCase(unittest.TestCase):
    def setUp(self):
        from engine.settings_manager import SettingsManager
        self.tmp = tempfile.mkdtemp(prefix="guineo_p348_s_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sm = SettingsManager(os.path.join(self.tmp, "settings"))
        self.devices = [
            {"name": "Speakers (MixPre)", "hostapi": "Windows DirectSound",
             "index": 5, "is_default": True},
            {"name": "LG ULTRAGEAR", "hostapi": "Windows DirectSound",
             "index": 6, "is_default": False},
        ]

    def dialog(self, **kw):
        from ui.panels.settings_dialog import SettingsDialog
        kw.setdefault("device_lister", lambda: self.devices)
        kw.setdefault("outputs_dir", os.path.join(self.tmp, "outputs"))
        dlg = SettingsDialog(self.sm, None, **kw)
        self.addCleanup(dlg.deleteLater)
        return dlg


class TestSettingsDevice(_SettingsCase):
    def test_lists_system_default_and_devices(self):
        combo = self.dialog()._output_device
        labels = [combo.itemText(i) for i in range(combo.count())]
        self.assertEqual(labels[0], "System default")
        self.assertIn("LG ULTRAGEAR (Windows DirectSound)", labels)
        self.assertEqual(combo.currentIndex(), 0)

    def test_choice_persists_by_name(self):
        dlg = self.dialog()
        combo = dlg._output_device
        combo.setCurrentIndex(combo.findText("LG ULTRAGEAR (Windows DirectSound)"))
        dlg._on_save()
        self.assertEqual(self.sm.get("audio", "output_device"),
                         {"name": "LG ULTRAGEAR",
                          "hostapi": "Windows DirectSound"})
        # Re-opened (restart): the same device is selected.
        again = self.dialog()
        self.assertEqual(again.selected_output_device(),
                         {"name": "LG ULTRAGEAR",
                          "hostapi": "Windows DirectSound"})

    def test_disconnected_saved_device_stays_visible(self):
        self.sm.set("audio", "output_device",
                    {"name": "USB Headset", "hostapi": "Windows DirectSound"})
        dlg = self.dialog()
        self.assertIn("not connected", dlg._output_device.currentText())
        dlg._on_save()
        self.assertEqual(self.sm.get("audio", "output_device")["name"],
                         "USB Headset", "opening Settings must not drop it")

    def test_no_lister_offers_only_system_default(self):
        dlg = self.dialog(device_lister=None)
        self.assertEqual(dlg._output_device.count(), 1)
        dlg._on_save()
        self.assertIsNone(self.sm.get("audio", "output_device"))


class TestSettingsAuditFixes(_SettingsCase):
    def test_save_keeps_seed_allow_sfx_and_format(self):
        import dataclasses
        params = dataclasses.replace(self.sm.get_generation_parameters(),
                                     seed=4242, allow_sfx=False)
        self.sm.set_generation_parameters(params)
        dlg = self.dialog()
        dlg._temperature.setValue(1.1)
        dlg._on_save()
        after = self.sm.get_generation_parameters()
        self.assertEqual(after.seed, 4242)
        self.assertFalse(after.allow_sfx)
        self.assertAlmostEqual(after.temperature, 1.1)

    def test_output_folder_is_read_only_and_real(self):
        dlg = self.dialog()
        self.assertTrue(dlg._output_dir.isReadOnly())
        self.assertEqual(dlg._output_dir.text(),
                         os.path.join(self.tmp, "outputs"))
        self.assertFalse(hasattr(dlg, "_browse_output_dir"))
        before = self.sm.get("audio", "output_directory", "outputs")
        dlg._on_save()
        self.assertEqual(self.sm.get("audio", "output_directory", "outputs"),
                         before)

    def test_reset_clears_device_choice(self):
        from PySide6.QtWidgets import QMessageBox
        self.sm.set("audio", "output_device",
                    {"name": "LG ULTRAGEAR", "hostapi": "Windows DirectSound"})
        dlg = self.dialog()
        with patch.object(QMessageBox, "question",
                          return_value=QMessageBox.StandardButton.Yes):
            dlg._on_reset()
        self.assertIsNone(self.sm.get("audio", "output_device"))
        self.assertEqual(dlg._output_device.currentIndex(), 0)
        self.assertEqual(self.sm.get("audio", "concatenate_silence_ms"), 300)


class TestEngineAppliesSetting(unittest.TestCase):
    def test_play_reads_setting_each_time(self):
        from engine.engine import Engine
        tmp = tempfile.mkdtemp(prefix="guineo_p348_e_")
        self.addCleanup(shutil.rmtree, tmp, True)
        eng = Engine(app_root=tmp)
        seen = []
        eng._audio.load_wav = lambda path: ([0.0] * 10, 24000)
        eng._audio.play = lambda *a, **k: seen.append(
            eng._audio.get_output_device())
        eng._settings.set("audio", "output_device",
                          {"name": "LG", "hostapi": "Windows DirectSound"})
        eng.play_audio("x.wav")
        eng._settings.set("audio", "output_device", None)
        eng.play_audio_from_position("x.wav", 1.0)
        self.assertEqual(seen, [{"name": "LG", "hostapi": "Windows DirectSound"},
                                None])


class TestAssembleFilename(unittest.TestCase):
    """Audit: the Assemble filename filter let Windows-invalid names
    through and compared source paths case-sensitively."""

    def test_windows_forbidden_characters_replaced(self):
        from engine.combined_audio import sanitize_output_filename as f
        self.assertEqual(f('Part <1>: "Intro"?.wav'), "Part _1__ _Intro__.wav")
        self.assertEqual(f("a|b*c.wav"), "a_b_c.wav")
        self.assertEqual(f("tab\there.wav"), "tab_here.wav")
        # "Chapter 1: Intro" — a colon that is not a drive letter would
        # otherwise create an NTFS alternate data stream name.
        self.assertEqual(f("Chapter 1: Intro.wav"), "Chapter 1_ Intro.wav")

    def test_trailing_dots_and_spaces_dropped(self):
        from engine.combined_audio import sanitize_output_filename as f
        self.assertEqual(f("Final mix. . "), "Final mix")

    def test_reserved_device_names(self):
        from engine.combined_audio import sanitize_output_filename as f
        for raw in ("CON", "con.wav", "Nul.WAV", "com1.wav", "LPT9"):
            out = f(raw)
            self.assertTrue(out.startswith("_"), (raw, out))
        self.assertEqual(f("Console.wav"), "Console.wav")
        self.assertEqual(f("COM10.wav"), "COM10.wav")

    def test_existing_behaviour_kept(self):
        from engine.combined_audio import sanitize_output_filename as f
        self.assertEqual(f("../../evil.wav"), "evil.wav")
        self.assertEqual(f("Eden_combined.wav"), "Eden_combined.wav")
        self.assertEqual(f("..."), "")
        self.assertEqual(f(""), "")

    def test_same_file_path_is_case_insensitive_on_windows(self):
        from engine.combined_audio import same_file_path
        tmp = tempfile.mkdtemp(prefix="guineo_p348_p_")
        self.addCleanup(shutil.rmtree, tmp, True)
        a = os.path.join(tmp, "Scene01.wav")
        self.assertTrue(same_file_path(a, os.path.join(tmp, "x", "..", "Scene01.wav")))
        if os.name == "nt":
            self.assertTrue(same_file_path(a, a.upper()))
        self.assertFalse(same_file_path(a, os.path.join(tmp, "Scene02.wav")))


class TestTopBarQuickIcons(unittest.TestCase):
    """#9: Generation History and Assemble icons in the top bar open the
    EXISTING windows through the existing handlers."""

    @classmethod
    def setUpClass(cls):
        from engine.engine import Engine
        from ui.main_window import MainWindow
        cls.tmp = tempfile.mkdtemp(prefix="guineo_p348_nav_")
        cls.calls = []
        cls._patchers = [
            patch.object(MainWindow, "_focus_history",
                         lambda self: cls.calls.append("history")),
            patch.object(MainWindow, "_on_assemble_scenes",
                         lambda self: cls.calls.append("assemble")),
            patch.object(MainWindow, "_offer_model_load", lambda self: None),
        ]
        for p in cls._patchers:
            p.start()
        cls.engine = Engine(app_root=cls.tmp)
        cls.win = MainWindow(cls.engine)

    @classmethod
    def tearDownClass(cls):
        for p in cls._patchers:
            p.stop()
        cls.win.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.calls.clear()

    def test_icons_present_with_tooltips(self):
        nav = self.win._top_nav
        self.assertIn("Generation History", nav._history_btn.toolTip())
        self.assertIn("Assemble Scenes", nav._assemble_btn.toolTip())
        for btn in (nav._history_btn, nav._assemble_btn):
            self.assertFalse(btn.icon().isNull())
            self.assertGreaterEqual(min(btn.width(), btn.height()), 32)

    def test_icons_sit_between_export_and_generate(self):
        nav = self.win._top_nav
        lay = nav._export_btn.parentWidget().layout()
        order = [lay.indexOf(w) for w in (nav._export_btn, nav._history_btn,
                                          nav._assemble_btn, nav._generate_btn)]
        self.assertEqual(order, sorted(order))

    def test_history_icon_uses_existing_handler(self):
        self.win._top_nav._history_btn.click()
        self.assertEqual(self.calls, ["history"])

    def test_assemble_icon_uses_existing_handler(self):
        self.win._top_nav._assemble_btn.click()
        self.assertEqual(self.calls, ["assemble"])

    def test_sidebar_entry_points_still_work(self):
        self.win._sidebar.open_history_view_requested.emit()
        self.win._sidebar.assemble_audio_requested.emit()
        self.assertEqual(self.calls, ["history", "assemble"])


if __name__ == "__main__":
    unittest.main()
