/* SPDX-License-Identifier: AGPL-3.0-or-later
 * Raven SmartDemod — experimental C5VRX-inspired FM phase-domain candidates for Sparrow2 IQ16.
 *
 * Conceptual inspiration: C5VRX D32-R2, nonlinear phase tracker (research/nl_tracker.py) and
 * confidence-aware demodulation (research/pc_demod.py) by Twotoz & C5VRX contributors
 * (github.com/Twotoz/C5VRX). All thresholds, scaling, and IQ16/FM_S8 fixed-point geometry are
 * Raven-native (15.36 MS/s, 12-bit quad_angle LUT, signed int8_t FM_S8 in [-127, +127]).
 *
 * Baseline mode (RK_SD_MODE_BASELINE = 0) matches s2/demods/fm_quad/quad_phase.S bit-for-bit.
 * Pure C header: compiles on both host PC benchmarks and Cortex-M7 AP hook (A/B selectable). */
#ifndef RK_SMART_DEMOD_H
#define RK_SMART_DEMOD_H
#include <stdint.h>

enum {
    RK_SD_MODE_BASELINE = 0,   /* Exact quad_iq16_phase reference */
    RK_SD_MODE_NL_TRACK = 1,   /* Causal piecewise-linear phase-error limiter */
    RK_SD_MODE_CLICK    = 2,   /* Upstream phase-domain FM click suppressor */
    RK_SD_MODE_CONF     = 3,   /* Confidence-aware weak-signal phase tracker (clz-based) */
    RK_SD_MODE_COMBINED = 4,   /* Combined confidence + nonlinear + click protection */
};

/* Calibrated for 15.36 MS/s FM_S8 (127 codes = pi rad = 7.68 MHz instantaneous freq). */
#define RK_SD_NL_THR      64   /* |err| <= 64 (~3.87 MHz 1-sample jump): 100% transparent */
#define RK_SD_CLICK_THR   108  /* |raw| >= 108 (~6.53 MHz): outside VTX deviation envelope */
#define RK_SD_FLIP_THR    64   /* sudden jump during carrier-null dip */
#define RK_SD_CONF_MARGIN 4    /* clz rise > 4 (~6 dB amplitude null) lowers confidence */

struct rk_smartdemod_state {
    uint32_t previous;         /* last packed IQ16 sample (same layout as quad_iq16_phase) */
    int16_t  pred_q4;          /* causal FM deviation + offset predictor (Q4 FM_S8 codes) */
    int8_t   prev_out;         /* last emitted FM_S8 code */
    uint8_t  seeded;           /* 0 until first valid sample seeds lz_ema_q4 */
    uint16_t lz_ema_q4;        /* causal baseline of clz(|im| | |re|) in Q4 */
};

static inline void rk_smartdemod_reset(struct rk_smartdemod_state *st)
{
    st->previous = 0u;
    st->pred_q4 = 0;
    st->prev_out = 0;
    st->seeded = 0u;
    st->lz_ema_q4 = 0u;
}

static inline int32_t rk_sd_clamp_s8(int32_t v)
{
    return v > 127 ? 127 : (v < -127 ? -127 : v);
}

/* Bit-exact C reference of quad_phase.inc (smusdx / smuad / clz-1 normalization / 4096-entry LUT). */
static inline int8_t rk_sd_phase_raw(uint32_t cur, uint32_t prev, const uint8_t *lut, uint32_t *lz_out)
{
    const int32_t pi = (int16_t)prev, pq = (int16_t)(prev >> 16);
    const int32_t ci = (int16_t)cur,  cq = (int16_t)(cur >> 16);
    const int32_t im = pi * cq - pq * ci;
    const int32_t re = pi * ci + pq * cq;
    const uint32_t mag = (uint32_t)((im ^ (im >> 31)) | (re ^ (re >> 31)));
    const uint32_t lz = mag ? (uint32_t)__builtin_clz(mag) : 32u;
    const uint32_t sh = lz - 1u;
    const uint32_t down = sh <= 26u ? 26u - sh : 31u;   /* tiny products: their signs only */
    if (lz_out) *lz_out = lz;
    return (int8_t)lut[((im >> down) + 32) * 64 + (re >> down) + 32];
}

