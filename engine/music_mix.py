"""Scene music: import, clip placement, ducking and the mix renderer
(MIX_AND_MASTER_DESIGN.md §4 step 2, §13.2–13.5; T2).

Pure numpy / soundfile, no Qt. Decisions it implements (2026-12-01):
music belongs to the Scene; clips never leave their Scene and never
overlap; auto-place with equal free gaps or snapped to block starts;
music gain −14 dB re. source by default; files are copied into the
project (``projects/<id>/music/``); speech is never changed — a safety
limiter at the end only acts on overs and reports it.

Track (``Scene.music_track``)::

    {"gain_db": -14.0,
     "duck": {"depth_db": -12.0, "attack_ms": 150, "release_ms": 600,
              "threshold_db": -35.0},
     "clips": [{"id", "path", "name", "source_s", "start_s", "length_s",
                "in_s", "gain_db", "fade_in_s", "fade_out_s", "loop"}]}

``path`` is app-root-relative POSIX; times are Scene-relative seconds.
"""
from __future__ import annotations

import os
import shutil
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

DEFAULT_MUSIC_GAIN_DB = -14.0
DEFAULT_DUCK = {"depth_db": -12.0, "attack_ms": 150.0, "release_ms": 600.0,
                "threshold_db": -35.0}
DEFAULT_FADE_IN_S = 2.0
DEFAULT_FADE_OUT_S = 3.0
FRAME_S = 0.02                      # control rate of the ducking (50 Hz)
HANGOVER_S = 0.25                   # speech stays "active" this long
LIMIT_CEILING = 10 ** (-1.0 / 20)   # −1 dBFS safety ceiling
PREVIEW_SR = 48000

PLACE_EQUAL = "equal"
PLACE_BLOCKS = "blocks"

MUSIC_EXTS = (".mp3", ".wav", ".flac", ".ogg", ".aif", ".aiff")


class PlacementError(ValueError):
    """The clips do not fit into the Scene."""


# ---------------------------------------------------------------------------
# Track / clip model
# ---------------------------------------------------------------------------
def default_track(gain_db: float = DEFAULT_MUSIC_GAIN_DB) -> Dict[str, Any]:
    return {"gain_db": float(gain_db), "duck": dict(DEFAULT_DUCK),
            "clips": []}


def ensure_track(scene: Any, gain_db: float = DEFAULT_MUSIC_GAIN_DB
                 ) -> Dict[str, Any]:
    """The Scene's track, created (and normalised) when missing."""
    track = getattr(scene, "music_track", None)
    if not isinstance(track, dict) or not track:
        track = default_track(gain_db)
        scene.music_track = track
    track.setdefault("gain_db", float(gain_db))
    duck = track.setdefault("duck", {})
    for k, v in DEFAULT_DUCK.items():
        duck.setdefault(k, v)
    track.setdefault("clips", [])
    return track


def clips_of(scene: Any) -> List[Dict[str, Any]]:
    track = getattr(scene, "music_track", None) or {}
    return [c for c in (track.get("clips") or []) if isinstance(c, dict)]


def new_clip(path: str, name: str, source_s: float,
             start_s: float = 0.0) -> Dict[str, Any]:
    return {"id": uuid.uuid4().hex[:10], "path": path, "name": name,
            "source_s": float(source_s), "start_s": float(start_s),
            "length_s": float(source_s), "in_s": 0.0, "gain_db": 0.0,
            "fade_in_s": min(DEFAULT_FADE_IN_S, source_s / 4.0),
            "fade_out_s": min(DEFAULT_FADE_OUT_S, source_s / 4.0),
            "loop": False}


def clip_end(clip: Dict[str, Any]) -> float:
    return float(clip.get("start_s", 0.0)) + float(clip.get("length_s", 0.0))


def max_length(clip: Dict[str, Any]) -> float:
    """Longest the clip may be: the rest of the source, unless looped."""
    if clip.get("loop"):
        return float("inf")
    return max(0.1, float(clip.get("source_s", 0.0))
               - float(clip.get("in_s", 0.0)))


