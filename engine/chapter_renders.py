"""
GUINEO — finished chapters kept on disk: "Render all" (2026-12-22).

``render_all`` runs every chapter through the export chain (voice
balance → music → EQ → preset target → true-peak limiter) and keeps the
result as 24-bit FLAC in ``projects/<id>/cache/renders``. The export and
the Mixed playback then read a finished chapter instead of rendering it
again, for as long as nothing that shapes its sound has changed; after an
edit only the chapters it touches are rendered.

What a stored chapter belongs to (:func:`render_key`): the speech file
(path, size, time), the music track with its files, the master settings,
the sample rate and the channels. The voice-balance gains are compared
separately: the voice levels are book-wide medians, so a new take in one
chapter moves every other chapter's gains by hundredths of a dB. A stored
chapter stays valid while each gain is within :data:`GAIN_TOLERANCE_DB`
(inaudible) — always against what was rendered, so it cannot drift.

Pure engine code (no Qt).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

RENDER_VERSION = 1           # raise when the chain's sound changes
GAIN_TOLERANCE_DB = 0.1
_BLOCK = 1 << 20


def project_render_dir(app_root: str, project: Any) -> str:
    return os.path.join(app_root, "projects", getattr(project, "id", "x"),
                        "cache", "renders")


def _file_sig(path: str) -> List[Any]:
    try:
        st = os.stat(path)
        return [os.path.normcase(os.path.abspath(path)), st.st_size,
                st.st_mtime_ns]
    except OSError:
        return [path, None, None]


def render_key(speech_path: str, duration_s: float,
               track: Optional[Dict[str, Any]], app_root: str, sr: int,
               master: Dict[str, Any], channels: int) -> str:
    """Everything that shapes the finished chapter, except the
    voice-balance gains (compared with a tolerance)."""
    from engine.combined_audio import ffmpeg_available
    from engine.mastering import master_eq, preset_mode
    from engine.music_mix import abs_path
    music = [_file_sig(abs_path(app_root, c.get("path", "")))
             for c in (track or {}).get("clips") or []]
    payload = [RENDER_VERSION, _file_sig(speech_path),
               round(float(duration_s), 3), track or None, music, int(sr),
               int(channels), ffmpeg_available(), master.get("preset"),
               preset_mode(master), master.get("target"),
               master.get("ceiling_db"), master_eq(master)]
    return hashlib.sha1(json.dumps(payload, sort_keys=True, default=str)
                        .encode()).hexdigest()[:20]


def _segs_list(segs) -> List[List[float]]:
    return [[float(v) for v in s] for s in (segs or [])]


def _same_gains(a, b) -> bool:
    if len(a) != len(b):
        return False
    return all(abs(x[0] - y[0]) < 1e-3 and abs(x[1] - y[1]) < 1e-3
               and abs(x[2] - y[2]) <= GAIN_TOLERANCE_DB + 1e-9
               for x, y in zip(a, b))


class RenderStore:
    """The finished chapters of one project. A chapter is a ``.flac`` and
    a ``.json`` (written last: without it the audio does not count)."""

    def __init__(self, folder: str):
        self.dir = folder

    @staticmethod
    def _stem(scene_id: str) -> str:
        return re.sub(r"[^A-Za-z0-9-]", "-", str(scene_id)) or "x"

    def _entries(self, scene_id: str) -> List[str]:
        head = self._stem(scene_id) + "_"
        try:
            return [f[:-5] for f in os.listdir(self.dir)
                    if f.endswith(".json") and
                    f.rsplit("_", 2)[0] + "_" == head]
        except OSError:
            return []

    def find(self, scene_id: str, key: str, segs
             ) -> Optional[Tuple[str, Dict[str, Any]]]:
        """(audio path, meta) of the stored chapter, or None."""
        want = _segs_list(segs)
        for name in self._entries(scene_id):
            if name.rsplit("_", 2)[1] != key:
                continue
            audio = os.path.join(self.dir, name + ".flac")
            try:
                with open(os.path.join(self.dir, name + ".json"),
                          encoding="utf-8") as f:
                    meta = json.load(f)
                if os.path.getsize(audio) == meta["bytes"] and \
                        _same_gains(meta["segs"], want):
                    return audio, meta
            except (OSError, ValueError, KeyError, TypeError, IndexError):
                continue
        return None

    def load(self, scene_id: str, key: str, segs
             ) -> Optional[Tuple[np.ndarray, Dict[str, Any]]]:
        """(samples, master report); None when missing or unreadable."""
        hit = self.find(scene_id, key, segs)
        if hit is None:
            return None
        import soundfile as sf
        try:
            y, sr = sf.read(hit[0], dtype="float32", always_2d=False)
        except Exception:                    # noqa: BLE001
            return None
        if len(y) != hit[1].get("frames") or sr != hit[1].get("sr"):
            return None
        return y, copy.deepcopy(hit[1]["report"])

    def save(self, scene_id: str, key: str, segs, y: np.ndarray, sr: int,
             report: Dict[str, Any]) -> str:
        """Keep a finished chapter; the older ones of this chapter go."""
        from engine.chapter_stream import open_scratch
        os.makedirs(self.dir, exist_ok=True)
        gains = _segs_list(segs)
        name = "{0}_{1}_{2}".format(
            self._stem(scene_id), key, hashlib.sha1(
                json.dumps(gains).encode()).hexdigest()[:8])
        audio = os.path.join(self.dir, name + ".flac")
        part = audio + ".part"
        try:
            with open_scratch(part, "w", samplerate=int(sr),
                              channels=2 if np.ndim(y) == 2 else 1,
                              subtype="PCM_24", format="FLAC") as f:
                for i in range(0, len(y), _BLOCK):
                    f.write(y[i:i + _BLOCK])
            os.replace(part, audio)
            meta = {"scene": str(scene_id), "sr": int(sr),
                    "frames": int(len(y)), "bytes": os.path.getsize(audio),
                    "segs": gains, "report": report}
            jpart = os.path.join(self.dir, name + ".json.part")
            with open(jpart, "w", encoding="utf-8") as f:
                json.dump(meta, f)
            os.replace(jpart, os.path.join(self.dir, name + ".json"))
        except BaseException:
            for p in (part, os.path.join(self.dir, name + ".json.part")):
                _remove(p)
            raise
        for old in self._entries(scene_id):
            if old != name:
                self._drop(old)
        return audio

    def _drop(self, name: str) -> None:
        # The .json first: audio still being played (locked on Windows)
        # then just waits for the next clean-up.
        _remove(os.path.join(self.dir, name + ".json"))
        _remove(os.path.join(self.dir, name + ".flac"))

    def clean(self, scene_ids: Sequence[str]) -> None:
        """Remove unfinished files and chapters no longer in the book."""
        keep = {self._stem(s) for s in scene_ids}
        try:
            files = os.listdir(self.dir)
        except OSError:
            return
        names = {f[:-5] for f in files if f.endswith(".json")}
        for f in files:
            stem, ext = os.path.splitext(f)
            if ext == ".part" or (ext == ".flac" and stem not in names):
                _remove(os.path.join(self.dir, f))
            elif ext == ".json" and stem.rsplit("_", 2)[0] not in keep:
                self._drop(stem)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# The whole book
# ---------------------------------------------------------------------------
def snapshot(chapters: Sequence[Any]) -> List[Any]:
    """The chapters with their own copy of the music track, so edits made
    while they render do not reach a half-rendered chapter."""
    out = []
    for c in chapters:
        scene = copy.copy(c.scene)
        scene.music_track = copy.deepcopy(
            getattr(c.scene, "music_track", None) or {})
        for name in ("audio_assets", "narration_blocks"):
            setattr(scene, name, list(getattr(c.scene, name, None) or []))
        c = copy.copy(c)
        c.scene = scene
        out.append(c)
    return out


def _plan(chapters, opts, app_root, loudness_cache, cancel):
    from engine import audiobook_export as X
    opts = X.resolved_options(opts, chapters, app_root)
    sr = X.ACX_SR if opts.profile == X.PROFILE_ACX else X.EXPORT_SR
    segs = X.book_segments(chapters, opts.master, loudness_cache, cancel)
    return opts, sr, segs


def rendered_scenes(chapters: Sequence[Any], opts, app_root: str,
                    store: RenderStore, loudness_cache: Optional[str] = None,
                    cancel: Optional[Callable[[], bool]] = None
                    ) -> Dict[str, bool]:
    """{scene id: is its stored chapter up to date} for these settings."""
    if not chapters:
        return {}
    from engine import audiobook_export as X
    opts, sr, segs = _plan(chapters, opts, app_root, loudness_cache, cancel)
    return {c.scene.id: store.find(c.scene.id, render_key(
        c.speech_path, c.duration_s, X._track_for(c), app_root, sr,
        opts.master, opts.n_channels), segs.get(c.scene.id)) is not None
        for c in chapters}


def render_all(chapters: Sequence[Any], opts, app_root: str,
               store: RenderStore, loudness_cache: Optional[str] = None,
               progress: Optional[Callable[[int, int, str], None]] = None,
               cancel: Optional[Callable[[], bool]] = None
               ) -> Dict[str, Any]:
    """Render every chapter that is not up to date, several at once.
    ``progress(done, total, scene_id)`` counts the chapters to render
    (``scene_id`` "" at the start). Cancelling raises ``ExportCancelled``;
    the chapters finished until then are kept."""
    from engine import audiobook_export as X
    stop = cancel or (lambda: False)
    say = progress or (lambda *_a: None)
    if not chapters:
        raise X.ExportError("No chapter has audio to render.")
    chapters = snapshot(chapters)
    store.clean([c.scene.id for c in chapters])
    opts, sr, segs = _plan(chapters, opts, app_root, loudness_cache, stop)
    nch = opts.n_channels

    def key_of(c):
        return render_key(c.speech_path, c.duration_s, X._track_for(c),
                          app_root, sr, opts.master, nch)
    todo = [(i, c, key_of(c)) for i, c in enumerate(chapters, 1)]
    todo = [(i, c, k) for i, c, k in todo
            if store.find(c.scene.id, k, segs.get(c.scene.id)) is None]
    total = len(todo)
    say(0, total, "")
    if not todo:
        return {"rendered": 0, "kept": len(chapters)}
    os.makedirs(store.dir, exist_ok=True)
    # 24-bit FLAC of speech takes well under this.
    need = int(sum(c.duration_s for _i, c, _k in todo) * sr * nch * 3 * 0.8)
    free = shutil.disk_usage(store.dir).free
    if free < need + (1 << 30):
        raise X.ExportError(
            "Not enough free disk space to render all chapters: about "
            "{0:.1f} GB needed, {1:.1f} GB free.".format(
                need / 1e9 + 1, free / 1e9))
    sources = X.SourceCache(os.path.join(store.dir, ".work"), sr,
                            X.ffmpeg_available(), nch)
    abort = threading.Event()

    def halted():
        return abort.is_set() or stop()

    def one(i, c, key):
        if halted():
            raise X.ExportCancelled()
        gains = segs.get(c.scene.id)
        y, report = X.render_final(c, app_root, sr, opts.master, gains,
                                   index=i, sources=sources, channels=nch,
                                   cancel=halted)
        # A speech or music file replaced meanwhile: not this render's key.
        if key_of(c) == key:
            store.save(c.scene.id, key, gains, y, sr, report)
        return c.scene.id

    done = 0
    try:
        with ThreadPoolExecutor(min(X.EXPORT_WORKERS, total),
                                thread_name_prefix="render-all") as ex:
            futures = [ex.submit(one, *t) for t in todo]
            try:
                for f in as_completed(futures):
                    sid = f.result()
                    done += 1
                    say(done, total, sid)
            except BaseException:
                abort.set()
                for f in futures:
                    f.cancel()
                raise
    finally:
        sources.close()
    return {"rendered": done, "kept": len(chapters) - total}
