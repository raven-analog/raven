#ifndef QUAD_H
#define QUAD_H

#include <stdint.h>

/* QuadFusion: the four chains' IQ8X4 records fused into one I/Q stream (quad8_weights +
 * quad8_iq, on the Sparrow2 CP, rk_cp_fusion.c), the FM phase of it on the AP (quad_phase.S).
 * The hook also uses the ring probe below (rate and byte layout). */

enum { QUAD_BLOCK = 1024, QUAD_LUT_BITS = 6 };

struct quad_state {
    uint32_t previous;
    uint32_t weights[4];
    uint32_t noise[4];     /* each chain's averaged noise power; 0 = no estimate yet */
    uint32_t offset[4];    /* each chain's DC offset in these samples (I | Q << 16, 1/256 LSB); mostly 0 */
    uint32_t held, level;  /* QUAD_HOLD: the samples these weights have served, and their level */
};

/* Or'd into stride_words: weights serve up to two blocks of samples before the next estimate. At
 * Full that is 67 us, one block at Standard: the weights move at Standard's pace, for half the work. */
enum { QUAD_HOLD = 0x100 };

/* IQ8X4 (Phase D, g3_1600 only): four chains of native signed 8-bit I/Q, one 8-byte record
 * per sample instant at bw=4 (at bw=5 there are two records per Standard output,
 * three per two High outputs, or one per Full output). Byte order chain a's I in byte 2a, Q in byte 2a + 1: reported by
 * upstream tinkerglass (IQP_FMT_IQ8X4, fw 1600, 2026-12-09), not yet seen on our unit.
 * quad8_layout_matches is the gate that rejects anything else seen so far (IQ16 words). */
enum { QUAD8_RECORD_BYTES = 8 };

uint32_t quad8_weights(struct quad_state *state, const uint32_t *rec,
                       unsigned samples, unsigned stride_words);

/* The dump engine's 8-bit samples are the 16-bit ones >> 4, rounded down: each byte sits about
 * 0.47 LSB low (upstream tinkerglass mods/analog view/view.c, measured on recordings
 * 2026-12-10; reported by another implementation). quad8_weights adds it back to its probes and
 * quad8_lanes turns it into one packed correction per block (lanes[4]). In 1/256 LSB; 0 = off. */
#define QUAD8_BIAS_Q8 120   /* 0.47 LSB */
#ifdef QUAD8_BIAS_TUNABLE   /* host and qemu tests: a variable; the hook: a constant (no .data) */
extern int32_t quad8_bias_q8;
#else
#define quad8_bias_q8 QUAD8_BIAS_Q8
#endif

/* Regroup per-chain weights (wI | wQ << 16) into the kernel's lane pairs:
 * {wI0|wI1, wQ0|wQ1, wI2|wI3, wQ2|wQ3}, and lanes[4] = the combined sample's correction for the
 * bias and the chains' offsets (quad_state) at the kernel's output scale (Im << 16 | Re). */
void quad8_lanes(const uint32_t weights[4], const uint32_t offset[4], uint32_t lanes[5]);

/* n combined samples (Im << 16 | Re, int16) per call into out (4 B each). stride_words 2
 * (single), 3 (3:2, aligned groups of four outputs), or 4 (pair mean), and QUAD_HOLD. Returns the summed probe power. */
uint64_t quad8_iq_ring(struct quad_state *state, const uint32_t *ring, unsigned ring_n,
                       unsigned *position, uint32_t *out, unsigned samples, unsigned stride_words);
void quad8_iq(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous);
void quad8_iq_high(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous);
void quad8_iq_avg(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous);
/* Demodulate packed I/Q into FM_S8. fm may start at iq for in-place conversion.
 * Carry previous across calls and reset it to zero after a discontinuity. */
void quad_iq16_phase(const uint32_t *iq, uint8_t *fm, unsigned n, uint32_t *previous);
/* The same at one scale for all n (a multiple of 4) samples: what the shift drops of a sample's
 * cross product goes into the next one's. state: the previous word and that remainder. */
void quad_phase_carry(const uint32_t *iq, uint8_t *fm, unsigned n, uint32_t state[2], unsigned shift);
unsigned quad8_stride_from_rate(uint32_t bytes, unsigned ms);
unsigned quad8_stride_from_cycles(uint32_t bytes, uint32_t cycles, uint32_t cpt);
enum { QUAD_LAYOUT_RECORDS = 64 };
int quad8_layout_matches(const uint32_t *buffer, unsigned stride_words);
int quad8_layout_quiet(const uint32_t *buffer, unsigned stride_words);
extern unsigned quad8_layout_why, quad8_layout_high;

/* atan2(y, x) as FM_S8, [(y + 32) << 6 | (x + 32)] with y and x six bits signed (gen_angle.py) */
extern const uint8_t quad_angle[1 << (2 * QUAD_LUT_BITS)];

#endif
