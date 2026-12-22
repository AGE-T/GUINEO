"""
GUINEO — long chapters rendered and mastered in chunks (2026-12-18).

The Mix & Master preview and the audiobook export used to build a whole
chapter in memory and master it there: ``render_chapter`` + ``master_finish``
keep several full-length copies (float32 mix, float64 K-weighting, the
limiter's gain curve...). A 24-minute chapter asked for over a gigabyte
at its peak, and the user saw "Unable to allocate 528 MiB" on a real
book.

For chapters longer than :data:`LONG_CHAPTER_S` the same chain runs in
:data:`CHUNK_S` windows instead, with only a few windows in memory:

1. ``render_chapter`` window by window (speech, voice balance, music,
   ducking — it already renders any [start, start + dur) window with
   context) into a float32 temp file, metered as it is written
   (``StreamMeter`` = ``measure`` on the joined signal);
2. EQ + gain to the preset target + true-peak limiter chunk by chunk
   (``master_file._write_whole`` — the chain "Master…" uses on whole
   books), with the same "limiter moved the level > 0.5 dB → once more"
   rule as ``master_finish``.

Shorter chapters keep the whole-array path unchanged.
"""

from __future__ import annotations

import math
import os
import shutil
import tempfile
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

import numpy as np

LONG_CHAPTER_S = 600.0       # longer than this: chunked
CHUNK_S = 30.0
OVERLAP_S = 0.05            # rendered past each window, then trimmed


def is_long(duration_s: float) -> bool:
    return float(duration_s or 0.0) > LONG_CHAPTER_S


def open_scratch(path: str, mode: str = "w", **kw):
    """A ``SoundFile`` for temporary and cache files. ``SoundFile.close``
    normally waits until the data is physically on the disk (on a busy
    disk that took half of the render time); a scratch file does not need
    it. The file is complete after closing either way."""
    import soundfile as sf

    class _Scratch(sf.SoundFile):
        def flush(self):
            pass
    return _Scratch(path, mode, **kw)


def _never() -> bool:
    return False


def _quiet(*_a) -> None:
    pass


def render_master_to_file(speech_path: Optional[str], speech_s: float,
                          track: Optional[Dict[str, Any]], app_root: str,
                          dest: str, sr: int,
                          master: Optional[Dict[str, Any]],
                          speech_segments: Optional[Sequence] = None,
                          channels: int = 1, subtype: str = "PCM_16",
                          chunk_s: float = CHUNK_S,
                          cancel: Optional[Callable[[], bool]] = None,
                          ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """Render ``speech_s`` seconds of the chapter mix into ``dest`` (WAV,
    ``subtype``), mastered with ``master`` (None: the −1 dBFS safety
    limiter only, as the preview without a master chain).

    Returns ``(mix report, master report or None)`` — the same keys as
    ``render_chapter`` / ``master_finish`` give. ``cancel()`` True stops
    between two windows (``MasterCancelled``)."""
    from engine import loudness as L
    from engine.music_mix import render_chapter
    nch = 2 if channels == 2 else 1
    stop = cancel or _never
    total = max(0.0, float(speech_s))
    mix_report = {"limiter": False, "clips": 0, "speech_over": False}

    def windows():
        t = 0.0
        while t < total - 1e-9:
            if stop():
                from engine.master_file import MasterCancelled
                raise MasterCancelled()
            dur = min(chunk_s, total - t)
            # Rendered a little past the window's end and trimmed: the
            # resampler then sees the next samples, so the join is the
            # same as in one long render (no held sample at the seam).
            y, rep = render_chapter(speech_path, speech_s, track, app_root,
                                    t, min(dur + OVERLAP_S, total - t),
                                    out_sr=sr,
                                    speech_segments=speech_segments,
                                    limit=master is None, channels=nch)
            y = y[:int(round((t + dur) * sr)) - int(round(t * sr))]
            mix_report["limiter"] |= bool(rep.get("limiter"))
            mix_report["speech_over"] |= bool(rep.get("speech_over"))
            mix_report["clips"] = max(mix_report["clips"],
                                      int(rep.get("clips", 0)))
            yield y
            t += dur

    if master is None:
        with open_scratch(dest, "w", samplerate=sr, channels=nch,
                          subtype=subtype, format="WAV") as f:
            for y in windows():
                f.write(y)
        return mix_report, None

    from engine.eq import apply_eq, describe as describe_eq
    from engine.master_file import _write_whole
    from engine.mastering import (MODE_LUFS, checks, master_eq,
                                  preset_mode)
    eq = master_eq(master)
    mode = preset_mode(master)
    ceiling = float(master.get("ceiling_db", -1.0))
    work = tempfile.mkdtemp(prefix="ss_chapter_")
    try:
        raw = os.path.join(work, "mix.wav")
        before_m = L.StreamMeter(sr)
        eq_m = (L.StreamMeter(sr, true_peak=False) if eq is not None
                else before_m)
        ctx = None
        with open_scratch(raw, "w", samplerate=sr, channels=nch,
                          subtype="FLOAT", format="WAV") as f:
            for y in windows():
                f.write(y)
                before_m.add(y)
                if eq is not None:
                    eq_m.add(apply_eq(y, sr, eq, context=ctx))
                    ctx = y[-sr:]
        report: Dict[str, Any] = {"preset": master.get("preset"),
                                  "before": before_m.result()}
        if eq is not None:
            report["eq"] = describe_eq(eq)
        gain_db = 0.0
        if mode is not None:
            src = eq_m.result() if eq is not None else report["before"]
            level = src["integrated" if mode == MODE_LUFS else "rms"]
            if math.isfinite(level):
                gain_db = float(master.get("target", -18.0)) - level
        after, gr = _write_whole(raw, dest, sr, eq, gain_db, ceiling,
                                 _quiet, stop, max(1.0, total), 0.0, 1.0,
                                 nch, subtype=subtype, opener=open_scratch)
        if mode is not None and gr > 0:
            moved = after["integrated" if mode == MODE_LUFS else "rms"] - \
                float(master.get("target"))
            if abs(moved) > 0.5:
                gain_db -= moved
                after, gr = _write_whole(raw, dest, sr, eq, gain_db, ceiling,
                                         _quiet, stop, max(1.0, total),
                                         0.0, 1.0, nch, subtype=subtype, opener=open_scratch)
        report["gain_db"] = gain_db
        report["limiter_db"] = gr
        report["after"] = after
        report["checks"] = checks(after, master)
        report["chunked"] = True
        return mix_report, report
    finally:
        shutil.rmtree(work, ignore_errors=True)


def read_float(path: str) -> np.ndarray:
    """The file as float32: 1-D mono or (n, 2)."""
    import soundfile as sf
    y, _sr = sf.read(path, dtype="float32", always_2d=False)
    return y


def measure_lean(y: np.ndarray, sr: int, chunk_s: float = CHUNK_S
                 ) -> Dict[str, float]:
    """``loudness.measure`` of an array without its full-length float64
    copies (fed to a ``StreamMeter`` in slices)."""
    from engine import loudness as L
    m = L.StreamMeter(sr)
    step = max(1, int(chunk_s * sr))
    for i in range(0, len(y), step):
        m.add(y[i:i + step])
    return m.result()