def clamp_clip(clip: Dict[str, Any], scene_s: float) -> Dict[str, Any]:
    """Keep the clip inside its Scene (decision 2026-12-01)."""
    scene_s = max(0.1, float(scene_s))
    length = min(float(clip.get("length_s", 0.0)), max_length(clip), scene_s)
    clip["length_s"] = max(0.1, length)
    clip["start_s"] = max(0.0, min(float(clip.get("start_s", 0.0)),
                                   scene_s - clip["length_s"]))
    half = clip["length_s"] / 2.0
    clip["fade_in_s"] = max(0.0, min(float(clip.get("fade_in_s", 0)), half))
    clip["fade_out_s"] = max(0.0, min(float(clip.get("fade_out_s", 0)), half))
    return clip


def overlaps(clips: Sequence[Dict[str, Any]]) -> bool:
    ordered = sorted(clips, key=lambda c: c.get("start_s", 0.0))
    return any(clip_end(a) > float(b.get("start_s", 0.0)) + 1e-6
               for a, b in zip(ordered, ordered[1:]))


def move_clip(clips: List[Dict[str, Any]], clip: Dict[str, Any],
              start_s: float, scene_s: float) -> float:
    """Move ``clip`` to ``start_s`` without overlapping its neighbours
    or leaving the Scene; returns the start actually used."""
    others = sorted((c for c in clips if c is not clip),
                    key=lambda c: c.get("start_s", 0.0))
    length = float(clip.get("length_s", 0.0))
    lo, hi = 0.0, max(0.0, scene_s - length)
    cur = float(clip.get("start_s", 0.0))
    for o in others:                      # neighbours of the CURRENT spot
        if clip_end(o) <= cur + 1e-6:
            lo = max(lo, clip_end(o))
        elif float(o.get("start_s", 0.0)) >= cur + length - 1e-6:
            hi = min(hi, float(o.get("start_s", 0.0)) - length)
    clip["start_s"] = max(lo, min(float(start_s), max(lo, hi)))
    return clip["start_s"]


def snap_time(t: float, points: Sequence[float], tolerance: float
              ) -> float:
    best = min(points, key=lambda p: abs(p - t), default=None)
    if best is not None and abs(best - t) <= tolerance:
        return best
    return t


def auto_place(clips: List[Dict[str, Any]], scene_s: float,
               mode: str = PLACE_EQUAL,
               block_starts: Sequence[float] = ()) -> None:
    """Place ``clips`` (in list order) inside the Scene (§13.3).

    ``equal``: equal free time before, between and after the clips.
    ``blocks``: the equal-gap ideal starts snapped to the nearest block
    start that keeps the order, never overlaps and stays inside; the
    ideal start is kept when no block start fits. Raises
    :class:`PlacementError` (and changes nothing) when the clips do not
    fit."""
    if not clips:
        return
    for c in clips:
        c["length_s"] = min(float(c.get("length_s", 0.0)), max_length(c))
    total = sum(float(c["length_s"]) for c in clips)
    if total > scene_s + 1e-6:
        raise PlacementError(
            "The music ({0:.0f} s) is longer than the chapter "
            "({1:.0f} s). Remove a clip or shorten one.".format(
                total, scene_s))
    gap = (scene_s - total) / (len(clips) + 1)
    ideal, t = [], gap
    for c in clips:
        ideal.append(t)
        t += float(c["length_s"]) + gap
    starts = list(ideal)
    if mode == PLACE_BLOCKS and block_starts:
        prev_end = 0.0
        for i, c in enumerate(clips):
            rest = sum(float(x["length_s"]) for x in clips[i + 1:])
            latest = scene_s - rest - float(c["length_s"])
            cands = sorted(block_starts, key=lambda b: abs(b - ideal[i]))
            chosen = next((b for b in cands if prev_end - 1e-6 <= b
                           <= latest + 1e-6), None)
            if chosen is None:
                chosen = min(max(ideal[i], prev_end), latest)
            starts[i] = chosen
            prev_end = chosen + float(c["length_s"])
    for c, s in zip(clips, starts):
        c["start_s"] = float(s)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
def music_duration(path: str) -> float:
    import soundfile as sf
    info = sf.info(path)
    return float(info.frames) / float(info.samplerate or 1)


