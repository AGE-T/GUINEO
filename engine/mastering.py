"""Master chain: presets, voice balance and the final loudness / limiter
step (MIX_AND_MASTER_DESIGN.md §4, §4.1, §5; Mix & Master T3). Pure.

Settings live in ``Project.mix["master"]``::

    {"preset": "audiobook", "target": -20.0, "ceiling_db": -3.0,
     "voice_balance": True, "speech_level_lufs": -18.0,
     "dramatic_range": 0.5,
     "tag_offsets": {"Whispering": -6.0, "Shouting": 3.0, "Singing": 0.0},
     "voice_trims": {"<voice id>": 0.0}}

Order per chapter (§4): voice balance gains on the speech → music with
ducking (from the levelled speech) → gain to the preset target →
true-peak limiter (iterate once if the limiter moved the loudness by more
than 0.5 LU). Sources are never modified; everything is rendered anew.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import statistics
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from engine import loudness as L
from engine.eq import apply_eq, default_eq, describe as describe_eq, \
    normalise_eq

# ---------------------------------------------------------------------------
# Presets (§5, user decision 2026-12-13)
# ---------------------------------------------------------------------------
MODE_LUFS = "lufs"
MODE_RMS = "rms"

PRESETS: Dict[str, Dict[str, Any]] = {
    "audiobook": {"label": "Audiobook (ACX)", "mode": MODE_RMS,
                  "target": -20.0, "ceiling_db": -3.0,
                  "note": "ACX: RMS −23…−18 dB, peak ≤ −3 dB, "
                          "noise floor ≤ −60 dB"},
    "podcast": {"label": "Podcast", "mode": MODE_LUFS, "target": -16.0,
                "ceiling_db": -1.0, "note": "−16 LUFS, −1 dBTP"},
    "streaming": {"label": "YouTube / streaming", "mode": MODE_LUFS,
                  "target": -14.0, "ceiling_db": -1.0,
                  "note": "−14 LUFS, −1 dBTP"},
    "custom": {"label": "Custom", "mode": MODE_LUFS, "target": -18.0,
               "ceiling_db": -1.0, "note": "your own target"},
    "off": {"label": "Off (raw levels)", "mode": None, "target": None,
            "ceiling_db": -1.0,
            "note": "no levelling; −1 dBFS safety limiter only"},
}
PRESET_ORDER = ("audiobook", "podcast", "streaming", "custom", "off")
DEFAULT_PRESET = "audiobook"

DEFAULT_TAG_OFFSETS = {"Whispering": -6.0, "Shouting": 3.0, "Singing": 0.0}
DEFAULT_MASTER = {"preset": DEFAULT_PRESET, "target": -20.0,
                  "ceiling_db": -3.0, "voice_balance": True,
                  "speech_level_lufs": -18.0, "dramatic_range": 0.5,
                  "tag_offsets": dict(DEFAULT_TAG_OFFSETS),
                  "voice_trims": {},
                  # T5: master EQ (engine/eq.py) and the user preset the
                  # settings came from ("" = none / edited since).
                  "eq": default_eq(), "user_preset": ""}
# Dramatic range as named choices (the slider is only "Fine-tune").
DYNAMICS_PRESETS = (("even", "Even", 0.25,
                     "Parts stay close to the voice level: calm, easy "
                     "listening."),
                    ("natural", "Natural", 0.5,
                     "Whispers and shouts keep half of their raw "
                     "difference."),
                    ("dramatic", "Dramatic", 0.8,
                     "Most of the raw difference is kept: lively, "
                     "theatrical."))
DYNAMICS_CUSTOM = "custom"


def match_dynamics(value: float) -> str:
    for key, _label, v, _note in DYNAMICS_PRESETS:
        if abs(float(value) - v) < 0.005:
            return key
    return DYNAMICS_CUSTOM


def dynamics_value(key: str) -> float:
    for k, _label, v, _note in DYNAMICS_PRESETS:
        if k == key:
            return v
    return 0.5


# What a saved user preset keeps (voice trims belong to a project's
# voices, so they stay with the project).
USER_PRESET_KEYS = ("preset", "target", "ceiling_db", "voice_balance",
                    "speech_level_lufs", "dramatic_range", "tag_offsets",
                    "eq")
USER_PRESETS_FILE = "master_presets.json"

VOICE_GAIN_LIMIT = 12.0
MIN_PART_SPEECH_S = 1.0
VOICE_SPREAD_WARN_LU = 3.0
ACX_RMS = (-23.0, -18.0)
ACX_PEAK = -3.0
ACX_NOISE = -60.0
ANALYSIS_VERSION = 1


def master_settings(project: Any) -> Dict[str, Any]:
    """The project's master settings with defaults filled in (a copy)."""
    mix = getattr(project, "mix", None) or {}
    raw = mix.get("master") if isinstance(mix.get("master"), dict) else {}
    out = copy.deepcopy(DEFAULT_MASTER)
    out.update({k: v for k, v in raw.items() if k in out})
    if out["preset"] not in PRESETS:
        out["preset"] = DEFAULT_PRESET
    if not isinstance(out["tag_offsets"], dict):
        out["tag_offsets"] = dict(DEFAULT_TAG_OFFSETS)
    if not isinstance(out["voice_trims"], dict):
        out["voice_trims"] = {}
    out["eq"] = normalise_eq(raw.get("eq", default_eq()))
    if not isinstance(out["user_preset"], str):
        out["user_preset"] = ""
    return out


