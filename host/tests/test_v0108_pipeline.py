# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host regressions for v0.1.08 pipeline improvements (#32-#37):
- CP QuadFusion redundant reference-lane correlation elimination (bit-exact)
- E3T short-line fallback table reuse (bit-exact across all n, PAL & NTSC)
- E3T bounded overload cancellation (rk_cvbs_decode_cancel, mode 1 & mode 2)
- Sub-millisecond stage latency histograms (rk_stage_hist_bin / pct)
- Beam pacer configurable aim lead (1.6 ms vs 1.0 ms A/B)
- Persistent field-scoped scaler horizontal cache (v0_resample_cached)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _compile_and_run(tmp_path: Path, name: str, code: str, extra_srcs: list[Path] | None = None,
                     extra_flags: list[str] | None = None) -> str:
    src = tmp_path / f"{name}.c"
    exe = tmp_path / (f"{name}.exe" if os.name == "nt" else name)
    src.write_text(code, encoding="utf-8")
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-UNDEBUG",
        f"-I{ROOT / 's2'}",
        f"-I{ROOT / 's2' / 'demods' / 'fm_quad'}",
        f"-I{ROOT / 'device'}",
        f"-I{ROOT / 'third_party' / 'opendji' / 'sdr'}",
        f"-I{ROOT / 'tinkerglass' / 'twotoz_analog'}",
        str(src),
        *[str(p) for p in (extra_srcs or [])],
        *(extra_flags or []),
        "-o", str(exe),
    ]
    if os.name != "nt":
        cmd.append("-lm")
    subprocess.run(cmd, check=True)
    res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
    return res.stdout


