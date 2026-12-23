/* guineo_dsp.dll - the audio maths of Mix & Master in C.
 *
 * Every function does what the NumPy code next to its caller does, with the
 * same formulas in the same precision; that code stays as the reference and
 * the fallback (engine/dsp_native.py, tests/test_dsp_native.py). Audio is
 * interleaved, (frames, channels). No global state: safe from any thread.
 *
 * Build: python tools/dsp/build.py
 */
#include <float.h>
#include <immintrin.h>
#include <intrin.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define API __declspec(dllexport)
#define ABI 1
#ifndef SOURCE_HASH
#define SOURCE_HASH "unknown"
#endif

typedef int64_t i64;

API int gd_abi(void) { return ABI; }
API const char *gd_source_hash(void) { return "guineo_dsp " SOURCE_HASH; }

/* Decaying filter tails must not run into (very slow) denormal numbers. */
static unsigned ftz_on(void)
{
    unsigned old = _mm_getcsr();
    _mm_setcsr(old | 0x8040);
    return old;
}

static __forceinline double get(const void *x, int f32, i64 i)
{
    return f32 ? (double)((const float *)x)[i] : ((const double *)x)[i];
}

static __forceinline double dmax(double a, double b) { return a > b ? a : b; }
static __forceinline float fmax_(float a, float b) { return a > b ? a : b; }
static __forceinline float fmin_(float a, float b) { return a < b ? a : b; }

/* ------------------------------------------------------------------------
 * Recursive filter: second-order sections (b0 b1 b2 1 a1 a2), direct form
 * II transposed. z = 2 doubles per section and channel, kept by the caller
 * between chunks. The first `skip` frames only settle the filter.
 * ---------------------------------------------------------------------- */
API int gd_sosfilt(const double *sos, int nsec, const void *x, int x32,
                   i64 n, int ch, i64 skip, void *y, int y32, double *z)
{
    unsigned csr;
    int c, s;
    i64 i;
    if (nsec < 1 || nsec > 8 || ch < 1) return -1;
    csr = ftz_on();
    for (c = 0; c < ch;) {
        int two = c + 1 < ch;
        __m128d b0[8], b1[8], b2[8], a1[8], a2[8], z1[8], z2[8];
        for (s = 0; s < nsec; s++) {
            const double *q = sos + 6 * s, *st = z + 2 * (s * ch + c);
            b0[s] = _mm_set1_pd(q[0]);
            b1[s] = _mm_set1_pd(q[1]);
            b2[s] = _mm_set1_pd(q[2]);
            a1[s] = _mm_set1_pd(q[4]);
            a2[s] = _mm_set1_pd(q[5]);
            z1[s] = _mm_set_pd(two ? st[2] : 0.0, st[0]);
            z2[s] = _mm_set_pd(two ? st[3] : 0.0, st[1]);
        }
        for (i = 0; i < n; i++) {
            i64 k = i * ch + c;
            __m128d v = _mm_set_pd(two ? get(x, x32, k + 1) : 0.0,
                                   get(x, x32, k));
            for (s = 0; s < nsec; s++) {
                __m128d o = _mm_add_pd(_mm_mul_pd(b0[s], v), z1[s]);
                z1[s] = _mm_add_pd(_mm_sub_pd(_mm_mul_pd(b1[s], v),
                                              _mm_mul_pd(a1[s], o)), z2[s]);
                z2[s] = _mm_sub_pd(_mm_mul_pd(b2[s], v),
                                   _mm_mul_pd(a2[s], o));
                v = o;
            }
            if (i < skip) continue;
            k -= skip * ch;
            if (y32) {
                __m128 f = _mm_cvtpd_ps(v);
                _mm_store_ss((float *)y + k, f);
                if (two) _mm_store_ss((float *)y + k + 1,
                                      _mm_shuffle_ps(f, f, 1));
            } else {
                _mm_store_sd((double *)y + k, v);
                if (two) _mm_storeh_pd((double *)y + k + 1, v);
            }
        }
        for (s = 0; s < nsec; s++) {
            double *st = z + 2 * (s * ch + c);
            _mm_store_sd(st, z1[s]);
            _mm_store_sd(st + 1, z2[s]);
            if (two) {
                _mm_storeh_pd(st + 2, z1[s]);
                _mm_storeh_pd(st + 3, z2[s]);
            }
        }
        c += two ? 2 : 1;
    }
    _mm_setcsr(csr);
    return 0;
}

