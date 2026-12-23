"""Master EQ — 4 bands (MIX_AND_MASTER_DESIGN.md §4 step 3; Mix & Master
T5). Pure numpy.

Bands (RBJ "Audio EQ Cookbook" biquads, applied in series):

1. high-pass (default on, 80 Hz, Q 0.707) — rumble / proximity boom
2. low shelf (default 200 Hz, 0 dB)
3. peaking "presence" (default 3 kHz, Q 1.0, 0 dB)
4. high shelf (default 8 kHz, 0 dB)

Settings (``Project.mix["master"]["eq"]``)::

    {"enabled": True,
     "bands": [{"kind": "highpass", "on": True, "freq": 80.0, "q": 0.707},
               {"kind": "lowshelf", "on": True, "freq": 200.0, "gain": 0.0},
               {"kind": "peak", "on": True, "freq": 3000.0, "gain": 0.0,
                "q": 1.0},
               {"kind": "highshelf", "on": True, "freq": 8000.0,
                "gain": 0.0}]}

The filter is applied as its (cached) impulse response with FFT
overlap-add — the same technique as the K-weighting in ``loudness``; the
result equals the recursive filter.
"""
from __future__ import annotations

import copy
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from engine.loudness import _biquad_impulse, fft_convolve

HIGHPASS, LOWSHELF, PEAK, HIGHSHELF = "highpass", "lowshelf", "peak", \
    "highshelf"
BAND_ORDER = (HIGHPASS, LOWSHELF, PEAK, HIGHSHELF)
BAND_LABELS = {HIGHPASS: "High-pass", LOWSHELF: "Low shelf",
               PEAK: "Presence", HIGHSHELF: "High shelf"}
FREQ_RANGE = {HIGHPASS: (20.0, 300.0), LOWSHELF: (40.0, 800.0),
              PEAK: (500.0, 8000.0), HIGHSHELF: (2000.0, 16000.0)}
GAIN_RANGE = (-12.0, 12.0)
Q_RANGE = (0.3, 4.0)
SHELF_SLOPE = 1.0

DEFAULT_EQ: Dict[str, Any] = {
    "enabled": True,
    "bands": [
        {"kind": HIGHPASS, "on": True, "freq": 80.0, "q": 0.707},
        {"kind": LOWSHELF, "on": True, "freq": 200.0, "gain": 0.0},
        {"kind": PEAK, "on": True, "freq": 3000.0, "gain": 0.0, "q": 1.0},
        {"kind": HIGHSHELF, "on": True, "freq": 8000.0, "gain": 0.0},
    ],
}

# ---------------------------------------------------------------------------
# Voice tone presets — the main UI (the curve is only "Fine-tune")
# ---------------------------------------------------------------------------
def _tone(hp=80.0, low=0.0, low_f=200.0, pres=0.0, pres_f=3000.0,
          pres_q=1.0, high=0.0, high_f=8000.0, enabled=True):
    return {"enabled": enabled, "bands": [
        {"kind": HIGHPASS, "on": True, "freq": hp, "q": 0.707},
        {"kind": LOWSHELF, "on": True, "freq": low_f, "gain": low},
        {"kind": PEAK, "on": True, "freq": pres_f, "gain": pres,
         "q": pres_q},
        {"kind": HIGHSHELF, "on": True, "freq": high_f, "gain": high}]}


TONE_CUSTOM = "custom"
TONE_DEFAULT = "natural"
TONE_PRESETS: Dict[str, Dict[str, Any]] = {
    "natural": {"label": "Natural",
                "note": "Only removes rumble below 80 Hz. The voice as it "
                        "was generated.",
                "eq": _tone()},
    "warm": {"label": "Warm",
             "note": "A little more body, softer top. Good for calm, "
                     "intimate narration.",
             "eq": _tone(low=2.0, high=-1.5)},
    "clear": {"label": "Clear",
              "note": "Less mud, more presence: words are easier to "
                      "follow, also on small speakers.",
              "eq": _tone(hp=90.0, low=-1.5, low_f=250.0, pres=2.0)},
    "bright": {"label": "Bright",
               "note": "More air and detail on top. For dull or muffled "
                       "voices.",
               "eq": _tone(pres=1.0, high=2.5, high_f=10000.0)},
    "less_boom": {"label": "Less boom",
                  "note": "Tames a boomy, chesty low end (deep voices, "
                          "close-up sound).",
                  "eq": _tone(hp=100.0, low=-3.0, low_f=250.0)},
    "less_harsh": {"label": "Less harsh",
                   "note": "Softens sharp, piercing or hissy voices.",
                   "eq": _tone(pres=-2.5, pres_f=3500.0, pres_q=1.2,
                               high=-2.0)},
    "broadcast": {"label": "Broadcast",
                  "note": "Full and forward, like radio: a touch of "
                          "warmth, presence and air.",
                  "eq": _tone(hp=90.0, low=1.0, low_f=150.0, pres=2.5,
                              high=1.0, high_f=10000.0)},
    "none": {"label": "No EQ",
             "note": "The master EQ is switched off.",
             "eq": _tone(enabled=False)},
}
TONE_ORDER = ("natural", "warm", "clear", "bright", "less_boom",
              "less_harsh", "broadcast", "none")


