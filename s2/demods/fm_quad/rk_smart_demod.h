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
    RK_SD_MODE_BASELINE  = 0,  /* Production ASM reference (quad_iq16_phase) */
    RK_SD_MODE_NL_TRACK  = 1,  /* Causal piecewise-linear phase-error limiter */
    RK_SD_MODE_CLICK     = 2,  /* Upstream phase-domain FM click suppressor */
    RK_SD_MODE_CONF      = 3,  /* Confidence-aware weak-signal phase tracker (clz-based) */
    RK_SD_MODE_COMBINED  = 4,  /* Combined confidence + nonlinear + click protection */
    RK_SD_MODE_PAIR_IMP  = 5,  /* Causal paired opposite-sign phase-impulse repair */
    RK_SD_MODE_SMART     = 6,  /* Gated 3-tap IQ smoother + pair impulse + combined */
    RK_SD_MODE_CHAN_IMP  = 7,  /* Static 5-tap pre-FM IQ channel FIR + pair impulse + combined */
    RK_SD_MODE_PAIR_COMB = 8,  /* Mode 6 with IQ smoothing bypassed (pair impulse + combined) */
};

/* Calibrated for 15.36 MS/s FM_S8 (127 codes = pi rad = 7.68 MHz instantaneous freq). */
#define RK_SD_NL_THR           64   /* |err| <= 64 (~3.87 MHz 1-sample jump): 100% transparent */
#define RK_SD_CLICK_THR        108  /* |raw| >= 108 (~6.53 MHz): outside VTX deviation envelope */
#define RK_SD_FLIP_THR         64   /* sudden jump during carrier-null dip */
#define RK_SD_CONF_MARGIN      4    /* clz rise > 4 (~6 dB amplitude null) lowers confidence */
#define RK_SD_PAIR_THR         56   /* min opposite-sign deviation from local anchor for doublet repair */
#define RK_SD_PAIR_CANCEL_SLOP 32   /* tolerance on |dp + dc| cancellation symmetry */
#define RK_SD_GATED_IQ_DROP    2    /* single-sample clz rise >= 2 (~12 dB dip) enables 3-tap IQ FIR */

struct rk_smartdemod_state {
    uint32_t previous;         /* last packed IQ16 sample (same layout as quad_iq16_phase) */
    int16_t  pred_q4;          /* causal FM deviation + offset predictor (Q4 FM_S8 codes) */
    int8_t   prev_out;         /* last emitted FM_S8 code */
    uint8_t  seeded;           /* 0 until first valid sample seeds lz_ema_q4 */
    uint16_t lz_ema_q4;        /* causal baseline of clz(|im| | |re|) in Q4 */
    uint32_t iq_hist[4];       /* causal packed IQ16 delay line for short linear-phase FIR */
    uint32_t hold_lz;          /* delayed product clz matching hold_raw */
    int16_t  pair_pred_q4;     /* causal FM offset/luma anchor for paired impulse detection */
    uint16_t iq_lz_ema_q4;     /* causal envelope of single-sample |I| | |Q| clz (Q4) */
    int8_t   hold_raw;         /* 1-sample delayed phase ready for opposite-sign pair repair */
    uint8_t  hist_len;         /* valid IQ samples seen (saturates at 5) */
    uint8_t  hold_valid;       /* 1 once hold_raw holds a valid prior phase sample */
    uint8_t  pair_seeded;      /* 1 once pair_pred_q4 has been initialized */
};

static inline void rk_smartdemod_reset(struct rk_smartdemod_state *st)
{
    st->previous = 0u;
    st->pred_q4 = 0;
    st->prev_out = 0;
    st->seeded = 0u;
    st->lz_ema_q4 = 0u;
    st->iq_hist[0] = 0u;
    st->iq_hist[1] = 0u;
    st->iq_hist[2] = 0u;
    st->iq_hist[3] = 0u;
    st->hold_lz = 0u;
    st->pair_pred_q4 = 0;
    st->iq_lz_ema_q4 = 0u;
    st->hold_raw = 0;
    st->hist_len = 0u;
    st->hold_valid = 0u;
    st->pair_seeded = 0u;
}