/* Fixed-cost O(1)-per-sample FM demodulator supporting baseline + all 4 SmartDemod candidates. */
static inline void rk_smartdemod_run(const uint32_t *iq16, uint8_t *fm_out, uint32_t count,
                                     struct rk_smartdemod_state *st, const uint8_t *lut, int mode)
{
    uint32_t prev = st->previous;
    int32_t pred_q4 = st->pred_q4;
    int32_t prev_out = st->prev_out;
    uint32_t lz_ema_q4 = st->lz_ema_q4;
    uint8_t seeded = st->seeded;

    if (mode == RK_SD_MODE_BASELINE) {
        for (uint32_t i = 0; i < count; i++) {
            uint32_t cur = iq16[i];
            fm_out[i] = (uint8_t)rk_sd_phase_raw(cur, prev, lut, 0);
            prev = cur;
        }
        st->previous = prev;
        return;
    }

    for (uint32_t i = 0; i < count; i++) {
        uint32_t cur = iq16[i];
        uint32_t lz = 0u;
        int32_t raw = (int32_t)rk_sd_phase_raw(cur, prev, lut, &lz);
        prev = cur;

        if (!seeded) {
            lz_ema_q4 = lz << 4;
            pred_q4 = raw << 4;
            seeded = 1u;
        } else {
            /* Slow causal envelope tracker of clz (tau ~ 64 samples = 4.2 us) */
            int32_t dlz = (int32_t)(lz << 4) - (int32_t)lz_ema_q4;
            lz_ema_q4 = (uint32_t)((int32_t)lz_ema_q4 + (dlz >> 6));
        }

        int32_t pred = (pred_q4 + 8) >> 4;
        int32_t err = raw - pred;
        int32_t out = raw;
        int32_t drop = (int32_t)lz - (int32_t)((lz_ema_q4 + 8u) >> 4);
        int is_click = 0;

        if (mode == RK_SD_MODE_CLICK || mode == RK_SD_MODE_COMBINED) {
            int32_t abs_raw = raw < 0 ? -raw : raw;
            int32_t abs_jump = raw - prev_out;
            if (abs_jump < 0) abs_jump = -abs_jump;
            if (abs_raw >= RK_SD_CLICK_THR || (drop > RK_SD_CONF_MARGIN && abs_jump >= RK_SD_FLIP_THR)) {
                is_click = 1;
                out = pred;
            }
        }

        if (!is_click && (mode == RK_SD_MODE_CONF || mode == RK_SD_MODE_COMBINED)) {
            int32_t conf = 16;
            if (drop > RK_SD_CONF_MARGIN) {
                conf = 16 - ((drop - RK_SD_CONF_MARGIN) << 2);
                if (conf < 2) conf = 2;
            }
            if (conf < 16) {
                out = pred + ((err * conf + 8) >> 4);
            }
        }

        if (!is_click && (mode == RK_SD_MODE_NL_TRACK || mode == RK_SD_MODE_COMBINED)) {
            int32_t e2 = out - pred;
            int32_t ae = e2 < 0 ? -e2 : e2;
            if (ae > RK_SD_NL_THR) {
                int32_t lim = RK_SD_NL_THR + ((ae - RK_SD_NL_THR) >> 2);
                out = pred + (e2 < 0 ? -lim : lim);
            }
        }

        out = rk_sd_clamp_s8(out);
        if (!is_click) {
            /* Fast causal predictor (alpha = 1/4) tracks video edges & carrier offset */
            pred_q4 += ((out << 4) - pred_q4) >> 2;
        }
        prev_out = out;
        fm_out[i] = (uint8_t)(int8_t)out;
    }

    st->previous = prev;
    st->pred_q4 = (int16_t)pred_q4;
    st->prev_out = (int8_t)prev_out;
    st->lz_ema_q4 = (uint16_t)lz_ema_q4;
    st->seeded = seeded;
}

#endif
