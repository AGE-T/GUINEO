"""GUINEO.exe: in the repository, up to date with its sources, no console."""

import os
import struct
import subprocess
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "tools", "launcher"))

import build  # noqa: E402


class TestLauncherExe(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(_ROOT, "GUINEO.exe")
        with open(self.path, "rb") as f:
            self.data = f.read()

    def test_built_from_the_current_sources(self):
        self.assertIn(build.source_hash().encode(), self.data,
                      "run tools/launcher/build.py")

    def test_windows_program_without_a_console(self):
        pe = struct.unpack_from("<I", self.data, 0x3C)[0]
        self.assertEqual(self.data[pe:pe + 4], b"PE\0\0")
        self.assertEqual(struct.unpack_from("<H", self.data, pe + 92)[0], 2)

    @unittest.skipUnless(os.path.isfile(build.CSC), "no C# compiler")
    def test_sources_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "x.exe")
            subprocess.run(
                [sys.executable, os.path.join(build.HERE, "build.py"), target],
                check=True, stdout=subprocess.DEVNULL)
            self.assertGreater(os.path.getsize(target), 20000)


if __name__ == "__main__":
    unittest.main()