def test_quad_weights_ref_skip_is_bit_exact(tmp_path: Path) -> None:
    """quad_weights_probes without ref-lane dot/cross must be bit-identical to the 4-lane loop."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "quad.c"

void quad8_iq(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous)
{ (void)rec; (void)out; (void)n; (void)lanes; (void)previous; }

void quad8_iq_avg(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous)
{ (void)rec; (void)out; (void)n; (void)lanes; (void)previous; }

void quad8_iq_skip(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous)
{ (void)rec; (void)out; (void)n; (void)lanes; (void)previous; }

#ifndef POINTS
#define POINTS 32u
#endif

/* Reference implementation with the original 4-lane correlation loop. */
static uint32_t quad_weights_probes_ref(struct quad_state *state, uint32_t probes[POINTS][4],
                                        uint32_t peak_input)
{
    unsigned gain_shift = (unsigned)__builtin_clz(peak_input | 1u) - 1;

    uint32_t power[4] = {0};
    uint32_t fourth[4] = {0};
    for (unsigned k = 0; k < POINTS; ++k) {
        for (unsigned a = 0; a < 4; ++a) {
            uint32_t word = probes[k][a];
            int32_t i = (int32_t)((uint32_t)i_part(word) << gain_shift) >> 21;
            int32_t q = (int32_t)((uint32_t)q_part(word) << gain_shift) >> 21;
            uint32_t reduced = pack(i, q);
            probes[k][a] = reduced;
            uint32_t envelope = (uint32_t)dot(reduced, reduced) >> 9;
            power[a] += envelope;
            fourth[a] += envelope * envelope;
        }
    }

    unsigned ref = 0;
    uint32_t best = 0;
    uint32_t signal[4], reciprocal[4];
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t m2 = power[a] / POINTS;
        uint32_t m4 = fourth[a] / POINTS;
        uint32_t discriminant = 2 * m2 * m2;
        signal[a] = discriminant > m4 ? root(discriminant - m4) : 0;
        if (signal[a] > m2) signal[a] = m2;
        uint32_t noise = m2 - signal[a] + (m2 >> 5) + 1;
        reciprocal[a] = 32768 / noise;
        uint32_t quality = signal[a] * reciprocal[a];
        if (quality > best) { best = quality; ref = a; }
    }
    unsigned level_ref = best ? ref : 0;
    if (!best)
        for (unsigned a = 1; a < 4; ++a)
            if (power[a] > power[level_ref]) level_ref = a;
    unsigned level_shift = 2 * (gain_shift - 16u);
    uint32_t level = ((power[level_ref] / POINTS) << 19) >> level_shift;
    if (!best) { quad_seed(state); return level; }

    int32_t re[4] = {0, 0, 0, 0};
    int32_t im[4] = {0, 0, 0, 0};
    for (unsigned k = 0; k < POINTS; ++k) {
        uint32_t anchor = probes[k][ref];
        for (unsigned a = 0; a < 4; ++a) {
            re[a] += dot(probes[k][a], anchor);
            im[a] += cross(probes[k][a], anchor);
        }
    }
    re[ref] = (int32_t)(signal[ref] << 14);
    im[ref] = 0;
    uint32_t magnitude = 0;
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t reliability = signal[a] * reciprocal[a];
        uint32_t gain = reliability < 8192 ? (reciprocal[a] * reliability) >> 13 : reciprocal[a];
        re[a] = (re[a] >> 11) * (int32_t)gain;
        im[a] = (im[a] >> 11) * (int32_t)gain;
        magnitude |= abs32(re[a]) | abs32(im[a]);
    }
    unsigned shrink = 21u - (unsigned)__builtin_clz(magnitude | 2048u);
    int32_t align_i = 0, align_q = 0;
    for (unsigned a = 0; a < 4; ++a) {
        re[a] >>= shrink;
        im[a] >>= shrink;
        uint32_t candidate = pack(re[a], im[a]);
        align_i += dot(candidate, state->weights[a]);
        align_q += cross(candidate, state->weights[a]);
    }
    uint32_t peak = abs32(align_i) | abs32(align_q);
    if (peak) {
        unsigned shift = 21u - (unsigned)__builtin_clz(peak | 2048u);
        align_i >>= shift;
        align_q >>= shift;
    } else {
        align_i = 1024;
    }
    uint32_t norm = 0;
    for (unsigned a = 0; a < 4; ++a) {
        int32_t real = re[a], imag = im[a];
        re[a] = (real * align_i - imag * align_q) >> 11;
        im[a] = (real * align_q + imag * align_i) >> 11;
        norm += abs32(re[a]) + abs32(im[a]);
    }
    if (!norm) return level;
    uint32_t scale = (8192u << 16) / norm;
    for (unsigned a = 0; a < 4; ++a) {
        int32_t real = (int32_t)((abs32(re[a]) * scale) >> 16);
        int32_t imag = (int32_t)((abs32(im[a]) * scale) >> 16);
        state->weights[a] = pack(re[a] < 0 ? -real : real, im[a] < 0 ? -imag : imag);
    }
    return level;
}

static uint32_t rng_state = 0x12345678u;
static int32_t rng_s16(int scale)
{
    rng_state = rng_state * 1664525u + 1013904223u;
    int32_t v = (int32_t)(rng_state >> 16) - 32768;
    return (v * scale) >> 15;
}

int main(void)
{
    struct quad_state st_opt = {0}, st_ref = {0};
    quad_seed(&st_opt);
    quad_seed(&st_ref);

    /* Test 1: each antenna strongest in turn (ref = 0, 1, 2, 3), fading, saturation, noise, 2-lane N3 */
    for (int scenario = 0; scenario < 200; ++scenario) {
        uint32_t p1[POINTS][4], p2[POINTS][4];
        uint32_t peak_i = 0, peak_q = 0;
        int strongest = scenario % 4;
        int mode = (scenario / 4) % 5; /* 0=clean, 1=fading, 2=saturated, 3=noise, 4=n3-2lane */
        for (unsigned k = 0; k < POINTS; ++k) {
            int32_t bi = rng_s16(mode == 2 ? 30000 : mode == 3 ? 200 : 8000);
            int32_t bq = rng_s16(mode == 2 ? 30000 : mode == 3 ? 200 : 8000);
            for (unsigned a = 0; a < 4; ++a) {
                int32_t ii = 0, qq = 0;
                if (mode == 4 && a < 2) {
                    ii = 0; qq = 0;
                } else if (mode == 3) {
                    ii = rng_s16(100); qq = rng_s16(100);
                } else {
                    int gain = ((int)a == strongest) ? 10 : (mode == 1 && (int)a == ((strongest + 1) & 3) ? 1 : 6);
                    ii = (bi * gain) / 10 + rng_s16(mode == 2 ? 500 : 80);
                    qq = (bq * gain) / 10 + rng_s16(mode == 2 ? 500 : 80);
                    if (ii > 32767) ii = 32767;
                    if (ii < -32768) ii = -32768;
                    if (qq > 32767) qq = 32767;
                    if (qq < -32768) qq = -32768;
                }
                p1[k][a] = p2[k][a] = pack(ii, qq);
                peak_i |= abs32(ii);
                peak_q |= abs32(qq);
            }
        }
        uint32_t l_opt = quad_weights_probes(&st_opt, p1, peak_i | peak_q);
        uint32_t l_ref = quad_weights_probes_ref(&st_ref, p2, peak_i | peak_q);
        assert(l_opt == l_ref);
        assert(memcmp(&st_opt, &st_ref, sizeof(st_opt)) == 0);
    }
    printf("quad_weights_ref_skip: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "quad_ref_test", code)
    assert "OK" in out


def test_short_line_fallback_is_bit_exact(tmp_path: Path) -> None:
    """Bounded short-line table reuse must match the 640-pixel rk_fx_pixel loop for all n."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_cvbs_demod.c"

