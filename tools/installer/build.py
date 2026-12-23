"""Build GUINEO_<version>_Setup.exe and the update ZIP, with checksums.

    venv\\Scripts\\python.exe tools\\installer\\build.py P3.52 [output folder]

Takes the files from the last commit, never from the working folder, so no
project, voice or setting can get into a release. Needs Inno Setup and an
installed Python 3.11 (python.org), whose files become GUINEO's private
Python: the user does not have to install one.
"""

import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
# In the repository and the ZIP, but of no use to someone who installs it.
NOT_INSTALLED = re.compile(
    r"^(tests/|research/|spec/|docs/(?!screenshots/)|\.git|launch\.sh$|requirements-dev\.txt$|"
    r"DEVELOPMENT_LOG\.txt$|poc_|qrhi_|"
    r"tools/(?!guineo_update\.py$))")
# Parts of Python that GUINEO never uses.
PYTHON_FILES = ("python.exe", "pythonw.exe", "python3.dll", "python311.dll",
                "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt")
PYTHON_SKIP = shutil.ignore_patterns(
    "__pycache__", "site-packages", "test", "tests", "idlelib", "tkinter",
    "turtledemo", "lib2to3", "_tkinter.pyd", "tcl*.dll", "tk*.dll",
    "_test*.pyd", "_ctypes_test.pyd", "xxlimited*.pyd")


def find_iscc():
    for base in (os.environ.get("ProgramFiles", ""),
                 os.environ.get("ProgramFiles(x86)", ""),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        for version in ("7", "6"):
            path = os.path.join(base, "Inno Setup " + version, "ISCC.exe")
            if os.path.isfile(path):
                return path
    raise SystemExit("Inno Setup was not found (https://jrsoftware.org).")


def release_zip():
    """The commit without releases/, as in every release so far."""
    return subprocess.run(
        ["git", "archive", "--format=zip", "HEAD", "--", ".",
         ":(exclude)releases"], cwd=ROOT, check=True,
        stdout=subprocess.PIPE).stdout


def copy_python(target):
    home = subprocess.run(
        ["py", "-3.11", "-c", "import sys; print(sys.base_prefix)"],
        check=True, capture_output=True, text=True).stdout.strip()
    os.makedirs(target)
    for name in PYTHON_FILES:
        shutil.copy2(os.path.join(home, name), target)
    for name in ("DLLs", "Lib"):
        shutil.copytree(os.path.join(home, name), os.path.join(target, name),
                        ignore=PYTHON_SKIP)


def prepare(staging, data):
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in zf.namelist():
            if not name.endswith("/") and not NOT_INSTALLED.match(name):
                zf.extract(name, staging)
    copy_python(os.path.join(staging, "python"))


def write_checksum(path):
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    with open(path + ".sha256", "w", newline="\n") as f:
        f.write("{0}  {1}\n".format(digest, os.path.basename(path)))


def build(version, out):
    sys.path.insert(0, os.path.join(ROOT, "tools", "launcher"))
    import build as launcher
    os.makedirs(out, exist_ok=True)
    data = release_zip()
    archive = os.path.join(out, "GUINEO_{0}_current.zip".format(version))
    with open(archive, "wb") as f:
        f.write(data)
    with tempfile.TemporaryDirectory() as tmp:
        staging, icon = os.path.join(tmp, "app"), os.path.join(tmp, "g.ico")
        prepare(staging, data)
        with open(icon, "wb") as f:
            f.write(launcher._icon())
        subprocess.run([find_iscc(), "/Qp", "/DVersion=" + version,
                        "/DStaging=" + staging, "/DIcon=" + icon,
                        "/DOutDir=" + os.path.abspath(out),
                        os.path.join(HERE, "GUINEO.iss")], check=True)
    setup = os.path.join(out, "GUINEO_{0}_Setup.exe".format(version))
    for path in (archive, setup):
        write_checksum(path)
        print("{0}  {1:.1f} MB".format(path, os.path.getsize(path) / 1e6))


if __name__ == "__main__":
    if len(sys.argv) < 2 or not re.match(r"^P\d+(\.\d+)+$", sys.argv[1]):
        raise SystemExit(__doc__)
    build(sys.argv[1], sys.argv[2] if len(sys.argv) > 2
          else os.path.join(ROOT, "releases"))
