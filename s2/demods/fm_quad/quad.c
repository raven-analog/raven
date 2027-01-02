#include "quad.h"

static inline int32_t i_part(uint32_t word) { return (int16_t)word; }
static inline int32_t q_part(uint32_t word) { return (int16_t)(word >> 16); }

static inline uint32_t pack(int32_t i, int32_t q)
{
    return (uint32_t)(uint16_t)i | ((uint32_t)(uint16_t)q << 16);
}


static inline uint32_t abs32(int32_t x)
{
    return (uint32_t)(x < 0 ? -x : x);
}

/* sum + b's product with conj(a): real and imaginary part. As builtins, so the compiler knows
 * their latency and can order the loops around them. */
static inline int32_t add_dot(int32_t sum, uint32_t a, uint32_t b)
{
#if defined(__ARM_FEATURE_DSP)
    return __builtin_arm_smlad((int32_t)a, (int32_t)b, sum);
#else
    return sum + i_part(a) * i_part(b) + q_part(a) * q_part(b);
#endif
}

static inline int32_t add_cross(int32_t sum, uint32_t a, uint32_t b)
{
#if defined(__ARM_FEATURE_DSP)
    return __builtin_arm_smlsdx((int32_t)a, (int32_t)b, sum);
#else
    return sum + i_part(a) * q_part(b) - q_part(a) * i_part(b);
#endif
}

static inline uint32_t add_pair(uint32_t a, uint32_t b)
{
#if defined(__ARM_FEATURE_DSP)
    return (uint32_t)__builtin_arm_sadd16((int32_t)a, (int32_t)b);
#else
    return pack(i_part(a) + i_part(b), q_part(a) + q_part(b));
#endif
}

static inline uint32_t sub_pair(uint32_t a, uint32_t b)
{
#if defined(__ARM_FEATURE_DSP)
    return (uint32_t)__builtin_arm_ssub16((int32_t)a, (int32_t)b);
#else
    return pack(i_part(a) - i_part(b), q_part(a) - q_part(b));
#endif
}

#if defined(__ARM_FEATURE_DSP)
#define SSAT(x, bits) __builtin_arm_ssat((x), (bits))
#else
#define SSAT(x, bits) clamp((x), (1 << ((bits) - 1)) - 1)
static inline int32_t clamp(int32_t x, int32_t top) { return x > top ? top : x < ~top ? ~top : x; }
#endif

static inline int32_t dot(uint32_t a, uint32_t b)
{
#if defined(__ARM_FEATURE_DSP)
    return __builtin_arm_smuad((int32_t)a, (int32_t)b);
#else
    return add_dot(0, a, b);
#endif
}

/* The input is below 2^25. Newton steps start from a power-of-two ceiling. */
static uint32_t root(uint32_t value)
{
    if (!value)
        return 0;
    uint32_t x = 1u << ((33u - (unsigned)__builtin_clz(value)) >> 1);
    for (;;) {
        uint32_t next = (x + value / x) >> 1;
        if (next >= x)
            return x;
        x = next;
    }
}

enum { QUAD_POINTS = 32, QUAD_ROUNDS = 2 };

static uint32_t quad_weights_probes(struct quad_state *state, uint32_t probes[QUAD_POINTS][4],
                                    uint32_t peak_input);

static uint32_t quad_seed(struct quad_state *state)
{
    if (!(state->weights[0] | state->weights[1] | state->weights[2] | state->weights[3]))
        state->weights[0] = 8191;
    return 0;
}


/* IQ8X4 (Phase D): one 8-byte record per sample instant, chain a's I in byte 2a and its Q
 * in byte 2a + 1 (QUAD8_* in quad.h). The probes are widened to the IQ16 scale (value << 8),
 * so the estimator below, its fixed-point ranges and the reported level are shared unchanged. */
#ifdef QUAD8_BIAS_TUNABLE
int32_t quad8_bias_q8 = QUAD8_BIAS_Q8;
#endif

/* Each signed ADC byte becomes the high byte of a Q8 halfword.
 * With a fractional bias in [0,255] neither half carries into its neighbour.
 * Complement negative halves independently, just as in the scalar peak OR. */
