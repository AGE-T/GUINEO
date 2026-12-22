"""Build GUINEO.exe with the C# compiler that is part of Windows.

    venv\\Scripts\\python.exe tools\\launcher\\build.py [output.exe]

PySide6 (from the venv) only makes the icon from the logo. The hash of the
sources is stored in the exe, so a test can tell when it is out of date.
"""

import hashlib
import os
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
LOGO = os.path.join(ROOT, "assets", "brand", "guineo_logo.png")
SOURCES = ("GuineoLauncher.cs", "app.manifest")
CSC = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET",
                   "Framework64", "v4.0.30319", "csc.exe")


def source_hash():
    digest = hashlib.sha256()
    for name in SOURCES:
        with open(os.path.join(HERE, name), "rb") as f:
            digest.update(f.read().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def _png(size):
    from PySide6.QtCore import QBuffer, Qt
    from PySide6.QtGui import QImage, QPainter
    logo = QImage(LOGO)
    if logo.isNull():
        raise SystemExit("Cannot read " + LOGO)
    logo = logo.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
    square = QImage(size, size, QImage.Format.Format_ARGB32)
    square.fill(0)
    painter = QPainter(square)
    painter.drawImage((size - logo.width()) // 2,
                      (size - logo.height()) // 2, logo)
    painter.end()
    buffer = QBuffer()
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    square.save(buffer, "PNG")
    return bytes(buffer.data())


def _icon(sizes=(16, 20, 24, 32, 40, 48, 64, 128, 256)):
    images = [_png(s) for s in sizes]
    head, offset = struct.pack("<HHH", 0, 1, len(sizes)), 6 + 16 * len(sizes)
    for size, data in zip(sizes, images):
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32,
                            len(data), offset)
        offset += len(data)
    return head + b"".join(images)


def build(output):
    with tempfile.TemporaryDirectory() as tmp:
        files = {"logo.png": _png(252), "guineo.ico": _icon(),
                 "info.cs": ('using System.Reflection;\n'
                             '[assembly: AssemblyTitle("GUINEO")]\n'
                             '[assembly: AssemblyProduct("GUINEO")]\n'
                             '[assembly: AssemblyVersion("1.0.0.0")]\n'
                             '[assembly: AssemblyInformationalVersion("{0}")]\n'
                             .format(source_hash())).encode()}
        for name, data in files.items():
            with open(os.path.join(tmp, name), "wb") as f:
                f.write(data)
        subprocess.check_call([
            CSC, "/nologo", "/target:winexe", "/optimize+", "/warnaserror+",
            "/codepage:65001", "/out:" + os.path.abspath(output),
            "/win32icon:" + os.path.join(tmp, "guineo.ico"),
            "/win32manifest:" + os.path.join(HERE, "app.manifest"),
            "/resource:" + os.path.join(tmp, "logo.png") + ",logo.png",
            "/r:System.dll", "/r:System.Core.dll", "/r:System.Drawing.dll",
            "/r:System.Windows.Forms.dll",
            os.path.join(HERE, "GuineoLauncher.cs"),
            os.path.join(tmp, "info.cs")])


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        ROOT, "GUINEO.exe")
    build(target)
    print("Built", target, os.path.getsize(target), "bytes")