static inline int32_t rk_sd_clamp_s8(int32_t v)
{
    return v > 127 ? 127 : (v < -127 ? -127 : v);
}

static inline int32_t rk_sd_clamp_s16(int32_t v)
{
    return v > 32767 ? 32767 : (v < -32767 ? -32767 : v);
}

static inline uint32_t rk_sd_pack_iq16(int32_t i, int32_t q)
{
    return (uint32_t)(uint16_t)(int16_t)rk_sd_clamp_s16(i) |
           ((uint32_t)(uint16_t)(int16_t)rk_sd_clamp_s16(q) << 16);
}

static inline uint32_t rk_sd_iq_sample_lz(uint32_t iq)
{
    int32_t si = (int16_t)iq;
    int32_t sq = (int16_t)(iq >> 16);
    uint32_t mag = (uint32_t)((si ^ (si >> 31)) | (sq ^ (sq >> 31)));
    return mag ? (uint32_t)__builtin_clz(mag) : 32u;
}

/* 3-tap symmetric complex I/Q smoother [1, 6, 1] / 8 around center sample d1. */
static inline uint32_t rk_sd_fir3_iq16(uint32_t d2, uint32_t d1, uint32_t cur)
{
    int32_t i = ((int32_t)(int16_t)d2 + 6 * (int32_t)(int16_t)d1 + (int32_t)(int16_t)cur + 4) >> 3;
    int32_t q = ((int32_t)(int16_t)(d2 >> 16) + 6 * (int32_t)(int16_t)(d1 >> 16) +
                 (int32_t)(int16_t)(cur >> 16) + 4) >> 3;
    return rk_sd_pack_iq16(i, q);
}

/* 5-tap symmetric complex I/Q channel filter [-1, 2, 14, 2, -1] / 16 around center sample d2. */
static inline uint32_t rk_sd_fir5_iq16(uint32_t d4, uint32_t d3, uint32_t d2, uint32_t d1, uint32_t cur)
{
    int32_t i = (-(int32_t)(int16_t)d4 + 2 * (int32_t)(int16_t)d3 + 14 * (int32_t)(int16_t)d2 +
                 2 * (int32_t)(int16_t)d1 - (int32_t)(int16_t)cur + 8) >> 4;
    int32_t q = (-(int32_t)(int16_t)(d4 >> 16) + 2 * (int32_t)(int16_t)(d3 >> 16) +
                 14 * (int32_t)(int16_t)(d2 >> 16) + 2 * (int32_t)(int16_t)(d1 >> 16) -
                 (int32_t)(int16_t)(cur >> 16) + 8) >> 4;
    return rk_sd_pack_iq16(i, q);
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
    const uint32_t im6 = ((uint32_t)im << sh) >> 26;
    const uint32_t re6 = ((uint32_t)re << sh) >> 26;
    if (lz_out) *lz_out = lz;
    return (int8_t)lut[(im6 << 6) | re6];
}

/* Shared per-sample click + confidence + nonlinear error limiter step. */
static inline int32_t rk_sd_filter_phase(int32_t raw, uint32_t lz, int32_t *pred_q4,
                                           int32_t prev_out, uint32_t *lz_ema_q4,
                                           uint8_t *seeded, int use_click, int use_conf, int use_nl)
{
    if (!*seeded) {
        *lz_ema_q4 = lz << 4;
        *pred_q4 = raw << 4;
        *seeded = 1u;
    } else {
        /* Slow causal envelope tracker of clz (tau ~ 64 samples = 4.2 us) */
        int32_t dlz = (int32_t)(lz << 4) - (int32_t)(*lz_ema_q4);
        *lz_ema_q4 = (uint32_t)((int32_t)(*lz_ema_q4) + (dlz >> 6));
    }

    int32_t pred = (*pred_q4 + 8) >> 4;
    int32_t err = raw - pred;
    int32_t out = raw;
    int32_t drop = (int32_t)lz - (int32_t)((*lz_ema_q4 + 8u) >> 4);
    int is_click = 0;

    if (use_click) {
        int32_t abs_raw = raw < 0 ? -raw : raw;
        int32_t abs_jump = raw - prev_out;
        if (abs_jump < 0) abs_jump = -abs_jump;
        if (abs_raw >= RK_SD_CLICK_THR || (drop > RK_SD_CONF_MARGIN && abs_jump >= RK_SD_FLIP_THR)) {
            is_click = 1;
            out = pred;
        }
    }

    if (!is_click && use_conf) {
        int32_t conf = 16;
        if (drop > RK_SD_CONF_MARGIN) {
            conf = 16 - ((drop - RK_SD_CONF_MARGIN) << 2);
            if (conf < 2) conf = 2;
        }
        if (conf < 16) {
            out = pred + ((err * conf + 8) >> 4);
        }
    }

    if (!is_click && use_nl) {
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
        *pred_q4 += ((out << 4) - *pred_q4) >> 2;
    }
    return out;
}

