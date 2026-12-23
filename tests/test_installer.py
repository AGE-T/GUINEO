"""The installer: what goes in, and what uninstalling must never delete."""

import importlib.util
import os
import re
import subprocess
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DIR = os.path.join(_ROOT, "tools", "installer")
_USER_DIRS = ("projects", "voices", "outputs", "presets", "settings")


def _load():
    spec = importlib.util.spec_from_file_location(
        "installer_build", os.path.join(_DIR, "build.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestInstaller(unittest.TestCase):
    def setUp(self):
        self.build = _load()
        with open(os.path.join(_DIR, "GUINEO.iss"), encoding="utf-8") as f:
            self.iss = f.read()

    def test_deletions_never_name_a_user_folder(self):
        rules = re.findall(r'^Type: (\w+); Name: "\{app\}\\?([^"]*)"',
                           self.iss, re.M)
        self.assertGreater(len(rules), 10)
        for kind, name in rules:
            if kind == "filesandordirs":
                self.assertTrue(name)
                self.assertNotIn(name.split("\\")[0], _USER_DIRS)
                self.assertNotEqual(name, "models")

    def test_what_the_app_needs_is_installed(self):
        for name in ("GUINEO.exe", "bootstrap.py", "SpeechStudio.py",
                     "requirements.txt", "launch.bat", "update.bat",
                     "tools/guineo_update.py", "engine/guineo_dsp.dll",
                     "assets/brand/guineo_logo.png", "README_HU.md",
                     "LICENSE_HIGGS_TTS_3.txt", "THIRD_PARTY_LICENSES.md",
                     "ui/main_window.py"):
            self.assertTrue(os.path.isfile(os.path.join(_ROOT, name)), name)
            self.assertIsNone(self.build.NOT_INSTALLED.match(name), name)
        for name in ("tests/conftest.py", "DEVELOPMENT_LOG.txt",
                     "docs/design/x.md", "tools/dsp/build.py", ".gitignore"):
            self.assertIsNotNone(self.build.NOT_INSTALLED.match(name), name)

    def test_no_user_data_in_the_repository(self):
        try:
            files = subprocess.run(
                ["git", "ls-files", *_USER_DIRS, "models", "venv", "native"],
                cwd=_ROOT, capture_output=True, text=True, check=True)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("not a git checkout")
        self.assertEqual(
            [f for f in files.stdout.split() if not f.endswith(".gitkeep")],
            [])

    def test_starters_look_for_the_private_python_first(self):
        for name, first, later in (
                ("launch.bat", r"python\python.exe", "py -3.11"),
                ("tools/launcher/GuineoLauncher.cs",
                 'Path.Combine(root, "python", "python.exe")', '"py", "-3.11')):
            with open(os.path.join(_ROOT, name), encoding="utf-8") as f:
                text = f.read()
            self.assertIn(first, text)
            self.assertLess(text.index(first), text.index(later), name)


if __name__ == "__main__":
    unittest.main()