static inline uint32_t probe20(uint32_t iq, uint32_t *peak)
{
    uint32_t pair = ((iq & 255u) << 8) | ((iq & 0xff00u) << 16)
                  | ((uint32_t)quad8_bias_q8 * 0x10001u);
    uint32_t signs = (pair >> 15) & 0x10001u;
    *peak |= pair ^ (signs * 0xffffu);
    return pair;
}

uint32_t quad8_weights(struct quad_state *state, const uint32_t *rec,
                       unsigned samples, unsigned stride_words)
{
    enum { POINTS = QUAD_POINTS };
    if (samples < POINTS)
        return quad_seed(state);

    uint32_t probes[POINTS][4];
    uint32_t peak_input = 0;
    unsigned interval = samples / POINTS;
    unsigned step = interval * stride_words;
    const uint32_t *sample = rec + (interval / 2) * stride_words;
    /* An unclocked chain (stock N3: RXDFE0/1; the N3 loader patch enables all four chains) is
     * an exact zero half, and one whose signal is below a step of the 8 bits stands at 0 or -1.
     * A constant looks like a perfect signal: it won the reference and the picture went. A chain
     * that differs from the probe before in fewer than 12 of the 31 steps is dead: zero probes, so
     * zero weight and no bias. */
    unsigned dead = 0u;
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t before = sample[a >> 1] >> (16u * (a & 1u));
        unsigned moved = 0u;
        for (unsigned k = 1; k < POINTS && moved < 12u; ++k) {
            uint32_t word = sample[k * step + (a >> 1)] >> (16u * (a & 1u));
            moved += (uint16_t)(word ^ before) != 0u;
            before = word;
        }
        if (moved < 12u) dead |= 1u << a;
    }
    uint32_t peak[4] = {0};
    for (unsigned k = 0; k < POINTS; ++k) {
        uint32_t lo = sample[k * step], hi = sample[k * step + 1];
        probes[k][0] = probe20(lo, &peak[0]);
        probes[k][1] = probe20(lo >> 16, &peak[1]);
        probes[k][2] = probe20(hi, &peak[2]);
        probes[k][3] = probe20(hi >> 16, &peak[3]);
    }
    for (unsigned a = 0; a < 4; ++a) {
        if (dead & (1u << a))
            for (unsigned k = 0; k < POINTS; ++k) probes[k][a] = 0u;
        else
            peak_input |= (peak[a] & 0xffffu) | (peak[a] >> 16);
    }
    return quad_weights_probes(state, probes, peak_input);
}


/* Three antenna pairs in one pass over the probes (all six at once spill registers).
 * cov[b][a] = sum of conj(b) * a, and cov[a][b] its conjugate. */
static __attribute__((always_inline)) inline void
correlate3(uint32_t cov[4][4], uint32_t probes[QUAD_POINTS][4], unsigned a0, unsigned b0,
           unsigned a1, unsigned b1, unsigned a2, unsigned b2)
{
    int32_t r0 = 0, i0 = 0, r1 = 0, i1 = 0, r2 = 0, i2 = 0;
#pragma clang loop unroll_count(2)
    for (unsigned k = 0; k < QUAD_POINTS; ++k) {
        const uint32_t *p = probes[k];
        r0 = add_dot(r0, p[b0], p[a0]);
        i0 = add_cross(i0, p[b0], p[a0]);
        r1 = add_dot(r1, p[b1], p[a1]);
        i1 = add_cross(i1, p[b1], p[a1]);
        r2 = add_dot(r2, p[b2], p[a2]);
        i2 = add_cross(i2, p[b2], p[a2]);
    }
    r0 >>= 12; i0 >>= 12; r1 >>= 12; i1 >>= 12; r2 >>= 12; i2 >>= 12;
    cov[b0][a0] = pack(r0, i0); cov[a0][b0] = pack(r0, -i0);
    cov[b1][a1] = pack(r1, i1); cov[a1][b1] = pack(r1, -i1);
    cov[b2][a2] = pack(r2, i2); cov[a2][b2] = pack(r2, -i2);
}

/* Bring four complex values below 2^bits together, keeping their ratios. Inlined and unrolled: it
 * runs six times a block, and as a call under -Os it cost about 3% of a CP job (ARM-emulated). */