def project_music_dir(app_root: str, project: Any) -> str:
    return os.path.join(app_root, "projects", getattr(project, "id", "x"),
                        "music")


def import_music(src: str, app_root: str, project: Any
                 ) -> Tuple[str, float]:
    """Copy ``src`` into the project's music folder (decision 2026-12-01)
    and return (app-root-relative POSIX path, duration). An identical file
    already there (same name and size) is reused, a different file with
    the same name gets a numbered name."""
    if not os.path.splitext(src)[1].lower() in MUSIC_EXTS:
        raise ValueError("Unsupported music file: {0}".format(
            os.path.basename(src)))
    duration = music_duration(src)          # also validates the file
    dest_dir = project_music_dir(app_root, project)
    os.makedirs(dest_dir, exist_ok=True)
    base, ext = os.path.splitext(os.path.basename(src))
    dest = os.path.join(dest_dir, base + ext)
    n = 2
    while os.path.exists(dest):
        if os.path.getsize(dest) == os.path.getsize(src):
            break
        dest = os.path.join(dest_dir, "{0} ({1}){2}".format(base, n, ext))
        n += 1
    if not os.path.exists(dest):
        shutil.copy2(src, dest)
    try:
        rel = os.path.relpath(dest, app_root)
    except ValueError:                   # another drive: keep it absolute
        rel = os.path.abspath(dest)
    return rel.replace(os.sep, "/"), duration


def abs_path(app_root: str, rel: str) -> str:
    return rel if os.path.isabs(rel) else os.path.join(app_root, rel)


# ---------------------------------------------------------------------------
# Ducking
# ---------------------------------------------------------------------------
def frame_amplitude(samples, sr: int, frame_s: float = FRAME_S):
    """Peak |amplitude| per control frame."""
    import numpy as np
    n = max(1, int(round(sr * frame_s)))
    k = len(samples) // n
    if k == 0:
        return np.zeros(0, dtype=np.float32)
    from engine import dsp_native
    out = dsp_native.frame_peaks(samples, k, n)
    if out is not None:
        return out
    a = np.abs(np.asarray(samples[:k * n], dtype=np.float32)).reshape(k, n)
    return a.max(axis=1)


def amplitude_from_peaks(peaks):
    """Frame amplitude from cached min/max peaks (50 bins/s = FRAME_S)."""
    import numpy as np
    if peaks is None or not len(peaks):
        return np.zeros(0, dtype=np.float32)
    return np.maximum(np.abs(peaks[:, 0]), np.abs(peaks[:, 1]))


def speech_activity(amplitude, threshold_db: float = -35.0,
                    frame_s: float = FRAME_S, hangover_s: float = HANGOVER_S,
                    lookahead_s: float = 0.15):
    """Boolean speech activity per frame, with hangover after speech and
    look-ahead before it (so the music is already down when it starts)."""
    import numpy as np
    thr = 10 ** (threshold_db / 20.0)
    act = np.asarray(amplitude) > thr
    if not len(act):
        return act
    out = act.copy()
    hang = int(round(hangover_s / frame_s))
    ahead = int(round(lookahead_s / frame_s))
    idx = np.flatnonzero(act)
    for shift in range(1, hang + 1):
        j = idx + shift
        out[j[j < len(out)]] = True
    for shift in range(1, ahead + 1):
        j = idx - shift
        out[j[j >= 0]] = True
    return out


def duck_gain_db(activity, depth_db: float = -12.0,
                 attack_ms: float = 150.0, release_ms: float = 600.0,
                 frame_s: float = FRAME_S):
    """Music gain in dB per frame: ``depth_db`` under speech, 0 elsewhere,
    moving with linear ramps (attack going down, release coming back)."""
    import numpy as np
    n = len(activity)
    out = np.zeros(n, dtype=np.float32)
    if not n:
        return out
    depth = min(0.0, float(depth_db))
    down = abs(depth) / max(1.0, attack_ms / 1000.0 / frame_s) \
        if depth else 0.0
    up = abs(depth) / max(1.0, release_ms / 1000.0 / frame_s) \
        if depth else 0.0
    from engine import dsp_native
    native = dsp_native.duck(activity, depth, down, up)
    if native is not None:
        return native
    g = 0.0
    for i in range(n):
        target = depth if activity[i] else 0.0
        if g > target:
            g = max(target, g - down)
        elif g < target:
            g = min(target, g + up)
        out[i] = g
    return out


