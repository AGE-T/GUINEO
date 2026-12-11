"""
P3.46.2 — pinned model revisions and file hashes (audit H4, backlog 11.5).

GUINEO loads the Higgs Audio V3 Transformers port with
``trust_remote_code=True``. Before P3.46.2 the revision was ``"main"``,
so whoever controls the community repository could change the Python
code that runs with the user's rights, and a partial re-download could
mix code and weights from different revisions. The audio codec
(``bosonai/higgs-audio-v2-tokenizer``) was fetched lazily at the first
generation, also from ``main``.

This module is the single source of truth for:

* the exact commit SHA of the model repository and of the codec
  repository;
* the SHA-256 of every small file (code, config, tokenizer, template);
* size + SHA-256 of the weight files.

The values were taken from a working, verified installation (the
Hugging Face ``local_dir`` download metadata and the hub cache
``refs/main`` both name the same commits).

STDLIB ONLY. ``bootstrap.py`` loads this file by path from the system /
venv interpreter before any third-party package is importable, so it
must not import anything outside the standard library and must not
import the ``engine`` package.
"""

import hashlib
import json
import os

# ---------------------------------------------------------------------------
# Model (Transformers port of Higgs Audio V3 TTS 4B)
# ---------------------------------------------------------------------------
MODEL_ID = "multimodalart/higgs-audio-v3-tts-4b-transformers"
MODEL_REVISION = "30f01593ee6a12efa586c92455afe4b76e45095d"
MODEL_DIR_NAME = "higgs-audio-v3"

# Small files: verified by full SHA-256 on every launch (cheap). The two
# ``*.py`` files are the remote code executed under trust_remote_code.
MODEL_FILE_SHA256 = {
    "configuration_higgs_multimodal_qwen3.py":
        "052000d1db58f1cb045220e20a4fc2a1bcc5a12c804f045d99783bdea2726d7f",
    "modeling_higgs_multimodal_qwen3.py":
        "5eab2e3f17a865ef0ebc8c13fcb71d8ee1707af8b0e31f7cc91bfecdd49c5666",
    "config.json":
        "04915260f0e671aeadb51950ade8d43878cbde5bcb91dd8974019c2bac9415b4",
    "model.safetensors.index.json":
        "cf2689739828b9b77b7c09f66bc400d147541377f0b58fd6871f826cf4c16010",
    "tokenizer.json":
        "eb883de2de5adc5113f1f02b54830a0ea7cd6ef191cde65c41aceb3737d4d1c1",
    "tokenizer_config.json":
        "b4d632e1239569fb1829bf0bfa3c674fa54f22c42e9cb2669d77c438d4b4e02c",
    "chat_template.jinja":
        "44d5f08f3f72b837eaad09f13a54c1f9f4eb58d75240334548b7fd52a5437fa5",
}

# Weight files: (size in bytes, SHA-256). Hashing 9 GB on every launch is
# too slow, so the launch-time check is size + the download metadata's
# recorded SHA-256; the full hash runs once, right after a download.
MODEL_WEIGHTS = {
    "model.safetensors": (
        9309834930,
        "2f7965264c360b38180885006944aa16bd1de20f4e6cff79f6473bfcf8ae3d5a",
    ),
}

# ---------------------------------------------------------------------------
# Audio codec (loaded by the model's remote code via config.audio_tokenizer_id)
# ---------------------------------------------------------------------------
CODEC_ID = "bosonai/higgs-audio-v2-tokenizer"
CODEC_REVISION = "815a03f1b57dcb5ae918db415f22cd0c8a6f0f54"
CODEC_DIR_NAME = "higgs-audio-v2-tokenizer"

CODEC_FILE_SHA256 = {
    "config.json":
        "eefb20806f7104e77c9a5277c9df0f9bb8826b08eb1d4e8ab2b9829b6ef9fac1",
}

CODEC_WEIGHTS = {
    "model.safetensors": (
        805665628,
        "fe7c5e8785e0a05833e1bfc3e002ec7f55af21e306b2e7154a448c1f54ccfb0d",
    ),
}

_CHUNK = 4 * 1024 * 1024