def tone_eq(key: str) -> Dict[str, Any]:
    """The EQ of a tone preset (unknown key → Natural)."""
    return copy.deepcopy(TONE_PRESETS.get(key, TONE_PRESETS[TONE_DEFAULT])
                         ["eq"])


def match_tone(eq: Any) -> str:
    """The tone preset this EQ is, or ``TONE_CUSTOM`` (fine-tuned)."""
    eq = normalise_eq(eq)
    if not eq.get("enabled"):
        return "none"
    for key in TONE_ORDER:
        ref = normalise_eq(TONE_PRESETS[key]["eq"])
        if not ref.get("enabled"):
            continue
        if all(a["on"] == b["on"]
               and all(abs(float(a.get(k, 0.0)) - float(b.get(k, 0.0)))
                       < 1e-3 for k in ("freq", "gain", "q"))
               for a, b in zip(eq["bands"], ref["bands"])):
            return key
    return TONE_CUSTOM


_IR_CACHE: Dict[Tuple, np.ndarray] = {}


def default_eq() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_EQ)


def _clamp(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(v):
        return default
    return min(hi, max(lo, v))


def normalise_eq(raw: Any) -> Dict[str, Any]:
    """Tolerant read: missing / broken values fall back to the defaults,
    values are clamped to the band ranges."""
    out = default_eq()
    if not isinstance(raw, dict):
        return out
    out["enabled"] = bool(raw.get("enabled", True))
    got = {b.get("kind"): b for b in raw.get("bands") or []
           if isinstance(b, dict)}
    for band in out["bands"]:
        src = got.get(band["kind"])
        if not src:
            continue
        lo, hi = FREQ_RANGE[band["kind"]]
        band["on"] = bool(src.get("on", band["on"]))
        band["freq"] = _clamp(src.get("freq"), lo, hi, band["freq"])
        if "gain" in band:
            band["gain"] = _clamp(src.get("gain"), *GAIN_RANGE,
                                  band["gain"])
        if "q" in band:
            band["q"] = _clamp(src.get("q"), *Q_RANGE, band["q"])
    return out


def active_bands(eq: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The bands that change the sound (a flat shelf / peak is skipped)."""
    if not eq or not eq.get("enabled"):
        return []
    out = []
    for b in eq.get("bands") or []:
        if not b.get("on"):
            continue
        if b["kind"] != HIGHPASS and abs(float(b.get("gain", 0.0))) < 1e-6:
            continue
        out.append(b)
    return out


def biquad(band: Dict[str, Any], sr: int):
    """(b, a) normalised (a0 = 1) for one band (RBJ cookbook)."""
    kind = band["kind"]
    f0 = min(float(band["freq"]), 0.45 * sr)
    w0 = 2.0 * math.pi * f0 / sr
    cw, sw = math.cos(w0), math.sin(w0)
    if kind == HIGHPASS:
        alpha = sw / (2.0 * float(band.get("q", 0.707)))
        b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]
        a = [1 + alpha, -2 * cw, 1 - alpha]
    elif kind == PEAK:
        A = 10 ** (float(band["gain"]) / 40.0)
        alpha = sw / (2.0 * float(band.get("q", 1.0)))
        b = [1 + alpha * A, -2 * cw, 1 - alpha * A]
        a = [1 + alpha / A, -2 * cw, 1 - alpha / A]
    else:
        A = 10 ** (float(band["gain"]) / 40.0)
        alpha = sw / 2.0 * math.sqrt((A + 1 / A) * (1 / SHELF_SLOPE - 1)
                                     + 2)
        sq = 2 * math.sqrt(A) * alpha
        if kind == LOWSHELF:
            b = [A * ((A + 1) - (A - 1) * cw + sq),
                 2 * A * ((A - 1) - (A + 1) * cw),
                 A * ((A + 1) - (A - 1) * cw - sq)]
            a = [(A + 1) + (A - 1) * cw + sq,
                 -2 * ((A - 1) + (A + 1) * cw),
                 (A + 1) + (A - 1) * cw - sq]
        else:
            b = [A * ((A + 1) + (A - 1) * cw + sq),
                 -2 * A * ((A - 1) + (A + 1) * cw),
                 A * ((A + 1) + (A - 1) * cw - sq)]
            a = [(A + 1) - (A - 1) * cw + sq,
                 2 * ((A - 1) - (A + 1) * cw),
                 (A + 1) - (A - 1) * cw - sq]
    a0 = a[0]
    return [v / a0 for v in b], [1.0, a[1] / a0, a[2] / a0]


def response_db(eq: Dict[str, Any], freqs: Sequence[float],
                sr: int = 48000) -> np.ndarray:
    """Magnitude response (dB) of the whole EQ at ``freqs`` (the curve)."""
    f = np.asarray(freqs, dtype=np.float64)
    z = np.exp(-1j * 2.0 * np.pi * f / sr)
    total = np.zeros(len(f))
    for band in active_bands(eq):
        b, a = biquad(band, sr)
        h = (b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z
                                                 + a[2] * z * z)
        total += 20.0 * np.log10(np.maximum(np.abs(h), 1e-12))
    return total


def _key(eq: Dict[str, Any], sr: int) -> Tuple:
    return (sr,) + tuple((b["kind"], round(float(b["freq"]), 3),
                          round(float(b.get("gain", 0.0)), 3),
                          round(float(b.get("q", 0.0)), 4))
                         for b in active_bands(eq))


def eq_ir(eq: Dict[str, Any], sr: int) -> Optional[np.ndarray]:
    """Impulse response of the active bands (None = nothing to do)."""
    bands = active_bands(eq)
    if not bands:
        return None
    key = _key(eq, sr)
    ir = _IR_CACHE.get(key)
    if ir is None:
        n = int(sr * 1.0)
        x = np.zeros(n)
        x[0] = 1.0
        for band in bands:
            b, a = biquad(band, sr)
            x = _biquad_impulse(b, a, x)
        tail = np.flatnonzero(np.abs(x) > 1e-7)
        ir = x[:tail[-1] + 1] if len(tail) else x[:1]
        if len(_IR_CACHE) > 32:
            _IR_CACHE.clear()
        _IR_CACHE[key] = ir
    return ir


def apply_eq(x: np.ndarray, sr: int, eq: Dict[str, Any],
             context: Optional[np.ndarray] = None) -> np.ndarray:
    """``x`` through the EQ (float32). ``context`` = the samples just
    before ``x`` (chunked processing keeps the filter continuous)."""
    from engine import dsp_native
    from engine.loudness import _sps
    if dsp_native.lib is not None or _sps is not None:
        # 2026-12-18: the biquads run recursively (C, or scipy) — context
        # (≤ 1 s before x) settles the filters as in one long pass.
        bands = active_bands(eq)
        if not bands:
            return np.asarray(x, dtype=np.float32)
        sos = np.array([list(b) + list(a) for b, a in
                        (biquad(band, sr) for band in bands)])
        xs = np.asarray(x, dtype=np.float64)
        pre = np.zeros((0,) + xs.shape[1:]) if context is None else \
            np.asarray(context, dtype=np.float64)
        joined = np.concatenate([pre, xs])
        y = dsp_native.sosfilt(sos, joined, skip=len(pre), dtype=np.float32)
        if y is not None:
            return y
        if _sps is None:                     # empty input
            return xs.astype(np.float32)
        y = _sps.sosfilt(sos, joined, axis=0)
        return y[len(pre):].astype(np.float32)
    ir = eq_ir(eq, sr)
    if ir is None:
        return np.asarray(x, dtype=np.float32)
    if np.ndim(x) == 2:                     # stereo: per channel
        cols = []
        for c in range(np.shape(x)[1]):
            ctx = None if context is None else np.asarray(context)[:, c]
            cols.append(apply_eq(np.asarray(x)[:, c], sr, eq, ctx))
        return np.stack(cols, axis=1).astype(np.float32)
    x = np.asarray(x, dtype=np.float64)
    pre = np.zeros(0) if context is None else \
        np.asarray(context, dtype=np.float64)[-(len(ir) - 1):] \
        if len(ir) > 1 else np.zeros(0)
    y = fft_convolve(np.concatenate([pre, x]), ir)[len(pre):]
    return y.astype(np.float32)


def describe(eq: Dict[str, Any]) -> str:
    """'HP 80 Hz · presence +2 dB @ 3 kHz' (report / tooltips)."""
    parts = []
    for b in active_bands(eq):
        f = b["freq"]
        fs = "{0:g} kHz".format(round(f / 1000.0, 1)) if f >= 1000 else \
            "{0:g} Hz".format(round(f))
        if b["kind"] == HIGHPASS:
            parts.append("HP " + fs)
        else:
            parts.append("{0} {1:+.1f} dB @ {2}".format(
                BAND_LABELS[b["kind"]].lower(), b["gain"], fs))
    return " · ".join(parts) if parts else "flat"