/* Causal 1-sample lookback paired opposite-sign phase-impulse canceller.
 * Returns the finalized sample for t-1 and updates hold_raw for t (rewriting both to pred if paired). */
static inline int32_t rk_sd_pair_step(int32_t cur_raw, struct rk_smartdemod_state *st)
{
    int32_t hold = (int32_t)st->hold_raw;
    if (!st->pair_seeded) {
        st->pair_pred_q4 = (int16_t)(cur_raw << 4);
        st->pair_seeded = 1u;
        st->hold_raw = (int8_t)cur_raw;
        return hold;
    }

    int32_t anchor = ((int32_t)st->pair_pred_q4 + 8) >> 4;
    int32_t dp = hold - anchor;
    int32_t dc = cur_raw - anchor;
    int32_t next_raw = cur_raw;
    int repaired = 0;

    /* Handle opposite-sign phase doublets across +/-pi wrap when cur_raw wraps past Nyquist. */
    if ((dp ^ dc) >= 0) {
        int32_t acur = cur_raw < 0 ? -cur_raw : cur_raw;
        int32_t diff = cur_raw - hold;
        if (diff < 0) diff = -diff;
        if (acur >= 96 && diff >= 8) {
            int32_t dc_wrap = (cur_raw + (cur_raw < 0 ? 254 : -254)) - anchor;
            if ((dp ^ dc_wrap) < 0)
                dc = dc_wrap;
        }
    }

    if ((dp ^ dc) < 0) {
        int32_t ap = dp < 0 ? -dp : dp;
        int32_t ac = dc < 0 ? -dc : dc;
        int32_t mx = ap > ac ? ap : ac;
        if (ap >= RK_SD_PAIR_THR && ac >= RK_SD_PAIR_THR) {
            int32_t sum = dp + dc;
            if (sum < 0) sum = -sum;
            int32_t ahold = hold < 0 ? -hold : hold;
            int32_t acur = cur_raw < 0 ? -cur_raw : cur_raw;
            int32_t peak = ahold > acur ? ahold : acur;
            if (sum * 3 <= (mx << 1) + RK_SD_PAIR_CANCEL_SLOP || peak >= RK_SD_CLICK_THR) {
                int32_t rep = rk_sd_clamp_s8(anchor);
                hold = rep;
                next_raw = rep;
                repaired = 1;
            }
        }
    }

    if (repaired) {
        st->pair_pred_q4 = (int16_t)((int32_t)st->pair_pred_q4 + (((hold << 4) - (int32_t)st->pair_pred_q4) >> 3));
    } else {
        st->pair_pred_q4 = (int16_t)((int32_t)st->pair_pred_q4 + (((hold << 4) - (int32_t)st->pair_pred_q4) >> 2));
    }
    st->hold_raw = (int8_t)next_raw;
    return hold;
}

