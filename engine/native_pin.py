"""Pinned files of the native engine (audio.cpp, Apache-2.0) and its model.

Design: docs/design/NATIVE_ENGINE_DESIGN.md. One exact release, every
download checked by SHA-256. STDLIB ONLY: bootstrap.py runs it before
anything is installed.
"""

import hashlib
import json
import os
import shutil
import sys
import urllib.request
import zipfile
from typing import Callable, List, Optional

VERSION = "0.9.9"
_RELEASE = ("https://github.com/0xShug0/audio.cpp/releases/download/v%s/"
            % VERSION)

# (url, size in bytes, SHA-256)
ARCHIVES = (
    (_RELEASE + "audio-v0.9.9-lib-windows-x64-cuda13.3.zip", 267708358,
     "6634a1fb4e8307b5875fa385bb0213dd8b7fa46dc2ce46adda5d16d580bd678d"),
    (_RELEASE + "audio-v0.9.9-cudart-windows-x64-cuda13.3.zip", 575457454,
     "a93baa4b3807e32eac5aa7024fbaff2a7a4091d1b65cfac15b84e91382375c89"),
)
MODEL_ID = "audio-cpp/audio.cpp-gguf (Higgs Audio v3 TTS 4B, bf16)"
MODEL_REVISION = "6746e8cdff91c04c61290d52d6b115f07b61c6ff"
MODEL_FILE = "higgs-audio-v3-tts-4b-bf16.gguf"
MODEL_SIZE = 8501592736
MODEL_SHA256 = \
    "d9fc55bee3e0d1e84eb9ffec779355c870190487bdaa4a2d26b99c1b1f40c12b"
MODEL_URL = ("https://huggingface.co/audio-cpp/audio.cpp-gguf/resolve/"
             + MODEL_REVISION + "/Higgs-Audio-v3-TTS-4B-GGUF/" + MODEL_FILE)

LIBRARY = "audiocpp.dll"
MARKER = "installed.json"
_CHUNK = 4 * 1024 * 1024


def engine_dir(app_root: str) -> str:
    return os.path.join(app_root, "native", "audiocpp-" + VERSION)


def library_path(app_root: str) -> str:
    return os.path.join(engine_dir(app_root), LIBRARY)


def model_path(app_root: str) -> str:
    return os.path.join(app_root, "models", "higgs-audio-v3-native",
                        MODEL_FILE)


def _library_problems(app_root: str) -> List[str]:
    try:
        with open(os.path.join(engine_dir(app_root), MARKER), "r",
                  encoding="utf-8") as handle:
            files = json.load(handle)["files"]
        out = []
        for name, size in files.items():
            path = os.path.join(engine_dir(app_root), name)
            if not os.path.isfile(path) or os.path.getsize(path) != size:
                out.append(name + " is missing or changed")
        if LIBRARY not in files:
            out.append(LIBRARY + " is missing")
        return out
    except (OSError, ValueError, KeyError, AttributeError):
        return ["the speech engine is not installed"]


def _model_problems(app_root: str) -> List[str]:
    path = model_path(app_root)
    if not os.path.isfile(path):
        return [MODEL_FILE + " is missing"]
    if os.path.getsize(path) != MODEL_SIZE:
        return [MODEL_FILE + " is not complete"]
    return []


def problems(app_root: str) -> List[str]:
    """What keeps the speech engine from running here (empty = ready).

    Cheap, runs before every load: the installer's record plus file sizes.
    The full hashes are checked once, by install().
    """
    if sys.platform != "win32":
        return ["the speech engine is packaged for Windows only"]
    return _library_problems(app_root) + _model_problems(app_root)


def is_installed(app_root: str) -> bool:
    return not problems(app_root)


# ---------------------------------------------------------------------------
# Installation
# ---------------------------------------------------------------------------
def bytes_needed(app_root: str) -> int:
    """Free disk space install() needs from here on."""
    need = 0
    if _library_problems(app_root):
        need += 2 * sum(size for _url, size, _sha in ARCHIVES)   # + unpacked
    if _model_problems(app_root):
        path = model_path(app_root)
        have = os.path.getsize(path) if os.path.isfile(path) else 0
        need += max(0, MODEL_SIZE - have)
    return need


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, size: int, target: str,
              progress: Callable[[str, int, int], None]) -> None:
    """Download to ``target``; an interrupted file is continued."""
    have = os.path.getsize(target) if os.path.isfile(target) else 0
    if have > size:
        os.remove(target)
        have = 0
    if have == size:
        return
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    if have:
        request.add_header("Range", "bytes=%d-" % have)
    with urllib.request.urlopen(request, timeout=60) as response:
        if have and response.status != 206:   # server ignored the range
            have = 0
        with open(target, "ab" if have else "wb") as handle:
            while True:
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                handle.write(chunk)
                have += len(chunk)
                progress(os.path.basename(target), have, size)


def _fetch(url: str, size: int, sha: str, directory: str,
           source: Optional[str], progress) -> str:
    """Return the path of a verified copy of ``url`` in ``directory``.

    A finished copy in ``source`` (an earlier download) is hard-linked, or
    copied when it is on another drive.
    """
    name = url.rsplit("/", 1)[1]
    target = os.path.join(directory, name)
    if not (os.path.isfile(target) and os.path.getsize(target) == size):
        local = os.path.join(source, name) if source else ""
        if local and os.path.isfile(local) and os.path.getsize(local) == size:
            if os.path.isfile(target):
                os.remove(target)
            try:
                os.link(local, target)
            except OSError:
                shutil.copyfile(local, target)
        else:
            _download(url, size, target, progress)
    progress("checking " + name, size, size)
    if os.path.getsize(target) != size or _sha256(target) != sha:
        os.remove(target)
        raise RuntimeError(name + " failed its SHA-256 check and was removed; "
                           "run the installer again")
    return target


def install(app_root: str, sources: Optional[List[str]] = None,
            progress: Callable[[str, int, int], None] = lambda *_: None
            ) -> None:
    """Install the engine and the model. Safe to run again."""
    dest = engine_dir(app_root)
    model_dir = os.path.dirname(model_path(app_root))
    os.makedirs(dest, exist_ok=True)
    os.makedirs(model_dir, exist_ok=True)

    def find(url: str) -> Optional[str]:
        name = url.rsplit("/", 1)[1]
        for folder in sources or []:
            if os.path.isfile(os.path.join(folder, name)):
                return folder
        return None

    if _library_problems(app_root):
        marker = os.path.join(dest, MARKER)
        if os.path.isfile(marker):
            os.remove(marker)             # not ready until all is in place
        files = {}
        for url, size, sha in ARCHIVES:
            archive = _fetch(url, size, sha, dest, find(url), progress)
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    name = os.path.basename(info.filename)   # flat, no paths
                    if not (name.lower().endswith(".dll")
                            or name == "LICENSE"):
                        continue
                    with zf.open(info) as src, \
                            open(os.path.join(dest, name), "wb") as dst:
                        shutil.copyfileobj(src, dst, _CHUNK)
                    files[name] = info.file_size
            os.remove(archive)
        tmp = marker + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"version": VERSION, "files": files}, handle, indent=1)
        os.replace(tmp, marker)
    if _model_problems(app_root):
        _fetch(MODEL_URL, MODEL_SIZE, MODEL_SHA256, model_dir,
               find(MODEL_URL), progress)