static void check_standard(int is_pal)
{
    fm_cvbs_demod_t d;
    fm_cvbs_init(&d, 15360000u, 1);
    rk_fx_tables(&d, 15360000u, is_pal);

    const float fs = 15360000.0f;
    const float us_to_s = fs * 1e-6f;
    const float fsc = is_pal ? 4433618.75f : 3579545.45f;
    const float sc_half_f = 0.5f * fs / fsc;
    const int sc_margin = (int)sc_half_f + 2;
    const float w_sc = TWO_PI_F * fsc / fs;
    const float act_start = (is_pal ? 10.6f : 9.75f) * us_to_s;
    const float step = ((is_pal ? 52.0f : 52.4f) * us_to_s) / (float)CVBS_OUT_W;

    for (int n = 0; n <= 1050; n++) {
        if (!(TX.last > (float)(n - sc_margin - 2))) continue;

        /* Reference: original 640-iteration loop */
        int16_t ri0[CVBS_OUT_W], rf0[CVBS_OUT_W], rip[CVBS_OUT_W], rfp[CVBS_OUT_W];
        int16_t rin[CVBS_OUT_W], rfn[CVBS_OUT_W], rc[CVBS_OUT_W], rs[CVBS_OUT_W];
        for (int x = 0; x < CVBS_OUT_W; x++) {
            float fpos = act_start + (float)x * step;
            if (fpos < (float)sc_margin) fpos = (float)sc_margin;
            if (fpos > (float)(n - sc_margin - 2)) fpos = (float)(n - sc_margin - 2);
            if (fpos < 0.0f) fpos = 0.0f;
            rk_fx_pixel(fpos, sc_half_f, w_sc, x, ri0, rf0, rip, rfp, rin, rfn, rc, rs);
            if (rip[x] < 0) { rip[x] = 0; rfp[x] = 0; }
            if (rin[x] > n) { rin[x] = (int16_t)n; rfn[x] = 0; }
        }

        /* Candidate: table reuse + single clamped boundary */
        int16_t ti0[CVBS_OUT_W], tf0[CVBS_OUT_W], tip[CVBS_OUT_W], tfp[CVBS_OUT_W];
        int16_t tin[CVBS_OUT_W], tfn[CVBS_OUT_W], tc[CVBS_OUT_W], ts[CVBS_OUT_W];
        float fmax = (float)(n - sc_margin - 2);
        if (fmax < 0.0f) fmax = 0.0f;
        int x_clamp = 0;
        if (fmax >= (float)sc_margin && fmax >= act_start) {
            x_clamp = (int)((fmax - act_start) / step);
            if (x_clamp > CVBS_OUT_W) x_clamp = CVBS_OUT_W;
            while (x_clamp < CVBS_OUT_W && act_start + (float)x_clamp * step <= fmax) x_clamp++;
            while (x_clamp > 0 && act_start + (float)(x_clamp - 1) * step > fmax) x_clamp--;
        }
        if (x_clamp > 0) {
            size_t bytes = (size_t)x_clamp * sizeof(int16_t);
            memcpy(ti0, TX.i0, bytes); memcpy(tf0, TX.f0, bytes);
            memcpy(tip, TX.ip, bytes); memcpy(tfp, TX.fp, bytes);
            memcpy(tin, TX.in, bytes); memcpy(tfn, TX.fn, bytes);
            memcpy(tc, TX.c, bytes);   memcpy(ts, TX.s, bytes);
        }
        if (x_clamp < CVBS_OUT_W) {
            int16_t ci0, cf0, cip, cfp, cin, cfn, cc0, cs0;
            rk_fx_pixel(fmax, sc_half_f, w_sc, 0, &ci0, &cf0, &cip, &cfp, &cin, &cfn, &cc0, &cs0);
            if (cip < 0) { cip = 0; cfp = 0; }
            if (cin > n) { cin = (int16_t)n; cfn = 0; }
            for (int x = x_clamp; x < CVBS_OUT_W; x++) {
                ti0[x] = ci0; tf0[x] = cf0;
                tip[x] = cip; tfp[x] = cfp;
                tin[x] = cin; tfn[x] = cfn;
                tc[x] = cc0;  ts[x] = cs0;
            }
        }
        assert(memcmp(ti0, ri0, sizeof(ti0)) == 0);
        assert(memcmp(tf0, rf0, sizeof(tf0)) == 0);
        assert(memcmp(tip, rip, sizeof(tip)) == 0);
        assert(memcmp(tfp, rfp, sizeof(tfp)) == 0);
        assert(memcmp(tin, rin, sizeof(tin)) == 0);
        assert(memcmp(tfn, rfn, sizeof(tfn)) == 0);
        assert(memcmp(tc, rc, sizeof(tc)) == 0);
        assert(memcmp(ts, rs, sizeof(ts)) == 0);
    }
}

