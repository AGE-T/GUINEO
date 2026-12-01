"""P3.46.1 (audit C4) — crash-safe JSON persistence.

Before P3.46.1 every persistent JSON file (``project.json``, scene files,
voice ``profile.json``, history entries, presets, dialogue scenes) was
written with ``open(path, "w")`` + ``json.dump``. A crash, power loss or
full disk mid-write left a truncated file; the loaders logged the parse
error and silently dropped the object (a whole project with every scene
vanished from the list).

This module provides:

* :func:`atomic_write_text` / :func:`atomic_write_json` — the content is
  serialised FIRST (a serialisation error never touches the disk), written
  to a unique temp file in the SAME directory, flushed and ``fsync``-ed,
  and only then ``os.replace``-d over the target. A reader therefore sees
  either the complete old file or the complete new file, never a torn one.
  With ``backup=True`` the previous version is kept as ``<path>.bak`` —
  but only when it is itself valid, so a corrupt file never overwrites a
  good backup.
* :func:`load_json_with_backup` — reads ``<path>``; if it is missing,
  unreadable, not valid JSON (or not an object when ``expect_dict``) and a
  valid ``<path>.bak`` exists, the backup is returned and the recovery is
  RECORDED so the UI can tell the user (:func:`drain_recovered_files`).

Temp files are named ``<path>.tmp-<pid>-<hex>`` so directory scanners that
filter on ``.json`` / ``.yaml`` never pick them up.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from typing import Any, Callable, List, Optional, Tuple

from engine.logger import get_logger

logger = get_logger("atomic_io")

BACKUP_SUFFIX = ".bak"
_TMP_MARKER = ".tmp-"

# os.replace on Windows fails with PermissionError while another process
# (antivirus, indexer, a second reader) briefly holds the target open.
_REPLACE_RETRIES = 6
_REPLACE_RETRY_DELAY_S = 0.05

_recovered_lock = threading.Lock()
_recovered: List[str] = []


# ----------------------------------------------------------------------
# Low-level helpers
# ----------------------------------------------------------------------
def _fsync_dir(directory: str) -> None:
    """Best-effort directory fsync so the rename itself is durable (POSIX;
    a no-op on Windows where directories cannot be opened)."""
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _replace_with_retry(src: str, dst: str) -> None:
    for attempt in range(_REPLACE_RETRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _REPLACE_RETRIES - 1:
                raise
            time.sleep(_REPLACE_RETRY_DELAY_S * (attempt + 1))


def _write_temp(directory: str, base: str, data: bytes) -> str:
    tmp_path = os.path.join(directory, "{0}{1}{2}-{3}".format(
        base, _TMP_MARKER, os.getpid(), uuid.uuid4().hex[:8]))
    with open(tmp_path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    return tmp_path


def _is_valid_json(raw: bytes) -> bool:
    try:
        json.loads(raw.decode("utf-8"))
        return True
    except Exception:
        return False


def _refresh_backup(path: str, validate: Optional[Callable[[bytes], bool]]
                    ) -> None:
    """Copy the CURRENT ``path`` to ``path.bak`` (atomically) when it is
    valid. Failures are logged, never raised: a missing backup must not
    block the primary save."""
    try:
        with open(path, "rb") as handle:
            current = handle.read()
    except OSError:
        return
    if not current:
        return
    if validate is not None and not validate(current):
        logger.warning("atomic_io: current %s is not valid — keeping the "
                       "existing backup instead of overwriting it.", path)
        return
    directory, base = os.path.split(path)
    tmp = None
    try:
        tmp = _write_temp(directory, base + BACKUP_SUFFIX, current)
        _replace_with_retry(tmp, path + BACKUP_SUFFIX)
        tmp = None
    except OSError as exc:
        logger.warning("atomic_io: could not refresh backup of %s: %s",
                       path, exc)
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass


# ----------------------------------------------------------------------
# Public write API
# ----------------------------------------------------------------------
def atomic_write_text(path: str, text: str, *, backup: bool = False,
                      validate: Optional[Callable[[bytes], bool]] = None
                      ) -> None:
    """Atomically replace ``path`` with ``text`` (UTF-8).

    Raises ``OSError`` when the new content could not be written; the
    previous file is then left untouched.
    """
    payload = text.encode("utf-8")
    directory, base = os.path.split(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    if backup and os.path.isfile(path):
        _refresh_backup(path, validate)
    tmp = _write_temp(directory, base, payload)
    try:
        _replace_with_retry(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass
    _fsync_dir(directory)


def atomic_write_json(path: str, data: Any, *, backup: bool = False,
                      indent: int = 2) -> None:
    """Serialise ``data`` and atomically replace ``path`` with it.

    Serialisation happens before any disk access, so a non-serialisable
    object raises ``TypeError``/``ValueError`` with the old file intact.
    """
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    atomic_write_text(path, text, backup=backup, validate=_is_valid_json)


# ----------------------------------------------------------------------
# Public read API
# ----------------------------------------------------------------------
def _read_json(path: str, expect_dict: bool) -> Any:
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        data = json.load(handle)
    if expect_dict and not isinstance(data, dict):
        raise ValueError("root is not a JSON object")
    return data


def load_json_with_backup(path: str, *, expect_dict: bool = True
                          ) -> Tuple[Any, bool]:
    """Load ``path``; fall back to ``path.bak`` when the primary is unusable.

    Returns ``(data, from_backup)``. Raises the PRIMARY error when neither
    file is usable (``FileNotFoundError`` when neither exists), so callers
    keep their existing error handling.
    """
    try:
        return _read_json(path, expect_dict), False
    except Exception as primary_exc:
        bak = path + BACKUP_SUFFIX
        if not os.path.isfile(bak):
            raise
        try:
            data = _read_json(bak, expect_dict)
        except Exception:
            raise primary_exc
        logger.warning("atomic_io: %s is unreadable (%s: %s) — RECOVERED "
                       "the previous version from %s", path,
                       type(primary_exc).__name__, primary_exc, bak)
        with _recovered_lock:
            if path not in _recovered:
                _recovered.append(path)
        return data, True


def drain_recovered_files() -> List[str]:
    """Return (and forget) the files restored from ``.bak`` since the last
    call — the UI shows them to the user once."""
    with _recovered_lock:
        items = list(_recovered)
        _recovered.clear()
    return items
