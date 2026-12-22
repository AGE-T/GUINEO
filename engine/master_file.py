""""Master…" on audio that is already assembled (MIX_AND_MASTER_DESIGN.md
§7; Mix & Master T5). No Qt.

Input: a Previous Assemblies entry (``Project.combined_outputs``) or any
audio file. It always writes a **new** file next to the source
(``<name>_Mastered_vNN.wav``) with a JSON report; the source is never
changed.

* **Rebuild** (preferred, an assembly whose chapter files all exist):
  every chapter goes through the same chain as the Mix & Master preview
  and the audiobook export — voice balance over the whole book, the
  Scene's music with ducking (optional), master EQ, gain to the preset
  target, true-peak limiter — joined with the assembly's own silence.
  Fixes voice-to-voice differences.
* **Whole file** (fallback: a chapter file is gone, or a plain file):
  master EQ, one gain to the target and the true-peak limiter on the file
  as it is, streamed in chunks (a whole book never sits in memory). Voice
  differences inside the file cannot be fixed this way; the plan says so.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np

from engine import loudness as L
from engine.eq import apply_eq, describe as describe_eq
from engine.mastering import (
    MODE_LUFS, PRESETS, _to_json, checks, master_eq, preset_mode,
)

METHOD_REBUILD = "rebuild"
METHOD_WHOLE = "whole"
CHUNK_S = 30.0
LIMIT_CONTEXT_S = 1.0          # limiter history kept across chunk joins
LIMIT_LOOKAHEAD_S = 0.05
DEFAULT_SILENCE_S = 1.0


class MasterCancelled(Exception):
    pass


class MasterError(Exception):
    pass


@dataclass
class MasterPlan:
    method: str
    source_path: str
    label: str
    duration_s: float = 0.0
    chapters: List[Any] = field(default_factory=list)   # ExportChapter
    missing: List[str] = field(default_factory=list)
    silence_s: float = DEFAULT_SILENCE_S
    entry: Optional[Dict[str, Any]] = None
    note: str = ""


@dataclass
class MasterResult:
    path: str
    report_path: str
    method: str
    before: Dict[str, float]
    after: Dict[str, float]
    checks: List[Any]
    seconds: float
    entry: Optional[Dict[str, Any]] = None
    mp3_path: str = ""


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------
def entry_label(entry: Dict[str, Any]) -> str:
    path = entry.get("output_path", "") or "?"
    return "{0} — {1} scenes, {2} — {3}".format(
        os.path.basename(path), entry.get("scene_count",
                                          len(entry.get("source_scenes")
                                              or [])),
        _hms(float(entry.get("duration") or 0.0)),
        (entry.get("created_at") or "")[:16].replace("T", " "))


def _scene_entry_for(scene, path: str) -> Dict[str, Any]:
    """The Scene Combined entry behind ``path`` (voice-balance lineage)."""
    norm = os.path.normcase(os.path.abspath(path))
    for e in getattr(scene, "combined_outputs", None) or []:
        p = e.get("output_path") if isinstance(e, dict) else None
        if p and os.path.normcase(os.path.abspath(p)) == norm:
            return dict(e)
    return {}


def _audio_seconds(path: str) -> float:
    try:
        import soundfile as sf
        info = sf.info(path)
        return float(info.frames) / float(info.samplerate)
    except Exception:                    # noqa: BLE001
        return 0.0


def plan_for_entry(entry: Dict[str, Any], project) -> MasterPlan:
    """Rebuild when every chapter file of the assembly exists, else the
    whole-file fallback (with the reason)."""
    from engine.audiobook_export import ExportChapter
    src = entry.get("output_path", "") or ""
    scenes = {getattr(s, "id", ""): s for s in
              getattr(project, "scenes", None) or []}
    chapters, missing = [], []
    for s in entry.get("source_scenes") or []:
        path = s.get("audio_path", "") or ""
        name = s.get("scene_name", "") or s.get("scene_id", "") or "?"
        if not path or not os.path.isfile(path):
            missing.append(name)
            continue
        scene = scenes.get(s.get("scene_id")) or SimpleNamespace(
            id=s.get("scene_id") or name, name=name, music_track={},
            audio_assets=[], narration_blocks=[], combined_outputs=[],
            voice_profile_id=None)
        dur = float(s.get("duration") or 0.0) or _audio_seconds(path)
        chapters.append(ExportChapter(scene, name, path, dur,
                                      _scene_entry_for(scene, path)))
    silence = float(entry.get("silence_ms", DEFAULT_SILENCE_S * 1000)
                    or 0.0) / 1000.0
    label = entry_label(entry)
    if chapters and not missing:
        return MasterPlan(METHOD_REBUILD, src, label,
                          sum(c.duration_s for c in chapters) + silence
                          * max(0, len(chapters) - 1), chapters, [],
                          silence, entry,
                          "Rebuilt from its {0} chapter files: voices are "
                          "balanced, music is mixed in.".format(
                              len(chapters)))
    if not os.path.isfile(src):
        raise MasterError("The assembled file is gone and so are some "
                          "of its chapter files: {0}".format(
                              ", ".join(missing) or src))
    return MasterPlan(METHOD_WHOLE, src, label, _audio_seconds(src), [],
                      missing, silence, entry,
                      "Some chapter files are gone ({0}) — the file is "
                      "mastered as it is; voice differences inside it "
                      "can't be fixed.".format(", ".join(missing[:4])
                                               + ("…" if len(missing) > 4
                                                  else "")))


def plan_for_file(path: str) -> MasterPlan:
    if not os.path.isfile(path):
        raise MasterError("File not found: {0}".format(path))
    return MasterPlan(METHOD_WHOLE, path, os.path.basename(path),
                      _audio_seconds(path), note="A single file is "
                      "mastered as it is (EQ, level, limiter); voice "
                      "differences inside it can't be fixed.")


def master_output_path(source_path: str) -> str:
    """``<stem>_Mastered_vNN.wav`` next to the source (first free NN)."""
    folder = os.path.dirname(os.path.abspath(source_path))
    stem = os.path.splitext(os.path.basename(source_path))[0]
    stem = re.sub(r"_Mastered_v\d+$", "", stem)
    n = 1
    while True:
        cand = os.path.join(folder, "{0}_Mastered_v{1:02d}.wav".format(
            stem, n))
        if not os.path.exists(cand):
            return cand
        n += 1


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
def master_existing(plan: MasterPlan, settings: Dict[str, Any],
                    app_root: str, loudness_cache: Optional[str] = None,
                    include_music: bool = True, mp3: bool = False,
                    out_path: Optional[str] = None,
                    progress: Optional[Callable[[str, float], None]] = None,
                    cancel: Optional[Callable[[], bool]] = None,
                    channels: str = "auto"
                    ) -> MasterResult:
    """Write the mastered file (+ report, + MP3 copy when asked). On
    cancel or error nothing is left behind. ``channels`` (auto / mono /
    stereo) applies to a rebuild; a whole-file master keeps the source's
    channels."""
    say = progress or (lambda _t, _f: None)
    stop = cancel or (lambda: False)
    t0 = time.time()
    out = out_path or master_output_path(plan.source_path)
    tmp = out + ".part.wav"
    try:
        if plan.method == METHOD_REBUILD:
            before, after, rep = _run_rebuild(plan, settings, app_root,
                                              loudness_cache, include_music,
                                              tmp, say, stop, channels)
        else:
            before, after, rep = _run_whole(plan.source_path, settings, tmp,
                                            say, stop)
        if stop():
            raise MasterCancelled()
        os.replace(tmp, out)
    except BaseException:
        try:                             # the output only appears whole
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise
    mp3_path = ""
    if mp3:
        say("Encoding MP3…", 0.99)
        mp3_path = _to_mp3(out)
    chk = checks(after, settings)
    report = {"method": plan.method, "source": plan.source_path,
              "output": out, "mp3": mp3_path, "note": plan.note,
              "missing": plan.missing, "preset": settings.get("preset"),
              "preset_label": PRESETS.get(settings.get("preset"),
                                          {}).get("label"),
              "user_preset": settings.get("user_preset", ""),
              "eq": describe_eq(master_eq(settings)) if master_eq(settings)
              else "off",
              "include_music": include_music, "before": before,
              "after": after, "checks": [list(c) for c in chk],
              "settings": settings, "seconds": round(time.time() - t0, 1),
              "created": time.strftime("%Y-%m-%d %H:%M:%S"), **rep}
    report_path = os.path.splitext(out)[0] + ".json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(_to_json(report), f, ensure_ascii=False, indent=2)
    entry = mastered_entry(plan, out, mp3_path, after, settings) \
        if plan.entry is not None else None
    say("Done", 1.0)
    return MasterResult(out, report_path, plan.method, before, after, chk,
                        time.time() - t0, entry, mp3_path)


def mastered_entry(plan: MasterPlan, out: str, mp3_path: str,
                   after: Dict[str, float], settings: Dict[str, Any]
                   ) -> Dict[str, Any]:
    """A new Previous Assemblies entry for the mastered file (same
    lineage as the source assembly, never replacing it)."""
    src = copy.deepcopy(plan.entry or {})
    src.update({"id": str(uuid.uuid4())[:12], "output_path": out,
                "mp3_path": mp3_path,
                "format": "wav+mp3" if mp3_path else "wav",
                "duration": round(_audio_seconds(out), 3),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "normalized": False, "version": None,
                "mastered_from": (plan.entry or {}).get("id", ""),
                "mastered_from_path": plan.source_path,
                "master": {"method": plan.method,
                           "preset": settings.get("preset"),
                           "user_preset": settings.get("user_preset", ""),
                           "integrated": after.get("integrated"),
                           "true_peak": after.get("true_peak")}})
    return src


def _run_rebuild(plan, settings, app_root, loudness_cache, include_music,
                 tmp, say, stop, channels="auto"):
    import soundfile as sf
    from engine import audiobook_export as X
    sr = X.EXPORT_SR
    chapters = list(plan.chapters)
    if not include_music:
        chapters = [X.ExportChapter(_no_music(c.scene), c.title,
                                    c.speech_path, c.duration_s, c.entry)
                    for c in chapters]
    nch = X.chapter_channels(chapters, channels, app_root)
    say("Measuring voices…", 0.0)
    segs = X.book_segments(chapters, settings, loudness_cache, stop)
    before_m, after_m = L.StreamMeter(sr), L.StreamMeter(sr)
    work = tempfile.mkdtemp(prefix="ss_master_")
    sources = X.SourceCache(work, sr, X.ffmpeg_available(), nch)
    reports = []
    k = int(round(plan.silence_s * sr))
    gap = np.zeros((k, 2) if nch == 2 else k, dtype=np.float32)
    try:
        with sf.SoundFile(tmp, "w", samplerate=sr, channels=nch,
                          subtype="PCM_24", format="WAV") as f:
            n = len(chapters)
            for i, ch in enumerate(chapters, 1):
                if stop():
                    raise MasterCancelled()
                say("Chapter {0} / {1}: {2}".format(i, n, ch.title),
                    (i - 1) / n)
                y, rep = X.render_final(ch, app_root, sr, settings,
                                        segs.get(ch.scene.id), index=i,
                                        sources=sources, channels=nch)
                if i > 1 and len(gap):
                    f.write(gap)
                    after_m.add(gap)
                f.write(y)
                after_m.add(y)
                reports.append({"title": ch.title,
                                "integrated": rep["after"]["integrated"],
                                "true_peak": rep["after"]["true_peak"],
                                "gain_db": rep.get("gain_db"),
                                "limiter_db": rep.get("limiter_db")})
                b = rep.get("before") or {}
                reports[-1]["before_integrated"] = b.get("integrated")
    finally:
        sources.close()
        shutil.rmtree(work, ignore_errors=True)
    say("Measuring the source…", 0.98)
    _meter_file(plan.source_path, before_m, stop)
    return before_m.result(), after_m.result(), {
        "chapters": reports, "sample_rate": sr,
        "channels": "stereo" if nch == 2 else "mono"}


def _no_music(scene):
    s = copy.copy(scene)
    try:
        s.music_track = {}
    except Exception:                    # noqa: BLE001
        s = SimpleNamespace(**{**vars(scene), "music_track": {}})
    return s


def _blocks(path: str, chunk_s: float = CHUNK_S):
    """float64 chunks of a file (+ its sample rate first): 1-D for a mono
    file, (n, 2) for a stereo one (more channels: the first two)."""
    import soundfile as sf
    with sf.SoundFile(path) as f:
        sr = f.samplerate
        yield sr
        n = int(chunk_s * sr)
        while True:
            x = f.read(n, dtype="float64", always_2d=True)
            if not len(x):
                break
            yield x[:, :2] if x.shape[1] >= 2 else x[:, 0]


def _meter_file(path: str, meter, stop) -> int:
    """Feed a file (resampled to the meter's rate when needed) into
    ``meter``."""
    it = _blocks(path)
    sr = next(it)
    for x in it:
        if stop():
            raise MasterCancelled()
        if sr != meter.sr:
            from engine.music_mix import _resample
            x = _resample(x, sr, meter.sr)
        meter.add(x)
    return sr


def _run_whole(path, settings, tmp, say, stop):
    import soundfile as sf
    it = _blocks(path)
    sr = next(it)
    total = max(1.0, _audio_seconds(path))
    eq = master_eq(settings)
    mode = preset_mode(settings)
    ceiling = float(settings.get("ceiling_db", -1.0))
    say("Measuring…", 0.02)
    nch = _file_channels(path)
    before_m = L.StreamMeter(sr)
    eq_m = (L.StreamMeter(sr, true_peak=False) if eq is not None
                else before_m)
    ctx = None
    done = 0.0
    for x in it:
        if stop():
            raise MasterCancelled()
        before_m.add(x)
        if eq is not None:
            eq_m.add(apply_eq(x, sr, eq, context=ctx))
            ctx = x[-sr:]
        done += len(x) / sr
        say("Measuring…", 0.3 * done / total)
    before = before_m.result()
    level_src = eq_m.result() if eq is not None else before
    gain_db = 0.0
    if mode is not None:
        level = level_src["integrated" if mode == MODE_LUFS else "rms"]
        if math.isfinite(level):
            gain_db = float(settings.get("target", -18.0)) - level
    after, gr = _write_whole(path, tmp, sr, eq, gain_db, ceiling, say, stop,
                             total, 0.3, 0.65, nch)
    if mode is not None and gr > 0:
        moved = after["integrated" if mode == MODE_LUFS else "rms"] - \
            float(settings.get("target"))
        if abs(moved) > 0.5:            # the limiter pulled the level down
            gain_db -= moved
            after, gr = _write_whole(path, tmp, sr, eq, gain_db, ceiling,
                                     say, stop, total, 0.65, 0.98, nch)
    return before, after, {"gain_db": gain_db, "limiter_db": gr,
                           "sample_rate": sr,
                           "channels": "stereo" if nch == 2 else "mono"}


def _file_channels(path: str) -> int:
    import soundfile as sf
    return 2 if sf.info(path).channels >= 2 else 1


def _write_whole(path, tmp, sr, eq, gain_db, ceiling, say, stop, total,
                 f0, f1, nch=1, subtype="PCM_24", opener=None):
    """EQ + gain + limiter, chunk by chunk with context on both sides of
    each join; returns (meters after, max gain reduction)."""
    import soundfile as sf
    g = 10 ** (gain_db / 20.0)
    hist = int(LIMIT_CONTEXT_S * sr)
    la = int(LIMIT_LOOKAHEAD_S * sr)
    meter = L.StreamMeter(sr)
    max_gr = 0.0
    it = _blocks(path)
    next(it)
    ctx_in = None
    empty = np.zeros((0, 2) if nch == 2 else 0, np.float32)
    prev_tail = empty
    cur = None
    done = 0.0

    def shaped(x):
        nonlocal ctx_in
        y = apply_eq(x, sr, eq, context=ctx_in) if eq is not None else \
            np.asarray(x, dtype=np.float32)
        ctx_in = x[-sr:]
        return (y * np.float32(g)).astype(np.float32)

    def flush(cur, nxt):
        nonlocal prev_tail, max_gr
        ahead = nxt[:la] if nxt is not None else empty
        seg = np.concatenate([prev_tail, cur, ahead]).astype(np.float32)
        lim, gr = L.true_peak_limit(seg, sr, ceiling)
        max_gr = max(max_gr, gr)
        out = lim[len(prev_tail):len(prev_tail) + len(cur)]
        prev_tail = cur[-hist:]
        return out

    with (opener or sf.SoundFile)(tmp, "w", samplerate=sr, channels=nch,
                                  subtype=subtype, format="WAV") as f:
        for x in it:
            if stop():
                raise MasterCancelled()
            nxt = shaped(x)
            if cur is not None:
                out = flush(cur, nxt)
                f.write(out)
                meter.add(out)
            cur = nxt
            done += len(x) / sr
            say("Mastering…", f0 + (f1 - f0) * done / total)
        if cur is not None:
            out = flush(cur, None)
            f.write(out)
            meter.add(out)
    return meter.result(), max_gr


def _to_mp3(wav: str) -> str:
    import subprocess
    from engine.audiobook_export import ffmpeg_available
    if not ffmpeg_available():
        return ""
    dst = os.path.splitext(wav)[0] + ".mp3"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-i", wav, "-c:a", "libmp3lame", "-b:a", "192k",
                        dst], capture_output=True, timeout=3600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW",
                                             0))
    return dst if r.returncode == 0 and os.path.isfile(dst) else ""


def _hms(seconds: float) -> str:
    s = int(round(seconds))
    return "{0}:{1:02d}:{2:02d}".format(s // 3600, s % 3600 // 60, s % 60)