/* Fixed-cost O(1)-per-sample FM demodulator supporting baseline + SmartDemod candidates. */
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

    if (mode >= RK_SD_MODE_PAIR_IMP) {
        uint32_t d1 = st->iq_hist[0], d2 = st->iq_hist[1], d3 = st->iq_hist[2], d4 = st->iq_hist[3];
        uint32_t iq_lz_ema_q4 = st->iq_lz_ema_q4;
        uint8_t hist_len = st->hist_len;
        const int use_fir3_gated = (mode == RK_SD_MODE_SMART);
        const int use_fir5_static = (mode == RK_SD_MODE_CHAN_IMP);
        const int use_combined = (mode == RK_SD_MODE_SMART ||
                                  mode == RK_SD_MODE_CHAN_IMP ||
                                  mode == RK_SD_MODE_PAIR_COMB);

        for (uint32_t i = 0; i < count; i++) {
            uint32_t cur = iq16[i];
            uint32_t iq_use = cur;
            int valid_iq = 1;

            if (use_fir3_gated) {
                if (hist_len >= 2u) {
                    uint32_t ilz = rk_sd_iq_sample_lz(d1);
                    if (ilz < 32u) {
                        if (iq_lz_ema_q4 == 0u) {
                            iq_lz_ema_q4 = ilz << 4;
                        } else {
                            int32_t idlz = (int32_t)(ilz << 4) - (int32_t)iq_lz_ema_q4;
                            iq_lz_ema_q4 = (uint32_t)((int32_t)iq_lz_ema_q4 + (idlz >> 6));
                        }
                    }
                    int32_t iq_drop = (int32_t)ilz - (int32_t)((iq_lz_ema_q4 + 8u) >> 4);
                    iq_use = (iq_drop >= RK_SD_GATED_IQ_DROP) ? rk_sd_fir3_iq16(d2, d1, cur) : d1;
                } else {
                    valid_iq = 0;
                }
            } else if (use_fir5_static) {
                if (hist_len >= 4u) {
                    iq_use = rk_sd_fir5_iq16(d4, d3, d2, d1, cur);
                } else {
                    valid_iq = 0;
                }
            }

            d4 = d3; d3 = d2; d2 = d1; d1 = cur;
            if (hist_len < 5u) hist_len++;

            if (!valid_iq) {
                fm_out[i] = 0u;
                continue;
            }

            uint32_t lz = 32u;
            int32_t raw = (prev != 0u) ? (int32_t)rk_sd_phase_raw(iq_use, prev, lut, &lz) : 0;
            uint32_t cur_prev = prev;
            prev = iq_use;

            if (cur_prev == 0u) {
                fm_out[i] = 0u;
                continue;
            }

            if (!st->hold_valid) {
                st->hold_raw = (int8_t)raw;
                st->hold_lz = lz;
                st->hold_valid = 1u;
                fm_out[i] = 0u;
                continue;
            }

            uint32_t final_lz = st->hold_lz;
            int32_t final_raw = rk_sd_pair_step(raw, st);
            st->hold_lz = lz;

            if (use_combined) {
                int32_t out = rk_sd_filter_phase(final_raw, final_lz, &pred_q4, prev_out,
                                                   &lz_ema_q4, &seeded, 1, 1, 1);
                prev_out = out;
                fm_out[i] = (uint8_t)(int8_t)out;
            } else {
                fm_out[i] = (uint8_t)(int8_t)rk_sd_clamp_s8(final_raw);
            }
        }

        st->iq_hist[0] = d1; st->iq_hist[1] = d2; st->iq_hist[2] = d3; st->iq_hist[3] = d4;
        st->iq_lz_ema_q4 = (uint16_t)iq_lz_ema_q4;
        st->hist_len = hist_len;
        st->previous = prev;
        st->pred_q4 = (int16_t)pred_q4;
        st->prev_out = (int8_t)prev_out;
        st->lz_ema_q4 = (uint16_t)lz_ema_q4;
        st->seeded = seeded;
        return;
    }

    const int use_click = (mode == RK_SD_MODE_CLICK || mode == RK_SD_MODE_COMBINED);
    const int use_conf  = (mode == RK_SD_MODE_CONF  || mode == RK_SD_MODE_COMBINED);
    const int use_nl    = (mode == RK_SD_MODE_NL_TRACK || mode == RK_SD_MODE_COMBINED);

    for (uint32_t i = 0; i < count; i++) {
        uint32_t cur = iq16[i];
        uint32_t lz = 0u;
        int32_t raw = (int32_t)rk_sd_phase_raw(cur, prev, lut, &lz);
        prev = cur;

        int32_t out = rk_sd_filter_phase(raw, lz, &pred_q4, prev_out,
                                           &lz_ema_q4, &seeded, use_click, use_conf, use_nl);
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
