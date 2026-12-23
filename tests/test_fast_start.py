"""Fast start: the slow checks are skipped only while nothing changed, and
the speech engine is downloaded when it is missing."""

import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

import bootstrap                                    # noqa: E402
from engine import native_engine                    # noqa: E402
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
                (bootstrap, "is_windows", lambda: True),
                (bootstrap.native_pin, "problems",
                 lambda root: self.model_problems)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"SystemRoot": self.windows})
        p.start()
        self.addCleanup(p.stop)
        os.makedirs(self.path("engine"))
        self.write("engine/native_pin.py", "pin")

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
            "model pin": lambda: self.write("engine/native_pin.py", "new"),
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
        self.model_problems = ["model.gguf is missing"]
        self.assertFalse(self.fast())
        self.model_problems = []
        self.write("logs/startup.log", "Traceback ...")
        self.assertFalse(self.fast())

    def test_a_damaged_file_is_not_an_error(self):
        self.write("venv/guineo_ready.json", "{")
        self.assertFalse(self.fast())

    def test_main_takes_the_fast_way_unless_told_otherwise(self):
        for args, fast in (([], True), (["--full"], False)):
            with mock.patch.multiple(
                    bootstrap, setup_logger=lambda: LOG,
                    log_banner=mock.DEFAULT, check_gpu=mock.DEFAULT,
                    verify_python_version=mock.DEFAULT,
                    can_start_fast=lambda log: True,
                    ensure_virtualenv=mock.DEFAULT,
                    ensure_dependencies=mock.DEFAULT,
                    ensure_folders=mock.DEFAULT,
                    ensure_speech_engine=mock.DEFAULT,
                    remember_ready=mock.DEFAULT,
                    start_application=mock.DEFAULT) as m, \
                    mock.patch.object(sys, "argv", ["bootstrap.py"] + args):
                self.assertEqual(bootstrap.main(), 0)
            self.assertTrue(m["start_application"].called)
            self.assertEqual(m["ensure_dependencies"].called, not fast)
            self.assertEqual(m["ensure_speech_engine"].called, not fast)
            self.assertEqual(m["remember_ready"].called, not fast)

    def test_the_app_prints_the_text_that_is_looked_for(self):
        with open(os.path.join(_ROOT, "SpeechStudio.py"),
                  encoding="utf-8") as f:
            self.assertIn(bootstrap.APP_IS_UP_TEXT, f.read())


class TestSpeechEngineDownload(unittest.TestCase):
    def run_it(self, problems, install=None, free=10 ** 12):
        install = install or mock.Mock()
        with mock.patch.multiple(
                bootstrap.native_pin, problems=mock.Mock(side_effect=problems),
                bytes_needed=lambda root: 100, install=install), \
                mock.patch.object(bootstrap, "is_windows", lambda: True), \
                mock.patch.object(bootstrap.time, "sleep"), \
                mock.patch("shutil.disk_usage",
                           return_value=mock.Mock(free=free)):
            bootstrap.ensure_speech_engine(LOG)
        return install

    def test_nothing_to_do(self):
        self.run_it([[]]).assert_not_called()

    def test_a_broken_connection_is_tried_again(self):
        install = mock.Mock(side_effect=[OSError("net"), OSError("net"), None])
        self.run_it([["missing"], []], install)
        self.assertEqual(install.call_count, 3)

    def test_it_gives_up_with_the_reason(self):
        install = mock.Mock(side_effect=OSError("no network"))
        with self.assertRaisesRegex(RuntimeError, "no network"):
            self.run_it([["missing"]], install)

    def test_a_full_disk_is_said_before_the_download(self):
        install = mock.Mock()
        with self.assertRaisesRegex(RuntimeError, "disk space"):
            self.run_it([["missing"]], install, free=99)
        install.assert_not_called()


class TestNoPyTorch(unittest.TestCase):
    def test_the_app_and_the_bootstrap_do_not_mention_it(self):
        import ast
        files = ["bootstrap.py", "SpeechStudio.py"]
        for folder in ("engine", "ui", "tools"):
            for base, _dirs, names in os.walk(os.path.join(_ROOT, folder)):
                files += [os.path.join(base, n) for n in names
                          if n.endswith(".py")]
        gone = {"torch", "torchaudio", "transformers", "huggingface_hub"}
        for path in files:
            with open(os.path.join(_ROOT, path), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                names = ([a.name for a in node.names]
                         if isinstance(node, ast.Import) else
                         [node.module or ""]
                         if isinstance(node, ast.ImportFrom) else [])
                for name in names:
                    self.assertNotIn(name.split(".")[0], gone, path)
        with open(os.path.join(_ROOT, "requirements.txt")) as f:
            wanted = [x.split(">")[0].strip() for x in f
                      if x.strip() and not x.startswith("#")]
        self.assertFalse(gone & set(wanted))

    def test_status_names_the_gpu_before_the_model_is_loaded(self):
        for name in ("Fake GPU", ""):
            with mock.patch.object(native_engine, "gpu_name",
                                   return_value=name):
                status = ModelManager(None, _ROOT).status()
            self.assertEqual((status.cuda_available, status.gpu_name),
                             (bool(name), name))


if __name__ == "__main__":
    unittest.main()