static __attribute__((always_inline)) inline void fit(int32_t re[4], int32_t im[4], unsigned bits)
{
    uint32_t magnitude = 0;
#pragma clang loop unroll(full)
    for (unsigned a = 0; a < 4; ++a)
        magnitude |= abs32(re[a]) | abs32(im[a]);
    unsigned shrink = 32u - bits - (unsigned)__builtin_clz(magnitude | (1u << (bits - 1u)));
#pragma clang loop unroll(full)
    for (unsigned a = 0; a < 4; ++a) {
        re[a] >>= shrink;
        im[a] >>= shrink;
    }
}

/* Weigh by inverse noise (gain <= 2^15) and leave the result below 2^11. A call: three inlined
 * copies took 340 bytes of the CP's window for 80 instructions a job. */
static __attribute__((noinline)) void noise_scale(int32_t re[4], int32_t im[4], const uint32_t gain[4])
{
    fit(re, im, 15);
#pragma clang loop unroll(full)
    for (unsigned a = 0; a < 4; ++a) {
        re[a] *= (int32_t)gain[a];
        im[a] *= (int32_t)gain[a];
    }
    fit(re, im, 11);
}

/* A chain's DC offset, in the probes' scale. The radio's own correction follows an offset once a
 * millisecond, and a gain step changes the offset at once: until then it can be as strong as the
 * signal. It is coherent over all four chains, so the weights below took it for the signal and
 * turned to it: flat grey, then a beat, up to 33 lines long (a flight; docs/CP-FUSION.md).
 * FM has a constant envelope: around an offset d, |x|^2 = S^2 + |d|^2 + 2 d.(x - d), so
 * d = cov(x, |x|^2) / var(x); a second round takes what an uneven spread of the phases leaves.
 * It is one only if the envelope is twice as even without it, and within 1/4: noise on a phase that
 * stands still is not. Once one chain has shown that the phases are spread, the others need no proof
 * (sure): one that faded far below its offset has none.
 * It goes out of the probes here, and out of the samples in quad8_lanes' bias term.
 * Ranges: a round whose power passes the first (<= 2^17) is refused. Fuzzed against 64-bit sums. */
static __attribute__((noinline)) uint32_t quad_offset(uint32_t *probe, uint32_t *power, uint32_t *fourth,
                                                      unsigned sure)
{
    uint32_t step = 0, all = 0;
    for (unsigned round = 0;;) {
        uint32_t pw = 0, fo = 0;
        int32_t sx = 0, sy = 0, cx = 0, cy = 0;
        for (unsigned k = 0; k < 4u * QUAD_POINTS; k += 4u) {
            uint32_t z = probe[k] = sub_pair(probe[k], step), envelope = (uint32_t)dot(z, z) >> 9;
            pw += envelope;
            fo += envelope * envelope;
            sx += i_part(z);
            sy += (int32_t)z >> 16;
            cx += i_part(z) * (int16_t)envelope;
            cy += q_part(z) * (int16_t)envelope;
        }
        /* the envelope's variance over its mean squared: with u = sum / 8 it is fourth / 2u^2 - 1 */
        uint32_t was = *power / 8u, is = pw / 8u;
        was *= 2u * was;
        is *= is;
        if ((round == 1 || round == 2) &&
            (pw >= *power || (round == 2 && !sure &&
                               (fo > 2u * is + is / 2u || (uint64_t)was * fo > (uint64_t)is * (*fourth + was))))) {
            step = sub_pair(0, all);                /* no: put it back */
            all = 0;
            round = 3;
            continue;
        }
        if (round >= 2) {
            *power = pw;
            *fourth = fo;
            return all;
        }
        ++round;
        /* POINTS = 2^5, and the envelope's unit is 2^9; its rounding is below 32 */
        int32_t spread = (int32_t)(pw - (((uint32_t)sx * (uint32_t)sx + (uint32_t)sy * (uint32_t)sy) >> 14)) + 32;
        int32_t mean = (int32_t)(pw / QUAD_POINTS);
        step = pack(SSAT((cx - sx * mean) / spread, 11), SSAT((cy - sy * mean) / spread, 11));
        all = sub_pair(all, sub_pair(0, step));
    }
}

