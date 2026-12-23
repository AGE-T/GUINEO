"""guineo_dsp.dll: the heavy loops of loudness, eq, mastering and music_mix
in C (source and build: tools/dsp).

Each function returns ``None`` (or False) when the library is not there; the
caller then runs its NumPy code, which stays the reference. The C functions
use the same formulas, so the result is the same to about float32 rounding
(tests/test_dsp_native.py). They also run without holding the Python
interpreter: playback and the window stay smooth during a render.

``GUINEO_DSP=numpy`` in the environment switches the library off.
"""
from __future__ import annotations

import ctypes
import os

import numpy as np

from engine.logger import get_logger

logger = get_logger("dsp_native")

ABI = 1
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "guineo_dsp.dll")
# Tests compare the plain C loops with the AVX2 ones.
simd = 1

_P, _I, _L, _D = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int64,
                  ctypes.c_double)
_SIGNATURES = {
    "gd_sosfilt": (_I, (_P, _I, _P, _I, _L, _I, _L, _P, _I, _P)),
    "gd_block_powers": (_L, (_P, _L, _I, _L, _L, _I, _P)),
    "gd_step_sums": (_L, (_P, _P, _L, _I, _L, _P, _P, _P, _P)),
    "gd_true_peak": (_D, (_P, _I, _L, _I, _P, _I, _D, _I)),
    "gd_limit_pass": (_D, (_P, _L, _I, _I, _D, _I, _D, _P, _D, _P, _I)),
    "gd_safety_limit": (_I, (_P, _L, _I, _I, _D, _D, _P)),
    "gd_resample": (None, (_P, _I, _L, _I, _D, _P, _L)),
    "gd_frame_peaks": (None, (_P, _L, _L, _P)),
    "gd_duck": (None, (_P, _L, _D, _D, _D, _P)),
    "gd_add_music": (None, (_P, _P, _L, _I, _D, _D, _D, _D, _D, _D, _P, _L,
                            _D, _L)),
}


def _load():
    if os.environ.get("GUINEO_DSP", "").lower() == "numpy":
        logger.info("Audio maths: NumPy (GUINEO_DSP=numpy)")
        return None
    try:
        lib = ctypes.CDLL(PATH)
        if lib.gd_abi() != ABI:
            raise OSError("version {0}, needs {1}".format(lib.gd_abi(), ABI))
        for name, (result, arguments) in _SIGNATURES.items():
            function = getattr(lib, name)
            function.restype, function.argtypes = result, arguments
    except (OSError, AttributeError) as exc:
        logger.warning("Audio maths: NumPy, guineo_dsp.dll not usable (%s)",
                       exc)
        return None
    logger.info("Audio maths: native (guineo_dsp.dll)")
    return lib


lib = _load()


def _samples(x):
    """(contiguous float32/float64 array, is float32, frames, channels)."""
    x = np.asarray(x)
    if x.dtype != np.float32:
        x = x.astype(np.float64, copy=False)
    x = np.ascontiguousarray(x)
    return (x, int(x.dtype == np.float32), len(x),
            x.shape[1] if x.ndim == 2 else 1)


def _usable(x) -> bool:
    return lib is not None and np.ndim(x) in (1, 2) and np.size(x) > 0


def sosfilt(sos, x, state=None, skip: int = 0, dtype=np.float64):
    """``x`` through second-order sections. ``state`` (sections, channels, 2)
    is updated in place; the first ``skip`` frames are not returned."""
    if not _usable(x) or len(sos) > 8:
        return None
    sos = np.ascontiguousarray(sos, dtype=np.float64)
    x, f32, n, ch = _samples(x)
    if state is None:
        state = np.zeros((len(sos), ch, 2))
    y = np.empty((n - skip,) + x.shape[1:], dtype=dtype)
    if lib.gd_sosfilt(sos.ctypes.data, len(sos), x.ctypes.data, f32, n, ch,
                      skip, y.ctypes.data, int(dtype == np.float32),
                      state.ctypes.data):
        return None
    return y