/* ------------------------------------------------------------------------
 * Energy of windows [k*step, k*step + win): the difference of two points
 * of the running sum, over win. mean: divide by the channel count.
 * ---------------------------------------------------------------------- */
API i64 gd_block_powers(const double *x, i64 n, int ch, i64 win, i64 step,
                        int mean, double *out)
{
    i64 i, open = 0, done = 0, count;
    double sum = 0.0;
    if (n < win || win < 1 || step < 1) return 0;
    count = (n - win) / step + 1;
    for (i = 0; i <= n; i++) {
        double e;
        int c;
        if (open < count && i == open * step) out[open++] = -sum;
        while (done < count && i == done * step + win) {
            out[done] = (sum + out[done]) / (double)win;
            done++;
        }
        if (i == n || done == count) break;
        e = x[i * ch] * x[i * ch];
        for (c = 1; c < ch; c++) e += x[i * ch + c] * x[i * ch + c];
        sum += mean ? e / ch : e;
    }
    return count;
}

/* One chunk of the streaming meter: sums per `step` frames of the
 * K-weighted energy and of the power, continued from `rest` (kw sum, power
 * sum, frames in them); totals = power sum, sample peak. */
API i64 gd_step_sums(const double *kw, const double *x, i64 n, int ch,
                     i64 step, double *rest, double *kw_out, double *x_out,
                     double *totals)
{
    double ks = rest[0], ps = rest[1], all = 0.0, peak = totals[1];
    i64 have = (i64)rest[2], i, made = 0;
    int c;
    for (i = 0; i < n; i++) {
        double e = 0.0, p = 0.0;
        for (c = 0; c < ch; c++) {
            double k = kw[i * ch + c], v = x[i * ch + c];
            e += k * k;
            p += v * v;
            peak = dmax(peak, fabs(v));
        }
        p /= ch;
        ks += e;
        ps += p;
        if (++have == step) {
            kw_out[made] = ks;
            x_out[made++] = ps;
            all += ps;
            ks = ps = 0.0;
            have = 0;
        }
    }
    totals[0] += all + ps - rest[1];
    totals[1] = peak;
    rest[0] = ks;
    rest[1] = ps;
    rest[2] = (double)have;
    return made;
}

/* ------------------------------------------------------------------------
 * True peak: 4x oversampling with the 128-tap filter h of loudness.py,
 * aligned like np.convolve(zero-stuffed x, h, "same"):
 *   y[4i + p] = sum over m of x[m] * h[4(i - m) + 63 + p]
 * ---------------------------------------------------------------------- */
#define TAPS 32
#define LINE 4096
#define CTX 32

typedef struct { double c[4][TAPS]; int first[4]; int avx2; } Phases;

static int has_avx2(void)
{
    int r[4];
    __cpuid(r, 0);
    if (r[0] < 7) return 0;
    __cpuid(r, 1);
    if (!(r[2] & (1 << 27)) || !(r[2] & (1 << 12))) return 0;  /* OS, FMA */
    if ((_xgetbv(0) & 6) != 6) return 0;
    __cpuidex(r, 7, 0);
    return (r[1] >> 5) & 1;
}

static void phases_init(Phases *f, const double *h, int simd)
{
    int p, k;
    for (p = 0; p < 4; p++) {
        /* lag = i - m runs down from the largest with 4*lag + 63 + p < 128 */
        int top = (127 - 63 - p) / 4;
        f->first[p] = -top;
        for (k = 0; k < TAPS; k++) f->c[p][k] = h[4 * (top - k) + 63 + p];
    }
    f->avx2 = simd && has_avx2();
}

/* m[i] = max over the 4 phases of |y[4i + p]|. Works in groups of 32: s and
 * m need room up to the next multiple. */
