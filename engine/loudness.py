"""Loudness and peak measurement (ITU-R BS.1770-4 / EBU R128) and a
true-peak limiter (MIX_AND_MASTER_DESIGN.md §4, §4.1, §5;
Mix & Master T3).

No scipy in the app: the K-weighting IIR (the two libebur128 biquads,
designed for any sample rate) is applied as its impulse response,
truncated where it has decayed below −150 dB, with FFT overlap-add —
the same result as the recursive filter to well under 0.01 LU.

2026-12-23: the heavy loops run in C (``engine/dsp_native.py``); the numpy
code below is the reference and runs when the library is missing.

Mono (1-D) or stereo ((samples, channels)) input: the channel energies
add up for loudness (BS.1770, weight 1.0 for L/R), peaks are the
louder channel's, the limiter is linked. Silence → ``-inf``.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

import numpy as np

from engine import dsp_native

try:  # 2026-12-18: recursive filters when scipy is there (much faster)
    from scipy import signal as _sps
except Exception:  # pragma: no cover - numpy-only fallback
    _sps = None

ABS_GATE = -70.0
REL_GATE = -10.0
LRA_REL_GATE = -20.0
NEG_INF = float("-inf")

_IR_CACHE: Dict[int, np.ndarray] = {}
_TP_FILTERS: Dict[int, np.ndarray] = {}


# ---------------------------------------------------------------------------
# K-weighting
# ---------------------------------------------------------------------------
def _k_biquads(sr: int):
    """(b, a) of the two K-weighting stages at ``sr`` (libebur128)."""
    f0, G, Q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    K = math.tan(math.pi * f0 / sr)
    Vh = 10 ** (G / 20.0)
    Vb = Vh ** 0.4996667741545416
    a0 = 1.0 + K / Q + K * K
    b1 = [(Vh + Vb * K / Q + K * K) / a0, 2.0 * (K * K - Vh) / a0,
          (Vh - Vb * K / Q + K * K) / a0]
    a1 = [1.0, 2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0]
    f0, Q = 38.13547087602444, 0.5003270373238773
    K = math.tan(math.pi * f0 / sr)
    d = 1.0 + K / Q + K * K
    b2 = [1.0, -2.0, 1.0]
    a2 = [1.0, 2.0 * (K * K - 1.0) / d, (1.0 - K / Q + K * K) / d]
    return (b1, a1), (b2, a2)


def _biquad_impulse(b, a, x):
    y = np.zeros_like(x)
    x1 = x2 = y1 = y2 = 0.0
    b0, b1_, b2 = b
    _, a1, a2 = a
    for i in range(len(x)):
        xi = x[i]
        yi = b0 * xi + b1_ * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1 = x1, xi
        y2, y1 = y1, yi
        y[i] = yi
    return y


def k_weighting_ir(sr: int) -> np.ndarray:
    """Impulse response of the K-weighting filter (cached per rate)."""
    ir = _IR_CACHE.get(sr)
    if ir is None:
        n = int(sr * 0.75)                 # 38 Hz high-pass: < −150 dB by then
        imp = np.zeros(n)
        imp[0] = 1.0
        s1, s2 = _k_biquads(sr)
        ir = _biquad_impulse(*s2, _biquad_impulse(*s1, imp))
        tail = np.flatnonzero(np.abs(ir) > 1e-8)
        ir = ir[:tail[-1] + 1] if len(tail) else ir[:1]
        _IR_CACHE[sr] = ir
    return ir


def fft_convolve(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    """Linear convolution, output trimmed to len(x) (overlap-add, FFT
    size ~8× the filter length)."""
    x = np.asarray(x, dtype=np.float64)
    n, m = len(x), len(h)
    if n == 0:
        return x
    nfft = max(16384, 1 << int(math.ceil(math.log2(8 * m))))
    block = nfft - m + 1
    H = np.fft.rfft(h, nfft)
    out = np.zeros(n + m - 1)
    for i in range(0, n, block):
        seg = x[i:i + block]
        y = np.fft.irfft(np.fft.rfft(seg, nfft) * H, nfft)[:len(seg) + m - 1]
        out[i:i + len(y)] += y
    return out[:n]


_SOS_CACHE: Dict[int, np.ndarray] = {}


def k_sos(sr: int) -> np.ndarray:
    """The two K-weighting biquads as second-order sections."""
    sos = _SOS_CACHE.get(sr)
    if sos is None:
        (b1, a1), (b2, a2) = _k_biquads(sr)
        sos = np.array([list(b1) + list(a1), list(b2) + list(a2)])
        _SOS_CACHE[sr] = sos
    return sos


def k_weight(x: np.ndarray, sr: int) -> np.ndarray:
    """K-weighted signal; a (n, channels) input is filtered per channel."""
    y = dsp_native.sosfilt(k_sos(sr), x)
    if y is not None:
        return y
    if _sps is not None:
        return _sps.sosfilt(k_sos(sr), np.asarray(x, dtype=np.float64),
                            axis=0)
    if np.ndim(x) == 2:
        ir = k_weighting_ir(sr)
        return np.stack([fft_convolve(x[:, c], ir)
                         for c in range(x.shape[1])], axis=1)
    return fft_convolve(x, k_weighting_ir(sr))


def _power(x: np.ndarray) -> np.ndarray:
    """Per-sample power: x² (mono) or the channel mean of x² (stereo —
    equal to the mono value when both channels carry the same signal)."""
    x = np.asarray(x, dtype=np.float64)
    return np.mean(x * x, axis=1) if x.ndim == 2 else x * x


# ---------------------------------------------------------------------------
# Loudness
# ---------------------------------------------------------------------------
def _block_powers(kw: np.ndarray, sr: int, win_s: float, step_s: float
                  ) -> np.ndarray:
    win, step = int(round(win_s * sr)), int(round(step_s * sr))
    if len(kw) < win:
        return np.zeros(0)
    z = dsp_native.block_powers(kw, win, step)
    if z is not None:
        return z
    # BS.1770: the channel energies add up (weight 1.0 for L and R).
    e = np.sum(kw * kw, axis=1) if kw.ndim == 2 else kw * kw
    c = np.concatenate([[0.0], np.cumsum(e)])
    starts = np.arange(0, len(kw) - win + 1, step)
    return (c[starts + win] - c[starts]) / win


def _lufs(power) -> float:
    return -0.691 + 10.0 * math.log10(power) if power > 0 else NEG_INF


def integrated_from_powers(z: np.ndarray) -> float:
    if not len(z):
        return NEG_INF
    with np.errstate(divide="ignore"):
        l = -0.691 + 10.0 * np.log10(np.maximum(z, 1e-30))
    z1 = z[l > ABS_GATE]
    if not len(z1):
        return NEG_INF
    rel = _lufs(float(z1.mean())) + REL_GATE
    l1 = -0.691 + 10.0 * np.log10(z1)
    z2 = z1[l1 > rel]
    return _lufs(float(z2.mean())) if len(z2) else NEG_INF


def integrated_loudness(x: np.ndarray, sr: int,
                        kw: Optional[np.ndarray] = None) -> float:
    """Gated integrated loudness (LUFS), 400 ms blocks, 75 % overlap."""
    if kw is None:
        kw = k_weight(x, sr)
    return integrated_from_powers(_block_powers(kw, sr, 0.4, 0.1))


def short_term_max(kw: np.ndarray, sr: int) -> float:
    z = _block_powers(kw, sr, 3.0, 0.1)
    return _lufs(float(z.max())) if len(z) else NEG_INF


def loudness_range(kw: np.ndarray, sr: int) -> float:
    """EBU Tech 3342 LRA (LU)."""
    z = _block_powers(kw, sr, 3.0, 0.1)
    if not len(z):
        return 0.0
    l = -0.691 + 10.0 * np.log10(np.maximum(z, 1e-30))
    z1 = z[l > ABS_GATE]
    if not len(z1):
        return 0.0
    rel = _lufs(float(z1.mean())) + LRA_REL_GATE
    l1 = -0.691 + 10.0 * np.log10(z1)
    l2 = l1[l1 > rel]
    if len(l2) < 2:
        return 0.0
    return float(np.percentile(l2, 95) - np.percentile(l2, 10))


# ---------------------------------------------------------------------------
# Peaks
# ---------------------------------------------------------------------------
def _tp_filter(factor: int = 4, taps_per_phase: int = 32) -> np.ndarray:
    h = _TP_FILTERS.get(factor)
    if h is None:
        n = factor * taps_per_phase
        t = (np.arange(n) - (n - 1) / 2.0) / factor
        h = np.sinc(t) * np.kaiser(n, 7.0)
        h = h * factor / h.sum()
        _TP_FILTERS[factor] = h
    return h


def oversample(x: np.ndarray, factor: int = 4) -> np.ndarray:
    """Zero-stuffed windowed-sinc interpolation (BS.1770-4 Annex 2),
    aligned like ``np.convolve(..., mode="same")``; FFT convolution for
    long runs."""
    h = _tp_filter(factor)
    if _sps is not None and len(x) >= 2048:
        # Polyphase, float32 FFT per phase (2× the old speed; a peak meter
        # needs far less than float32's precision).
        off = (len(h) - 1) // 2
        xp = np.concatenate([np.asarray(x, dtype=np.float32),
                             np.zeros(len(h), np.float32)])
        full = np.zeros(len(xp) * factor, np.float32)
        for p in range(factor):
            full[p::factor] = _sps.oaconvolve(
                xp, h[p::factor].astype(np.float32), mode="full"
            )[:len(xp)]
        out = full[off:off + len(x) * factor]
        return out.astype(np.float64)
    up = np.zeros(len(x) * factor)
    up[::factor] = x
    if len(up) < 8192:
        return np.convolve(up, h, mode="same")
    off = (len(h) - 1) // 2
    full = fft_convolve(np.concatenate([up, np.zeros(off)]), h)
    return full[off:off + len(up)]


def _runs(mask: np.ndarray):
    """(start, end) of the runs of True in ``mask``."""
    idx = np.flatnonzero(mask)
    if not len(idx):
        return []
    cuts = np.flatnonzero(np.diff(idx) > 1)
    starts = np.concatenate([[idx[0]], idx[cuts + 1]])
    ends = np.concatenate([idx[cuts], [idx[-1]]]) + 1
    return list(zip(starts.tolist(), ends.tolist()))


def to_db(v: float) -> float:
    return 20.0 * math.log10(v) if v > 0 else NEG_INF


def sample_peak_db(x: np.ndarray) -> float:
    return to_db(float(np.max(np.abs(x)))) if len(x) else NEG_INF


ISP_MARGIN = 10 ** (6.0 / 20)      # inter-sample peaks stay within this


def true_peak_db(x: np.ndarray, blk: int = 4096) -> float:
    """4× oversampled peak. Only blocks whose sample peak is within 6 dB
    of the loudest sample are oversampled — a quieter block cannot hold
    the true peak (inter-sample overs of real programme stay well under
    6 dB)."""
    if not len(x):
        return NEG_INF
    x = np.asarray(x)
    peak = dsp_native.true_peak(x, _tp_filter(), blk, ISP_MARGIN)
    if peak is not None:
        return to_db(peak)
    if x.ndim == 2:
        return max(true_peak_db(x[:, c], blk) for c in range(x.shape[1]))
    nb = -(-len(x) // blk)
    pad = np.zeros(nb * blk)
    pad[:len(x)] = x
    bpk = np.abs(pad).reshape(nb, blk).max(axis=1)
    top = float(bpk.max())
    if top <= 0:
        return NEG_INF
    best = top
    ctx = 32                     # context so the filter edges stay outside
    cand = bpk * ISP_MARGIN >= top
    if cand.mean() > 0.25:       # limited / dense audio: one pass is faster
        return to_db(max(best, float(np.max(np.abs(oversample(pad))))))
    for a, b in _runs(cand):
        lo = max(0, a * blk - ctx)
        seg = np.abs(oversample(pad[lo:b * blk + ctx]))
        off = (a * blk - lo) * 4
        best = max(best, float(np.max(seg[off:off + (b - a) * blk * 4])))
    return to_db(best)


def rms_db(x: np.ndarray) -> float:
    if not len(x):
        return NEG_INF
    return to_db(float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))))


def noise_floor_db(x: np.ndarray, sr: int, win_s: float = 0.5) -> float:
    """Quietest 0.5 s RMS window (ACX "noise floor" / room tone)."""
    win = int(sr * win_s)
    if len(x) < win:
        return rms_db(x)
    step = max(1, win // 5)
    ms = dsp_native.block_powers(x, win, step, mean=True)
    if ms is None:
        c = np.concatenate([[0.0], np.cumsum(_power(x))])
        starts = np.arange(0, len(x) - win + 1, step)
        ms = (c[starts + win] - c[starts]) / win
    return to_db(float(np.sqrt(ms.min())))


def measure(x: np.ndarray, sr: int) -> Dict[str, float]:
    """All meters at once (one K-weighting pass)."""
    x = np.asarray(x, dtype=np.float64)
    kw = k_weight(x, sr)
    return {"integrated": integrated_loudness(x, sr, kw),
            "short_term_max": short_term_max(kw, sr),
            "lra": loudness_range(kw, sr),
            "true_peak": true_peak_db(x),
            "sample_peak": sample_peak_db(x),
            "rms": rms_db(x),
            "noise_floor": noise_floor_db(x, sr)}


# ---------------------------------------------------------------------------
# True-peak limiter
# ---------------------------------------------------------------------------
def true_peak_limit(x: np.ndarray, sr: int, ceiling_db: float = -1.0,
                    release_s: float = 0.1, lookahead_s: float = 0.005,
                    passes: int = 3):
    """See :func:`_limit_pass`. Heavy limiting modulates the signal fast
    enough to leave small inter-sample overs, so the result is checked
    and limited again (at most ``passes`` times in all)."""
    y, gr = _limit_pass(x, sr, ceiling_db, release_s, lookahead_s)
    for _ in range(passes - 1):
        if gr == 0.0 or true_peak_db(y) <= ceiling_db + 0.02:
            break
        y, more = _limit_pass(y, sr, ceiling_db, release_s, lookahead_s)
        gr += more
    return y, gr


def _limit_pass(x: np.ndarray, sr: int, ceiling_db: float,
                release_s: float, lookahead_s: float):
    """Gain only where the (4× oversampled) peak would pass the ceiling.
    1 ms blocks; the gain reaches its minimum ``lookahead_s`` early and
    recovers linearly over ``release_s``. Returns (y, gain_reduction_db
    max) — 0.0 when it did nothing."""
    x = np.asarray(x, dtype=np.float32)
    if not len(x):
        return x, 0.0
    ceiling = 10 ** (ceiling_db / 20.0)
    blk = max(1, sr // 1000)
    la = max(1, int(round(lookahead_s * 1000)))
    rel = 1.0 / max(1.0, release_s * 1000.0)
    done = dsp_native.limit_pass(x, blk, ceiling, la, rel, _tp_filter(),
                                 ISP_MARGIN)
    if done is not None:
        y, low = done
        return y, float(-to_db(low)) if low < 1.0 else 0.0
    nb = -(-len(x) // blk)
    # Stereo: one gain for both channels (linked — the image never
    # moves), driven by the louder channel.
    chans = [x[:, c] for c in range(x.shape[1])] if x.ndim == 2 else [x]
    peak = None
    for ch in chans:
        p = _block_true_peaks(ch, nb, blk, ceiling)
        if p is None:
            continue
        peak = p if peak is None else np.maximum(peak, p)
    if peak is None or float(peak.max()) <= ceiling:
        return x, 0.0
    need = np.minimum(1.0, ceiling / np.maximum(peak, 1e-12))
    g = need.copy()
    for k in range(1, la + 1):             # look-ahead (and one block back)
        g[:-k] = np.minimum(g[:-k], need[k:])
    g[1:] = np.minimum(g[1:], need[:-1])
    g = release_ramp(g, rel)
    centers = (np.arange(nb) + 0.5) * blk
    gs = np.interp(np.arange(len(x)), centers, g).astype(np.float32)
    if x.ndim == 2:
        gs = gs[:, None]
    # Interpolation between blocks may leave a hair over: final clamp at
    # the sample level (true peak stays within a few hundredths of a dB).
    y = np.clip(x * gs, -ceiling, ceiling).astype(np.float32)
    return y, float(-to_db(float(g.min())))


def release_ramp(g: np.ndarray, rel: float) -> np.ndarray:
    """Linear gain recovery: each block may rise at most ``rel`` above the
    previous one (``g[i] = min(g[i], g[i-1] + rel)``). Vectorised
    (2026-12-18): the per-block Python loop held the interpreter for
    seconds on a long chapter and starved the playback callback (choppy
    sound). Same values: min over j <= i of g[j] + rel * (i - j)."""
    if len(g) < 2:
        return g
    ramp = rel * np.arange(len(g), dtype=np.float64)
    out = np.minimum.accumulate(np.asarray(g, dtype=np.float64) - ramp) + ramp
    return out.astype(g.dtype)


def _block_true_peaks(x: np.ndarray, nb: int, blk: int, ceiling: float):
    """Per 1 ms block: the (4× oversampled where it matters) peak of one
    channel; None when no block can reach the ceiling."""
    pad = np.zeros(nb * blk, dtype=np.float32)
    pad[:len(x)] = x
    peak = np.abs(pad).reshape(nb, blk).max(axis=1)
    # Oversample only the blocks that could pass the ceiling between
    # samples (in runs, with a few samples of context).
    cand = peak * ISP_MARGIN > ceiling
    if not cand.any():
        return None
    for a, b in _runs(cand):
        lo = max(0, a * blk - 32)
        seg = np.abs(oversample(pad[lo:b * blk + 32]))
        off = (a * blk - lo) * 4
        seg = seg[off:off + (b - a) * blk * 4]
        peak[a:b] = np.maximum(peak[a:b],
                               seg.reshape(b - a, blk * 4).max(axis=1))
    return peak


# ---------------------------------------------------------------------------
# Streaming meters (Mix & Master T5: "Master…" on long files)
# ---------------------------------------------------------------------------
class StreamMeter:
    """The ``measure`` meters for audio that arrives in chunks (a whole
    book never sits in memory). Keeps only 100 ms sums: K-weighted energy
    (gating blocks, short-term, LRA), raw energy (RMS, noise floor) and
    the peaks. Equal to ``measure`` on the joined signal (the K filter
    runs with the previous samples as context)."""

    def __init__(self, sr: int, true_peak: bool = True):
        self.sr = sr
        self._want_tp = true_peak          # False: level only (faster)
        self.step = int(round(0.1 * sr))
        self._ir = k_weighting_ir(sr)
        # Internally (samples, channels); mono is one channel.
        self._ctx = None                   # last input samples (K context)
        self._tp_tail = None               # last samples (true-peak context)
        self._kw_rest = None               # K-weighted energy < one step
        self._x_rest = None                # power < one step
        self._kw_sums: List[float] = []
        self._x_sums: List[float] = []
        self.n = 0
        self._sq = 0.0
        self._peak = 0.0
        self._tp = NEG_INF

    def add(self, x: np.ndarray) -> None:
        """Mono samples (1-D) or (samples, channels)."""
        x = np.asarray(x, dtype=np.float64)
        x = x.reshape(-1, 1) if x.ndim == 1 else x
        if not len(x):
            return
        ch = x.shape[1]
        if dsp_native.lib is not None:
            self._add_native(x, ch)
            return
        if self._ctx is None:
            self._ctx = np.zeros((0, ch))
            self._tp_tail = np.zeros((0, ch))
            self._kw_rest = np.zeros(0)
            self._x_rest = np.zeros(0)
        if _sps is not None:
            # Recursive K filter with its state carried across chunks.
            if getattr(self, "_zi", None) is None:
                self._zi = np.zeros((2, 2, ch))
            kw, self._zi = _sps.sosfilt(k_sos(self.sr), x, axis=0,
                                        zi=self._zi)
        else:
            m = len(self._ir) - 1
            pre = self._ctx[-m:] if m > 0 else np.zeros((0, ch))
            joined = np.concatenate([pre, x])
            kw = np.stack([fft_convolve(joined[:, c], self._ir)[len(pre):]
                           for c in range(ch)], axis=1)
            self._ctx = joined[-max(m, 1):]
        self.n += len(x)
        pw = np.mean(x * x, axis=1)            # = x² for mono
        self._sq += float(np.sum(pw))
        self._peak = max(self._peak, float(np.max(np.abs(x))))
        seg = np.concatenate([self._tp_tail, x])
        if self._want_tp:
            self._tp = max(self._tp, true_peak_db(seg if ch > 1
                                                  else seg[:, 0]))
        self._tp_tail = x[-64:]
        ke = np.concatenate([self._kw_rest, np.sum(kw * kw, axis=1)])
        xs = np.concatenate([self._x_rest, pw])
        full = len(ke) // self.step * self.step
        if full:
            self._kw_sums.extend(np.sum(
                ke[:full].reshape(-1, self.step), axis=1).tolist())
            self._x_sums.extend(np.sum(
                xs[:full].reshape(-1, self.step), axis=1).tolist())
        self._kw_rest = ke[full:]
        self._x_rest = xs[full:]

    def _add_native(self, x: np.ndarray, ch: int) -> None:
        if self._tp_tail is None:
            self._tp_tail = np.zeros((0, ch))
            self._state = np.zeros((2, ch, 2))   # K filter
            self._rest = np.zeros(3)             # sums of an open 100 ms step
            self._totals = np.zeros(2)           # power, sample peak
        kw = dsp_native.sosfilt(k_sos(self.sr), x, self._state)
        ks, ps = dsp_native.step_sums(kw, x, self.step, self._rest,
                                      self._totals)
        self._kw_sums.extend(ks.tolist())
        self._x_sums.extend(ps.tolist())
        self.n += len(x)
        self._sq, self._peak = self._totals.tolist()
        if self._want_tp:
            self._tp = max(self._tp, true_peak_db(
                np.concatenate([self._tp_tail, x])))
        self._tp_tail = x[-64:]

    def _windows(self, sums: np.ndarray, k: int) -> np.ndarray:
        if len(sums) < k:
            return np.zeros(0)
        c = np.concatenate([[0.0], np.cumsum(sums)])
        return (c[k:] - c[:-k]) / (k * self.step)

    def result(self) -> Dict[str, float]:
        kws = np.asarray(self._kw_sums)
        xs = np.asarray(self._x_sums)
        z4 = self._windows(kws, 4)
        z30 = self._windows(kws, 30)
        if len(z30):
            l = -0.691 + 10.0 * np.log10(np.maximum(z30, 1e-30))
            z1 = z30[l > ABS_GATE]
            lra = 0.0
            if len(z1):
                rel = _lufs(float(z1.mean())) + LRA_REL_GATE
                l1 = -0.691 + 10.0 * np.log10(z1)
                l2 = l1[l1 > rel]
                if len(l2) >= 2:
                    lra = float(np.percentile(l2, 95)
                                - np.percentile(l2, 10))
            st = _lufs(float(z30.max()))
        else:
            lra, st = 0.0, NEG_INF
        win = int(self.sr * 0.5)
        if self.n < win:
            floor = to_db(math.sqrt(self._sq / self.n)) if self.n else \
                NEG_INF
        else:
            w5 = self._windows(xs, 5) * (5 * self.step) / win
            floor = to_db(math.sqrt(float(w5.min()))) if len(w5) else \
                NEG_INF
        return {"integrated": integrated_from_powers(z4),
                "short_term_max": st, "lra": lra, "true_peak": self._tp,
                "sample_peak": to_db(self._peak),
                "rms": to_db(math.sqrt(self._sq / self.n)) if self.n
                else NEG_INF,
                "noise_floor": floor}