static uint32_t quad_weights_probes(struct quad_state *state, uint32_t probes[QUAD_POINTS][4],
                                    uint32_t peak_input)
{
    enum { POINTS = QUAD_POINTS };
    // Normalize sparsely sampled input before estimating envelope statistics.
    // Large and small ADC readings use the same fixed-point precision.
    unsigned gain_shift = (unsigned)__builtin_clz(peak_input | 1u) - 1;
    uint32_t power[4];
    uint32_t fourth[4];
    unsigned look = 0;
    /* antenna outer, probe inner: the two sums stay in registers (the same sums, mod 2^32) */
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t pw = 0, fo = 0, sum = 0;
#pragma clang loop unroll_count(4)
        for (unsigned k = 0; k < POINTS; ++k) {
            uint32_t word = probes[k][a];
            /* peak_input is at most 0x7fff, so gain_shift >= 16.
             * The left shift discards Q before I is sign-extended. */
            uint32_t is = word << gain_shift;
            uint32_t qs = (word >> 16) << gain_shift;
#if defined(__ARM_FEATURE_DSP)
            uint32_t reduced;
            /* Q bits 31:21 land at 26:16 with sign extension above. */
            __asm__("pkhtb %0, %1, %2, asr #21"
                    : "=r"(reduced) : "r"((int32_t)qs >> 5), "r"(is));
#else
            uint32_t reduced = pack((int32_t)is >> 21, (int32_t)qs >> 21);
#endif
            probes[k][a] = reduced;
            uint32_t envelope = (uint32_t)dot(reduced, reduced) >> 9;
            pw += envelope;
            fo += envelope * envelope;
            sum = add_pair(sum, reduced);           /* 32 of at most 2^10: fits */
        }
        power[a] = pw;
        fourth[a] = fo;
        /* Worth a look: the envelope varies by more than 1/16 (15 dB of noise, or an offset of 1/5)
         * and the mean is over a third of the amplitude (one noisy block in 50). */
        uint32_t u = pw / 8u;
        int32_t sx = i_part(sum), sy = q_part(sum);
        look |= (unsigned)(fo > 2u * u * u + (u * u >> 3) && (uint32_t)(sx * sx) + (uint32_t)(sy * sy) > pw << 11) << a;
        state->offset[a] = 0;
    }

    /* One chain has to show it; after that the others, and those before it, are taken as they are. */
    unsigned found = 0;
    for (unsigned k = 0; look && k < (found ? 8u : 4u); ++k) {
        unsigned a = k & 3u;
        if ((found ? found : ~look) >> a & 1u)
            continue;
        uint32_t offset = quad_offset(&probes[0][a], &power[a], &fourth[a], found);
        if (offset) found |= 1u << a;
        int32_t scale = 1 << (30u - gain_shift);    /* to 1/256 LSB: << 21 - gain_shift */
        state->offset[a] = pack(SSAT((i_part(offset) * scale) >> 9, 16), SSAT((q_part(offset) * scale) >> 9, 16));
    }

    unsigned level_shift = 2 * (gain_shift - 16u);
    uint32_t signal[4], reciprocal[4];
    uint32_t fresh[4], total[4];   /* noise and power on the input's scale, as `level` */
    uint32_t common = 65536;
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t m2 = power[a] / POINTS;
        uint32_t m4 = fourth[a] / POINTS;
        uint32_t discriminant = 2 * m2 * m2;
        uint32_t tone = discriminant > m4 ? root(discriminant - m4) : 0;
        if (tone > m2)
            tone = m2;
        fresh[a] = ((m2 - tone) << 19) >> level_shift;
        total[a] = (m2 << 19) >> level_shift;
        /* A chain cannot hold more noise than power: the gain went down, for all four alike. */
        uint32_t old = state->noise[a];
        if (total[a] && old > total[a]) {
            unsigned up = (unsigned)__builtin_clz(old);
            uint32_t ratio = (total[a] << up) / ((old << up) >> 16);
            if (ratio < common)
                common = ratio;
        }
    }

    unsigned ref = 0;
    uint32_t best = 0;
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t m2 = power[a] / POINTS;
        signal[a] = 0;
        if (total[a]) {
            /* 32 probes give a poor noise estimate, so average it over about four blocks
             * (0.27 ms). The noise itself is kept, not the SNR, so a chain that fades or is
             * blocked loses its weight in the same block. */
            uint32_t mean = fresh[a];
            if (state->noise[a]) {
                uint32_t old = (uint32_t)(((uint64_t)state->noise[a] * common) >> 16);
                if (old > total[a])
                    old = total[a];
                mean = old - (old >> 2) + (mean >> 2);
            }
            state->noise[a] = mean ? mean : 1u;   /* 0 = no estimate yet */
            signal[a] = m2 - ((mean << level_shift) >> 19);
        }
        // A 1/32 power floor bounds the effect of envelope-estimation noise.
        uint32_t noise = m2 - signal[a] + (m2 >> 5) + 1;
        reciprocal[a] = 32768 / noise;
        uint32_t quality = signal[a] * reciprocal[a];
        if (quality > best) {
            best = quality;
            ref = a;
        }
    }
    unsigned level_ref = best ? ref : 0;
    if (!best)
        for (unsigned a = 1; a < 4; ++a)
            if (power[a] > power[level_ref])
                level_ref = a;
    uint32_t level = ((power[level_ref] / POINTS) << 19) >> level_shift;

    if (!best) {
        quad_seed(state);
        return level;
    }

    /* No single antenna is the phase reference: every pair is correlated, and the weights are the
     * main direction of that 4x4 matrix. The best chain's row is only the starting point; each
     * round then correlates all chains with the combined signal of the round before.
     * cov[b][a] = sum of conj(b) * a, the diagonal the signal power without its noise.
     * |sum| <= 32 * 2 * 1024^2 = 2^26, so >> 12 leaves at most 2^14. */
    uint32_t cov[4][4];
    uint32_t gain[4];
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t reliability = signal[a] * reciprocal[a];
        gain[a] = reliability < 8192 ? (reciprocal[a] * reliability) >> 13 : reciprocal[a];
        cov[a][a] = pack((int32_t)(signal[a] << 2), 0);   /* POINTS(32) << 9 >> 12 */
    }
    correlate3(cov, probes, 0, 1, 0, 2, 0, 3);
    correlate3(cov, probes, 1, 2, 1, 3, 2, 3);

    int32_t re[4];
    int32_t im[4];
    uint32_t joint[4];
    for (unsigned a = 0; a < 4; ++a) {
        re[a] = i_part(cov[a][ref]);
        im[a] = q_part(cov[a][ref]);
    }
    noise_scale(re, im, gain);
    for (unsigned round = 0; round < QUAD_ROUNDS; ++round) {
        for (unsigned a = 0; a < 4; ++a)
            joint[a] = pack(re[a], im[a]);
        for (unsigned a = 0; a < 4; ++a) {
            /* four terms of at most 2 * 2^14 * 2^11 */
            re[a] = im[a] = 0;
            for (unsigned b = 0; b < 4; ++b) {
                re[a] = add_dot(re[a], cov[b][a], joint[b]);
                im[a] = add_cross(im[a], cov[b][a], joint[b]);
            }
        }
        noise_scale(re, im, gain);
    }
    int32_t align_i = 0;
    int32_t align_q = 0;
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t candidate = pack(re[a], im[a]);
        align_i = add_dot(align_i, candidate, state->weights[a]);
        align_q = add_cross(align_q, candidate, state->weights[a]);
    }
    uint32_t peak = abs32(align_i) | abs32(align_q);
    if (peak) {
        unsigned shift = 21u - (unsigned)__builtin_clz(peak | 2048u);
        align_i >>= shift;
        align_q >>= shift;
    } else {
        align_i = 1024;
    }

    // Keep the output phase consistent as the strongest antenna changes.
    uint32_t norm = 0;
    for (unsigned a = 0; a < 4; ++a) {
        int32_t real = re[a];
        int32_t imag = im[a];
        re[a] = (real * align_i - imag * align_q) >> 11;
        im[a] = (real * align_q + imag * align_i) >> 11;
        norm += abs32(re[a]) + abs32(im[a]);
    }
    if (!norm)
        return level;

    // Truncate magnitudes before restoring sign so sum(abs(weights)) <= 8192. A chain that has it
    // all gets 8191: quad8_iq needs four times a weight in 16 bits.
    uint32_t scale = (8192u << 16) / norm;
    for (unsigned a = 0; a < 4; ++a) {
        int32_t real = (int32_t)((abs32(re[a]) * scale) >> 16);
        int32_t imag = (int32_t)((abs32(im[a]) * scale) >> 16);
        real -= real >> 13;
        imag -= imag >> 13;
        state->weights[a] = pack(re[a] < 0 ? -real : real, im[a] < 0 ? -imag : imag);
    }
    return level;
}