static void tp_line_avx2(const double *s, int n, const Phases *f, double *m)
{
    const __m256d sign = _mm256_set1_pd(-0.0);
    int i, p, k, v;
    for (i = 0; i < n; i += 32) {
        for (p = 0; p < 4; p++) {
            const double *q = s + i + f->first[p], *c = f->c[p];
            __m256d a0 = _mm256_setzero_pd(), a1 = a0, a2 = a0, a3 = a0,
                    a4 = a0, a5 = a0, a6 = a0, a7 = a0, a[8];
            for (k = 0; k < TAPS; k++, q++) {
                __m256d w = _mm256_broadcast_sd(c + k);
                a0 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q), a0);
                a1 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q + 4), a1);
                a2 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q + 8), a2);
                a3 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q + 12), a3);
                a4 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q + 16), a4);
                a5 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q + 20), a5);
                a6 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q + 24), a6);
                a7 = _mm256_fmadd_pd(w, _mm256_loadu_pd(q + 28), a7);
            }
            a[0] = a0; a[1] = a1; a[2] = a2; a[3] = a3;
            a[4] = a4; a[5] = a5; a[6] = a6; a[7] = a7;
            for (v = 0; v < 8; v++) {
                __m256d y = _mm256_andnot_pd(sign, a[v]);
                if (p) y = _mm256_max_pd(y, _mm256_loadu_pd(m + i + 4 * v));
                _mm256_storeu_pd(m + i + 4 * v, y);
            }
        }
    }
    _mm256_zeroupper();
}

static void tp_line_c(const double *s, int n, const Phases *f, double *m)
{
    int i, p, k, j;
    for (i = 0; i < n; i += 32)
        for (p = 0; p < 4; p++) {
            const double *q = s + i + f->first[p];
            double a[32] = {0};
            for (k = 0; k < TAPS; k++, q++) {
                double w = f->c[p][k];
                for (j = 0; j < 32; j++) a[j] += w * q[j];
            }
            for (j = 0; j < 32; j++) {
                double y = fabs(a[j]);
                m[i + j] = p ? dmax(m[i + j], y) : y;
            }
        }
}

/* Oversampled peaks of frames [a, a + n), n <= LINE, of one channel. */
static void tp_line(const void *x, int x32, i64 frames, int ch, int c, i64 a,
                    int n, const Phases *f, double *m)
{
    double buf[CTX + LINE + CTX + 32];
    int i, total = CTX + ((n + 31) & ~31) + CTX;
    for (i = 0; i < total; i++) {
        i64 k = a - CTX + i;
        buf[i] = k >= 0 && k < frames ? get(x, x32, k * ch + c) : 0.0;
    }
    if (f->avx2) tp_line_avx2(buf + CTX, n, f, m);
    else tp_line_c(buf + CTX, n, f, m);
}

/* Linear true peak. Only blocks of `blk` frames whose sample peak times
 * `margin` reaches the loudest sample are oversampled. -1: no memory. */
API double gd_true_peak(const void *x, int x32, i64 n, int ch,
                        const double *h, int blk, double margin, int simd)
{
    Phases f;
    double best = 0.0, *peaks;
    i64 nb = (n + blk - 1) / blk, b, i;
    int c;
    if (n < 1) return 0.0;
    if (blk < 1 || blk > LINE) return -1.0;
    peaks = (double *)malloc((size_t)nb * sizeof(double));
    if (!peaks) return -1.0;
    phases_init(&f, h, simd);
    for (c = 0; c < ch; c++) {
        double top = 0.0, m[LINE + 32];
        for (b = 0; b < nb; b++) {
            i64 end = (b + 1) * blk < n ? (b + 1) * blk : n;
            double p = 0.0;
            for (i = b * blk; i < end; i++)
                p = dmax(p, fabs(get(x, x32, i * ch + c)));
            peaks[b] = p;
            top = dmax(top, p);
        }
        best = dmax(best, top);
        if (top <= 0.0) continue;
        for (b = 0; b < nb; b++) {
            if (peaks[b] * margin < top) continue;
            tp_line(x, x32, n, ch, c, b * blk, blk, &f, m);
            for (i = 0; i < blk; i++) best = dmax(best, m[i]);
        }
    }
    free(peaks);
    return best;
}

/* ------------------------------------------------------------------------
 * Limiter gain
 * ---------------------------------------------------------------------- */
/* Each block may rise at most rel above the one before:
 * out[i] = min over j <= i of (g[j] - rel j) + rel i, in double. */
static void release_ramp(float *g, i64 n, double rel)
{
    double low = DBL_MAX;
    i64 i;
    if (n < 2) return;
    for (i = 0; i < n; i++) {
        double r = rel * (double)i, v = (double)g[i] - r;
        if (v < low) low = v;
        g[i] = (float)(low + r);
    }
}