def sha256_file(path):
    """Return the hex SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _download_metadata_sha(directory, filename):
    """Return the SHA-256 that huggingface_hub recorded for a local_dir file.

    ``hf_hub_download(local_dir=...)`` writes
    ``<dir>/.cache/huggingface/download/<file>.metadata`` with three lines:
    commit hash, etag, timestamp. For LFS files the etag is the file's
    SHA-256. Returns ``None`` when there is no usable metadata.
    """
    meta = os.path.join(directory, ".cache", "huggingface", "download",
                        filename + ".metadata")
    try:
        with open(meta, "r", encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    if len(lines) < 2:
        return None
    etag = lines[1].strip().strip('"').lower()
    return etag if len(etag) == 64 else None


def check_small_files(directory, expected):
    """Return ``[(filename, problem)]`` for files that are missing or differ.

    ``problem`` is ``"missing"`` or ``"hash mismatch"``.
    """
    problems = []
    for name, want in sorted(expected.items()):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            problems.append((name, "missing"))
            continue
        try:
            got = sha256_file(path)
        except OSError:
            problems.append((name, "unreadable"))
            continue
        if got != want:
            problems.append((name, "hash mismatch"))
    return problems


VERIFIED_MARKER = ".guineo_verified.json"


def _read_marker(directory):
    path = os.path.join(directory, VERIFIED_MARKER)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _marker_sha(directory, name, stat):
    """SHA-256 from our own marker, valid only for the same size + mtime."""
    entry = _read_marker(directory).get(name)
    if not isinstance(entry, dict):
        return None
    if entry.get("size") != stat.st_size or entry.get("mtime_ns") != stat.st_mtime_ns:
        return None
    sha = entry.get("sha256")
    return sha if isinstance(sha, str) and len(sha) == 64 else None


def _record_marker(directory, name, stat, sha):
    """Remember a full-hash result so later launches stay fast."""
    data = _read_marker(directory)
    data[name] = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                  "sha256": sha}
    path = os.path.join(directory, VERIFIED_MARKER)
    tmp = path + ".tmp-{0}".format(os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def check_weights(directory, expected, full_hash=False, allow_full_hash=True,
                  record=False):
    """Return ``[(filename, problem)]`` for weight files that fail the check.

    * The size must always match.
    * ``full_hash=True``: the file is hashed completely.
    * Otherwise the SHA-256 recorded by the download metadata, or by our
      own marker (same size + mtime), must equal the pinned one. When
      neither exists the file is hashed completely if ``allow_full_hash``
      (bootstrap), or accepted on size alone if not (the model loader,
      which must stay fast).
    * ``record=True`` stores a successful full hash in the marker file.
    """
    problems = []
    for name, (size, want) in sorted(expected.items()):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            problems.append((name, "missing"))
            continue
        try:
            stat = os.stat(path)
        except OSError:
            problems.append((name, "unreadable"))
            continue
        if stat.st_size != size:
            problems.append((name, "size mismatch"))
            continue
        if not full_hash:
            recorded = (_download_metadata_sha(directory, name)
                        or _marker_sha(directory, name, stat))
            if recorded is not None:
                if recorded != want:
                    problems.append((name, "revision mismatch"))
                continue
            if not allow_full_hash:
                continue
        try:
            got = sha256_file(path)
        except OSError:
            problems.append((name, "unreadable"))
            continue
        if got != want:
            problems.append((name, "hash mismatch"))
        elif record:
            _record_marker(directory, name, stat, got)
    return problems


def check_model_dir(directory, **kwargs):
    """All problems of the model directory (small files + weights)."""
    return (check_small_files(directory, MODEL_FILE_SHA256)
            + check_weights(directory, MODEL_WEIGHTS, **kwargs))


def check_codec_dir(directory, **kwargs):
    """All problems of the codec directory (config + weights)."""
    return (check_small_files(directory, CODEC_FILE_SHA256)
            + check_weights(directory, CODEC_WEIGHTS, **kwargs))


def codec_dir_for(model_dir):
    """The codec directory that sits next to the model directory."""
    return os.path.join(os.path.dirname(os.path.abspath(model_dir)),
                        CODEC_DIR_NAME)