def apply_preset(settings: Dict[str, Any], preset: str) -> Dict[str, Any]:
    """Switch preset: target and ceiling follow it (Custom keeps the
    current values)."""
    settings["preset"] = preset
    p = PRESETS[preset]
    if preset != "custom" and p["target"] is not None:
        settings["target"] = p["target"]
    settings["ceiling_db"] = p["ceiling_db"] if preset != "custom" else \
        settings.get("ceiling_db", -1.0)
    return settings


def preset_mode(settings: Dict[str, Any]) -> Optional[str]:
    return PRESETS.get(settings.get("preset"), {}).get("mode")


# ---------------------------------------------------------------------------
# Chapter parts (voice balance input)
# ---------------------------------------------------------------------------
def _get(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def chapter_parts(scene: Any, entry: Optional[Dict[str, Any]],
                  duration_s: float,
                  tag_names: Sequence[str] = tuple(DEFAULT_TAG_OFFSETS)
                  ) -> List[Dict[str, Any]]:
    """Parts of a chapter in the combined speech file: start, duration,
    voice and tag. From the Scene Combined lineage (``sources`` +
    ``silence_ms``); without lineage the whole chapter is one part of the
    Scene voice."""
    scene_voice = _get(scene, "voice_profile_id") or "scene"
    assets = {_get(a, "id"): a for a in (_get(scene, "audio_assets") or [])}
    styles = {}
    for b in _get(scene, "narration_blocks") or []:
        st = _get(b, "style")
        if st in tag_names:
            styles[_get(b, "id")] = st
    sources = (entry or {}).get("sources") or []
    if not sources:
        return [{"start_s": 0.0, "dur_s": float(duration_s),
                 "voice": scene_voice, "tag": "", "label": "Chapter"}]
    gap = float((entry or {}).get("silence_ms", 0) or 0) / 1000.0
    parts, t = [], 0.0
    for i, src in enumerate(sources):
        dur = float(src.get("duration") or 0.0)
        asset = assets.get(src.get("asset_id")) or {}
        voice = (_get(asset, "voice_profile_id") or scene_voice)
        parts.append({"start_s": t, "dur_s": dur, "voice": voice,
                      "tag": styles.get(src.get("block_id"), ""),
                      "label": "{0} · part {1}".format(
                          src.get("block_label") or "Block",
                          src.get("part_index") or i + 1)})
        t += dur + gap
    return parts


def _file_key(path: str) -> str:
    st = os.stat(path)
    return hashlib.sha1("{0}|{1}|{2}|{3}".format(
        os.path.abspath(path), st.st_size, st.st_mtime_ns,
        ANALYSIS_VERSION).encode()).hexdigest()[:20]


def analyse_chapter(speech_path: str, parts: List[Dict[str, Any]],
                    cache_dir: Optional[str] = None) -> Dict[str, Any]:
    """Loudness of every part and of the whole raw chapter, cached on the
    speech file (path, size, mtime). Returns {"parts": [lufs|None ...],
    "chapter": meters}."""
    import soundfile as sf
    spans = [(round(p["start_s"], 3), round(p["dur_s"], 3)) for p in parts]
    key = _file_key(speech_path) + hashlib.sha1(
        json.dumps(spans).encode()).hexdigest()[:8]
    cache = os.path.join(cache_dir, key + ".json") if cache_dir else None
    if cache and os.path.exists(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                return _from_json(json.load(f))
        except (OSError, ValueError):
            pass
    x, sr = sf.read(speech_path, dtype="float32", always_2d=True)
    x = x.mean(axis=1).astype(np.float64)
    kw = L.k_weight(x, sr)
    values = []
    for p in parts:
        a = int(round(p["start_s"] * sr))
        b = min(len(x), a + int(round(p["dur_s"] * sr)))
        if b - a < MIN_PART_SPEECH_S * sr:
            values.append(None)
            continue
        z = L._block_powers(kw[a:b], sr, 0.4, 0.1)
        v = L.integrated_from_powers(z)
        values.append(v if math.isfinite(v) else None)
    result = {"parts": values, "chapter": {
        "integrated": L.integrated_loudness(x, sr, kw),
        "true_peak": L.true_peak_db(x), "rms": L.rms_db(x)}}
    if cache:
        # Unique temp name: the background book analysis and a playback
        # render may measure the same chapter at the same time.
        import threading
        tmp = "{0}.{1}.{2}.part".format(cache, os.getpid(),
                                        threading.get_ident())
        try:
            os.makedirs(cache_dir, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(_to_json(result), f)
            os.replace(tmp, cache)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return result


def _to_json(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {k: _to_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_to_json(x) for x in v]
    return v


def _from_json(v):
    if isinstance(v, dict):
        return {k: (L.NEG_INF if x is None and k != "parts" else
                    _from_json(x)) for k, x in v.items()}
    return v


# ---------------------------------------------------------------------------
# Voice balance (§4.1)
# ---------------------------------------------------------------------------
def voice_table(chapters: Sequence[Tuple[List[Dict[str, Any]],
                                         List[Optional[float]]]],
                settings: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Per voice: median speech loudness of its untagged parts (all parts
    when it has none), suggested gain to the speech level (±12 dB), the
    manual trim and the resulting gain."""
    per: Dict[str, Dict[str, list]] = {}
    for parts, values in chapters:
        for p, v in zip(parts, values):
            if v is None:
                continue
            d = per.setdefault(p["voice"], {"plain": [], "all": []})
            d["all"].append(v)
            if not p.get("tag"):
                d["plain"].append(v)
    target = float(settings.get("speech_level_lufs", -18.0))
    trims = settings.get("voice_trims") or {}
    table = {}
    for voice, d in per.items():
        vals = d["plain"] or d["all"]
        median = float(statistics.median(vals))
        suggested = max(-VOICE_GAIN_LIMIT,
                        min(VOICE_GAIN_LIMIT, target - median))
        trim = float(trims.get(voice, 0.0) or 0.0)
        table[voice] = {"median": median, "parts": len(d["all"]),
                        "suggested": suggested, "trim": trim,
                        "gain": suggested + trim}
    return table


def voice_spread(table: Dict[str, Dict[str, Any]]) -> float:
    """Largest difference between two voices AFTER balancing (LU)."""
    levels = [t["median"] + t["gain"] for t in table.values()]
    return (max(levels) - min(levels)) if len(levels) > 1 else 0.0


def part_gains(parts: List[Dict[str, Any]],
               values: List[Optional[float]],
               table: Dict[str, Dict[str, Any]],
               settings: Dict[str, Any]) -> List[float]:
    """g_part = g_voice + (1 − r)·(intended − L_part), intended =
    L_voice + tag offset. Unmeasured parts get the voice gain."""
    r = max(0.0, min(1.0, float(settings.get("dramatic_range", 0.5))))
    offsets = settings.get("tag_offsets") or DEFAULT_TAG_OFFSETS
    gains = []
    for p, v in zip(parts, values):
        t = table.get(p["voice"])
        if t is None:
            gains.append(0.0)
            continue
        g = t["gain"]
        if v is not None:
            intended = t["median"] + float(offsets.get(p.get("tag"), 0.0)
                                           if p.get("tag") else 0.0)
            g += (1.0 - r) * (intended - v)
        gains.append(max(-VOICE_GAIN_LIMIT - 6, min(VOICE_GAIN_LIMIT + 6, g)))
    return gains


def gain_segments(parts: List[Dict[str, Any]], gains: List[float],
                  duration_s: float) -> List[Tuple[float, float, float]]:
    """(start, end, dB) covering the chapter: each part's gain runs to the
    next part's start (the silence between them goes with the part before,
    so changes happen at the start of a part, inside silence)."""
    segs = []
    for i, (p, g) in enumerate(zip(parts, gains)):
        a = 0.0 if i == 0 else p["start_s"]
        b = parts[i + 1]["start_s"] if i + 1 < len(parts) else duration_s
        segs.append((a, max(a, b), float(g)))
    return segs


def segment_envelope(segments: Sequence[Tuple[float, float, float]],
                     t0: float, n: int, sr: int,
                     ramp_s: float = 0.01) -> np.ndarray:
    """Linear gain per sample for [t0, t0 + n/sr), 10 ms ramps."""
    if not segments:
        return np.ones(n, dtype=np.float32)
    pts_t, pts_g = [], []
    for k, (a, b, g) in enumerate(segments):
        lin = 10 ** (g / 20.0)
        if k == 0:
            pts_t.append(a)
        else:
            pts_t.append(a + ramp_s)
        pts_g.append(lin)
        pts_t.append(b)
        pts_g.append(lin)
    t = t0 + np.arange(n) / float(sr)
    return np.interp(t, pts_t, pts_g).astype(np.float32)


# ---------------------------------------------------------------------------
# Final loudness + limiter
# ---------------------------------------------------------------------------
def _level(x: np.ndarray, sr: int, mode: str) -> float:
    return L.integrated_loudness(x, sr) if mode == MODE_LUFS else L.rms_db(x)


def master_finish(y: np.ndarray, sr: int, settings: Dict[str, Any]
                  ) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Gain to the preset target, then the true-peak limiter; iterate
    once when the limiter moved the level by more than 0.5 dB/LU.
    Returns (samples, report with before/after meters and checks)."""
    y = np.asarray(y, dtype=np.float32)
    report: Dict[str, Any] = {"preset": settings.get("preset"),
                              "before": L.measure(y, sr)}
    # T5: the master EQ shapes the mix before gain and limiter (§4 step 3;
    # "Off" = raw levels, no EQ either).
    eq = master_eq(settings)
    if eq is not None:
        y = apply_eq(y, sr, eq)
        report["eq"] = describe_eq(eq)
    mode = preset_mode(settings)
    ceiling = float(settings.get("ceiling_db", -1.0))
    gain_db = 0.0
    if mode is not None:
        level = report["before"]["integrated" if mode == MODE_LUFS
                                 else "rms"]
        if eq is not None:                   # the EQ moved the level
            level = _level(y, sr, mode)
        target = float(settings.get("target", -18.0))
        if math.isfinite(level):
            gain_db = target - level
    out, gr = L.true_peak_limit(y * np.float32(10 ** (gain_db / 20.0)), sr,
                                ceiling)
    if mode is not None and gr > 0:
        moved = _level(out, sr, mode) - float(settings.get("target"))
        if abs(moved) > 0.5:
            gain_db -= moved
            out, gr = L.true_peak_limit(
                y * np.float32(10 ** (gain_db / 20.0)), sr, ceiling)
    report["gain_db"] = gain_db
    report["limiter_db"] = gr
    report["after"] = L.measure(out, sr)
    report["checks"] = checks(report["after"], settings)
    return out, report


def master_eq(settings: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The EQ to apply (None when off: disabled, or the Off preset)."""
    if settings.get("preset") == "off":
        return None
    eq = normalise_eq(settings.get("eq", default_eq()))
    return eq if eq.get("enabled") else None


# ---------------------------------------------------------------------------
# User presets (T5): the whole chain under a name, app-wide
# ---------------------------------------------------------------------------
def user_presets_path(app_root: str) -> str:
    return os.path.join(app_root, "presets", USER_PRESETS_FILE)


def load_user_presets(path: str) -> Dict[str, Dict[str, Any]]:
    """{name: settings}; a missing or broken file is an empty list."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    items = data.get("presets") if isinstance(data, dict) else None
    if not isinstance(items, dict):
        return {}
    out = {}
    for name, raw in items.items():
        if isinstance(name, str) and name.strip() and isinstance(raw, dict):
            out[name] = preset_payload(raw)
    return out


def preset_payload(settings: Dict[str, Any]) -> Dict[str, Any]:
    """The part of the settings a user preset keeps (normalised)."""
    full = copy.deepcopy(DEFAULT_MASTER)
    full.update({k: copy.deepcopy(settings[k]) for k in USER_PRESET_KEYS
                 if k in settings})
    if full["preset"] not in PRESETS:
        full["preset"] = "custom"
    full["eq"] = normalise_eq(full.get("eq"))
    if not isinstance(full["tag_offsets"], dict):
        full["tag_offsets"] = dict(DEFAULT_TAG_OFFSETS)
    return {k: full[k] for k in USER_PRESET_KEYS}


def _write_user_presets(path: str, presets: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "{0}.{1}.tmp".format(path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "presets": presets}, f, ensure_ascii=False,
                  indent=2)
    os.replace(tmp, path)


def save_user_preset(path: str, name: str, settings: Dict[str, Any]
                     ) -> Dict[str, Dict[str, Any]]:
    name = (name or "").strip()
    if not name:
        raise ValueError("A preset needs a name.")
    presets = load_user_presets(path)
    presets[name] = preset_payload(settings)
    _write_user_presets(path, presets)
    return presets


def delete_user_preset(path: str, name: str) -> Dict[str, Dict[str, Any]]:
    presets = load_user_presets(path)
    if presets.pop(name, None) is not None:
        _write_user_presets(path, presets)
    return presets


def apply_user_preset(settings: Dict[str, Any], name: str,
                      payload: Dict[str, Any]) -> Dict[str, Any]:
    """Load a saved chain into ``settings`` (voice trims are kept)."""
    for k, v in preset_payload(payload).items():
        settings[k] = copy.deepcopy(v)
    settings["user_preset"] = name
    return settings


def checks(m: Dict[str, float], settings: Dict[str, Any]
           ) -> List[Tuple[str, bool, str]]:
    """(name, ok, detail) for the preset's delivery rules."""
    out = []
    preset = settings.get("preset")
    ceiling = float(settings.get("ceiling_db", -1.0))
    if preset == "audiobook":
        out.append(("RMS −23…−18 dB", ACX_RMS[0] <= m["rms"] <= ACX_RMS[1],
                    _fmt(m["rms"], "dB")))
        out.append(("Peak ≤ −3 dB", m["true_peak"] <= ACX_PEAK + 0.05,
                    _fmt(m["true_peak"], "dBTP")))
        out.append(("Noise floor ≤ −60 dB", m["noise_floor"] <= ACX_NOISE,
                    _fmt(m["noise_floor"], "dB")))
    elif preset in ("podcast", "streaming", "custom"):
        tgt = float(settings.get("target", -16.0))
        out.append(("Loudness {0:g} LUFS ±1".format(tgt),
                    abs(m["integrated"] - tgt) <= 1.0,
                    _fmt(m["integrated"], "LUFS")))
        out.append(("True peak ≤ {0:g} dBTP".format(ceiling),
                    m["true_peak"] <= ceiling + 0.05,
                    _fmt(m["true_peak"], "dBTP")))
    return out


def _fmt(v: float, unit: str) -> str:
    return "−∞ {0}".format(unit) if not math.isfinite(v) else \
        "{0:.1f} {1}".format(v, unit).replace("-", "−")
