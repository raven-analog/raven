/* Scalar reference for the Thumb-2 IQ8X4 kernels: the combine (s2/demods/fm_quad/quad_fm.S
 * quad8_iq, quad8_iq_avg, on the CP) and the FM phase of the combined words (quad_phase.S
 * quad_iq16_phase, on the AP). It mirrors the assembly instruction for instruction (32-bit wrap,
 * the same shifts, the same CLZ normalisation and LUT index), so the host suite can run the
 * fusion path, and test_quad8_kernel_matches_on_arm checks under qemu-arm that it is bit-exact. */
#include <stdint.h>
#include "quad.h"

static int32_t lo16(uint32_t w) { return (int16_t)w; }
static int32_t hi16(uint32_t w) { return (int16_t)(w >> 16); }

static uint32_t smuad(uint32_t a, uint32_t b)
{
    return (uint32_t)(lo16(a) * lo16(b)) + (uint32_t)(hi16(a) * hi16(b));
}

static uint32_t smusdx(uint32_t a, uint32_t b)
{
    return (uint32_t)(lo16(a) * hi16(b)) - (uint32_t)(hi16(a) * lo16(b));
}

static uint32_t sxtb16(uint32_t w)
{
    return (uint32_t)(uint16_t)(int16_t)(int8_t)w | ((uint32_t)(uint16_t)(int16_t)(int8_t)(w >> 16) << 16);
}

static uint32_t qadd16(uint32_t a, uint32_t b)
{
    int32_t lo = lo16(a) + lo16(b), hi = hi16(a) + hi16(b);
    lo = lo > 32767 ? 32767 : lo < -32768 ? -32768 : lo;
    hi = hi > 32767 ? 32767 : hi < -32768 ? -32768 : hi;
    return (uint32_t)(uint16_t)lo | ((uint32_t)(uint16_t)hi << 16);
}

static uint8_t phase(uint32_t cur, uint32_t prev)
{
    uint32_t im = smusdx(prev, cur), re = smuad(prev, cur);
    uint32_t m = (im ^ (uint32_t)((int32_t)im >> 31)) | (re ^ (uint32_t)((int32_t)re >> 31));
    unsigned sh = (m ? (unsigned)__builtin_clz(m) : 32u) - 1u;
    uint32_t y = (im << sh) >> 26, x = (re << sh) >> 26;
    return quad_angle[x | (y << 6)];
}

/* The combine (quad8_iq, quad8_iq_avg): one combined IQ16 word per sample; _avg first takes
 * each 16-byte step's byte-wise floor mean (shadd8). */
static uint32_t shadd8_ref(uint32_t a, uint32_t b)
{
    uint32_t r = 0;
    for (unsigned k = 0; k < 32u; k += 8u)
        r |= (uint32_t)(uint8_t)(((int32_t)(int8_t)(a >> k) + (int32_t)(int8_t)(b >> k)) >> 1) << k;
    return r;
}

static uint32_t combine(uint32_t w0, uint32_t w1, const uint32_t l[5])
{
    uint32_t i01 = sxtb16(w0), q01 = sxtb16(w0 >> 8 | w0 << 24);
    uint32_t i23 = sxtb16(w1), q23 = sxtb16(w1 >> 8 | w1 << 24);
    uint32_t re = smuad(i01, l[0]) + smuad(i23, l[2]) - (smuad(q01, l[1]) + smuad(q23, l[3]));
    uint32_t im = smuad(i01, l[1]) + smuad(i23, l[3]) + smuad(q01, l[0]) + smuad(q23, l[2]);
    return qadd16(((im << 10) & 0xffff0000u) | ((uint32_t)((int32_t)re >> 6) & 0xffffu), l[4]);
}

/* The two-lane variant (quad8_iq2): the same combine with the low pair dropped. */
static uint32_t combine2(uint32_t w1, const uint32_t l[3])
{
    uint32_t i23 = sxtb16(w1), q23 = sxtb16(w1 >> 8 | w1 << 24);
    uint32_t re = smuad(i23, l[0]) - smuad(q23, l[1]);
    uint32_t im = smuad(i23, l[1]) + smuad(q23, l[0]);
    return qadd16(((im << 10) & 0xffff0000u) | ((uint32_t)((int32_t)re >> 6) & 0xffffu), l[2]);
}

static void run_iq2(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[3],
                    uint32_t *previous, int avg)
{
    uint32_t cur = *previous;
    for (unsigned k = 0; k < n; ++k) {
        const uint32_t *r = rec + k * (avg ? 4u : 2u);
        uint32_t w1 = avg ? shadd8_ref(r[1], r[3]) : r[1];
        out[k] = cur = combine2(w1, l);
    }
    *previous = cur;
}

static void run_iq(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[5],
                   uint32_t *previous, int avg)
{
    uint32_t cur = *previous;
    for (unsigned k = 0; k < n; ++k) {
        const uint32_t *r = rec + k * (avg ? 4u : 2u);
        uint32_t w0 = avg ? shadd8_ref(r[0], r[2]) : r[0], w1 = avg ? shadd8_ref(r[1], r[3]) : r[1];
        out[k] = cur = combine(w0, w1, l);
    }
    *previous = cur;
}

void quad8_iq_ref(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[5], uint32_t *p)
{
    run_iq(rec, out, n, l, p, 0);
}

void quad8_iq_avg_ref(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[5], uint32_t *p)
{
    run_iq(rec, out, n, l, p, 1);
}

/* the discriminator on its own, as rk_analogd takes it of the combined words */
uint8_t quad8_phase_ref(uint32_t cur, uint32_t prev)
{
    return phase(cur, prev);
}

void quad8_iq2_ref(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[3], uint32_t *p)
{
    run_iq2(rec, out, n, l, p, 0);
}

void quad8_iq2_avg_ref(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[3], uint32_t *p)
{
    run_iq2(rec, out, n, l, p, 1);
}

#ifndef QUAD8_REF_ONLY
void quad8_iq2(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[3], uint32_t *p)
{
    run_iq2(rec, out, n, l, p, 0);
}

void quad8_iq2_avg(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[3], uint32_t *p)
{
    run_iq2(rec, out, n, l, p, 1);
}

void quad8_iq(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[5], uint32_t *p)
{
    run_iq(rec, out, n, l, p, 0);
}

void quad8_iq_avg(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t l[5], uint32_t *p)
{
    run_iq(rec, out, n, l, p, 1);
}
#endif