void quad8_lanes(const uint32_t weights[4], const uint32_t offset[4], uint32_t lanes[5])
{
    int32_t re = 8192, im = 8192;
    for (unsigned half = 0; half < 2; ++half) {
        uint32_t lo = weights[2 * half], hi = weights[2 * half + 1];
        lanes[2 * half] = (lo & 0xffffu) | (hi << 16);               /* wI(a), wI(a+1) */
        lanes[2 * half + 1] = (lo >> 16) | (hi & 0xffff0000u);       /* wQ(a), wQ(a+1) */
    }
    /* (x + c) w = x w + c w, c = b(1 + j) - offset; the kernel's output is the sum >> 6, c is in
     * 1/256 LSB: >> 14 with rounding. */
    for (unsigned a = 0; a < 4; ++a) {
        int32_t i = quad8_bias_q8 - i_part(offset[a]), q = quad8_bias_q8 - q_part(offset[a]);
        re += i * i_part(weights[a]) - q * q_part(weights[a]);
        im += i * q_part(weights[a]) + q * i_part(weights[a]);
    }
    lanes[4] = pack(re >> 14, im >> 14);
}

#if !defined(__arm__)
/* Portable reference for the M7 two-phase kernel. Every 3 consecutive
 * records A,B,C produce samples at 0.25 and 1.75, then 3.25, 4.75 ... */