def duck_curve(peaks, duck: Optional[Dict[str, Any]] = None):
    """Ducking gain (dB per 20 ms frame) for a chapter from its cached
    peaks — what the timeline draws."""
    d = dict(DEFAULT_DUCK)
    d.update(duck or {})
    act = speech_activity(amplitude_from_peaks(peaks), d["threshold_db"],
                          lookahead_s=d["attack_ms"] / 1000.0)
    return duck_gain_db(act, d["depth_db"], d["attack_ms"], d["release_ms"])


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def _resample(x, sr_in: int, sr_out: int):
    """Linear-interpolation resampler (preview quality; the export
    resampler comes with T3/T4)."""
    import numpy as np
    if sr_in == sr_out or not len(x):
        return np.asarray(x, dtype=np.float32)
    from engine import dsp_native
    y = dsp_native.resample(x, sr_in / float(sr_out),
                            int(round(len(x) * sr_out / float(sr_in))))
    if y is not None:
        return y
    if np.ndim(x) == 2:
        return np.stack([_resample(x[:, c], sr_in, sr_out)
                         for c in range(x.shape[1])], axis=1)
    n_out = int(round(len(x) * sr_out / float(sr_in)))
    t = np.arange(n_out) * (sr_in / float(sr_out))
    return np.interp(t, np.arange(len(x)), x).astype(np.float32)


def _read_mono(path: str, start_s: float, dur_s: float):
    return _read(path, start_s, dur_s, 1)


def _read(path: str, start_s: float, dur_s: float, channels: int = 1):
    """Samples at the file's rate: 1-D mono (a stereo file is averaged)
    or, with ``channels`` = 2, (n, 2) — a mono file goes to both sides."""
    import numpy as np
    import soundfile as sf
    with sf.SoundFile(path) as f:
        sr = f.samplerate
        start = max(0, int(round(start_s * sr)))
        if start >= f.frames:
            shape = (0, 2) if channels == 2 else 0
            return np.zeros(shape, dtype=np.float32), sr
        f.seek(start)
        data = f.read(max(0, int(round(dur_s * sr))), dtype="float32",
                      always_2d=True)
    if channels == 2:
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        elif data.shape[1] > 2:
            data = data[:, :2]
        return np.ascontiguousarray(data, dtype=np.float32), sr
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    return mono.astype(np.float32), sr


def file_channels(path: str) -> int:
    """Channel count of an audio file (0 when it cannot be read)."""
    try:
        import soundfile as sf
        return int(sf.info(path).channels)
    except Exception:                      # noqa: BLE001
        return 0


CHANNELS_AUTO = "auto"
CHANNELS_MONO = "mono"
CHANNELS_STEREO = "stereo"
CHANNEL_MODES = (CHANNELS_AUTO, CHANNELS_MONO, CHANNELS_STEREO)
CHANNEL_LABELS = {
    CHANNELS_AUTO: "Auto \u2014 stereo when the music is stereo",
    CHANNELS_MONO: "Mono",
    CHANNELS_STEREO: "Stereo"}


def resolve_channels(mode: str, tracks: Sequence[Optional[Dict[str, Any]]],
                     app_root: str) -> int:
    """1 or 2. Auto = 2 when any music clip used is a stereo file (the
    voice is mono and stays in the centre either way)."""
    if mode == CHANNELS_STEREO:
        return 2
    if mode == CHANNELS_MONO:
        return 1
    for t in tracks:
        for c in clips_of(SimpleTrack(t)) if t else []:
            if file_channels(abs_path(app_root, c.get("path", ""))) >= 2:
                return 2
    return 1