/* y = clip(x * gain): the block gains g, linear between block centres. */
static void apply_gain(const float *x, i64 n, int ch, const float *g, i64 nb,
                       int blk, float ceiling, float *y)
{
    i64 i = 0, j;
    int c;
    for (j = -1; j < nb && i < n; j++) {
        double centre = ((double)j + 0.5) * blk;
        double base = g[j < 0 ? 0 : j], slope = 0.0;
        i64 end = n;
        if (j + 1 < nb) {
            double next = ((double)(j + 1) + 0.5) * blk;
            end = (i64)ceil(next);
            if (end > n) end = n;
            if (j >= 0) slope = ((double)g[j + 1] - base) / (next - centre);
        }
        for (; i < end; i++) {
            float k = (float)(slope * ((double)i - centre) + base);
            for (c = 0; c < ch; c++) {
                float v = x[i * ch + c] * k;
                y[i * ch + c] = fmin_(fmax_(v, -ceiling), ceiling);
            }
        }
    }
}

/* One pass of loudness._limit_pass. Returns the smallest gain, 1.0 when
 * nothing had to be done (y is not written then), -1.0: no memory. */
API double gd_limit_pass(const float *x, i64 n, int ch, int blk,
                         double ceiling, int la, double rel, const double *h,
                         double margin, float *y, int simd)
{
    Phases f;
    i64 nb = (n + blk - 1) / blk, b, i;
    float *peak, *need, *g, top = 0.0f, low = 1.0f;
    double m[LINE + 32];
    int c, k;
    if (n < 1) return 1.0;
    if (blk < 1 || blk > LINE) return -1.0;
    peak = (float *)calloc((size_t)nb * 3, sizeof(float));
    if (!peak) return -1.0;
    need = peak + nb;
    g = need + nb;
    phases_init(&f, h, simd);
    for (c = 0; c < ch; c++) {
        i64 group = LINE / blk;
        for (b = 0; b < nb; b++) {
            i64 end = (b + 1) * blk < n ? (b + 1) * blk : n;
            float p = 0.0f;
            for (i = b * blk; i < end; i++)
                p = fmax_(p, fabsf(x[i * ch + c]));
            need[b] = p;                      /* this channel's peaks */
        }
        for (b = 0; b < nb;) {                /* runs of loud blocks */
            i64 e = b;
            while (e < nb && e - b < group &&
                   need[e] * (float)margin > (float)ceiling) e++;
            if (e == b) { b++; continue; }
            tp_line(x, 1, n, ch, c, b * blk, (int)((e - b) * blk), &f, m);
            for (i = b; i < e; i++) {
                double p = need[i];
                for (k = 0; k < blk; k++) p = dmax(p, m[(i - b) * blk + k]);
                need[i] = (float)p;
            }
            b = e;
        }
        for (b = 0; b < nb; b++) {
            peak[b] = fmax_(peak[b], need[b]);
            top = fmax_(top, need[b]);
        }
    }
    if ((double)top <= ceiling) { free(peak); return 1.0; }
    for (b = 0; b < nb; b++)
        need[b] = fmin_(1.0f, (float)ceiling / fmax_(peak[b], 1e-12f));
    for (b = 0; b < nb; b++) {        /* look-ahead, and one block back */
        float v = need[b];
        for (k = 1; k <= la && b + k < nb; k++) v = fmin_(v, need[b + k]);
        if (b) v = fmin_(v, need[b - 1]);
        g[b] = v;
    }
    release_ramp(g, nb, rel);
    for (b = 0; b < nb; b++) low = fmin_(low, g[b]);
    apply_gain(x, n, ch, g, nb, blk, (float)ceiling, y);
    free(peak);
    return low;
}

/* music_mix.safety_limit: sample peaks only. 1 = acted, 0 = nothing to do
 * (y is not written), -1 = no memory. */
