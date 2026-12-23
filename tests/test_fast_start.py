"""Fast start: the slow checks are skipped only while nothing changed, and
the app start does not import torch when the native engine is used."""

import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import bootstrap                                    # noqa: E402
from engine import native_engine, native_pin        # noqa: E402
from engine.model_manager import ModelManager       # noqa: E402

LOG = logging.getLogger("test_fast_start")


class TestFastStart(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.packages = self.path("venv", "Lib", "site-packages")
        self.windows = self.path("windows")
        for folder in (self.packages, self.path("logs"),
                       self.path("venv", "Scripts"),
                       os.path.join(self.windows, "System32")):
            os.makedirs(folder)
        os.mkdir(os.path.join(self.packages, "torch-2.15.0+cu132.dist-info"))
        self.write("requirements.txt", "a")
        self.write("venv/pyvenv.cfg", "x")
        self.write("venv/Scripts/python.exe", "x")
        self.write("windows/System32/nvcuda.dll", "driver")
        self.write("logs/startup.log", "[INFO] SpeechStudio main window shown.")
        self.model_problems = []
        for target, name, value in (
                (bootstrap, "APP_ROOT", self.root),
                (bootstrap, "VENV_DIR", self.path("venv")),
                (bootstrap, "LOGS_DIR", self.path("logs")),
                (bootstrap, "REQUIREMENTS_FILE", self.path("requirements.txt")),
                (bootstrap, "READY_FILE",
                 self.path("venv", "guineo_ready.json")),
                (bootstrap.model_pin, "check_model_dir",
                 lambda *a, **k: self.model_problems),
                (bootstrap.model_pin, "check_codec_dir", lambda *a, **k: [])):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"SystemRoot": self.windows})
        p.start()
        self.addCleanup(p.stop)
        os.makedirs(self.path("engine"))
        self.write("engine/model_pin.py", "pin")

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def write(self, rel, text):
        with open(self.path(*rel.split("/")), "w") as f:
            f.write(text)

    def fast(self):
        return bootstrap.can_start_fast(LOG)

    def test_only_after_a_full_bootstrap(self):
        self.assertFalse(self.fast())
        bootstrap.remember_ready(LOG)
        self.assertTrue(self.fast())

    def test_any_change_runs_everything_again(self):
        changes = {
            "requirements": lambda: self.write("requirements.txt", "a\nb"),
            "model pin": lambda: self.write("engine/model_pin.py", "new"),
            "package": lambda: os.mkdir(
                os.path.join(self.packages, "numpy-3.dist-info")),
            "driver": lambda: self.write("windows/System32/nvcuda.dll",
                                         "newer driver"),
            "venv": lambda: self.write("venv/pyvenv.cfg", "y"),
        }
        for name, change in changes.items():
            with self.subTest(name):
                bootstrap.remember_ready(LOG)
                self.assertTrue(self.fast())
                change()
                self.assertFalse(self.fast())

    def test_a_failed_app_start_or_model_file_runs_everything(self):
        bootstrap.remember_ready(LOG)
        self.model_problems = [("model.safetensors", "missing")]
        self.assertFalse(self.fast())
        self.model_problems = []
        self.write("logs/startup.log", "Traceback ...")
        self.assertFalse(self.fast())

    def test_cpu_torch_beside_a_gpu_is_never_remembered(self):
        bootstrap.remember_ready(LOG)
        os.rename(os.path.join(self.packages, "torch-2.15.0+cu132.dist-info"),
                  os.path.join(self.packages, "torch-2.15.0.dist-info"))
        bootstrap.remember_ready(LOG)
        self.assertFalse(self.fast())
        self.assertFalse(os.path.exists(bootstrap.READY_FILE))

    def test_a_damaged_file_is_not_an_error(self):
        self.write("venv/guineo_ready.json", "{")
        self.assertFalse(self.fast())

    def test_main_takes_the_fast_way_unless_told_otherwise(self):
        for args, fast in (([], True), (["--full"], False)):
            with mock.patch.multiple(
                    bootstrap, setup_logger=lambda: LOG,
                    log_banner=mock.DEFAULT, running_in_venv=lambda: False,
                    verify_python_version=mock.DEFAULT,
                    can_start_fast=lambda log: True,
                    ensure_virtualenv=mock.DEFAULT,
                    ensure_dependencies=mock.DEFAULT,
                    ensure_folders=mock.DEFAULT,
                    relaunch_in_venv=mock.DEFAULT,
                    remember_ready=mock.DEFAULT,
                    start_application=mock.DEFAULT) as m, \
                    mock.patch.object(sys, "argv", ["bootstrap.py"] + args):
                self.assertEqual(bootstrap.main(), 0)
            self.assertEqual(m["start_application"].called, fast)
            self.assertEqual(m["ensure_dependencies"].called, not fast)
            self.assertEqual(m["remember_ready"].called, not fast)

    def test_the_app_prints_the_text_that_is_looked_for(self):
        with open(os.path.join(_ROOT, "SpeechStudio.py"),
                  encoding="utf-8") as f:
            self.assertIn(bootstrap.APP_IS_UP_TEXT, f.read())


class TestStartWithoutTorch(unittest.TestCase):
    def test_version_info_does_not_import_torch(self):
        code = ("import sys, json; from engine import version as v; "
                "v.get_startup_log_header(); t = v.get_debug_info(); "
                "print(json.dumps(['torch' in sys.modules, "
                "'transformers' in sys.modules, t]))")
        out = subprocess.run([sys.executable, "-c", code], cwd=_ROOT,
                             capture_output=True, text=True, check=True)
        torch, transformers, text = json.loads(out.stdout.splitlines()[-1])
        self.assertEqual((torch, transformers), (False, False))
        self.assertIn("PyTorch: ", text)

    def test_status_names_the_gpu_before_the_model_is_loaded(self):
        for choice, seen in (("auto", True), ("pytorch", False)):
            manager = ModelManager(
                None, os.path.join(_ROOT, "models", "higgs-audio-v3"),
                mock.Mock(get=lambda s, k, d=None:
                          choice if k == "engine" else d))
            with mock.patch.dict(sys.modules), \
                    mock.patch.object(native_pin, "is_installed",
                                      return_value=True), \
                    mock.patch.object(native_engine, "gpu_name",
                                      return_value="Fake GPU"):
                sys.modules.pop("torch", None)
                status = manager.status()
            self.assertEqual((status.cuda_available, status.gpu_name),
                             (seen, "Fake GPU" if seen else ""))


if __name__ == "__main__":
    unittest.main()