def _clip_audio(clip: Dict[str, Any], app_root: str, rel_from: float,
                dur: float, out_sr: int, channels: int = 1):
    """``dur`` seconds of the clip's audio starting ``rel_from`` seconds
    into the clip (looping when asked), at ``out_sr`` — 1-D mono or
    (n, 2) stereo."""
    import numpy as np
    path = abs_path(app_root, clip.get("path", ""))
    in_s = float(clip.get("in_s", 0.0))
    src_len = max(0.1, float(clip.get("source_s", 0.0)) - in_s)
    pieces, t, left = [], rel_from, dur
    while left > 1e-4:
        pos = (t % src_len) if clip.get("loop") else t
        if pos >= src_len:
            break
        take = min(left, src_len - pos)
        data, sr = _read(path, in_s + pos, take, channels)
        data = _resample(data, sr, out_sr)
        if not len(data):
            break
        pieces.append(data)
        t += take
        left -= take
        if not clip.get("loop"):
            break
    n = int(round(dur * out_sr))
    out = np.zeros((n, 2) if channels == 2 else n, dtype=np.float32)
    if pieces:
        cat = np.concatenate(pieces)[:len(out)]
        out[:len(cat)] = cat
    return out


def _fade_envelope(clip: Dict[str, Any], rel_from: float, n: int,
                   sr: int):
    import numpy as np
    t = rel_from + np.arange(n) / float(sr)
    length = float(clip.get("length_s", 0.0))
    g = np.ones(n, dtype=np.float32)
    fi = float(clip.get("fade_in_s", 0.0))
    fo = float(clip.get("fade_out_s", 0.0))
    if fi > 0:
        g *= np.clip(t / fi, 0.0, 1.0)
    if fo > 0:
        g *= np.clip((length - t) / fo, 0.0, 1.0)
    return g