void quad8_iq_high(const uint32_t *rec, uint32_t *out, unsigned n,
                   const uint32_t lanes[5], uint32_t *previous)
{
    for (unsigned i = 0; i < n; i += 2, rec += 6) {
        uint32_t pair[4];
        int8_t *dst = (int8_t *)pair;
        const int8_t *src = (const int8_t *)rec;
        for (unsigned j = 0; j < 8; ++j) {
            dst[j] = (3 * src[j] + src[8+j]) >> 2;
            dst[8+j] = (3 * src[16+j] + src[8+j]) >> 2;
        }
        quad8_iq(pair, out+i, 2, lanes, previous);
    }
}
#endif

uint64_t quad8_iq_ring(struct quad_state *state, const uint32_t *ring, unsigned ring_n,
                       unsigned *position, uint32_t *out, unsigned samples, unsigned stride_words)
{
    unsigned pos = *position;
    unsigned hold = stride_words & QUAD_HOLD;
    stride_words &= ~(unsigned)QUAD_HOLD;
    uint64_t power = 0;
    uint32_t lanes[5];
    for (unsigned done = 0; done < samples;) {
        unsigned count = samples - done;
        if (count > QUAD_BLOCK)
            count = QUAD_BLOCK;
        if (count > ring_n - pos)
            count = ring_n - pos;
        const uint32_t *rec = ring + pos * stride_words;
        /* A 12-byte effective stride is not an IQ record boundary.
         * Probe the original 8-byte records, never split the antenna pairs. */
        uint32_t level = state->level;
        if (hold && state->held && state->held + count <= 2u * QUAD_BLOCK) {
            state->held += count;
        } else {
            level = stride_words == 3
                ? quad8_weights(state, rec, count * 3u / 2u, 2u)
                : quad8_weights(state, rec, count, stride_words);
            state->level = level;
            state->held = count >= QUAD_POINTS ? count : 0;   /* fewer: nothing was estimated */
        }
        quad8_lanes(state->weights, state->offset, lanes);
        if (stride_words == 3)
            quad8_iq_high(rec, out + done, count, lanes, &state->previous);
        else if (stride_words == 4)
            quad8_iq_avg(rec, out + done, count, lanes, &state->previous);
        else
            quad8_iq(rec, out + done, count, lanes, &state->previous);
        power += (uint64_t)level * (count / 4u);
        done += count;
        pos += count;
        if (pos == ring_n)
            pos = 0;
    }
    *position = pos;
    return power;
}



