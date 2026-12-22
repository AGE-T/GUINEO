"""
GUINEO — Mix & Master "Mixed" playback in short windows (2026-12-18).

The mixed preview used to render the whole chapter (24–35 min on a real
book, about a minute) before the first sound, and again after every
change. Here playback starts after one short window:

* :func:`chapter_gain_db` — the master gain to the preset target, from
  ONE pass over the voice (voice balance and master EQ applied), cached
  on disk. The music is left out of this level: under the voice and
  ducked it moves the integrated level by a fraction of a dB; the export
  still measures the full mix.
* :class:`WindowSource` — renders any [t, t + dur) of the chapter exactly
  like the full chain (speech, voice balance, music with ducking, EQ,
  gain, true-peak limiter), with context before and after the window so
  the joins are seamless; recent windows are kept.
* :class:`WindowPlayer` — a sounddevice stream fed by a thread that
  renders ahead of the playhead.
"""

from __future__ import annotations

import collections
import hashlib
import json
import math
import os
import threading
import time
from typing import Any, Callable, Dict, Optional, Sequence

import numpy as np

SR = 48000
FIRST_WINDOW_S = 6.0         # the first window is short: sound starts soon
WINDOW_S = 20.0
CONTEXT_S = 1.0              # rendered before a window (EQ, limiter, ducking)
LOOKAHEAD_S = 0.06           # rendered after it (resampler, limiter)
AHEAD_S = 45.0               # rendered ahead of the playhead
LEVEL_VERSION = 1
SAMPLE_BLOCKS = 12           # quick level estimate: 12 × 10 s of the voice


# ---------------------------------------------------------------------------
# Chapter level (one voice pass, cached)
# ---------------------------------------------------------------------------
def _level_key(speech_path: str, speech_s: float, segs, master: Dict,
               channels: int) -> str:
    from engine.mastering import _file_key, master_eq, preset_mode
    payload = json.dumps([LEVEL_VERSION, _file_key(speech_path),
                          round(float(speech_s), 3),
                          [list(map(float, s)) for s in (segs or [])],
                          master_eq(master), preset_mode(master),
                          int(channels)], sort_keys=True, default=str)
    return hashlib.sha1(payload.encode()).hexdigest()[:24]