int main(void)
{
    check_standard(0); /* NTSC */
    check_standard(1); /* PAL */
    printf("short_line_fallback: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "short_line_test", code, extra_flags=["-DRK_NEON=0"])
    assert "OK" in out


def test_cvbs_decode_cancel_overload_recovery(tmp_path: Path) -> None:
    """rk_cvbs_decode_cancel must drop obsolete queued lines safely without deadlock or stale output."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_cvbs_demod.c"

static unsigned g_lines_out = 0;
static unsigned g_fields_rendered = 0;
static unsigned g_fields_shed = 0;

static void sink_cb(const struct rk_cvbs_line *l)
{
    (void)l;
    g_lines_out++;
}

static void fe_cb(const struct rk_cvbs_field_end *f)
{
    if (f->rendered) g_fields_rendered++;
    else g_fields_shed++;
}

/* Generate synthetic NTSC-like FM_S8 lines with H-sync pulses so the sync stage queues lines. */
static void make_ntsc_lines(uint8_t *buf, unsigned n_lines, unsigned line_len)
{
    for (unsigned l = 0; l < n_lines; l++) {
        uint8_t *p = buf + l * line_len;
        for (unsigned i = 0; i < line_len; i++) {
            int8_t v;
            if (i < 72u) v = -80;       /* sync tip (~4.7 us at 15.36 MS/s) */
            else if (i < 145u) v = -30; /* back porch / blanking */
            else v = 40;                /* active white */
            p[i] = (uint8_t)v;
        }
    }
}

int main(void)
{
    const unsigned line_len = 976u; /* ~63.55 us at 15.36 MS/s */
    const unsigned n_lines = 80u;
    static uint8_t fm[80u * 976u];
    make_ntsc_lines(fm, n_lines, line_len);

    fm_cvbs_demod_t d;
    fm_cvbs_init(&d, 15360000u, 0);
    rk_cvbs_set_line_sink(sink_cb);
    rk_cvbs_set_field_end(fe_cb);

    /* Mode 1: queue lines, then cancel before draining */
    assert(rk_cvbs_decode_async(1, NULL, NULL) == 0);
    (void)rk_cvbs_feed(&d, fm, n_lines * line_len, 1, 0);
    unsigned pending = rk_cvbs_decode_pending();
    assert(pending > 20u);

    unsigned before_lines = g_lines_out;
    uint32_t before_cancelled = rk_cvbs_decode_cancelled();
    rk_cvbs_decode_cancel();
    assert(rk_cvbs_decode_pending() == 0u);
    assert(g_lines_out == before_lines); /* obsolete queued lines were NOT decoded */
    assert(rk_cvbs_decode_cancelled() - before_cancelled == pending);

    /* Fresh lines after cancel + gap must decode normally */
    (void)rk_cvbs_feed(&d, fm, n_lines * line_len, 0, 16384u);
    assert(rk_cvbs_decode_pending() > 20u);
    rk_cvbs_decode_drain();
    assert(rk_cvbs_decode_pending() == 0u);
    assert(g_lines_out > before_lines + 20u);

    /* Flush releases all fed blocks cleanly */
    rk_cvbs_feed_flush(&d);
    assert(rk_cvbs_feed_released() == rk_cvbs_feed_count());

    printf("cvbs_decode_cancel: OK (cancelled=%u, decoded=%u)\n",
           rk_cvbs_decode_cancelled(), g_lines_out);
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "cancel_test", code, extra_flags=["-DRK_NEON=0"])
    assert "OK" in out


def test_stage_hist_and_beam_aim_and_scaler_cache(tmp_path: Path) -> None:
    """Verify rk_stage_hist_pct_us, rk_beam_pacer_set_aim, and v0_resample_cached."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_bench.h"
#include "rk_beam.h"
#include "video0_scale.h"

static void test_stage_hist(void)
{
    uint32_t bins[RK_STAGE_HIST_BINS] = {0};
    assert(rk_stage_hist_pct_us(bins, RK_STAGE_HIST_BINS, RK_STAGE_HIST_STEP_US, 50u) == 0u);
    /* 90 samples at 500 us (bin 2), 9 at 2000 us (bin 8), 1 at 50000 us (overflow bin 128) */
    for (int i = 0; i < 90; i++) bins[rk_stage_hist_bin(500u)]++;
    for (int i = 0; i < 9; i++)  bins[rk_stage_hist_bin(2000u)]++;
    bins[rk_stage_hist_bin(50000u)]++;
    assert(rk_stage_hist_pct_us(bins, RK_STAGE_HIST_BINS, RK_STAGE_HIST_STEP_US, 50u) == 500u);
    assert(rk_stage_hist_pct_us(bins, RK_STAGE_HIST_BINS, RK_STAGE_HIST_STEP_US, 95u) == 2000u);
    assert(rk_stage_hist_pct_us(bins, RK_STAGE_HIST_BINS, RK_STAGE_HIST_STEP_US, 99u) == 2000u);
    assert(rk_stage_hist_pct_us(bins, RK_STAGE_HIST_BINS, RK_STAGE_HIST_STEP_US, 100u) == 128u * 250u);
}

static void test_beam_aim_ab(void)
{
    struct rk_beam_pacer p;
    rk_beam_pacer_init(&p);
    assert(p.aim_lead_us == RK_BEAM_AIM_LEAD_US);

    /* 1.6 ms adaptive target lead */
    rk_beam_pacer_set_aim(&p, 1600);
    assert(p.aim_lead_us == 1600);

    /* Clamping bounds */
    rk_beam_pacer_set_aim(&p, 100);
    assert(p.aim_lead_us == RK_BEAM_AIM_MIN_US);
    rk_beam_pacer_set_aim(&p, 99999);
    assert(p.aim_lead_us == RK_BEAM_AIM_MAX_US);
}

static void test_scaler_cache(void)
{
    struct v0_filter flt = {0};
    v0_filter_init(&flt, 1440u);
    static uint8_t src[240 * 640];
    for (unsigned y = 0; y < 240; y++)
        for (unsigned x = 0; x < 640; x++)
            src[y * 640 + x] = (uint8_t)((y * 3u + x * 5u) & 0xffu);

    static uint8_t dst_whole[1080 * 1920];
    static uint8_t dst_cached[1080 * 1920];
    v0_pq_level = 0u;
    v0_vshift = 0;

    /* Whole-field reference */
    v0_resample(&flt, src, 240u, 0u, 240u, 0u, 1080u, 0u, dst_whole, 1920u, NULL, NULL, NULL);

    /* Streaming 8-row stripes with persistent field-scoped cache and true lookahead */
    struct v0_row_cache rc = {0};
    v0_row_cache_reset(&rc);
    for (unsigned row = 0; row < 240u; row += 8u) {
        unsigned top = (row * 1080u) / 240u;
        unsigned bot = ((row + 8u) * 1080u) / 240u;
        v0_resample_cached(&flt, src + row * 640u, 240u, row, row + 8u, 240u,
                           top, bot, 0u, dst_cached, 1920u, NULL, NULL, NULL,
                           &rc, 42u, src);
    }
    assert(memcmp(dst_whole, dst_cached, sizeof(dst_whole)) == 0);
    assert(rc.hits > 0u);
    /* Every native row horizontally filtered at most once across all 30 stripes! */
    assert(rc.misses <= 240u);

    /* Generation change invalidates cache */
    uint32_t misses_before = rc.misses;
    v0_resample_cached(&flt, src, 240u, 0u, 8u, 240u, 0u, 36u, 0u, dst_cached, 1920u,
                       NULL, NULL, NULL, &rc, 43u, src);
    assert(rc.misses > misses_before);
}

int main(void)
{
    test_stage_hist();
    test_beam_aim_ab();
    test_scaler_cache();
    printf("stage_hist_beam_scaler_cache: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "misc_pipeline_test", code)
    assert "OK" in out


def test_field_mark_does_not_retain_stale_history(tmp_path: Path) -> None:
    """Field-end markers must initialize start and not pin rk_feed_need() to stale sample positions."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_cvbs_demod.c"

static void dummy_wake(uint32_t *w) { (void)w; }
static void dummy_wait(uint32_t *w, uint32_t v) { (void)w; (void)v; }
static void dummy_fe(const struct rk_cvbs_field_end *fe) { (void)fe; }

int main(void)
{
    fm_cvbs_demod_t d;
    memset(&d, 0, sizeof d);
    d.frames_completed = 7u;
    d.out_h = 240u;

    memset(&g_lq, 0, sizeof g_lq);
    memset(&g_st, 0, sizeof g_st);
    g_lq.mode = 2;
    g_lq.wake = dummy_wake;
    g_lq.wait = dummy_wait;
    g_field_end = dummy_fe;
    g_no_mark = 0;

    /* Pre-seed slots with stale start = 100 and advance line_start far ahead. */
    g_lq.rec[0].start = 100u;
    g_lq.rec[1].start = 200u;
    g_st.line_start = 500000u;
    g_st.last_rendered = 1u;

    rk_field_mark(&d);
    assert(g_lq.w == 1u);
    assert(g_lq.rec[0].marker == 1);
    assert(g_lq.rec[0].start == 500000u);
    /* Marker-only queue must not pin feed_need to stale 100u. */
    assert(rk_feed_need() == 500000u - RK_FX_WARM);

    /* Consecutive markers must also not pin feed_need to stale 200u. */
    d.frames_completed = 8u;
    rk_field_mark(&d);
    assert(g_lq.w == 2u);
    assert(g_lq.rec[1].marker == 1);
    assert(g_lq.rec[1].start == 500000u);
    assert(rk_feed_need() == 500000u - RK_FX_WARM);

    /* Queue a real line behind consecutive markers; rk_feed_need() must skip markers and use that line's start. */
    g_lq.rec[2].marker = 0;
    g_lq.rec[2].start = 480000u;
    g_lq.w = 3u;
    assert(rk_feed_need() == 480000u - RK_FX_WARM);

    printf("field_mark_feed_need: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "field_mark_feed_need_test", code, extra_flags=["-DRK_NEON=0"])
    assert "OK" in out


def test_release_wake_callback_on_line_retire(tmp_path: Path) -> None:
    """Advancing g_lq.r via rk_lq_wake_r() must fire rk_cvbs_set_release_wake() callback."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_cvbs_demod.c"

static void dummy_wake(uint32_t *w) { (void)w; }
static void dummy_wait(uint32_t *w, uint32_t v) { (void)w; (void)v; }
static int g_rel_wakes = 0;
static void on_rel_wake(void) { g_rel_wakes++; }

int main(void)
{
    memset(&g_lq, 0, sizeof g_lq);
    g_lq.mode = 2;
    g_lq.wake = dummy_wake;
    g_lq.wait = dummy_wait;
    rk_cvbs_set_release_wake(on_rel_wake);

    rk_lq_done(0u, NULL);
    assert(g_rel_wakes == 1);
    assert(__atomic_load_n(&g_lq.r, __ATOMIC_SEQ_CST) == 1u);

    rk_lq_done_n(1u, NULL, 0u, 0);
    assert(g_rel_wakes == 1);
    rk_lq_wake_r();
    assert(g_rel_wakes == 2);

    rk_cvbs_set_release_wake(NULL);
    printf("release_wake_callback: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "release_wake_test", code, extra_flags=["-DRK_NEON=0"])
    assert "OK" in out


def test_smartsync_predicted_window_false_sync_and_bright_lamp(tmp_path: Path) -> None:
    """SmartSync must reject early dark pulses while locked, ignore false V-sync candidates
    during cooldown, keep sync_thr_locked anchored under bright-lamp saturation, and reacquire
    after holdover on genuine phase jumps."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_cvbs_demod.c"

static void emit_samples(fm_cvbs_demod_t *d, int8_t *buf, uint32_t max_n,
                         uint32_t *pos, uint32_t count, int8_t code)
{
    for (uint32_t i = 0; i < count; i++) {
        buf[(*pos)++] = code;
        if (*pos == max_n) {
            rk_cvbs_feed(d, (const uint8_t *)buf, max_n, 0, 0);
            *pos = 0;
        }
    }
}

/* Convert radians to FM_S8 code (+1.0 rad -> ~40.4) */
static int8_t rad_to_fm(float rad)
{
    int v = (int)(rad * (127.0f / 3.14159265f));
    if (v > 127) v = 127;
    if (v < -128) v = -128;
    return (int8_t)v;
}

static void emit_line(fm_cvbs_demod_t *d, int8_t *buf, uint32_t max_n, uint32_t *pos,
                      uint32_t line_samp, uint32_t sync_samp, float sync_rad,
                      float blank_rad, float active_rad, int false_dark_at,
                      int false_dark_len)
{
    const uint32_t bp_end = 154u; /* ~10 us at 15.36 MS/s */
    int8_t c_sync = rad_to_fm(sync_rad);
    int8_t c_blank = rad_to_fm(blank_rad);
    int8_t c_act = rad_to_fm(active_rad);
    emit_samples(d, buf, max_n, pos, sync_samp, c_sync);
    emit_samples(d, buf, max_n, pos, bp_end - sync_samp, c_blank);
    uint32_t rem = line_samp - bp_end;
    if (false_dark_at > (int)bp_end && false_dark_len > 0 &&
        (uint32_t)false_dark_at + (uint32_t)false_dark_len < line_samp) {
        uint32_t pre = (uint32_t)false_dark_at - bp_end;
        emit_samples(d, buf, max_n, pos, pre, c_act);
        emit_samples(d, buf, max_n, pos, (uint32_t)false_dark_len, c_sync);
        emit_samples(d, buf, max_n, pos, rem - pre - (uint32_t)false_dark_len, c_act);
    } else {
        emit_samples(d, buf, max_n, pos, rem, c_act);
    }
}

static void emit_vsync_field(fm_cvbs_demod_t *d, int8_t *buf, uint32_t max_n, uint32_t *pos,
                             uint32_t line_samp, int active_lines, float sync_rad,
                             float blank_rad, float active_rad, int inject_false_dark,
                             int inject_cooldown_broad)
{
    int8_t c_sync = rad_to_fm(sync_rad);
    int8_t c_blank = rad_to_fm(blank_rad);
    /* 6 broad V-sync pulses (~27 us low, ~5 us high) across 3 lines */
    for (int p = 0; p < 6; p++) {
        emit_samples(d, buf, max_n, pos, 415u, c_sync);
        emit_samples(d, buf, max_n, pos, line_samp / 2u - 415u, c_blank);
    }
    for (int l = 0; l < active_lines; l++) {
        if (inject_cooldown_broad && l == 20) {
            /* Stray 20 us broad pulse during cooldown must not arm vp_armed */
            emit_samples(d, buf, max_n, pos, 320u, c_sync);
            emit_samples(d, buf, max_n, pos, line_samp - 320u, c_blank);
            continue;
        }
        int dark_at = (inject_false_dark && l > 30 && l < 200) ? (int)(line_samp * 85u / 100u) : 0;
        emit_line(d, buf, max_n, pos, line_samp, 72u, sync_rad, blank_rad, active_rad,
                  dark_at, 40);
    }
}

int main(void)
{
    static fm_cvbs_demod_t d;
    static int8_t buf[16384];
    uint32_t pos = 0;

    fm_cvbs_init(&d, 15360000u, 1);
    rk_cvbs_decode_async(0, NULL, NULL);
    rk_cvbs_stream_begin(&d);

    const uint32_t ntsc_line = 976u;
    const float sync_r = -0.35f, blank_r = -0.05f, normal_white = 0.65f, lamp_white = 2.10f;

    /* 1. Acquire NTSC lock over 2 clean fields */
    emit_vsync_field(&d, buf, sizeof buf, &pos, ntsc_line, 259, sync_r, blank_r, normal_white, 0, 0);
    emit_vsync_field(&d, buf, sizeof buf, &pos, ntsc_line, 259, sync_r, blank_r, normal_white, 0, 0);
    if (pos) { rk_cvbs_feed(&d, (const uint8_t *)buf, pos, 0, 0); pos = 0; }
    assert(d.hsync_locked == 1);
    assert(d.detected_std == CVBS_STD_NTSC);
    float base_thr = d.sync_thr_locked;
    assert(base_thr < -0.10f && base_thr > -0.30f);

    /* 2. Early dark pulses at 0.85 * line while locked + stray broad pulse during cooldown */
    uint32_t vs_before = d.vsync_count;
    emit_vsync_field(&d, buf, sizeof buf, &pos, ntsc_line, 259, sync_r, blank_r, normal_white, 1, 1);
    if (pos) { rk_cvbs_feed(&d, (const uint8_t *)buf, pos, 0, 0); pos = 0; }
    assert(d.hsync_locked == 1);
    assert(d.vsync_count == vs_before + 1);
    assert(g_st.vp_armed == 0);
    assert(d.detected_std == CVBS_STD_NTSC);

    /* 3. Bright-lamp transient (white = 2.10 rad -> glob_span ~2.45, sync_h = 0.30 -> 0.122 < 0.14):
     *    must keep H-sync locked, keep sync_thr_locked near 20 IRE midpoint, and keep NTSC. */
    emit_vsync_field(&d, buf, sizeof buf, &pos, ntsc_line, 259, sync_r, blank_r, lamp_white, 0, 0);
    if (pos) { rk_cvbs_feed(&d, (const uint8_t *)buf, pos, 0, 0); pos = 0; }
    assert(d.hsync_locked == 1);
    assert(d.detected_std == CVBS_STD_NTSC);
    assert(d.sync_thr_locked < -0.10f && d.sync_thr_locked > -0.30f);

    /* 4. Genuine large phase jump (+300 samples): holdover clears after 10 missed H-syncs and reacquires */
    emit_samples(&d, buf, sizeof buf, &pos, 300u, rad_to_fm(blank_r));
    for (int l = 0; l < 25; l++) {
        emit_line(&d, buf, sizeof buf, &pos, ntsc_line, 72u, sync_r, blank_r, normal_white, 0, 0);
    }
    if (pos) { rk_cvbs_feed(&d, (const uint8_t *)buf, pos, 0, 0); pos = 0; }
    assert(d.hsync_locked == 1);
    assert(d.missed_hsync == 0);

    printf("smartsync_predicted_false_bright_lamp: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "smartsync_regression_test", code, extra_flags=["-DRK_NEON=0"])
    assert "OK" in out


def test_fm_budget_blocks_and_async_cancel_nonblocking(tmp_path: Path) -> None:
    """Verify ms-scaled FM skip/keep/shed block counts across 8/16/32 KiB, non-blocking
    async rk_cvbs_decode_cancel() in mode 2, and non-blocking sync admission when g_lq is full."""
    code = r'''
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_demod_mode.h"
#include "rk_cvbs_demod.c"

static pthread_mutex_t g_wmu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_wcv = PTHREAD_COND_INITIALIZER;
static pthread_mutex_t g_pmu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_pcv = PTHREAD_COND_INITIALIZER;
static volatile int g_pause_worker = 1;
static volatile int g_quit_worker = 0;
static unsigned g_decoded_lines = 0;

static void w_wait(uint32_t *word, uint32_t seen)
{
    pthread_mutex_lock(&g_wmu);
    if (__atomic_load_n(word, __ATOMIC_SEQ_CST) == seen && !__atomic_load_n(&g_quit_worker, __ATOMIC_SEQ_CST))
        pthread_cond_wait(&g_wcv, &g_wmu);
    pthread_mutex_unlock(&g_wmu);
}

static void w_wake(uint32_t *word)
{
    (void)word;
    pthread_mutex_lock(&g_wmu);
    pthread_cond_broadcast(&g_wcv);
    pthread_mutex_unlock(&g_wmu);
}

static void sink_pause_cb(const struct rk_cvbs_line *l)
{
    (void)l;
    g_decoded_lines++;
}

static void fe_pause_cb(const struct rk_cvbs_field_end *f)
{
    (void)f;
}

static void *worker_fn(void *arg)
{
    (void)arg;
    pthread_mutex_lock(&g_pmu);
    while (g_pause_worker && !g_quit_worker)
        pthread_cond_wait(&g_pcv, &g_pmu);
    pthread_mutex_unlock(&g_pmu);
    rk_cvbs_decode_worker(&g_quit_worker);
    return NULL;
}

static void make_lines(uint8_t *buf, unsigned n_lines, unsigned line_len)
{
    for (unsigned l = 0; l < n_lines; l++) {
        uint8_t *p = buf + l * line_len;
        for (unsigned i = 0; i < line_len; i++) {
            int8_t v = (i < 72u) ? -80 : (i < 145u) ? -30 : 40;
            p[i] = (uint8_t)v;
        }
    }
}

int main(void)
{
    /* 1. Block-size invariant ms budgets */
    assert(rk_fm_budget_blocks(25000u, 16384u, 15360000u, 2u, 40u) == 24u);
    assert(rk_fm_budget_blocks(8500u,  16384u, 15360000u, 2u, 40u) == 8u);
    assert(rk_fm_budget_blocks(25000u, 8192u,  15360000u, 2u, 40u) == 40u);
    assert(rk_fm_budget_blocks(8500u,  8192u,  15360000u, 2u, 40u) == 16u);
    assert(rk_fm_budget_blocks(25000u, 32768u, 15360000u, 2u, 40u) == 12u);

    /* 2. Mode 2 async cancel + non-blocking sync admission while worker is paused */
    const unsigned line_len = 976u;
    const unsigned n_lines = 430u; /* > RK_LQ_N (384) so queue saturates */
    static uint8_t fm[430u * 976u];
    make_lines(fm, n_lines, line_len);

    static fm_cvbs_demod_t d;
    fm_cvbs_init(&d, 15360000u, 0);
    rk_cvbs_set_line_sink(sink_pause_cb);
    rk_cvbs_set_field_end(fe_pause_cb);
    assert(rk_cvbs_decode_async(2, w_wait, w_wake) == 0);
    rk_cvbs_set_nonblocking(1);

    pthread_t th;
    assert(pthread_create(&th, NULL, worker_fn, NULL) == 0);

    /* Feed > 384 lines while worker is paused: sync must NOT block, and must omit overflow lines */
    (void)rk_cvbs_feed(&d, fm, n_lines * line_len, 1, 0);
    assert(rk_cvbs_decode_omitted() > 0u);
    assert(rk_cvbs_decode_pending() <= RK_LQ_N);

    /* Async cancel must return immediately even while worker is still paused */
    rk_cvbs_decode_cancel();
    assert(__atomic_load_n(&g_lq.cancel_on, __ATOMIC_SEQ_CST) == 1);

    /* Resume worker: cancelled lines are skipped, zero decoded from cancelled batch */
    pthread_mutex_lock(&g_pmu);
    g_pause_worker = 0;
    pthread_cond_broadcast(&g_pcv);
    pthread_mutex_unlock(&g_pmu);
    rk_cvbs_decode_drain();
    assert(g_decoded_lines == 0u);
    assert(rk_cvbs_decode_cancelled() >= 300u);

    /* Subsequent clean field after field-boundary recovery decodes normally */
    (void)rk_cvbs_feed(&d, fm, 300u * line_len, 0, 16384u);
    rk_cvbs_decode_drain();
    assert(g_decoded_lines > 100u);

    pthread_mutex_lock(&g_wmu);
    __atomic_store_n(&g_quit_worker, 1, __ATOMIC_SEQ_CST);
    pthread_cond_broadcast(&g_wcv);
    pthread_mutex_unlock(&g_wmu);
    pthread_join(th, NULL);
    rk_cvbs_set_nonblocking(0);
    printf("fm_budget_async_cancel_nonblocking: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "async_cancel_nb_test", code, extra_flags=["-DRK_NEON=0", "-lpthread"])
    assert "OK" in out
