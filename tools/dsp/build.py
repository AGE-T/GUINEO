"""Build engine/guineo_dsp.dll with the C compiler of Visual Studio 2022.

    venv\\Scripts\\python.exe tools\\dsp\\build.py [output.dll]

The DLL needs nothing else (static C runtime). The hash of the source is
stored in it, so a test can tell when it is out of date.
"""

import hashlib
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SOURCE = os.path.join(HERE, "guineo_dsp.c")
VSWHERE = os.path.join(
    os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
    "Microsoft Visual Studio", "Installer", "vswhere.exe")


def source_hash():
    with open(SOURCE, "rb") as f:
        return hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest()


def vcvars():
    """Path of vcvars64.bat, None without a C compiler."""
    if not os.path.isfile(VSWHERE):
        return None
    root = subprocess.run(
        [VSWHERE, "-latest", "-products", "*", "-requires",
         "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
         "-property", "installationPath"],
        capture_output=True, text=True).stdout.strip()
    path = os.path.join(root, "VC", "Auxiliary", "Build", "vcvars64.bat")
    return path if root and os.path.isfile(path) else None


def build(output):
    setup = vcvars()
    if setup is None:
        raise SystemExit("Visual Studio 2022 with the C++ tools is needed.")
    with tempfile.TemporaryDirectory() as tmp:
        script = os.path.join(tmp, "build.bat")
        with open(script, "w") as f:
            f.write('@echo off\ncall "{0}" >nul\ncl /nologo /O2 /fp:precise '
                    '/W4 /WX /wd4100 /MT /LD /Brepro '
                    '/DSOURCE_HASH=\\"{1}\\" "{2}" /Fe:"{3}" '
                    '/link /Brepro /INCREMENTAL:NO\n'.format(
                        setup, source_hash(), SOURCE,
                        os.path.join(tmp, "guineo_dsp.dll")))
        run = subprocess.run(["cmd", "/c", script], cwd=tmp,
                             capture_output=True, text=True, errors="replace")
        if run.returncode:
            raise SystemExit(run.stdout + run.stderr)
        with open(os.path.join(tmp, "guineo_dsp.dll"), "rb") as f:
            data = f.read()
    with open(output, "wb") as f:
        f.write(data)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        ROOT, "engine", "guineo_dsp.dll")
    build(target)
    print("Built", target, os.path.getsize(target), "bytes")
