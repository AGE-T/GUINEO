"""Audiobook export (MIX_AND_MASTER_DESIGN.md §13.6; Mix & Master T4).

Profiles:

- **M4B audiobook** — one ``.m4b`` (AAC, default 96 kbps), chapter marks,
  title / author / narrator / year / cover. The chapter pause goes
  between chapters.
- **ACX (Audible)** — one MP3 per chapter, 44.1 kHz, 192 kbps CBR, room
  tone at the head (0.75 s) and tail (2 s) and under the whole file
  (ACX rejects digital silence), the ACX checks per file.
- **MP3 per chapter** — ``NN – Title.mp3``, 48 kHz, up to 320 kbps,
  ID3 tags (track = chapter).
- **Single file** — WAV 48 kHz 16-bit or MP3, chapter pauses included.

Every chapter goes through the T3 chain (voice balance → music with
ducking → preset target → true-peak limiter). Nothing is written next
to the sources: each export is a new versioned folder
``outputs/exports/<book>_<profile>_vNN/`` with an ``export_report``
(JSON + text). Long books are never held in memory or in a temp WAV:
chapters are rendered one at a time and streamed into FFmpeg.

Pure engine code (no Qt). FFmpeg is needed for M4B and MP3.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np

from engine import loudness as L
from engine.combined_audio import ffmpeg_available, sanitize_output_filename
from engine.mastering import (
    analyse_chapter, chapter_parts, gain_segments, master_finish,
    part_gains, voice_table,
)
from engine.music_mix import clamp_clip, render_chapter

PROFILE_M4B = "m4b"
PROFILE_ACX = "acx"
PROFILE_MP3 = "mp3"
PROFILE_SINGLE = "single"

PROFILES: Dict[str, Dict[str, Any]] = {
    PROFILE_M4B: {"label": "M4B audiobook", "ffmpeg": True,
                  "note": "One .m4b with chapter marks, title, author, "
                          "narrator and cover. AAC."},
    PROFILE_ACX: {"label": "ACX (Audible)", "ffmpeg": True,
                  "note": "One MP3 per chapter, 44.1 kHz, 192 kbps CBR, "
                          "room tone at head and tail; ACX checks per "
                          "file."},
    PROFILE_MP3: {"label": "MP3 per chapter", "ffmpeg": True,
                  "note": "NN – Title.mp3, 48 kHz, ID3 tags (track = "
                          "chapter)."},
    PROFILE_SINGLE: {"label": "Single file", "ffmpeg": False,
                     "note": "The whole book in one WAV (48 kHz 16-bit) "
                             "or MP3, chapter pauses included."},
}
PROFILE_ORDER = (PROFILE_M4B, PROFILE_ACX, PROFILE_MP3, PROFILE_SINGLE)

EXPORT_SR = 48000
ACX_SR = 44100
ACX_BITRATE = 192
ACX_HEAD_S = 0.75
ACX_TAIL_S = 2.0
ROOM_TONE_DB = -72.0           # RMS of the room tone (ACX floor ≤ −60)
ACX_MAX_MINUTES = 120
# Lossy encoders raise peaks a little; the limiter aims this much lower
# for them (measured on S01 decoded: MP3 192 kbps ≤ +0.1 dB, AAC 96 kbps
# fast coder ≤ +0.15 dB). Every lossy file is decoded and measured after
# encoding anyway (``decoded_peak``), so the report shows the real value.
CODEC_MARGIN_DB = {"mp3": 0.5, "aac": 0.5}
# FFmpeg's native AAC encoder: the default "twoloop" coder produced a
# +1 dB click on real S01 material at 96 kbps; the "fast" coder did not.
AAC_ARGS = ["-c:a", "aac", "-aac_coder", "fast"]


def codec_margin(opts) -> float:
    if opts.profile == PROFILE_M4B:
        return CODEC_MARGIN_DB["aac"]
    if opts.profile == PROFILE_SINGLE and opts.single_format != "mp3":
        return 0.0
    return CODEC_MARGIN_DB["mp3"]


class ExportCancelled(Exception):
    pass


class ExportError(Exception):
    pass


@dataclass
class ExportChapter:
    """One chapter to export (a Scene with usable audio)."""
    scene: Any
    title: str
    speech_path: str
    duration_s: float
    entry: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExportOptions:
    profile: str = PROFILE_M4B
    book_title: str = ""
    author: str = ""
    narrator: str = ""
    year: str = ""
    cover_path: str = ""
    bitrate_kbps: int = 96
    single_format: str = "wav"            # "wav" | "mp3"
    chapter_pause_s: float = 2.0
    master: Dict[str, Any] = field(default_factory=dict)
    # "auto" / "mono" / "stereo" (music_mix.CHANNEL_MODES); the export
    # resolves it once into ``n_channels`` (1 or 2).
    channels: str = "auto"
    n_channels: int = 0


@dataclass
class ExportResult:
    folder: str
    files: List[str]
    report_path: str
    chapters: List[Dict[str, Any]]
    failed_checks: int
    seconds: float
    encoded: List[Dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Names and folders
# ---------------------------------------------------------------------------
EXPORT_KEYS = ("profile", "author", "narrator", "year", "cover_path",
               "bitrate_kbps", "single_format", "book_title", "channels")


def export_settings(project) -> Dict[str, Any]:
    """The dialog's last values, from ``Project.mix["export"]`` (the book
    title defaults to the project name)."""
    mix = getattr(project, "mix", None) or {}
    raw = mix.get("export") if isinstance(mix, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    out: Dict[str, Any] = {
        "profile": PROFILE_M4B, "author": "", "narrator": "", "year": "",
        "cover_path": "", "bitrate_kbps": 96, "single_format": "wav",
        "book_title": "", "channels": "auto"}
    for k in EXPORT_KEYS:
        if k in raw and raw[k] is not None:
            out[k] = raw[k]
    if out["profile"] not in PROFILES:
        out["profile"] = PROFILE_M4B
    try:
        out["bitrate_kbps"] = int(out["bitrate_kbps"])
    except (TypeError, ValueError):
        out["bitrate_kbps"] = 96
    if out["single_format"] not in ("wav", "mp3"):
        out["single_format"] = "wav"
    from engine.music_mix import CHANNEL_MODES
    if out["channels"] not in CHANNEL_MODES:
        out["channels"] = "auto"
    if not out["book_title"]:
        out["book_title"] = getattr(project, "name", "") or "Audiobook"
    return out


def chapters_from_layout(layout, scenes: Sequence[Any]):
    """(chapters to export, [(name, reason)] left out) from a
    ``mix_timeline.TimelineLayout``: only chapters with usable audio."""
    from engine.mix_timeline import STATUS_AUDIO
    by_id = {getattr(s, "id", ""): s for s in scenes}
    out, skipped = [], []
    for ch in layout.chapters:
        scene = by_id.get(ch.scene_id)
        if (scene is None or ch.status != STATUS_AUDIO
                or not ch.audio_path or not os.path.isfile(ch.audio_path)):
            skipped.append((ch.name, ch.reason or (
                "needs review" if ch.status != "none" else "no audio yet")))
            continue
        out.append(ExportChapter(scene, ch.name, ch.audio_path,
                                 ch.duration_s, dict(ch.entry or {})))
    return out, skipped


def chapter_file_title(index: int, title: str) -> str:
    """'NN – Title' (the Book Import names already look like that)."""
    title = (title or "").strip() or "Chapter"
    if re.match(r"^\d{1,3}\s*[–\-.]", title):
        return title
    return "{0:02d} – {1}".format(index, title)


def safe_name(text: str, fallback: str) -> str:
    return sanitize_output_filename(text) or fallback


def export_folder(app_root: str, book: str, profile: str) -> str:
    """A new ``outputs/exports/<book>_<profile>_vNN`` folder path."""
    base = os.path.join(app_root, "outputs", "exports")
    stem = "{0}_{1}".format(safe_name(book, "Book"), profile)
    n = 1
    while os.path.exists(os.path.join(base, "{0}_v{1:02d}".format(stem, n))):
        n += 1
    return os.path.join(base, "{0}_v{1:02d}".format(stem, n))


# ---------------------------------------------------------------------------
# Rendering one chapter through the chain
# ---------------------------------------------------------------------------
def book_segments(chapters: Sequence[ExportChapter],
                  settings: Dict[str, Any], cache_dir: Optional[str],
                  cancel: Optional[Callable[[], bool]] = None
                  ) -> Dict[str, Any]:
    """Voice-balance gain segments per Scene id (book-wide voice table);
    {} when voice balance is off."""
    if not settings.get("voice_balance"):
        return {}
    tags = tuple(settings.get("tag_offsets") or ())
    analysed = {}
    for ch in chapters:
        if cancel and cancel():
            raise ExportCancelled()
        parts = chapter_parts(ch.scene, ch.entry, ch.duration_s, tags)
        values = analyse_chapter(ch.speech_path, parts, cache_dir)["parts"]
        analysed[ch.scene.id] = (parts, values)
    table = voice_table(list(analysed.values()), settings)
    return {sid: gain_segments(p, part_gains(p, v, table, settings),
                               next(c.duration_s for c in chapters
                                    if c.scene.id == sid))
            for sid, (p, v) in analysed.items()}


def _track_for(ch: ExportChapter) -> Optional[Dict[str, Any]]:
    import copy
    track = getattr(ch.scene, "music_track", None) or {}
    if not track.get("clips"):
        return None
    t = copy.deepcopy(track)
    t["clips"] = [clamp_clip(c, ch.duration_s) for c in t["clips"]]
    return t


def chapter_channels(chapters: Sequence[ExportChapter], mode: str,
                     app_root: str) -> int:
    """1 or 2 for the whole book (one format for every file)."""
    from engine.music_mix import resolve_channels
    return resolve_channels(mode, [_track_for(c) for c in chapters],
                            app_root)


def room_tone(n: int, db: float = ROOM_TONE_DB, seed: int = 0) -> np.ndarray:
    """Quiet pink-ish noise at ``db`` RMS (deterministic)."""
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n)
    pink = np.cumsum(white) * 0.02 + white      # gentle low tilt
    pink -= np.convolve(pink, np.ones(256) / 256, mode="same")
    pink /= max(1e-12, float(np.sqrt(np.mean(pink * pink))))
    return (pink * 10 ** (db / 20.0)).astype(np.float32)


_SOXR: Optional[bool] = None


def soxr_available() -> bool:
    """FFmpeg built with libsoxr (the high-quality resampler)?"""
    global _SOXR
    if _SOXR is None:
        try:
            r = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f",
                 "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "0.05",
                 "-af", "aresample=resampler=soxr", "-ar", "48000", "-f",
                 "null", "-"], capture_output=True, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _SOXR = r.returncode == 0
        except Exception:               # noqa: BLE001
            _SOXR = False
    return _SOXR


class SourceCache:
    """Speech and music resampled by FFmpeg to the export rate (soxr when
    available) into a work folder, so the mix runs at one rate and the
    preview's linear interpolation is never used for an export. Without
    FFmpeg the sources are used as they are."""

    def __init__(self, work_dir: str, sr: int, use_ffmpeg: bool,
                 music_channels: int = 1):
        self.dir = work_dir
        self.sr = sr
        self.use = use_ffmpeg
        # The voice is always converted to mono; the music keeps its
        # stereo for a stereo export.
        self.music_channels = music_channels
        self._music: Dict[str, str] = {}
        import threading
        self._lock = threading.Lock()      # chapters render in parallel
        self.store = None                  # finished chapters (Render all)
        os.makedirs(work_dir, exist_ok=True)

    def _convert(self, src: str, name: str, channels: int = 1) -> str:
        dst = os.path.join(self.dir, name)
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-i", src, "-ac", str(channels), "-ar", str(self.sr)]
        if soxr_available():
            cmd += ["-af", "aresample=resampler=soxr:precision=28"]
        cmd += ["-c:a", "pcm_f32le", dst]
        r = subprocess.run(cmd, capture_output=True, timeout=1800,
                           creationflags=getattr(subprocess,
                                                 "CREATE_NO_WINDOW", 0))
        if r.returncode != 0:
            raise ExportError("FFmpeg could not read {0}: {1}".format(
                os.path.basename(src),
                r.stderr.decode("utf-8", "replace")[-400:]))
        return dst

    def speech(self, path: str, tag: str = "") -> str:
        if not self.use:
            return path
        return self._convert(path, "speech{0}.wav".format(tag))

    def release_speech(self, tag: str = "") -> None:
        try:
            os.remove(os.path.join(self.dir, "speech{0}.wav".format(tag)))
        except OSError:
            pass

    def track(self, track: Optional[Dict[str, Any]], app_root: str):
        if not track or not self.use:
            return track
        from engine.music_mix import abs_path
        for c in track.get("clips") or []:
            src = abs_path(app_root, c.get("path", ""))
            with self._lock:
                if src not in self._music:
                    self._music[src] = self._convert(
                        src, "music_{0}.wav".format(len(self._music) + 1),
                        self.music_channels)
                c["path"] = self._music[src]
        return track

    def close(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


def render_final(ch: ExportChapter, app_root: str, sr: int,
                 master: Dict[str, Any], segments=None,
                 acx: bool = False, index: int = 0,
                 sources: Optional[SourceCache] = None, channels: int = 1,
                 store=None, cancel: Optional[Callable[[], bool]] = None):
    """The finished chapter (float32; 1-D mono or (n, 2) stereo) and its
    master report. ``store`` (``chapter_renders.RenderStore``): a chapter
    "Render all" finished with these settings is read, not rendered."""
    speech, track = ch.speech_path, _track_for(ch)
    ready = None
    if store is not None:
        from engine.chapter_renders import render_key
        ready = store.load(ch.scene.id, render_key(
            speech, ch.duration_s, track, app_root, sr, master, channels),
            segments)
    if ready is not None:
        y, report = ready
        from engine.mastering import checks
        report["checks"] = checks(report["after"], master)
    else:
        y, report = _render_chain(ch, speech, track, app_root, sr, master,
                                  segments, index, sources, channels,
                                  cancel)
    if acx:
        head = int(round(ACX_HEAD_S * sr))
        tail = int(round(ACX_TAIL_S * sr))
        shape = (lambda k: (k, 2)) if np.ndim(y) == 2 else (lambda k: k)
        body = np.concatenate([np.zeros(shape(head), np.float32), y,
                               np.zeros(shape(tail), np.float32)])
        tone = room_tone(len(body), seed=index)
        body = body + (tone[:, None] if np.ndim(y) == 2 else tone)
        y = body.astype(np.float32)
        from engine.chapter_stream import is_long
        if is_long(ch.duration_s):
            from engine.chapter_stream import measure_lean
            report["after"] = measure_lean(y, sr)
        else:
            report["after"] = L.measure(y, sr)
        from engine.mastering import checks
        report["checks"] = checks(report["after"], master)
    return y, report


def _render_chain(ch, speech, track, app_root, sr, master, segments, index,
                  sources, channels, cancel):
    """Speech + music through the whole chain: (samples, report)."""
    if sources is not None:
        speech = sources.speech(speech, tag=str(index))
        track = sources.track(track, app_root)
    from engine.chapter_stream import is_long
    long_chapter = is_long(ch.duration_s)
    try:
        if long_chapter:
            # 2026-12-18: long chapters rendered and mastered in chunks;
            # only the finished chapter is held (one float32 copy).
            y, report = _render_final_chunked(speech, ch.duration_s, track,
                                              app_root, sr, master, segments,
                                              channels, cancel)
        else:
            y, _ = render_chapter(speech, ch.duration_s, track, app_root,
                                  0.0, ch.duration_s, out_sr=sr,
                                  speech_segments=segments, limit=False,
                                  channels=channels)
    finally:
        if sources is not None:
            sources.release_speech(tag=str(index))
    if not long_chapter:
        y, report = master_finish(y, sr, master)
    return y, report


def _render_final_chunked(speech, duration_s, track, app_root, sr, master,
                          segments, channels, cancel=None):
    from engine.master_file import MasterCancelled
    from engine.chapter_stream import read_float, render_master_to_file
    work = tempfile.mkdtemp(prefix="ss_final_")
    try:
        out = os.path.join(work, "chapter.wav")
        _mix, report = render_master_to_file(
            speech, duration_s, track, app_root, out, sr, master,
            speech_segments=segments, channels=channels, subtype="FLOAT",
            cancel=cancel)
        return read_float(out), report
    except MasterCancelled:
        raise ExportCancelled() from None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def to_pcm16(y: np.ndarray) -> bytes:
    """16-bit little-endian; a (n, 2) array comes out interleaved."""
    return np.ascontiguousarray(
        (np.clip(y, -1.0, 32767 / 32768.0) * 32768.0).astype("<i2")
    ).tobytes()


# ---------------------------------------------------------------------------
# FFmpeg
# ---------------------------------------------------------------------------
class _Encoder:
    """FFmpeg reading 16-bit PCM (mono, or interleaved stereo) from
    stdin; stderr goes to a temp file (never a pipe that could fill up
    and block)."""

    def __init__(self, args: List[str], sr: int, channels: int = 1):
        self._err = tempfile.TemporaryFile()
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-f", "s16le", "-ar", str(sr), "-ac", str(channels),
               "-i", "pipe:0"]
        cmd += args
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL,
                                     stderr=self._err, creationflags=flags)

    def write(self, y: np.ndarray) -> None:
        try:
            self.proc.stdin.write(to_pcm16(y))
        except (BrokenPipeError, OSError):
            self.finish()               # raises with FFmpeg's message

    def finish(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        code = self.proc.wait()
        if code != 0:
            self._err.seek(0)
            msg = self._err.read().decode("utf-8", "replace")[-800:]
            raise ExportError("FFmpeg failed ({0}): {1}".format(code, msg))

    def kill(self) -> None:
        try:
            self.proc.kill()
            self.proc.wait(timeout=5)
        except Exception:               # noqa: BLE001
            pass


def _meta_args(opts: ExportOptions, title: str,
               track: Optional[str] = None) -> List[str]:
    meta = {"title": title, "album": opts.book_title,
            "artist": opts.author, "album_artist": opts.author,
            "genre": "Audiobook", "date": opts.year,
            "composer": opts.narrator,
            "comment": ("Read by " + opts.narrator) if opts.narrator else ""}
    if track:
        meta["track"] = track
    out = []
    for k, v in meta.items():
        if v:
            out += ["-metadata", "{0}={1}".format(k, v)]
    return out


def _cover_args(opts: ExportOptions, input_index: int) -> List[str]:
    if not (opts.cover_path and os.path.isfile(opts.cover_path)):
        return []
    return ["-map", "{0}:v".format(input_index), "-c:v", "mjpeg",
            "-disposition:v", "attached_pic"]


def _ffmeta_escape(text: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", text or "")


def write_ffmetadata(path: str, opts: ExportOptions,
                     marks: Sequence[tuple]) -> None:
    """Book tags + chapters [(title, start_ms, end_ms)]."""
    lines = [";FFMETADATA1"]
    for k, v in (("title", opts.book_title), ("album", opts.book_title),
                 ("artist", opts.author), ("album_artist", opts.author),
                 ("composer", opts.narrator), ("genre", "Audiobook"),
                 ("date", opts.year),
                 ("comment", ("Read by " + opts.narrator)
                  if opts.narrator else "")):
        if v:
            lines.append("{0}={1}".format(k, _ffmeta_escape(v)))
    for title, a, b in marks:
        lines += ["", "[CHAPTER]", "TIMEBASE=1/1000",
                  "START={0}".format(int(a)), "END={0}".format(int(b)),
                  "title={0}".format(_ffmeta_escape(title))]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def resolved_options(opts: ExportOptions, chapters: Sequence[ExportChapter],
                     app_root: str) -> ExportOptions:
    """``opts`` as they are rendered: the ceiling lowered by the codec
    margin, the channels worked out."""
    import copy
    opts = copy.copy(opts)
    opts.master = dict(opts.master)
    margin = codec_margin(opts)
    if margin:
        opts.master["ceiling_db"] = float(
            opts.master.get("ceiling_db", -1.0)) - margin
    opts.n_channels = opts.n_channels or chapter_channels(
        chapters, opts.channels, app_root)
    return opts


def export_audiobook(chapters: Sequence[ExportChapter], opts: ExportOptions,
                     app_root: str, loudness_cache: Optional[str] = None,
                     progress: Optional[Callable[[str, float], None]] = None,
                     cancel: Optional[Callable[[], bool]] = None,
                     folder: Optional[str] = None,
                     store=None) -> ExportResult:
    """Export ``chapters`` with ``opts``; see the module docstring.
    ``store``: finished chapters of "Render all" to reuse.
    ``progress(text, fraction)``; ``cancel()`` → True stops it (the
    unfinished folder is removed)."""
    if not chapters:
        raise ExportError("No chapter has audio to export.")
    prof = opts.profile
    if prof not in PROFILES:
        raise ExportError("Unknown export profile: {0}".format(prof))
    needs_ffmpeg = PROFILES[prof]["ffmpeg"] or (
        prof == PROFILE_SINGLE and opts.single_format == "mp3")
    if needs_ffmpeg and not ffmpeg_available():
        raise ExportError("FFmpeg is not installed (needed for M4B and "
                          "MP3). Install FFmpeg, or export a single WAV.")
    t_start = time.time()
    folder = folder or export_folder(app_root, opts.book_title, prof)
    os.makedirs(folder, exist_ok=False)
    say = progress or (lambda _t, _f: None)
    stop = cancel or (lambda: False)
    n = len(chapters)
    try:
        user_ceiling = float(opts.master.get("ceiling_db", -1.0))
        margin = codec_margin(opts)
        opts = resolved_options(opts, chapters, app_root)
        say("Measuring voices…", 0.0)
        segs = book_segments(chapters, opts.master, loudness_cache, stop)
        runner = {PROFILE_M4B: _export_m4b, PROFILE_ACX: _export_per_chapter,
                  PROFILE_MP3: _export_per_chapter,
                  PROFILE_SINGLE: _export_single}[prof]
        sr = ACX_SR if prof == PROFILE_ACX else EXPORT_SR
        sources = SourceCache(os.path.join(folder, ".work"), sr,
                              ffmpeg_available(), opts.n_channels)
        sources.store = store
        try:
            files, reports = runner(chapters, opts, app_root, segs, folder,
                                    say, stop, sources)
        finally:
            sources.close()
        encoded = []
        if margin:
            from concurrent.futures import ThreadPoolExecutor
            say("Checking the encoded files\u2026", 0.99)
            if stop():
                raise ExportCancelled()
            with ThreadPoolExecutor(EXPORT_WORKERS) as ex:
                peaks = list(ex.map(
                    lambda f: decoded_peak(f, channels=opts.n_channels),
                    files))
            for f, tp in zip(files, peaks):
                encoded.append({
                    "file": os.path.basename(f), "true_peak_db": tp,
                    "ok": tp is None or tp <= user_ceiling + 0.05})
    except ExportCancelled:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    failed = sum(1 for r in reports for _n, ok, _d in r.get("checks", [])
                 if not ok) + sum(1 for e in encoded if not e["ok"])
    report_path = _write_report(folder, opts, reports, files,
                                time.time() - t_start, encoded,
                                user_ceiling)
    say("Done", 1.0)
    return ExportResult(folder=folder, files=files, report_path=report_path,
                        chapters=reports, failed_checks=failed,
                        seconds=time.time() - t_start, encoded=encoded)


def decoded_peak(path: str, chunk_s: float = 30.0,
                 channels: int = 1) -> Optional[float]:
    """True peak (dBTP) of an encoded file, decoded by FFmpeg and measured
    in chunks so a whole book never sits in memory (stereo: the louder
    channel, never a downmix). None if FFmpeg could not decode it."""
    from engine.loudness import true_peak_db
    sr = 48000
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
           "-map", "0:a:0", "-ac", str(channels), "-ar", str(sr), "-f",
           "f32le", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess,
                                                  "CREATE_NO_WINDOW", 0))
    best = float("-inf")
    frame = 4 * channels
    n = int(chunk_s * sr) * frame
    tail = np.zeros((0, channels) if channels > 1 else 0, dtype=np.float32)
    try:
        while True:
            buf = proc.stdout.read(n)
            if not buf:
                break
            x = np.frombuffer(buf[:len(buf) // frame * frame], dtype="<f4")
            if channels > 1:
                x = x.reshape(-1, channels)
            seg = np.concatenate([tail, x])
            if len(seg):
                best = max(best, true_peak_db(seg.astype(np.float64)))
            tail = x[-64:]
    finally:
        proc.stdout.close()
        code = proc.wait()
    if code != 0:
        return None
    return best


def _chapter_report(i: int, ch: ExportChapter, title: str, rep: Dict,
                    file: str, seconds: float) -> Dict[str, Any]:
    a = rep.get("after") or {}
    return {"index": i, "title": title, "scene_id": ch.scene.id,
            "file": os.path.basename(file), "duration_s": round(seconds, 2),
            "integrated_lufs": a.get("integrated"),
            "true_peak_db": a.get("true_peak"), "rms_db": a.get("rms"),
            "noise_floor_db": a.get("noise_floor"),
            "gain_db": rep.get("gain_db"),
            "limiter_db": rep.get("limiter_db"),
            "checks": [list(c) for c in rep.get("checks") or []]}


def _export_per_chapter(chapters, opts, app_root, segs, folder, say, stop,
                        sources=None):
    acx = opts.profile == PROFILE_ACX
    sr = ACX_SR if acx else EXPORT_SR
    kbps = ACX_BITRATE if acx else int(opts.bitrate_kbps)
    files, reports = [], []
    n = len(chapters)

    def one(i, ch):
        if stop():
            raise ExportCancelled()
        title = chapter_file_title(i, ch.title)
        y, rep = render_final(ch, app_root, sr, opts.master,
                              segs.get(ch.scene.id), acx=acx, index=i,
                              sources=sources,
                              channels=opts.n_channels or 1,
                              store=getattr(sources, "store", None),
                              cancel=stop)
        if acx and len(y) / sr > ACX_MAX_MINUTES * 60:
            rep.setdefault("checks", []).append(
                ("Length ≤ 120 min", False,
                 "{0:.0f} min".format(len(y) / sr / 60)))
        path = os.path.join(folder, safe_name(title, "{0:02d}".format(i))
                            + ".mp3")
        args = []
        cover = opts.cover_path and os.path.isfile(opts.cover_path)
        if cover:
            args = ["-i", opts.cover_path, "-map", "0:a"] + \
                _cover_args(opts, 1) + ["-id3v2_version", "3"]
        args += ["-c:a", "libmp3lame", "-b:a", "{0}k".format(kbps),
                 "-ar", str(sr)]
        args += _meta_args(opts, title, "{0}/{1}".format(i, n))
        args.append(path)
        enc = _Encoder(args, sr, opts.n_channels or 1)
        try:
            enc.write(y)
            enc.finish()
        except Exception:
            enc.kill()
            raise
        return path, _chapter_report(i, ch, title, rep, path, len(y) / sr)

    # 2026-12-18: several chapters render and encode at once (in order).
    for i, (path, rep) in _in_order(chapters, one, stop, say, n):
        files.append(path)
        reports.append(rep)
    return files, reports


EXPORT_WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))


def _in_order(chapters, fn, stop, say, n):
    """``fn(i, ch)`` for every chapter on :data:`EXPORT_WORKERS` threads
    (numpy / scipy / FFmpeg release the interpreter), yielded in chapter
    order with at most that many results waiting — memory stays bounded."""
    from concurrent.futures import ThreadPoolExecutor
    items = list(enumerate(chapters, 1))
    workers = min(EXPORT_WORKERS, max(1, len(items)))
    with ThreadPoolExecutor(workers, thread_name_prefix="export") as ex:
        pending = {}
        nxt = 0
        try:
            for i, ch in items:
                while len(pending) < workers and nxt < len(items):
                    k, c = items[nxt]
                    pending[k] = ex.submit(fn, k, c)
                    nxt += 1
                if stop():
                    raise ExportCancelled()
                say("Chapter {0} / {1}: {2}".format(
                    i, n, chapter_file_title(i, ch.title)), (i - 1) / n)
                yield i, pending.pop(i).result()
        except BaseException:
            for f in pending.values():
                f.cancel()
            raise


def _chapter_marks(chapters, sr, pause_s):
    """[(title, start_ms, end_ms)] from the exact rendered lengths."""
    marks, t = [], 0
    pause = int(round(pause_s * sr))
    for i, ch in enumerate(chapters, 1):
        n = int(round(ch.duration_s * sr))
        a = t
        t += n
        if i < len(chapters):
            t += pause
        marks.append((chapter_file_title(i, ch.title),
                      round(a * 1000 / sr), round(t * 1000 / sr)))
    return marks


def _stream_book(chapters, opts, app_root, segs, write, say, stop, sr,
                 sources=None):
    """Render every chapter into ``write`` with the pauses between."""
    reports = []
    n = len(chapters)
    nch = opts.n_channels or 1
    k = int(round(opts.chapter_pause_s * sr))
    pause = np.zeros((k, 2) if nch == 2 else k, np.float32)
    def one(i, ch):
        if stop():
            raise ExportCancelled()
        return render_final(ch, app_root, sr, opts.master,
                            segs.get(ch.scene.id), index=i,
                            sources=sources, channels=nch,
                            store=getattr(sources, "store", None),
                            cancel=stop)

    for i, (y, rep) in _in_order(chapters, one, stop, say, n):
        ch = chapters[i - 1]
        title = chapter_file_title(i, ch.title)
        want = int(round(ch.duration_s * sr))
        if len(y) != want:                       # keep the marks exact
            pad = ((0, max(0, want - len(y))),) + (((0, 0),)
                                                   if np.ndim(y) == 2
                                                   else ())
            y = np.pad(y, pad)[:want]
        write(y)
        if i < n and len(pause):
            write(pause)
        reports.append(_chapter_report(i, ch, title, rep, "", len(y) / sr))
    return reports


def _export_m4b(chapters, opts, app_root, segs, folder, say, stop,
                sources=None):
    sr = EXPORT_SR
    path = os.path.join(folder, safe_name(opts.book_title, "Book") + ".m4b")
    meta = os.path.join(folder, "chapters.ffmeta")
    write_ffmetadata(meta, opts, _chapter_marks(chapters, sr,
                                                opts.chapter_pause_s))
    args = ["-f", "ffmetadata", "-i", meta]
    cover = opts.cover_path and os.path.isfile(opts.cover_path)
    if cover:
        args += ["-i", opts.cover_path]
    args += ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    if cover:
        args += _cover_args(opts, 2)
    args += AAC_ARGS + ["-b:a", "{0}k".format(int(opts.bitrate_kbps)),
             "-movflags", "+faststart", "-f", "mp4", path]
    enc = _Encoder(args, sr, opts.n_channels or 1)
    try:
        reports = _stream_book(chapters, opts, app_root, segs, enc.write,
                               say, stop, sr, sources)
        say("Finishing the M4B…", 0.99)
        enc.finish()
    except Exception:
        enc.kill()
        raise
    finally:
        try:
            os.remove(meta)
        except OSError:
            pass
    for r in reports:
        r["file"] = os.path.basename(path)
    return [path], reports


def _export_single(chapters, opts, app_root, segs, folder, say, stop,
                   sources=None):
    import soundfile as sf
    sr = EXPORT_SR
    base = safe_name(opts.book_title, "Book")
    if opts.single_format == "mp3":
        path = os.path.join(folder, base + ".mp3")
        args = ["-c:a", "libmp3lame",
                "-b:a", "{0}k".format(int(opts.bitrate_kbps))]
        args += _meta_args(opts, opts.book_title) + [path]
        enc = _Encoder(args, sr, opts.n_channels or 1)
        try:
            reports = _stream_book(chapters, opts, app_root, segs,
                                   enc.write, say, stop, sr, sources)
            enc.finish()
        except Exception:
            enc.kill()
            raise
    else:
        path = os.path.join(folder, base + ".wav")
        with sf.SoundFile(path, "w", samplerate=sr,
                          channels=opts.n_channels or 1,
                          subtype="PCM_16", format="WAV") as f:
            reports = _stream_book(chapters, opts, app_root, segs,
                                   f.write, say, stop, sr, sources)
    for r in reports:
        r["file"] = os.path.basename(path)
    return [path], reports


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
def _num(v, unit="", sign=False):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    if v == float("-inf"):
        return "−∞ " + unit
    return (("{0:+.1f}" if sign else "{0:.1f}").format(v) + " " + unit
            ).strip()


def _write_report(folder, opts, reports, files, seconds, encoded=None,
                  ceiling=None) -> str:
    from engine.mastering import PRESETS, _to_json
    data = {"profile": opts.profile,
            "profile_label": PROFILES[opts.profile]["label"],
            "book_title": opts.book_title, "author": opts.author,
            "narrator": opts.narrator, "year": opts.year,
            "preset": opts.master.get("preset"),
            "preset_label": PRESETS.get(opts.master.get("preset"),
                                        {}).get("label"),
            "master": opts.master, "chapter_pause_s": opts.chapter_pause_s,
            "channels": "stereo" if opts.n_channels == 2 else "mono",
            "codec_margin_db": codec_margin(opts),
            "files": [os.path.basename(f) for f in files],
            "resampler": ("FFmpeg soxr" if ffmpeg_available()
                          and soxr_available() else "FFmpeg" if
                          ffmpeg_available() else "linear (no FFmpeg)"),
            "chapters": reports, "encoded": encoded or [],
            "export_seconds": round(seconds, 1),
            "created": time.strftime("%Y-%m-%d %H:%M:%S")}
    with open(os.path.join(folder, "export_report.json"), "w",
              encoding="utf-8") as f:
        json.dump(_to_json(data), f, ensure_ascii=False, indent=2)
    total = sum(r["duration_s"] for r in reports)
    lines = ["{0} — {1}".format(opts.book_title or "Book",
                                PROFILES[opts.profile]["label"]),
             "Preset: {0}   Channels: {1}".format(
                 data["preset_label"] or "—", data["channels"]),
             "Chapters: {0}   Total: {1}".format(
                 len(reports), _hms(total)), ""]
    for r in reports:
        bad = [c for c in r["checks"] if not c[1]]
        lines.append("{0:>3}  {1:<44} {2:>9}  {3:>11}  TP {4:>10}  "
                     "limiter {5:>8}  {6}".format(
                         r["index"], r["title"][:44], _hms(r["duration_s"]),
                         _num(r["integrated_lufs"], "LUFS"),
                         _num(r["true_peak_db"], "dB"),
                         _num(-(r["limiter_db"] or 0.0), "dB"),
                         "OK" if not bad else "FAIL: " + "; ".join(
                             "{0} ({1})".format(c[0], c[2]) for c in bad)))
    if encoded:
        lines += ["", "Encoded files (decoded and measured, ceiling "
                  "{0})".format(_num(ceiling, "dBTP"))]
        for e in encoded:
            lines.append("     {0:<44} TP {1:>10}  {2}".format(
                e["file"][:44], _num(e["true_peak_db"], "dB"),
                "OK" if e["ok"] else "FAIL: over the ceiling"))
    path = os.path.join(folder, "export_report.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def _hms(seconds: float) -> str:
    s = int(round(seconds))
    return "{0}:{1:02d}:{2:02d}".format(s // 3600, s % 3600 // 60, s % 60)