def safety_limit(x, sr: int, ceiling: float = LIMIT_CEILING,
                 release_s: float = 0.1):
    """Peak safety limiter: gain only where |x| would exceed the ceiling,
    computed on 1 ms blocks with one block of look-ahead and a linear
    release, then interpolated per sample. Returns (y, acted)."""
    import numpy as np
    if not len(x) or float(np.max(np.abs(x))) <= ceiling:
        return x, False
    blk = max(1, sr // 1000)
    rel = 1.0 / max(1.0, release_s * 1000.0)
    from engine import dsp_native
    done = dsp_native.safety_limit(x, blk, ceiling, rel)
    if done is not None:
        return done
    nb = -(-len(x) // blk)
    pad = np.zeros(nb * blk, dtype=np.float32)
    # Stereo: linked — one gain from the louder channel.
    pad[:len(x)] = np.max(np.abs(x), axis=1) if np.ndim(x) == 2 \
        else np.abs(x)
    peak = pad.reshape(nb, blk).max(axis=1)
    need = np.minimum(1.0, ceiling / np.maximum(peak, 1e-9))
    need = np.minimum(need, np.concatenate([need[1:], [1.0]]))  # look-ahead
    need = np.minimum(need, np.concatenate([[1.0], need[:-1]]))
    from engine.loudness import release_ramp
    g = release_ramp(need.copy(), rel)     # release ramp (per block)
    centers = (np.arange(nb) + 0.5) * blk
    gs = np.interp(np.arange(len(x)), centers, g).astype(np.float32)
    if np.ndim(x) == 2:
        gs = gs[:, None]
    y = np.clip(x * gs, -ceiling, ceiling).astype(np.float32)
    return y, True


def render_chapter(speech_path: Optional[str], speech_s: float,
                   track: Optional[Dict[str, Any]], app_root: str,
                   start_s: float, dur_s: float, out_sr: int = PREVIEW_SR,
                   with_music: bool = True,
                   speech_segments: Optional[Sequence[Tuple[float, float,
                                                            float]]] = None,
                   limit: bool = True,
                   channels: int = 1) -> Tuple[Any, Dict[str, Any]]:
    """Mix of one chapter for [start_s, start_s + dur_s): mono (1-D), or
    with ``channels`` = 2 stereo (n, 2) — the voice in the centre (the
    same signal on both sides), the music as recorded (a mono music file
    on both sides).

    Speech is resampled and, when ``speech_segments`` (start, end, dB —
    the T3 voice balance) are given, levelled; otherwise unchanged.
    Music clips get their gain, fades and the ducking from the (levelled)
    speech in this window. ``limit`` = the −1 dBFS safety limiter (off
    when the master chain follows). Returns (samples, report) — report:
    {"limiter": bool, "clips": n, "speech_over": bool}."""
    import numpy as np
    from engine import dsp_native
    dur_s = max(0.0, min(dur_s, speech_s - start_s))
    n = int(round(dur_s * out_sr))
    stereo = channels == 2
    out = np.zeros((n, 2) if stereo else n, dtype=np.float32)
    report = {"limiter": False, "clips": 0, "speech_over": False}
    if n == 0:
        return out, report
    margin = 1.0
    amp = None
    speech_peak = 0.0
    if speech_path:
        lead = min(margin, start_s)
        sp, sr = _read_mono(speech_path, start_s - lead, dur_s + lead
                            + margin)
        if speech_segments:
            from engine.mastering import segment_envelope
            sp = sp * segment_envelope(speech_segments, start_s - lead,
                                       len(sp), sr)
        amp = frame_amplitude(sp, sr)
        lead_frames = int(round(lead / FRAME_S))
        body = _resample(sp[int(round(lead * sr)):
                            int(round(lead * sr)) + int(round(dur_s * sr))],
                         sr, out_sr)
        k = min(n, len(body))
        if stereo:
            out[:k] += body[:k, None]
        else:
            out[:k] += body[:k]
        speech_peak = float(np.max(np.abs(body))) if len(body) else 0.0
    clips = clips_of(SimpleTrack(track)) if track else []
    if with_music and clips:
        duck = dict(DEFAULT_DUCK)
        duck.update((track or {}).get("duck") or {})
        if amp is not None and len(amp):
            act = speech_activity(amp, duck["threshold_db"],
                                  lookahead_s=duck["attack_ms"] / 1000.0)
            gdb = duck_gain_db(act, duck["depth_db"], duck["attack_ms"],
                               duck["release_ms"])[lead_frames:]
        else:
            gdb = np.zeros(0, dtype=np.float32)
        duck_lin = None
        base = 10 ** (float((track or {}).get("gain_db",
                                              DEFAULT_MUSIC_GAIN_DB)) / 20.0)
        for c in clips:
            c0, c1 = float(c.get("start_s", 0.0)), clip_end(c)
            a, b = max(c0, start_s), min(c1, start_s + dur_s)
            if b <= a:
                continue
            seg = _clip_audio(c, app_root, a - c0, b - a, out_sr, channels)
            gain = base * 10 ** (float(c.get("gain_db", 0.0)) / 20.0)
            i0 = int(round((a - start_s) * out_sr))
            report["clips"] += 1
            if dsp_native.add_music(
                    out, seg, float(out_sr), a - c0,
                    float(c.get("length_s", 0.0)),
                    float(c.get("fade_in_s", 0.0)),
                    float(c.get("fade_out_s", 0.0)), gain, gdb, FRAME_S, i0):
                continue
            if duck_lin is None:
                duck_lin = (10 ** (np.interp(
                    np.arange(n) / float(out_sr),
                    np.arange(len(gdb)) * FRAME_S, gdb) / 20.0)
                    if len(gdb) else np.ones(n, dtype=np.float32))
            env = _fade_envelope(c, a - c0, len(seg), out_sr)
            seg *= env[:, None] if stereo else env
            seg *= gain
            i1 = min(n, i0 + len(seg))
            dl = duck_lin[i0:i1]
            out[i0:i1] += seg[:i1 - i0] * (dl[:, None] if stereo else dl)
    acted = False
    if limit:
        out, acted = safety_limit(out, out_sr)
    report["limiter"] = acted
    # Speech alone over the ceiling: the limiter would act without music
    # too — that is a speech-level issue (T3 loudness), not the music's.
    report["speech_over"] = speech_peak > LIMIT_CEILING
    return out, report


class SimpleTrack:
    """Adapter so ``clips_of`` works on a bare track dict."""

    def __init__(self, track):
        self.music_track = track or {}


# ---------------------------------------------------------------------------
# Preview file (cached)
# ---------------------------------------------------------------------------
PREVIEW_KEEP = 4          # rendered chapter previews kept per project


def preview_key(speech_path: Optional[str], speech_s: float,
                track: Optional[Dict[str, Any]], extra: Any = None) -> str:
    import hashlib
    import json
    h = hashlib.sha1()
    if speech_path and os.path.exists(speech_path):
        st = os.stat(speech_path)
        h.update("{0}|{1}|{2}".format(os.path.abspath(speech_path),
                                      st.st_size, st.st_mtime_ns).encode())
    h.update("{0:.3f}".format(speech_s).encode())
    h.update(json.dumps(track or {}, sort_keys=True).encode())
    if extra is not None:
        h.update(json.dumps(extra, sort_keys=True, default=str).encode())
    return h.hexdigest()[:20]


def render_preview_file(speech_path: Optional[str], speech_s: float,
                        track: Optional[Dict[str, Any]], app_root: str,
                        cache_dir: str,
                        speech_segments: Optional[Sequence] = None,
                        master: Optional[Dict[str, Any]] = None,
                        channels: int = 1
                        ) -> Tuple[str, Dict[str, Any]]:
    """The whole chapter mixed into ``cache_dir/<key>.wav`` (48 kHz mono
    or stereo, 16-bit), reused while speech, track, voice balance and master
    settings are unchanged (the report is kept next to it). With
    ``master`` the T3 chain finishes it (target + true-peak limiter).
    Older previews beyond :data:`PREVIEW_KEEP` are removed."""
    import json
    import soundfile as sf
    os.makedirs(cache_dir, exist_ok=True)
    extra = [list(speech_segments or []), master]
    if channels == 2:                 # mono keys stay as they were
        extra.append("stereo")
    key = preview_key(speech_path, speech_s, track, extra)
    dest = os.path.join(cache_dir, key + ".wav")
    meta = dest + ".json"
    if os.path.exists(dest):
        os.utime(dest, None)
        report = {}
        try:
            with open(meta, encoding="utf-8") as f:
                report = json.load(f)
        except (OSError, ValueError):
            pass
        report["cached"] = True
        return dest, report
    import threading
    tmp = "{0}.{1}.{2}.part".format(dest, os.getpid(), threading.get_ident())
    from engine.chapter_stream import is_long, render_master_to_file
    if is_long(speech_s):
        # 2026-12-18: long chapters in chunks (a whole one in memory ran
        # out of memory on a real book).
        report, mreport = render_master_to_file(
            speech_path, speech_s, track, app_root, tmp, PREVIEW_SR, master,
            speech_segments=speech_segments, channels=channels,
            subtype="PCM_16")
        if mreport is not None:
            report["master"] = mreport
    else:
        y, report = render_chapter(speech_path, speech_s, track, app_root,
                                   0.0, speech_s,
                                   speech_segments=speech_segments,
                                   limit=master is None, channels=channels)
        if master is not None:
            from engine.mastering import master_finish
            y, mreport = master_finish(y, PREVIEW_SR, master)
            report["master"] = mreport
        sf.write(tmp, y, PREVIEW_SR, subtype="PCM_16", format="WAV")
        del y
    try:
        from engine.mastering import _to_json
        with open(tmp + ".json", "w", encoding="utf-8") as f:
            json.dump(_to_json(report), f)
        os.replace(tmp + ".json", meta)
    except (OSError, TypeError, ValueError):
        pass
    try:
        os.replace(tmp, dest)
    except OSError:
        # The same preview was rendered concurrently (and may be playing):
        # the existing copy is identical — keep it, drop ours.
        if not os.path.exists(dest):
            raise
        try:
            os.remove(tmp)
        except OSError:
            pass
    def _mtime(path):
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0
    olds = sorted((os.path.join(cache_dir, f) for f in os.listdir(cache_dir)
                   if f.endswith(".wav")), key=_mtime, reverse=True)
    for f in olds[PREVIEW_KEEP:]:
        for victim in (f, f + ".json"):
            try:
                os.remove(victim)
            except OSError:
                pass
    report["cached"] = False
    return dest, report


def project_preview_dir(app_root: str, project: Any) -> str:
    return os.path.join(app_root, "projects", getattr(project, "id", "x"),
                        "cache", "mix")


def project_loudness_dir(app_root: str, project: Any) -> str:
    return os.path.join(app_root, "projects", getattr(project, "id", "x"),
                        "cache", "loudness")