#ifndef RK_QUAD_FUSION_ONLY   /* the hook: the ring probe; the CP image leaves it out */
/* compact = bytes per sample instant of the compact record (16 IQ16 quad, 8 IQ8X4) */
static unsigned stride_from(uint64_t actual, uint64_t compact_per_unit, unsigned compact_words)
{
    uint64_t dup = compact_per_unit * 2u;
    if (actual >= (compact_per_unit * 3u) / 4u && actual <= (compact_per_unit * 5u) / 4u)
        return compact_words;
    if (actual >= (dup * 3u) / 4u && actual <= (dup * 5u) / 4u)
        return compact_words * 2u;
    return 0;
}

/* The ring's stride from its measured byte rate over 1..3 ms: one 8-byte IQ8X4 record per
 * output sample at bw=4 (stride 2 words), two 30.72 MS/s records at bw=5 (stride 4; the combine
 * takes their byte-wise mean, as upstream tinkerglass hook.c pk_span8x4_4, SPDX MIT, LAP87 and
 * contributors). 0 when the rate is neither. */
unsigned quad8_stride_from_rate(uint32_t bytes, unsigned ms)
{
    if (ms < 1 || ms > 3)
        return 0;
    return stride_from(bytes, (uint64_t)15360u * QUAD8_RECORD_BYTES * ms, QUAD8_RECORD_BYTES / 4u);
}

unsigned quad8_stride_from_cycles(uint32_t bytes, uint32_t cycles, uint32_t cpt)
{
    if (!cpt || !cycles)
        return 0;
    return stride_from((uint64_t)bytes * cpt, (uint64_t)15360u * QUAD8_RECORD_BYTES * cycles,
                       QUAD8_RECORD_BYTES / 4u);
}

/* An IQ8X4 record has the same size as a compact dual IQ16 record (two I/Q words), so the
 * rate cannot tell them apart. The bytes can: in IQ16 the odd bytes are the high halves of
 * the samples and stay small at any gain short of clipping, while the low bytes look uniform;
 * in IQ8X4 every byte is a sample. Also reject repeated compact records, a lane that stands
 * still away from zero and two chains that are always identical. A 16-byte record (stride 4) is bw=5's
 * 30.72 Msps: two consecutive samples, or a duplicate; both pass. rk_analogd streams at bw=4 (stride 2). */
/* Why the last call refused (0: it accepted), for the hook's refusal status: 1 stride, 2 repeated
 * records, 3 + b lane b constant, 11 no signal, 12 + a antenna a's I/Q apart, 16 + p two chains
 * identical; quad8_layout_high = the strongest lane's sum of |byte| over the records. */
unsigned quad8_layout_why, quad8_layout_high;