API int gd_safety_limit(const float *x, i64 n, int ch, int blk,
                        double ceiling, double rel, float *y)
{
    i64 nb = (n + blk - 1) / blk, b, i;
    float top = 0.0f, *need, *g;
    for (i = 0; i < n * ch; i++) top = fmax_(top, fabsf(x[i]));
    if (n < 1 || (double)top <= ceiling) return 0;
    need = (float *)malloc((size_t)nb * 2 * sizeof(float));
    if (!need) return -1;
    g = need + nb;
    for (b = 0; b < nb; b++) {
        i64 end = ((b + 1) * blk < n ? (b + 1) * blk : n) * ch;
        float p = 0.0f;
        for (i = b * blk * ch; i < end; i++) p = fmax_(p, fabsf(x[i]));
        need[b] = fmin_(1.0f, (float)ceiling / fmax_(p, 1e-9f));
    }
    /* one block ahead, then one block back of that */
    for (b = 0; b < nb; b++)
        g[b] = b + 1 < nb ? fmin_(need[b], need[b + 1]) : need[b];
    for (b = nb - 1; b > 0; b--) g[b] = fmin_(g[b], g[b - 1]);
    release_ramp(g, nb, rel);
    apply_gain(x, n, ch, g, nb, blk, (float)ceiling, y);
    free(need);
    return 1;
}

/* ------------------------------------------------------------------------
 * Mixing
 * ---------------------------------------------------------------------- */
/* np.interp(arange(n_out) * ratio, arange(n), x) per channel. */
API void gd_resample(const void *x, int x32, i64 n, int ch, double ratio,
                     float *y, i64 n_out)
{
    i64 i;
    int c;
    for (i = 0; i < n_out; i++) {
        double t = (double)i * ratio;
        i64 j = (i64)t;
        for (c = 0; c < ch; c++) {
            double v;
            if (j >= n - 1) v = get(x, x32, (n - 1) * ch + c);
            else {
                double a = get(x, x32, j * ch + c);
                v = (get(x, x32, (j + 1) * ch + c) - a) * (t - (double)j) + a;
            }
            y[i * ch + c] = (float)v;
        }
    }
}

/* Largest |x| of each run of `len` samples. */
API void gd_frame_peaks(const float *x, i64 frames, i64 len, float *out)
{
    i64 k, i;
    for (k = 0; k < frames; k++, x += len) {
        float p = 0.0f;
        for (i = 0; i < len; i++) p = fmax_(p, fabsf(x[i]));
        out[k] = p;
    }
}

/* Ducking gain in dB: depth under speech, 0 elsewhere, linear ramps. */
API void gd_duck(const uint8_t *active, i64 n, double depth, double down,
                 double up, float *out)
{
    double g = 0.0;
    i64 i;
    for (i = 0; i < n; i++) {
        double target = active[i] ? depth : 0.0;
        if (g > target) g = dmax(target, g - down);
        else if (g < target) g = g + up < target ? g + up : target;
        out[i] = (float)g;
    }
}

/* out += music * fades * gain * ducking.
 * Fades: seconds into the clip t = from + i / sr (0 = no fade).
 * Ducking: duck[k] dB at k * frame_s, for the time (at + i) / sr. */
API void gd_add_music(float *out, const float *seg, i64 n, int ch, double sr,
                      double from, double length, double fade_in,
                      double fade_out, double gain, const float *duck,
                      i64 nduck, double frame_s, i64 at)
{
    double lin = 1.0, held = 0.0;
    i64 i, j = 0;
    int c;
    for (i = 0; i < n; i++) {
        float env = 1.0f;
        if (fade_in > 0.0 || fade_out > 0.0) {
            double t = from + (double)i / sr, v;
            if (fade_in > 0.0) {
                v = t / fade_in;
                env = (float)(env * (v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v));
            }
            if (fade_out > 0.0) {
                v = (length - t) / fade_out;
                env = (float)(env * (v < 0.0 ? 0.0 : v > 1.0 ? 1.0 : v));
            }
        }
        if (nduck) {
            double t = (double)(at + i) / sr, db;
            while (j + 1 < nduck && t >= (double)(j + 1) * frame_s) j++;
            if (j + 1 >= nduck) db = duck[nduck - 1];
            else {
                double a = (double)j * frame_s;
                db = ((double)duck[j + 1] - duck[j]) /
                     ((double)(j + 1) * frame_s - a) * (t - a) + duck[j];
            }
            if (db != held) {
                held = db;
                lin = pow(10.0, db / 20.0);
            }
        }
        for (c = 0; c < ch; c++) {
            float v = seg[i * ch + c] * env * (float)gain;
            out[i * ch + c] = (float)((double)out[i * ch + c] +
                                      (double)v * lin);
        }
    }
}
