"""Exact decoder kernels: scalar oracle against the selected host/NEON path."""
from pathlib import Path
import importlib.util
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


KERNELS_C = r'''
#include <assert.h>
#include <string.h>
#include "rk_cvbs_demod.c"

static void test_q12(void)
{
    for (int sign = -25939; sign <= 25939; sign += 51878) {
        for (int i = -128; i < 128; i += 8) {
            int8_t samples[8];
            int16_t got[8];
            for (int j = 0; j < 8; ++j) samples[j] = (int8_t)(i + j);
#if RK_NEON
            vst1q_s16(got, rk_decode_q12x8(vld1_s8(samples), (int16_t)sign));
#else
            for (int j = 0; j < 8; ++j) got[j] = rk_decode_q12((uint8_t)samples[j], sign);
#endif
            for (int j = 0; j < 8; ++j) {
                int32_t ref = (samples[j] * sign + 128) >> 8;
                int32_t mulh = (((int32_t)samples[j] * 128) * sign + 16384) >> 15;
                assert(got[j] == ref && mulh == ref);
            }
        }
    }
}

static void test_luma(void)
{
    int16_t input[CVBS_OUT_W], got[CVBS_OUT_W];
    for (unsigned i = 0; i < CVBS_OUT_W; ++i)
        input[i] = (int16_t)((i * 19723u + 12345u) & 65535u);
    rk_pq_tables();
    assert(rk_decode_luma_pairs(g_pq_taps[1][2], g_pq_taps[1][3]) == 1u);
    assert(rk_decode_luma_pairs(g_pq_taps[4][2], g_pq_taps[4][3]) == 2u);
    assert(rk_decode_luma_pairs(g_pq_taps[8][2], g_pq_taps[8][3]) == 3u);
    for (int k = 1; k <= 8; ++k) {
        memcpy(got, input, sizeof got);
        rk_pq_luma(got, k * RK_PQ_ONE / 8);
        for (int x = 0; x < CVBS_OUT_W; ++x) {
            int32_t acc = input[x] * g_pq_taps[k][0];
            for (int t = 1; t <= 3; ++t) {
                int a = x - t < 0 ? 0 : x - t;
                int b = x + t >= CVBS_OUT_W ? CVBS_OUT_W - 1 : x+t;
                acc += (input[a] + input[b]) * g_pq_taps[k][t];
            }
            assert(got[x] == (int16_t)((acc + 8192) >> 14));
        }
    }
}

static void test_short_lines(void)
{
    static fm_cvbs_demod_t demod;
    static int16_t lb[2048 + 4];
    int16_t y[CVBS_OUT_W], k[CVBS_OUT_W], cp[CVBS_OUT_W], cq[CVBS_OUT_W];
    int16_t tail[8];
    const unsigned prefix_cases[] = {0, 1, 7, 8, 31, 127, 500, 639, 640};
    /* kind 0: the general path; 1: |lb| <= 16382, the line's `small` path, at its bounds; 2: the
     * FIR's largest output, 18193, general path */
    for (int kind = 0; kind < 3; ++kind)
    for (int pal = 0; pal <= 1; ++pal) {
        const int small = kind == 1, top = kind == 2 ? 18193 : 16382;
        uint32_t seed = 11u + (uint32_t)pal;
        for (int i = 0; i < 2052; ++i) {
            seed = seed * 1664525u + 1013904223u;
            lb[i] = kind == 0 ? (int16_t)((i * 3137u) % 20001u - 10000u)
                  : (int16_t)(seed >> 30 ? ((seed >> 20) & 1u ? top : -top) : (int)((seed >> 8) % (2u * (unsigned)top + 1u)) - top);
            if (kind == 2 && i) {             /* and its largest step between two samples, 18686 */
                if (lb[i] - lb[i-1] > 18686) lb[i] = (int16_t)(lb[i-1] + 18686);
                if (lb[i] - lb[i-1] < -18686) lb[i] = (int16_t)(lb[i-1] - 18686);
            }
        }
        fm_cvbs_init(&demod, 15360000u, 1);
        rk_fx_tables(&demod, 15360000u, pal);
        assert(TN.ok && !TN.wide);
        assert((RK_FX_SMALL_PEAK * 25939 / 256 + 1) * (int64_t)45964 / 32768 + 1 <= 16382);
        rk_fx_pixel(743.625f, 0.5f * 15360000.0f / (pal ? 4433618.75f : 3579545.45f),
                    TWO_PI_F * (pal ? 4433618.75f : 3579545.45f) / 15360000.0f,
                    0, &tail[0], &tail[1], &tail[2], &tail[3], &tail[4], &tail[5], &tail[6], &tail[7]);
        for (unsigned n = 0; n < sizeof(prefix_cases)/sizeof(prefix_cases[0]); ++n) {
            int prefix = (int)prefix_cases[n];
            rk_fx_comb_chroma(lb, TX.i0, TX.f0, TX.ip, TX.fp, TX.in, TX.fn,
                              prefix, tail, TX.c, TX.s, y, k, cp, cq, small);
            for (int x = 0; x < CVBS_OUT_W; ++x) {
                int t = x >= prefix;
                int32_t raw = rk_fx_lerp(lb, t ? tail[0] : TX.i0[x], t ? tail[1] : TX.f0[x]);
                int32_t rp = rk_fx_lerp(lb, t ? tail[2] : TX.ip[x], t ? tail[3] : TX.fp[x]);
                int32_t rn = rk_fx_lerp(lb, t ? tail[4] : TX.in[x], t ? tail[5] : TX.fn[x]);
                int32_t ya = (2 * raw + rp + rn + 2) >> 2;
                int32_t col = raw - ya;
                assert(y[x] == ya && k[x] == col);
                int32_t p = (col * (t ? tail[6] : TX.c[x]) + 8192) >> 14;
                int32_t q = (col * (t ? tail[7] : TX.s[x]) + 8192) >> 14;
                assert(cp[x] == p && cq[x] == q);
            }
            /* Detail-disabled path may skip ccol without changing the other outputs. */
            int16_t y2[CVBS_OUT_W], p2[CVBS_OUT_W], q2[CVBS_OUT_W];
            rk_fx_comb_chroma(lb, TX.i0, TX.f0, TX.ip, TX.fp, TX.in, TX.fn,
                              prefix, tail, TX.c, TX.s, y2, NULL, p2, q2, small);
            assert(!memcmp(y,y2,sizeof y) && !memcmp(cp,p2,sizeof cp) && !memcmp(cq,q2,sizeof cq));
        }
    }
}

static void test_rotation(void)
{
    int16_t p[CVBS_OUT_W], q[CVBS_OUT_W];
    int32_t u[CVBS_OUT_W], v[CVBS_OUT_W];
    for (unsigned x = 0; x < CVBS_OUT_W; ++x) {
        p[x] = (int16_t)(x * 3217u);
        q[x] = (int16_t)(x * 7151u);
    }
    int32_t coefs[][2] = {{10036,0},{-10036,0},{7096,-7096},{0,10036},{320,-431}};
    for (unsigned i=0;i<sizeof coefs/sizeof coefs[0];++i) {
        int32_t a=coefs[i][0],b=coefs[i][1];
        for(int flip=0;flip<=1;++flip) {
            rk_fx_rotate(p,q,a,b,flip,u,v);
            for(unsigned x=0;x<CVBS_OUT_W;++x) {
                int32_t ue=((int32_t)p[x]*a+(int32_t)q[x]*b+2048)>>12;
                int32_t ve=((int32_t)p[x]*b-(int32_t)q[x]*a+2048)>>12;
                if(flip) ve=-ve;
                if(ue>65535)ue=65535;else if(ue < -65535)ue=-65535;
                if(ve>65535)ve=65535;else if(ve < -65535)ve=-65535;
                assert(u[x]==ue && v[x]==ve);
            }
        }
    }
}

/* The locked-line fast path must stop on the very same group as the
 * scalar tracker, including the two asymmetric clipping limits. */
static void test_quiet(void)
{
    int16_t samples[256];
    uint32_t seed = 41;
    for (int t = 0; t < 128; ++t) {
        for (unsigned i = 0; i < 256; ++i) {
            seed = 1664525u * seed + 1013904223u;
            samples[i] = (int16_t)((int)(seed >> 18) - 8192);
        }
        int32_t sl = 0, slev = -350000, wlev = 350000, prev = 0;
        int32_t ref = sl, low = slev, high = wlev, last = 0;
        int32_t thr = t & 1 ? -2000 : -9000, a4 = 1000 + t*240;
        float pos = 0.25f, expected = pos;
        g_fs.init = 32;
        unsigned n = 0;
        while (n < 256) {
            last = ref;
            rk_fs_filter(samples[n++], &ref, &low, &high, a4, thr);
            if (ref < thr) break;
            expected += 4.0f;
        }
        assert(rk_fs_quiet(samples, 256, a4, thr, &sl, &slev, &wlev, &pos, &prev, 4.0f) == n);
        assert(sl == ref && slev == low && wlev == high && pos == expected && prev == last);
    }
}

/* High and Full: the factored low-pass against its scalar form at every tail length, the full
 * input range included, and against the eight taps it stands for. */
static void test_lpf(void)
{
    static fm_cvbs_demod_t demod;
    const uint32_t rates[] = {20480000u, 30720000u};
    int16_t in[16 + 200], out[200];
    uint32_t seed = 5;
    for (int r = 0; r < 2; ++r) {
        fm_cvbs_init(&demod, rates[r], 1);
        rk_fx_tables(&demod, rates[r], 0);
        for (int n = 0; n < 200; ++n) {
            for (int i = 0; i < 216; ++i) {
                seed = 1664525u * seed + 1013904223u;
                in[i] = (int16_t)(n % 3 == 0 ? 12970 : n % 3 == 1 ? (seed >> 31 ? 12970 : -12970)
                                                     : (int)((seed >> 8) % 25941u) - 12970);
            }
            const int16_t *x = in + 16;
            rk_fx_lpf(x, out, n);
            for (int j = 0; j < n; ++j) {
                int32_t v = rk_fx_lpf2(x + j) + rk_fx_mulq15(rk_fx_lpf2(x + j - 4), TX.pole[2]);
                assert(v >= -32768 && v <= 32767);
                assert(out[j] == rk_fx_mulq15(v, TX.pole[3]));
                int64_t acc = 16384;
                for (int t = 0; t < RK_FX_TAPS; ++t) acc += (int64_t)TX.taps[t] * x[j - t];
                int d = out[j] - (int)(acc >> 15);
                assert(d >= -4 && d <= 4);           /* Q12: one FM code is 101 */
            }
        }
    }
}

/* Full: the means of 8 codes, vectors and the click fallback, against the scalar definition */
static void test_means8(void)
{
    static fm_cvbs_demod_t demod;
    fm_cvbs_init(&demod, 30720000u, 1);
    rk_fx_tables(&demod, 30720000u, 0);
    uint8_t raw[8 * 37];
    int16_t got[37];
    uint32_t seed = 9;
    for (int t = 0; t < 400; ++t) {
        const int dc = t & 1, sgn = t & 2 ? -1 : 1, wild = t % 5 == 0;
        for (unsigned i = 0; i < sizeof raw; ++i) {
            seed = 1664525u * seed + 1013904223u;
            raw[i] = (uint8_t)(wild || (seed >> 9) % 300u == 0 ? seed >> 24 : (seed >> 24) % 161u - 80u);
        }
        int32_t last = t - 200, ref = last;
        rk_fs_group_means8(raw, got, 37, sgn, dc, &last);
        for (unsigned g = 0; g < 37; ++g) {
            int32_t sum = 0;
            for (unsigned i = 0; i < 8; ++i) {
                const uint8_t c = raw[8 * g + i];
                if (!(dc && TX.clk[c])) ref = sgn * (int8_t)c;
                sum += dc && TX.clk[c] ? ref : sgn * (int8_t)c;
            }
            assert(got[g] == (int16_t)((sum * 25939 + 1024) >> 11));
        }
        assert(last == ref);
    }
}

/* One colour per pixel pair: a batch's filter against a line at a time, both poles */
static void test_chroma_half(void)
{
    static struct rk_front batch[4], ref[4];
    static struct rk_front_scratch scratch;
    struct rk_front *f[4] = { &batch[0], &batch[1], &batch[2], &batch[3] };
    const int widths[] = {1152, 1280, 1600};
    uint32_t seed = 21;
    for (int t = 0; t < 24; ++t) {
        g_decode_width = widths[t % 3];
        assert(rk_chroma_half() && rk_chroma_cols() == widths[t % 3] / 2);
        for (int l = 0; l < 4; ++l) {
            for (int x = 0; x < RK_FIELD_MAX_WIDTH; ++x) {
                seed = 1664525u * seed + 1013904223u;
                batch[l].cp[x] = (int16_t)(t & 1 ? (int)((seed >> 8) % 36401u) - 18200 : seed >> 31 ? 18200 : -18200);
                batch[l].cq[x] = (int16_t)((int)((seed >> 4) % 36401u) - 18200);
            }
            batch[l].level = t & 2 ? RK_PQ_ONE : 0;
            batch[l].lpf = 1;
            ref[l] = batch[l];
            rk_pq_chroma(ref[l].cp, ref[l].cq, ref[l].level);
        }
        rk_front_chroma(f, 4, &scratch);
        for (int l = 0; l < 4; ++l)
            assert(!memcmp(batch[l].cp, ref[l].cp, sizeof ref[l].cp) && !memcmp(batch[l].cq, ref[l].cq, sizeof ref[l].cq));
    }
    g_decode_width = CVBS_OUT_W;
}

/* The 16-bit rows (rk_line_narrow) give the wide kernels' integers and bytes, also where a
 * wide line comes between them. */
static void test_narrow(void)
{
#if RK_NEON
    static int16_t cp[RK_FIELD_MAX_WIDTH], cq[RK_FIELD_MAX_WIDTH], cc[RK_FIELD_MAX_WIDTH], cs[RK_FIELD_MAX_WIDTH];
    static int16_t k[RK_FIELD_MAX_WIDTH], y[2][RK_FIELD_MAX_WIDTH];
    static int32_t hu[RK_FIELD_MAX_WIDTH], hv[RK_FIELD_MAX_WIDTH];
    static uint8_t oy[2][RK_FIELD_MAX_WIDTH], ouv[2][RK_FIELD_MAX_WIDTH], oh[2][RK_FIELD_MAX_WIDTH];
    const int widths[] = {640, 800, 1024, 1152, 1280, 1600};
    uint32_t seed = 5;
    int took = 0;
    unsigned shifts = 0;
#define RND(n) ((int)((seed = 1664525u * seed + 1013904223u) >> 8) % (n))
    for (int t = 0; t < 600; ++t) {
        g_decode_width = widths[t % 6];
        const int cols = rk_chroma_cols(), vneg = t >> 1 & 1;
        struct rk_front *f = &g_front[0][0];
        f->top = (uint16_t)(20 + RND(108));
        /* what rk_line_narrow says such a line's chroma and picture stay within */
        const int lb = (int)((int64_t)f->top * 25939 / 256 * 45964 / 32768) + 20;
        const double turn = t * 0.37, gain = 0.3 + RND(1000) * 0.002;
        const int32_t bc2 = (int32_t)(4096 * gain * __builtin_cos(turn)), bs2 = (int32_t)(4096 * gain * __builtin_sin(turn));
        const int32_t blank = RND(4000) - 2000;
        for (int x = 0; x < g_decode_width; ++x) {
            const double a = x * 1.46 + t, h = t & 8 ? x * 0.01 - turn : RND(1000) * 0.00628;  /* like the row above, or not */
            const int raw = RND(4) ? RND(2 * lb + 1) - lb : RND(2) ? lb : -lb;
            const int r = t & 4 ? lb : RND(lb);
            cc[x] = (int16_t)(16384 * __builtin_cos(a));
            cs[x] = (int16_t)(16384 * __builtin_sin(a));
            cp[x] = (int16_t)(r * __builtin_cos(h));
            cq[x] = (int16_t)(r * __builtin_sin(h));
            k[x] = (int16_t)(RND(2 * lb + 1) - lb);
            y[0][x] = y[1][x] = (int16_t)rk_sat16(rk_sat16(raw - k[x]) - blank);
        }
        const int level = t % 5 == 0 ? 0 : t % 5 == 1 ? RK_PQ_ONE : RND(RK_PQ_ONE + 1);
        const struct rk_line_rec r = {.v = {.row = (unsigned)t, .frames_completed = 1}, .valid = 1};
        const float inv = 1.0f / (0.3f + RND(1000) * 0.002f);
        const int ok = rk_line_narrow(f, bc2, bs2, blank);
        g_pq_vc.row = t - 1; g_pq_vc.field = 1; g_pq_vc.valid = 1;
        /* the wide answer from the same row above, whichever form that has */
        const int was = g_pq_vc16.on;
        static int16_t su[RK_FIELD_MAX_WIDTH], sv[RK_FIELD_MAX_WIDTH];
        static int32_t wu[RK_FIELD_MAX_WIDTH], wv[RK_FIELD_MAX_WIDTH];
        memcpy(su, g_pq_vc16.u, sizeof su); memcpy(sv, g_pq_vc16.v, sizeof sv);
        memcpy(wu, g_pq_vc.u, sizeof wu); memcpy(wv, g_pq_vc.v, sizeof wv);
        assert(!rk_pq_chroma_vertical(cp, cq, bc2, bs2, vneg, &r, level, inv, 0));
        memcpy(hu, g_pq_vc.u, sizeof hu); memcpy(hv, g_pq_vc.v, sizeof hv);
        g_pq_vc16.on = was;
        memcpy(g_pq_vc16.u, su, sizeof su); memcpy(g_pq_vc16.v, sv, sizeof sv);
        memcpy(g_pq_vc.u, wu, sizeof wu); memcpy(g_pq_vc.v, wv, sizeof wv);
        g_pq_vc.row = t - 1;
        const int narrow = rk_pq_chroma_vertical(cp, cq, bc2, bs2, vneg, &r, level, inv, ok);
        for (int x = 0; x < cols; ++x) {
            assert((narrow ? g_pq_vc16.u[x] : g_pq_vc.u[x]) == hu[x]);
            assert((narrow ? g_pq_vc16.v[x] : g_pq_vc.v[x]) == hv[x]);
        }
        if (!narrow) continue;
        took++;
        rk_pq_luma_detail(y[0], k, cc, cs, g_decode_width, 0, 0, (int16_t)bc2, (int16_t)bs2, hu, hv, vneg, level);
        rk_pq_luma_detail16(y[1], k, cc, cs, (int16_t)bc2, (int16_t)bs2, g_pq_vc16.u, g_pq_vc16.v, vneg, level);
        assert(!memcmp(y[0], y[1], (size_t)g_decode_width * 2));
        struct rk_fx_mat m;
        rk_fx_matrix(inv, t % 7 ? 0.5f + RND(100) * 0.01f : 6.0f, &m);
        shifts |= 1u << m.shift;
        for (int i = 0; i < 2; ++i) {
            struct rk_nv12_out o = {.y = oy[i], .uv = ouv[i], .hist = t % 3 ? oh[i] : 0, .top = t % 3 == 2};
            if (i) rk_fx_yuv_nv12_16(y[1], g_pq_vc16.u, g_pq_vc16.v, &m, &o);
            else rk_fx_yuv_nv12(y[0], hu, hv, &m, &o);
        }
        assert(!memcmp(oy[0], oy[1], (size_t)g_decode_width) && !memcmp(ouv[0], ouv[1], (size_t)g_decode_width));
        assert(!memcmp(oh[0], oh[1], sizeof oh[0]));
    }
    assert(shifts & (shifts - 1));              /* the usual precision and a high gain's */
    assert(took > 100 && took < 590);           /* both forms, and the changes between them */
#undef RND
    g_pq_vc16.on = 0;
    g_pq_vc.row = -9;
    g_decode_width = CVBS_OUT_W;
#endif
}

/* Standard: the FIR at every start and length (pairs of vectors, one vector, the scalar rest) */
static void test_fir(void)
{
    static fm_cvbs_demod_t demod;
    static const int32_t sharp[RK_FX_TAPS] = {19386, 16136, 2021, -1945, -2396, -1991, -266, 1823};
    int16_t in[16 + 80], out[80];
    uint32_t seed = 3;
    fm_cvbs_init(&demod, 15360000u, 1);
    rk_fx_tables(&demod, 15360000u, 0);
    for (int t = 0; t < 2; ++t)
    for (int from = 0; from < 18; ++from)
    for (int stop = from; stop <= 80; ++stop) {
        const int32_t *h = t ? sharp : TX.taps;
        for (int i = 0; i < 96; ++i) {
            seed = 1664525u * seed + 1013904223u;
            in[i] = (int16_t)(stop & 1 ? (seed >> 31 ? 12970 : -12970) : (int)((seed >> 8) % 25941u) - 12970);
        }
        for (int j = 0; j < 80; ++j) out[j] = 32123;
        rk_fx_fir(in + 16, out, from, stop, h);
        for (int j = 0; j < 80; ++j) {
            int32_t acc = 16384;
            for (int k = 0; k < RK_FX_TAPS; ++k) acc += h[k] * in[16 + j - k];
            assert(out[j] == (j < from || j >= stop ? 32123 : (int16_t)(acc >> 15)));
        }
    }
}

/* Standard and High: the means of 4 codes, pairs of vectors and the click fallback */
static void test_means4(void)
{
    static fm_cvbs_demod_t demod;
    fm_cvbs_init(&demod, 15360000u, 1);
    rk_fx_tables(&demod, 15360000u, 0);
    uint8_t raw[4 * 45];
    int16_t got[45];
    uint32_t seed = 13;
    for (int t = 0; t < 900; ++t) {
        const int dc = t & 1, wild = t % 5 == 0;
        const uint32_t ng = (uint32_t)(t % 46);
        const int32_t sgn = t & 2 ? -25939 : 25939;
        for (unsigned i = 0; i < sizeof raw; ++i) {
            seed = 1664525u * seed + 1013904223u;
            raw[i] = (uint8_t)(wild || (seed >> 9) % 200u == 0 ? seed >> 24 : (seed >> 24) % 161u - 80u);
        }
        int32_t last = t - 200, ref = last;
        rk_fs_group_means(raw, got, ng, sgn, dc, &last);
        for (uint32_t g = 0; g < ng; ++g) {
            int32_t sum = 2;
            for (unsigned i = 0; i < 4; ++i) {
                const uint8_t c = raw[4 * g + i];
                if (!(dc && TX.clk[c])) ref = rk_decode_q12(c, sgn);
                sum += ref;
            }
            assert(got[g] == (int16_t)(sum >> 2));
        }
        assert(last == ref);
    }
}

/* The comb and mixer at every rate, width and vector remainder, against the scalar path (no table
 * of gathers): 2- and 3-register gathers, one colour per pixel and per pair. */
static void test_comb_modes(void)
{
    static fm_cvbs_demod_t demod;
    static int16_t lb[4096 + 4], o[2][4][RK_FIELD_MAX_WIDTH];
    static const struct { uint32_t fs; int width; } m[] = {
        {15360000u, 640}, {15360000u, 800}, {20480000u, 640}, {20480000u, 1024}, {20480000u, 1152},
        {30720000u, 640}, {30720000u, 1152}, {30720000u, 1280}, {30720000u, 1440}, {30720000u, 1600}};
    uint32_t seed = 77;
    int gathers = 0;
    for (unsigned c = 0; c < sizeof m / sizeof m[0]; ++c)
    for (int pal = 0; pal <= 1; ++pal) {
        g_decode_width = m[c].width;
        fm_cvbs_init(&demod, m[c].fs, 1);
        rk_fx_tables(&demod, m[c].fs, pal);
#if RK_NEON
        assert(TN.ok);
#endif
        gathers |= 1 << TN.wide;
        for (int t = 0; t < 12; ++t) {
            const int small = t & 1, top = small ? 16382 : 18193;
            int16_t tail[8] = {40, 77, 38, 99, 42, 1234, 9000, -13000};
            const int rest[] = {0, 1, 7, 8, 9, 15, 16, 17, 24, 31, 33, 40};
            const int prefix = t ? m[c].width - rest[t] : m[c].width;
            for (int i = 0; i < 4100; ++i) {
                seed = 1664525u * seed + 1013904223u;
                int v = (int)((seed >> 8) % (2u * (unsigned)top + 1u)) - top;
                if (i && v > lb[i-1] + 18686) v = lb[i-1] + 18686;
                if (i && v < lb[i-1] - 18686) v = lb[i-1] - 18686;
                lb[i] = (int16_t)v;
            }
            const int ok = TN.ok;
            memset(o, 0, sizeof o);
            for (int k = 0; k < 2; ++k) {
                if (k) TN.ok = 0;
                rk_fx_comb_chroma(lb, TX.i0, TX.f0, TX.ip, TX.fp, TX.in, TX.fn, prefix, tail, TX.c, TX.s,
                                  o[k][0], o[k][1], o[k][2], o[k][3], small);
            }
            TN.ok = ok;
            assert(!memcmp(o[0], o[1], sizeof o[0]));
        }
    }
#if RK_NEON
    assert(gathers == 7);
#endif
    (void)gathers;
    g_decode_width = CVBS_OUT_W;
}

/* The in-place luma filter and the row blend at every width (their last 16 to 48 pixels too),
 * full-range input, against the scalar definitions; nothing is written past the line. */
static void test_picture_widths(void)
{
    static const int widths[] = {640, 704, 720, 768, 800, 960, 1024, 1152, 1280, 1440, 1600};
    static int16_t in[RK_FIELD_MAX_WIDTH + 16], got[RK_FIELD_MAX_WIDTH + 16];
    static uint8_t y[RK_FIELD_MAX_WIDTH + 16], prev[RK_FIELD_MAX_WIDTH + 16], out[RK_FIELD_MAX_WIDTH + 16];
    uint32_t seed = 19;
    rk_pq_tables();
    for (unsigned c = 0; c < sizeof widths / sizeof widths[0]; ++c) {
        const int w = g_decode_width = widths[c];
        for (int k = 1; k <= 8; ++k) {
            for (int x = 0; x < w + 16; ++x) {
                seed = 1664525u * seed + 1013904223u;
                got[x] = in[x] = (int16_t)(seed >> 16);
                y[x] = out[x] = (uint8_t)(seed >> 8);
                prev[x] = (uint8_t)(y[x] + (int)(seed >> 26) - 32);
            }
            rk_pq_luma(got, k * RK_PQ_ONE / 8);
            rk_pq_blend_y(out, prev, 3 * k);
            for (int x = 0; x < w + 16; ++x) {
                if (x >= w) { assert(got[x] == in[x] && out[x] == y[x]); continue; }
                int32_t acc = in[x] * g_pq_taps[k][0];
                for (int t = 1; t <= 3; ++t)
                    acc += (in[x - t < 0 ? 0 : x - t] + in[x + t >= w ? w - 1 : x + t]) * g_pq_taps[k][t];
                assert(got[x] == (int16_t)((acc + 8192) >> 14));
                const int d = prev[x] - y[x], a = d < 0 ? -d : d, m = a < 3 * k ? a : 6 * k - a;
                const int delta = m > 0 ? m / 2 : 0;
                assert(out[x] == y[x] + (d < 0 ? -delta : delta));
            }
        }
    }
    g_decode_width = CVBS_OUT_W;
}

/* One colour column per four pixels: the decimator and the way back against their definitions, at
 * every width that has them, and what of the mixer's 2 fsc product comes through. */
static void test_chroma_quarter(void)
{
    static const int widths[] = {1280, 1440, 1600};
    static const int32_t taps[4] = {RK_DEC_T0, RK_DEC_T1, RK_DEC_T2, RK_DEC_T3};
    static int16_t c[2][RK_FIELD_MAX_WIDTH / 2 + 8], in[2][RK_FIELD_MAX_WIDTH / 2], ref[2][RK_FIELD_MAX_WIDTH / 4];
    static int16_t out[2][RK_FIELD_MAX_WIDTH / 2 + 8];
    static int32_t wide[RK_FIELD_MAX_WIDTH / 4], wout[RK_FIELD_MAX_WIDTH / 2];
    uint32_t seed = 23;
    assert(taps[0] + taps[1] + taps[2] + taps[3] == 32768);
    rk_cvbs_set_chroma_quarter(1);
    g_decode_width = 1152;
    assert(!rk_chroma_quarter() && rk_chroma_cols() == 576);
    g_decode_width = 640;
    assert(!rk_chroma_quarter() && rk_chroma_cols() == 640);
    for (int t = 0; t < 60; ++t) {
        const int w = g_decode_width = widths[t % 3], pairs = w / 2, cols = w / 4, strong = t & 1;
        assert(rk_chroma_quarter() && rk_chroma_cols() == cols && cols % 8 == 0);
        for (int k = 0; k < 2; ++k) {
            for (int x = 0; x < pairs + 8; ++x) {
                seed = 1664525u * seed + 1013904223u;
                c[k][x] = (int16_t)(t % 4 < 2 ? (seed >> 31 ? 18200 : -18200) : (int)((seed >> 8) % 36401u) - 18200);
                if (x < pairs) in[k][x] = c[k][x];
                out[k][x] = 31000;
            }
            for (int x = 0; x < cols; ++x) {
                int32_t a = 0;
                for (int j = 0; j < 4; ++j) {
                    const int l = 2 * x - j, r = 2 * x + 1 + j;
                    a += (((in[k][l < 0 ? 0 : l] + in[k][r >= pairs ? pairs - 1 : r]) >> 1) * taps[j] + 16384) >> 15;
                }
                assert(a >= -18203 && a <= 18203);
                ref[k][x] = (int16_t)a;
            }
            if (strong) {
                static int16_t one[RK_FIELD_MAX_WIDTH / 4];
                memcpy(one, ref[k], sizeof one);
#define AT(X) one[(X) < 0 ? 0 : (X) >= cols ? cols - 1 : (X)]
                for (int x = 0; x < cols; ++x)
                    ref[k][x] = (int16_t)(((((AT(x - 1) + AT(x + 1)) >> 1) * RK_DEC_BOX + 16384) >> 15) +
                                          ((((AT(x - 2) + AT(x + 2)) >> 1) * RK_DEC_BOX + 16384) >> 15) +
                                          ((one[x] * (32768 - 2 * RK_DEC_BOX) + 16384) >> 15));
#undef AT
            }
        }
        int16_t past[2][8];
        for (int k = 0; k < 2; ++k) memcpy(past[k], c[k] + pairs, sizeof past[k]);
        rk_chroma_decimate(c[0], c[1], cols, strong);
        for (int k = 0; k < 2; ++k) {
            assert(!memcmp(c[k], ref[k], (unsigned)cols * sizeof c[k][0]));
            assert(!memcmp(c[k] + pairs, past[k], sizeof past[k]));
        }
#if RK_NEON
        rk_chroma_expand16(c[0], c[1], out[0], out[1], cols);
#endif
        for (int k = 0; k < 2; ++k) {
            for (int x = 0; x < cols; ++x) wide[x] = ref[k][x];
            rk_chroma_expand32(wide, wout, cols);
            for (int x = 0; x < pairs; ++x) {
                const int v = wide[x / 2], n = x & 1 ? (x / 2 + 1 < cols ? x / 2 + 1 : x / 2) : (x / 2 ? x / 2 - 1 : 0);
                assert(wout[x] == v + ((((wide[n] - v) >> 1) + 1) >> 1));
#if RK_NEON
                assert(out[k][x] == wout[x]);
#endif
            }
#if RK_NEON
            assert(out[k][pairs] == 31000);
#endif
        }
    }
    for (int t = 0; t < 6; ++t) {                   /* 16000 of the 2 fsc product, as pairs leave the mixer */
        const int w = g_decode_width = widths[t % 3];
        const float turn = TWO_PI_F * (t < 3 ? 2.0f * 3.579545f * 52.4f : 2.0f * 4.433619f * 52.0f) * 2.0f / (float)w;
        for (int x = 0; x < w / 2; ++x)
            c[0][x] = c[1][x] = (int16_t)(16000.0f * __builtin_sinf(turn * (float)x));
        rk_chroma_decimate(c[0], c[1], w / 4, 0);
        for (int x = 4; x < w / 4 - 4; ++x) assert(c[0][x] > -900 && c[0][x] < 900);
    }
    rk_cvbs_set_chroma_quarter(0);
    g_decode_width = CVBS_OUT_W;
}

static void test_detail960(void)
{
    uint8_t src[960], y[960];
    for (int x = 0; x < 960; ++x) src[x] = (uint8_t)(16 + (43*x + x*x) % 220);
    for (int level = 0; level <= RK_PQ_ONE; ++level) {
        memcpy(y, src, sizeof y);
        rk_detail960_y(y, level);
        for (int x = 0; x < 960; ++x) {
            int c = src[x], d = 2*c - src[x ? x-1 : x] - src[x < 959 ? x+1 : x];
            int b = level >= 128 ? 0 : (d * (128-level) + 512) >> 10;
            int v = c + (b < -12 ? -12 : b > 12 ? 12 : b);
            assert(y[x] == (v < 16 ? 16 : v > 235 ? 235 : v));
        }
    }
    g_decode_width = 960;
    assert(rk_cvbs_set_detail960(1) == 480 && !rk_mixer_half() && rk_chroma_half());
    for (int pal = 0; pal <= 1; ++pal) {
        int16_t cp[960], cq[960];
        const float turn = TWO_PI_F * 2 * (pal ? 4.433619f * 52.0f : 3.579545f * 52.4f) / 960;
        for (int x = 0; x < 960; ++x)
            cp[x] = cq[x] = (int16_t)(16000.0f * __builtin_sinf(turn*x));
        rk_chroma_decimate(cp, cq, 480, 0);
        for (int x = 4; x < 476; ++x) assert(cp[x] > -320 && cp[x] < 320);
    }
    assert(rk_cvbs_set_detail960(0) == 960 && !rk_chroma_half());
    g_decode_width = CVBS_OUT_W;
}

/* rk_pq_chroma_frame16 gives rk_pq_chroma_frame's rows, over frames, widths and a lost field. */
static void test_chroma_frame(void)
{
#if RK_NEON
    static const int modes[][3] = { { 960, 1, 0 }, { 640, 0, 0 }, { 1280, 0, 0 }, { 1280, 0, 1 } };
    static struct { int32_t u[1600], v[1600]; } wide[8];
    static struct { int16_t u[1600], v[1600]; } narrow[8];
    static int16_t y[1600], c[1600];
    unsigned seed = 5;
    for (unsigned m = 0; m < 4; m++) {
        g_decode_width = modes[m][0];
        g_detail960 = modes[m][1];
        g_chroma_quarter = modes[m][2];
        const int cols = rk_chroma_cols();
        int changed = 0;
        memset(&g_pq_frame, 0, sizeof g_pq_frame);
        for (unsigned f = 0; f < 8; f++) {
            struct rk_line_rec r = { .v = { .row = 7, .frames_completed = 100 + f + (f > 5) } };
            for (int x = 0; x < cols; x++) {
                seed = seed * 1664525u + 1013904223u;
                const int a = (x / 5 * 7919) % 9000 - 4500, sign = f & 2 ? -1 : 1, top = x > cols - 40 ? 4 : 1;
                narrow[f].u[x] = (int16_t)(wide[f].u[x] = top * (sign * a + (int)(seed >> 20) - 2048));
                narrow[f].v[x] = (int16_t)(wide[f].v[x] = top * (sign * (a / 2) + (int)(seed >> 8 & 1023)));
            }
            for (int x = 0; x < g_decode_width; x++) {
                y[x] = (int16_t)(x / 32 % 3 * 2000 + x % 7 * 100);
                c[x] = (int16_t)(x % 11 * 60 - 300);
            }
            static int16_t u[1600], v[1600];
            memcpy(u, narrow[f].u, sizeof u);
            memcpy(v, narrow[f].v, sizeof v);
            rk_pq_chroma_frame16(u, v, y, c, &r, 300, 1100);
            for (int x = 0; x < cols; x++) changed += u[x] != narrow[f].u[x];
            memset(&narrow[f], 0, sizeof narrow[f]);
            memcpy(narrow[f].u, u, sizeof u);
            memcpy(narrow[f].v, v, sizeof v);
        }
        memset(&g_pq_frame, 0, sizeof g_pq_frame);
        for (unsigned f = 0; f < 8; f++) {
            struct rk_line_rec r = { .v = { .row = 7, .frames_completed = 100 + f + (f > 5) } };
            rk_pq_chroma_frame(wide[f].u, wide[f].v, y, c, &r, 300, 1100);
            for (int x = 0; x < cols; x++) assert(wide[f].u[x] == narrow[f].u[x] && wide[f].v[x] == narrow[f].v[x]);
        }
        assert(changed > 50);
    }
    g_decode_width = CVBS_OUT_W;
    g_detail960 = g_chroma_quarter = 0;
#endif
}

int main(void)
{
    test_chroma_frame();
    test_detail960();
    test_chroma_quarter();
    test_picture_widths();
    test_fir();
    test_means4();
    test_comb_modes();
    test_narrow();
    test_chroma_half();
    test_lpf();
    test_means8();
    test_quiet();
    test_q12();
    test_luma();
    test_short_lines();
    test_rotation();
    return 0;
}
'''


def _run(tmp_path, *target, runner=()):
    src = tmp_path / "exact_decode.c"
    exe = tmp_path / "exact_decode"
    src.write_text(KERNELS_C, encoding="utf-8")
    cc = [sys.executable, "-m", "ziglang", "cc"] if importlib.util.find_spec("ziglang") else [shutil.which("cc") or "cc"]
    subprocess.run([*cc, *target, "-O2", "-UNDEBUG", "-Wall", "-Wextra",
                    f"-I{ROOT / 'device'}", f"-I{ROOT / 'third_party' / 'opendji' / 'sdr'}",
                    str(src), "-o", str(exe)], check=True)
    subprocess.run([*runner, str(exe)], check=True)


def test_exact_decode_kernels(tmp_path):
    _run(tmp_path)


def test_exact_decode_kernels_on_arm(tmp_path):
    qemu = shutil.which("qemu-aarch64")
    if not qemu or not importlib.util.find_spec("ziglang"):
        pytest.skip("needs qemu-aarch64 and ziglang")
    _run(tmp_path, "-target", "aarch64-linux-musl", "-static", runner=(qemu,))