int quad8_layout_matches(const uint32_t *words, unsigned stride)
{
    quad8_layout_why = 1u;
    quad8_layout_high = 0u;
    if (stride != 2 && stride != 4)
        return 0;
    unsigned repeated = 0;
    unsigned changes[8] = {0};
    unsigned identical[6] = {0};
    uint32_t magnitude[8] = {0};
    const uint8_t *first = (const uint8_t *)words;
    for (unsigned k = 0; k < QUAD_LAYOUT_RECORDS; ++k) {
        const uint32_t *rec = words + k * stride;
        const uint32_t *next = rec + 2;
        repeated += rec[0] == next[0] && rec[1] == next[1];
        const uint8_t *bytes = (const uint8_t *)rec;
        for (unsigned b = 0; b < 8; ++b) {
            int32_t v = (int8_t)bytes[b];
            magnitude[b] += (uint32_t)(v < 0 ? -v : v);
            changes[b] += bytes[b] != first[b];
        }
        unsigned pair = 0;
        for (unsigned a = 0; a < 4; ++a)
            for (unsigned c = a + 1; c < 4; ++c)
                identical[pair++] += bytes[2 * a] == bytes[2 * c] && bytes[2 * a + 1] == bytes[2 * c + 1];
    }
    quad8_layout_why = 2u;
    if (stride == 2 && repeated > 4)
        return 0;
    /* Judged per antenna (bytes 2a, 2a + 1 = its I and Q). The antennas need not be equally
     * strong: on our unit (fw 1600, 2026-12-11, aligned probe) antenna 3 read ~15.5 mean |byte|,
     * antennas 0/1 ~3.2 and antenna 2 ~0.5, which the old rule (every lane >= 1 and >= 1/8 of
     * the strongest) refused, so Quadversity never started. The combiner weights a weak
     * antenna low anyway. What still tells IQ16 apart: an IQ16 sample's low byte is uniform
     * (mean |byte| ~64) and its high byte small, so within one "antenna" the two lanes differ
     * by far more than 8x; IQ8X4's I and Q of one antenna have the same size. That rule is
     * applied where a pair carries signal (mean |byte| >= 4); a weak pair is too noisy for it.
     * The strongest lane must carry signal (mean |byte| >= 1). */
    uint32_t high = 0;
    for (unsigned b = 0; b < 8; ++b)
        if (magnitude[b] > high) high = magnitude[b];
    quad8_layout_high = high;
    /* An antenna that stands still near zero is no reason to refuse: at the low gain of a start its
     * signal is below one step of the 8 bits (seen on the G3 at 20 MHz, 4 to 12 refusals, a second
     * each), and on a stock N3 0900 chains 0/1 have no clock and read zero. The others show the
     * layout, the kernel gives it next to no weight, and it joins in once it moves. Still and further
     * off is a stuck chain or a stale window. */
    unsigned still = 0u;
    for (unsigned b = 0; b < 8; ++b) {
        quad8_layout_why = 3u + b;
        if (changes[b] >= 8u)
            continue;
        if (magnitude[b] >= 2u * QUAD_LAYOUT_RECORDS || magnitude[b ^ 1u] >= 2u * QUAD_LAYOUT_RECORDS)
            return 0;
        still |= 1u << (b / 2u);
    }
    quad8_layout_why = 11u;
    if (high < QUAD_LAYOUT_RECORDS || still == 15u)
        return 0;
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t i_mag = magnitude[2 * a], q_mag = magnitude[2 * a + 1];
        uint32_t lo = i_mag < q_mag ? i_mag : q_mag, hi = i_mag < q_mag ? q_mag : i_mag;
        quad8_layout_why = 12u + a;
        if (hi >= 4u * QUAD_LAYOUT_RECORDS && lo * 8u < hi)
            return 0;
    }
    unsigned pair = 0;
    for (unsigned a = 0; a < 4; ++a)
        for (unsigned c = a + 1; c < 4; ++c, ++pair) {
            quad8_layout_why = 16u + pair;
            if (identical[pair] >= 60 && !(still >> a & still >> c & 1u))
                return 0;
        }
    quad8_layout_why = 0u;
    return 1;
}

/* With the VTX off and the gain low the noise is below one step of the 8-bit samples: every lane
 * stands still or nearly so, and quad8_layout_matches has nothing to judge. That is no wrong layout.
 * 1: a silent ring; 2: all zero, receivers that are not running; 0: neither. An IQ16 ring passes
 * only when it is silent on a 16 times finer scale, so look again once there is something. */
int quad8_layout_quiet(const uint32_t *words, unsigned stride)
{
    int32_t any = 0;
    for (unsigned b = 0; b < 8; ++b) {
        const int8_t *lane = (const int8_t *)words + b;
        int32_t lo = 127, hi = -128;
        for (unsigned k = 0; k < QUAD_LAYOUT_RECORDS; ++k, lane += stride * 4u) {
            if (*lane < lo) lo = *lane;
            if (*lane > hi) hi = *lane;
        }
        if (hi - lo > 8 || lo < -32 || hi > 32)
            return 0;
        any |= lo | hi;
    }
    return any ? 1 : 2;
}

#endif