def block_powers(x, win: int, step: int, mean: bool = False):
    """Window energies / win; channels added up, or averaged (``mean``)."""
    if not _usable(x) or len(x) < win:
        return None
    x, f32, n, ch = _samples(x)
    if f32:
        x = x.astype(np.float64)
    out = np.empty((n - win) // step + 1)
    lib.gd_block_powers(x.ctypes.data, n, ch, win, step, int(mean),
                        out.ctypes.data)
    return out


def step_sums(kw, x, step: int, rest, totals):
    """The streaming meter's sums for one chunk, both arrays (n, channels)
    float64. ``rest`` (3 values) and ``totals`` (2) are updated in place."""
    room = len(x) // step + 1
    ks, ps = np.empty(room), np.empty(room)
    kw, x = np.ascontiguousarray(kw), np.ascontiguousarray(x)
    made = lib.gd_step_sums(kw.ctypes.data, x.ctypes.data, len(x),
                            x.shape[1], step, rest.ctypes.data,
                            ks.ctypes.data, ps.ctypes.data,
                            totals.ctypes.data)
    return ks[:made], ps[:made]


def true_peak(x, taps, blk: int, margin: float):
    """Linear 4x oversampled peak of all channels."""
    if not _usable(x):
        return None
    x, f32, n, ch = _samples(x)
    peak = lib.gd_true_peak(x.ctypes.data, f32, n, ch, taps.ctypes.data, blk,
                            margin, simd)
    return None if peak < 0 else peak


def limit_pass(x, blk: int, ceiling: float, lookahead: int, rel: float,
               taps, margin: float):
    """(limited samples, smallest gain); ``x`` is float32."""
    if not _usable(x):
        return None
    x, _f32, n, ch = _samples(x)
    y = np.empty_like(x)
    low = lib.gd_limit_pass(x.ctypes.data, n, ch, blk, ceiling, lookahead,
                            rel, taps.ctypes.data, margin, y.ctypes.data,
                            simd)
    if low < 0:
        return None
    return (x, 1.0) if low >= 1.0 else (y, low)


def safety_limit(x, blk: int, ceiling: float, rel: float):
    """(samples, acted)."""
    if not _usable(x) or np.asarray(x).dtype != np.float32:
        return None
    x, _f32, n, ch = _samples(x)
    y = np.empty_like(x)
    acted = lib.gd_safety_limit(x.ctypes.data, n, ch, blk, ceiling, rel,
                                y.ctypes.data)
    if acted < 0:
        return None
    return (y, True) if acted else (x, False)


def resample(x, ratio: float, n_out: int):
    if not _usable(x):
        return None
    x, f32, n, ch = _samples(x)
    y = np.empty((n_out,) + x.shape[1:], dtype=np.float32)
    lib.gd_resample(x.ctypes.data, f32, n, ch, ratio, y.ctypes.data, n_out)
    return y


def frame_peaks(x, frames: int, length: int):
    if lib is None:
        return None
    x = np.ascontiguousarray(x[:frames * length], dtype=np.float32)
    out = np.empty(frames, dtype=np.float32)
    lib.gd_frame_peaks(x.ctypes.data, frames, length, out.ctypes.data)
    return out


def duck(activity, depth: float, down: float, up: float):
    if lib is None:
        return None
    a = np.ascontiguousarray(activity, dtype=np.uint8)
    out = np.empty(len(a), dtype=np.float32)
    lib.gd_duck(a.ctypes.data, len(a), depth, down, up, out.ctypes.data)
    return out


def add_music(out, seg, sr: float, start: float, length: float,
              fade_in: float, fade_out: float, gain: float, duck_db,
              frame_s: float, at: int) -> bool:
    """``out[at:] += seg`` with fades, gain and ducking, in place."""
    if lib is None or not (out.flags.c_contiguous
                           and out.dtype == np.float32):
        return False
    n = min(len(out) - at, len(seg))
    if n <= 0:
        return True
    seg = np.ascontiguousarray(seg[:n], dtype=np.float32)
    duck_db = np.ascontiguousarray(duck_db, dtype=np.float32)
    lib.gd_add_music(out[at:].ctypes.data, seg.ctypes.data, n,
                     1 if out.ndim == 1 else out.shape[1], sr, start, length,
                     fade_in, fade_out, gain, duck_db.ctypes.data,
                     len(duck_db), frame_s, at)
    return True