def cached_level(speech_path, speech_s, segs, master, channels,
                 cache_dir) -> Optional[float]:
    if not cache_dir or not speech_path:
        return None
    try:
        key = _level_key(speech_path, speech_s, segs, master, channels)
        with open(os.path.join(cache_dir, "level_" + key + ".json"),
                  encoding="utf-8") as f:
            return float(json.load(f)["level"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def chapter_level(speech_path: str, speech_s: float, segs, master: Dict,
                  channels: int = 1, cache_dir: Optional[str] = None,
                  chunk_s: float = 30.0, sample_blocks: int = 0
                  ) -> Optional[float]:
    """Integrated loudness (LUFS presets) or RMS dB of the voice after
    voice balance and master EQ — None when the preset has no target.

    ``sample_blocks`` > 0: a quick estimate from that many evenly spaced
    10 s pieces (not cached)."""
    from engine import loudness as L
    from engine.eq import apply_eq
    from engine.mastering import (MODE_LUFS, master_eq, preset_mode,
                                  segment_envelope)
    mode = preset_mode(master)
    if mode is None or not speech_path:
        return None
    path = None
    if sample_blocks:
        cache_dir = None
    if cache_dir:
        hit = cached_level(speech_path, speech_s, segs, master, channels,
                           cache_dir)
        if hit is not None:
            return hit
        key = _level_key(speech_path, speech_s, segs, master, channels)
        path = os.path.join(cache_dir, "level_" + key + ".json")
    import soundfile as sf
    eq = master_eq(master)
    if sample_blocks and speech_s > sample_blocks * 10.0 * 2:
        meter = L.StreamMeter(SR)
        step = speech_s / float(sample_blocks)
        from engine.music_mix import _read_mono, _resample
        for k in range(sample_blocks):
            t0 = (k + 0.5) * step - 5.0
            x, sr = _read_mono(speech_path, t0 - 1.0, 11.0)
            if segs:
                x = x * segment_envelope(segs, t0 - 1.0, len(x), sr)
            if eq is not None:
                x = apply_eq(x, sr, eq)
            meter.add(x[sr:])          # the first second was EQ context
            # (pieces are joined in the meter; their few seams do not
            # move a 400 ms-gated integrated level measurably)
        res = meter.result()
        level = res["integrated" if mode == MODE_LUFS else "rms"]
        if not math.isfinite(level):
            return None
        if channels == 2 and mode == MODE_LUFS:
            level += 10 * math.log10(2.0)
        return level
    with sf.SoundFile(speech_path) as f:
        sr = f.samplerate
        meter = L.StreamMeter(sr)
        n = int(chunk_s * sr)
        t0, ctx = 0.0, None
        limit = int(round(speech_s * sr))
        read = 0
        while read < limit:
            x = f.read(min(n, limit - read), dtype="float32",
                       always_2d=True)
            if not len(x):
                break
            x = x.mean(axis=1) if x.shape[1] > 1 else x[:, 0]
            if segs:
                x = x * segment_envelope(segs, t0, len(x), sr)
            y = apply_eq(x, sr, eq, context=ctx) if eq is not None else x
            ctx = x[-sr:]
            meter.add(y)
            read += len(x)
            t0 += len(x) / float(sr)
    res = meter.result()
    level = res["integrated" if mode == MODE_LUFS else "rms"]
    if not math.isfinite(level):
        return None
    if channels == 2 and mode == MODE_LUFS:
        level += 10 * math.log10(2.0)     # the same voice on both sides
    if path:
        try:
            os.makedirs(cache_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"level": level}, f)
        except OSError:
            pass
    return level


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------
class WindowSource:
    """One chapter's mixed preview, rendered window by window."""

    def __init__(self, speech_path: Optional[str], speech_s: float,
                 track: Optional[Dict[str, Any]], app_root: str,
                 master: Optional[Dict[str, Any]], segs=None,
                 channels: int = 1, cache_dir: Optional[str] = None,
                 keep: int = 8, segs_fn: Optional[Callable] = None,
                 rendered_fn: Optional[Callable] = None):
        # rendered_fn(segs) -> the finished chapter's file ("Render all")
        # or None; when it is up to date the windows are read from it.
        self._rendered_fn = rendered_fn
        self.rendered_path: Optional[str] = None
        self._segs_fn = segs_fn          # voice balance, worked out lazily
        self.speech_path = speech_path
        self.duration_s = max(0.0, float(speech_s))
        self.track = track
        self.app_root = app_root
        self.master = master
        self.segs = segs
        self.channels = 2 if channels == 2 else 1
        self.cache_dir = cache_dir
        self._gain_db: Optional[float] = None
        self._windows: "collections.OrderedDict" = collections.OrderedDict()
        self._keep = keep
        self._lock = threading.Lock()

    @property
    def total_samples(self) -> int:
        return int(round(self.duration_s * SR))

    def prepare(self) -> None:
        """Voice-balance segments (may analyse the chapter once)."""
        fn, self._segs_fn = self._segs_fn, None
        if fn is not None:
            self.segs = fn()
        fn, self._rendered_fn = self._rendered_fn, None
        if fn is not None:
            self.rendered_path = fn(self.segs)

    def _read_rendered(self, i0: int, i1: int) -> Optional[np.ndarray]:
        """The window from the finished chapter; None: render it live."""
        try:
            import soundfile as sf
            with sf.SoundFile(self.rendered_path) as f:
                if f.samplerate != SR:
                    raise ValueError("another sample rate")
                f.seek(min(i0, f.frames))
                y = f.read(i1 - i0, dtype="float32", always_2d=True)
        except Exception:                    # noqa: BLE001
            self.rendered_path = None
            return None
        if len(y) < i1 - i0:
            y = np.concatenate([y, np.zeros((i1 - i0 - len(y), y.shape[1]),
                                            np.float32)])
        if self.channels == 1:
            return y.mean(axis=1) if y.shape[1] > 1 else y[:, 0]
        return y if y.shape[1] == 2 else np.repeat(y, 2, axis=1)

    def gain_db(self) -> float:
        """The master gain: from the cached exact voice level; the first
        time a quick estimate (sound starts at once) while the exact pass
        runs in the background for the next playback."""
        if self._gain_db is None:
            self.prepare()
            from engine.mastering import preset_mode
            g = 0.0
            self.estimated = False
            if self.master is not None and preset_mode(self.master):
                args = (self.speech_path, self.duration_s, self.segs,
                        self.master, self.channels)
                level = cached_level(*args, self.cache_dir)
                if level is None:
                    level = chapter_level(*args, sample_blocks=SAMPLE_BLOCKS)
                    if level is not None and self.cache_dir:
                        self.estimated = True
                        threading.Thread(
                            target=chapter_level, args=args,
                            kwargs={"cache_dir": self.cache_dir},
                            name="mix-level", daemon=True).start()
                if level is not None:
                    g = float(self.master.get("target", -18.0)) - level
            self._gain_db = g
        return self._gain_db

    estimated = False

    def render(self, t: float, dur: float) -> np.ndarray:
        """Samples [round(t·SR), round((t+dur)·SR)) of the finished mix."""
        key = (round(t, 4), round(dur, 4))
        with self._lock:
            if key in self._windows:
                self._windows.move_to_end(key)
                return self._windows[key]
        from engine import loudness as L
        from engine.music_mix import render_chapter
        self.prepare()
        i0 = int(round(t * SR))
        i1 = min(self.total_samples, int(round((t + dur) * SR)))
        if i1 <= i0:
            return np.zeros((0, 2) if self.channels == 2 else 0, np.float32)
        if self.rendered_path:
            y = self._read_rendered(i0, i1)
            if y is not None:
                return y
        ctx = min(CONTEXT_S, t)
        start = t - ctx
        span = min(dur + ctx + LOOKAHEAD_S, self.duration_s - start)
        y, _ = render_chapter(self.speech_path, self.duration_s, self.track,
                              self.app_root, start, span, out_sr=SR,
                              speech_segments=self.segs,
                              limit=self.master is None,
                              channels=self.channels)
        if self.master is not None:
            from engine.eq import apply_eq
            from engine.mastering import master_eq
            eq = master_eq(self.master)
            if eq is not None:
                y = apply_eq(y, SR, eq)
            y = (y * np.float32(10 ** (self.gain_db() / 20.0))).astype(
                np.float32)
            y, _gr = L.true_peak_limit(
                y, SR, float(self.master.get("ceiling_db", -1.0)))
        a = int(round(start * SR))
        out = np.ascontiguousarray(y[i0 - a:i1 - a], dtype=np.float32)
        if len(out) < i1 - i0:                   # end of a short file
            pad = np.zeros(((i1 - i0 - len(out), 2) if out.ndim == 2
                            else i1 - i0 - len(out)), np.float32)
            out = np.concatenate([out, pad])
        with self._lock:
            self._windows[key] = out
            while len(self._windows) > self._keep:
                self._windows.popitem(last=False)
        return out


def window_plan(offset: float, total: float):
    """(start, duration) of the windows from ``offset``: a short first
    one, then :data:`WINDOW_S` each, aligned so the same windows come back
    after a small seek."""
    out = []
    t = max(0.0, offset)
    if t >= total:
        return out
    first = min(FIRST_WINDOW_S, total - t)
    out.append((t, first))
    t += first
    while t < total - 1e-9:
        d = min(WINDOW_S, total - t)
        out.append((t, d))
        t += d
    return out


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------
class WindowPlayer:
    """Plays a :class:`WindowSource` from an offset, rendering ahead.

    ``state``: "buffering" (waiting for audio), "playing", "ended",
    "error" (``error`` holds the message), "stopped"."""

    def __init__(self, source: WindowSource, offset: float,
                 device: Optional[int] = None, volume: float = 1.0,
                 stream_factory: Optional[Callable] = None):
        self.source = source
        self.offset = max(0.0, min(float(offset), source.duration_s))
        self.device = device
        self.volume = max(0.0, min(1.0, float(volume)))
        self.state = "buffering"
        self.error = ""
        self._queue: "collections.deque" = collections.deque()
        self._queued_s = 0.0
        self._played = 0                      # samples sent to the device
        self._cur = None
        self._cur_pos = 0
        self._done_rendering = False
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._stream = None
        self._stream_factory = stream_factory
        self._thread = threading.Thread(target=self._render_loop,
                                        name="mix-window-render",
                                        daemon=True)

    # ---- control ----------------------------------------------------
    def start(self) -> None:
        self._thread.start()
        try:
            self._open_stream()
        except Exception as exc:              # noqa: BLE001
            self.state = "error"
            self.error = "Could not open the audio output: {0}".format(exc)
            self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self.state not in ("error", "ended"):
            self.state = "stopped"
        s, self._stream = self._stream, None
        if s is not None:
            try:
                s.stop()
                s.close()
            except Exception:                 # noqa: BLE001
                pass

    def set_volume(self, volume: float) -> None:
        self.volume = max(0.0, min(1.0, float(volume)))

    @property
    def position_s(self) -> float:
        """Chapter time of what has been played."""
        return self.offset + self._played / float(SR)

    # ---- internals --------------------------------------------------
    def _open_stream(self) -> None:
        factory = self._stream_factory
        if factory is None:
            import sounddevice as sd
            factory = sd.OutputStream
        channels = self.source.channels
        try:
            self._stream = factory(samplerate=SR, channels=channels,
                                   dtype="float32", callback=self._callback,
                                   device=self.device, latency="high")
        except Exception:                     # noqa: BLE001
            if channels == 1:
                raise
            self._mono_out = True             # the device takes mono only
            self._stream = factory(samplerate=SR, channels=1,
                                   dtype="float32", callback=self._callback,
                                   device=self.device, latency="high")
        self._stream.start()

    _mono_out = False

    def _render_loop(self) -> None:
        try:
            for t, d in window_plan(self.offset, self.source.duration_s):
                while not self._stop.is_set():
                    with self._lock:
                        ahead = self._queued_s
                    if ahead < AHEAD_S:
                        break
                    time.sleep(0.05)
                if self._stop.is_set():
                    return
                y = self.source.render(t, d)
                with self._lock:
                    self._queue.append(y)
                    self._queued_s += len(y) / float(SR)
        except Exception as exc:              # noqa: BLE001
            self.error = "Could not render the preview: {0}".format(exc)
            self.state = "error"
            self._stop.set()
            return
        self._done_rendering = True

    def _callback(self, outdata, frames, _time, _status) -> None:
        out = outdata
        filled = 0
        stereo_src = self.source.channels == 2
        with self._lock:
            while filled < frames:
                if self._cur is None or self._cur_pos >= len(self._cur):
                    if not self._queue:
                        break
                    self._cur = self._queue.popleft()
                    self._cur_pos = 0
                take = min(frames - filled, len(self._cur) - self._cur_pos)
                chunk = self._cur[self._cur_pos:self._cur_pos + take]
                if stereo_src and self._mono_out:
                    chunk = chunk.mean(axis=1)
                if chunk.ndim == 1:
                    out[filled:filled + take, 0] = chunk * self.volume
                    if out.shape[1] > 1:
                        out[filled:filled + take, 1:] = \
                            out[filled:filled + take, :1]
                else:
                    out[filled:filled + take, :] = chunk * self.volume
                self._cur_pos += take
                self._queued_s -= take / float(SR)
                filled += take
            self._played += filled
        if filled < frames:
            out[filled:] = 0
            if self._done_rendering and not self._queue and (
                    self._cur is None or self._cur_pos >= len(self._cur)):
                if self.state in ("playing", "buffering"):
                    self.state = "ended"
            elif self.state == "playing":
                self.state = "buffering"      # waiting for the renderer
        elif self.state == "buffering":
            self.state = "playing"
