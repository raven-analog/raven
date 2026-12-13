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

static inline int32_t dot(uint32_t a, uint32_t b)
{
#if defined(__ARM_FEATURE_DSP)
    int32_t result;
    __asm__("smuad %0, %1, %2" : "=r"(result) : "r"(a), "r"(b));
    return result;
#else
    return i_part(a) * i_part(b) + q_part(a) * q_part(b);
#endif
}

static inline int32_t cross(uint32_t a, uint32_t b)
{
#if defined(__ARM_FEATURE_DSP)
    int32_t result;
    __asm__("smusdx %0, %1, %2" : "=r"(result) : "r"(a), "r"(b));
    return result;
#else
    return i_part(a) * q_part(b) - q_part(a) * i_part(b);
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

enum { QUAD_POINTS = 32 };

static uint32_t quad_weights_probes(struct quad_state *state, uint32_t probes[QUAD_POINTS][4],
                                    uint32_t peak_input);

/* Match quad8_iq_avg's signed byte mean for the two-sample records. */
static inline int quad_byte(const int8_t *x, unsigned stride)
{
    return stride == 4 ? (x[0] + x[8]) >> 1 : x[0];
}

/* Estimate R (input) and Q (band edges) together on four triples per job.
 * A second difference suppresses a centred FM carrier. Use twice the
 * midpoint sample for R, including the half-LSB correction. For white
 * noise Q/R is then (1+4+1)/4. Both matrices use the same 32-job IIR.
 * Only the upper triangles are stored, in row order. */
static void quad_covariance(struct quad_state *s, const uint32_t *rec,
                            unsigned samples, unsigned stride)
{
    /* Decay in place. Each sum is bounded by 32 * 4 * 2 * 510^2 + 31.
     * A new stream drops the old history before its first probe. */
    for (unsigned p = 0; p < 10; ++p) {
        struct quad_pair *v = &s->cov[p];
        if (!s->blocks) {
            v->ri = v->rq = v->qi = v->qq = 0;
        } else {
            v->ri -= v->ri >> 5;
            v->rq -= v->rq >> 5;
            v->qi -= v->qi >> 5;
            v->qq -= v->qq >> 5;
        }
    }
    for (unsigned k = 0; k < 4; ++k) {
        unsigned mid = (2 * k + 1) * samples / 8;
        const int8_t *x = (const int8_t *)(rec + mid * stride);
        int step = (int)stride * 4;
        uint32_t r[4], q[4];
        for (int a = 0; a < 4; ++a, x += 2) {
            int i = 2 * quad_byte(x, stride), j = 2 * quad_byte(x + 1, stride);
            r[a] = pack(i + 1, j + 1);
            q[a] = pack(quad_byte(x - step, stride) - i + quad_byte(x + step, stride),
                        quad_byte(x + 1 - step, stride) - j + quad_byte(x + 1 + step, stride));
        }
        unsigned p = 0;
        for (unsigned a = 0; a < 4; ++a)
            for (unsigned b = a; b < 4; ++b, ++p) {
                s->cov[p].ri += dot(r[a], r[b]);
                s->cov[p].rq += cross(r[b], r[a]);
                s->cov[p].qi += dot(q[a], q[b]);
                s->cov[p].qq += cross(q[b], q[a]);
            }
    }
    if (s->blocks < 32) ++s->blocks;
}

/* One ascent step per job for (w R w^H)/(w Q w^H), using the previous
 * Q13 row of applied weights. At equilibrium w R = (Pr/Pq) w Q.
 * Diagonal loading limits gain in nearly singular noise directions. */
static int quad_max_snr(const struct quad_state *s, int32_t re[4], int32_t im[4])
{
    const struct quad_pair *c = s->cov;
    int32_t tr = c[0].ri + c[4].ri + c[7].ri + c[9].ri;
    int32_t tq = c[0].qi + c[4].qi + c[7].qi + c[9].qi;
    if (s->blocks < 32 || !tq) return 0;

    /* Scale both traces below 2^14. The kernel bounds sum |w| by 8192. */
    unsigned shift = 18u - __builtin_clz((unsigned)(tr | tq) | 8192u);
    tq >>= shift;
    if (tq < 64) return 0;
    int32_t load = tq >> 6;
    int32_t ri[4] = {0}, rq[4] = {0}, qi[4] = {0}, qq[4] = {0};
    unsigned p = 0;
    for (unsigned a = 0; a < 4; ++a) {
        for (unsigned b = a; b < 4; ++b, ++p) {
            int32_t x = c[p].ri >> shift, y = c[p].rq >> shift;
            int32_t u = (c[p].qi >> shift) + (a == b ? load : 0);
            int32_t v = c[p].qq >> shift;
            uint32_t wa = s->weights[a], wb = s->weights[b];
            ri[b] += dot(wa, pack(x, -y));
            rq[b] += dot(wa, pack(y, x));
            qi[b] += dot(wa, pack(u, -v));
            qq[b] += dot(wa, pack(v, u));
            if (a != b) {
                ri[a] += dot(wb, pack(x, y));
                rq[a] += dot(wb, pack(-y, x));
                qi[a] += dot(wb, pack(u, v));
                qq[a] += dot(wb, pack(-v, u));
            }
        }
    }
    int32_t pr = 0, pq = 0;
    for (unsigned a = 0; a < 4; ++a) {
        ri[a] >>= 13; rq[a] >>= 13;
        qi[a] >>= 13; qq[a] >>= 13;
        pr += dot(s->weights[a], pack(ri[a], rq[a]));
        pq += dot(s->weights[a], pack(qi[a], qq[a]));
    }
    /* Require a centre-band excess over white noise, and enough precision. */
    pr >>= 13; pq >>= 13;
    if (pq < 4 || pr <= pq) return 0;
    int32_t ratio = (pq << 12) / pr;
    int32_t scale = (8192 << 8) / (tq + 4 * load);
    for (unsigned a = 0; a < 4; ++a) {
        int32_t di = ((ri[a] * ratio) >> 12) - qi[a];
        int32_t dq = ((rq[a] * ratio) >> 12) - qq[a];
        re[a] = i_part(s->weights[a]) + ((di * scale) >> 8);
        im[a] = q_part(s->weights[a]) + ((dq * scale) >> 8);
    }
    return 1;
}

static uint32_t quad_seed(struct quad_state *state)
{
    if (!(state->weights[0] | state->weights[1] | state->weights[2] | state->weights[3]))
        state->weights[0] = 8192;
    return 0;
}


/* IQ8X4 (Phase D): one 8-byte record per sample instant, chain a's I in byte 2a and its Q
 * in byte 2a + 1 (QUAD8_* in quad.h). The probes are widened to the IQ16 scale (value << 8),
 * so the estimator below, its fixed-point ranges and the reported level are shared unchanged. */
#ifdef QUAD8_BIAS_TUNABLE
int32_t quad8_bias_q8 = QUAD8_BIAS_Q8;
#endif

uint32_t quad8_weights(struct quad_state *state, const uint32_t *rec,
                       unsigned samples, unsigned stride_words)
{
    enum { POINTS = QUAD_POINTS };
    if (samples < POINTS)
        return quad_seed(state);

    quad_covariance(state, rec, samples, stride_words);
    uint32_t probes[POINTS][4];
    uint32_t peak_input = 0;
    unsigned interval = samples / POINTS;
    unsigned step = interval * stride_words;
    const uint32_t *sample = rec + (interval / 2) * stride_words;
    for (unsigned k = 0; k < POINTS; ++k) {
        for (unsigned a = 0; a < 4; ++a) {
            uint32_t word = sample[k * step + (a >> 1)] >> (16u * (a & 1u));
            int32_t i = (int32_t)(int8_t)word * 256 + quad8_bias_q8;
            int32_t q = (int32_t)(int8_t)(word >> 8) * 256 + quad8_bias_q8;
            probes[k][a] = pack(i, q);
            peak_input |= (uint32_t)((i ^ (i >> 31)) | (q ^ (q >> 31)));
        }
    }
    return quad_weights_probes(state, probes, peak_input);
}


static uint32_t quad_weights_probes(struct quad_state *state, uint32_t probes[QUAD_POINTS][4],
                                    uint32_t peak_input)
{
    enum { POINTS = QUAD_POINTS };
    // Normalize sparsely sampled input before estimating envelope statistics.
    // Large and small ADC readings use the same fixed-point precision.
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
        if (signal[a] > m2)
            signal[a] = m2;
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
    unsigned level_shift = 2 * (gain_shift - 16u);
    uint32_t level = ((power[level_ref] / POINTS) << 19) >> level_shift;

    int32_t re[4] = {0}, im[4] = {0};
    if (!quad_max_snr(state, re, im)) {
        if (!best) {
            quad_seed(state);
            return level;
        }

        for (unsigned k = 0; k < POINTS; ++k) {
            uint32_t anchor = probes[k][ref];
            for (unsigned a = 0; a < 4; ++a) {
                re[a] += dot(probes[k][a], anchor);
                im[a] += cross(probes[k][a], anchor);
            }
        }

        // Scale correlation by inverse noise and downweight near-zero envelope SNR.
        // Products stay signed-32: correlations are reduced to at most 16384 first.
        re[ref] = (int32_t)(signal[ref] << 14); /* POINTS(32) << 9 */
        im[ref] = 0;
        for (unsigned a = 0; a < 4; ++a) {
            uint32_t reliability = signal[a] * reciprocal[a];
            uint32_t gain = reliability < 8192 ? (reciprocal[a] * reliability) >> 13 : reciprocal[a];
            re[a] = (re[a] >> 11) * (int32_t)gain;
            im[a] = (im[a] >> 11) * (int32_t)gain;
        }
    }
    uint32_t magnitude = 0;
    for (unsigned a = 0; a < 4; ++a)
        magnitude |= abs32(re[a]) | abs32(im[a]);
    unsigned shrink = 21u - (unsigned)__builtin_clz(magnitude | 2048u);
    int32_t align_i = 0;
    int32_t align_q = 0;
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

    // Truncate magnitudes before restoring sign so sum(abs(weights)) <= 8192.
    uint32_t scale = (8192u << 16) / norm;
    for (unsigned a = 0; a < 4; ++a) {
        int32_t real = (int32_t)((abs32(re[a]) * scale) >> 16);
        int32_t imag = (int32_t)((abs32(im[a]) * scale) >> 16);
        state->weights[a] = pack(re[a] < 0 ? -real : real, im[a] < 0 ? -imag : imag);
    }
    return level;
}



void quad8_lanes(const uint32_t weights[4], uint32_t lanes[5])
{
    int32_t si = 0, sq = 0;
    for (unsigned half = 0; half < 2; ++half) {
        uint32_t lo = weights[2 * half], hi = weights[2 * half + 1];
        lanes[2 * half] = (lo & 0xffffu) | (hi << 16);               /* wI(a), wI(a+1) */
        lanes[2 * half + 1] = (lo >> 16) | (hi & 0xffff0000u);       /* wQ(a), wQ(a+1) */
    }
    for (unsigned a = 0; a < 4; ++a) {
        si += (int16_t)weights[a];
        sq += (int16_t)(weights[a] >> 16);
    }
    /* (x + b(1 + j)) w = x w + b((wI - wQ) + j(wI + wQ)); the kernel's output is the sum >> 6,
     * b is in 1/256 LSB: >> 14 with rounding. */
    int32_t re = (quad8_bias_q8 * (si - sq) + 8192) >> 14;
    int32_t im = (quad8_bias_q8 * (si + sq) + 8192) >> 14;
    lanes[4] = (uint32_t)(uint16_t)re | ((uint32_t)(uint16_t)im << 16);
}

uint64_t quad8_iq_ring(struct quad_state *state, const uint32_t *ring, unsigned ring_n,
                       unsigned *position, uint32_t *out, unsigned samples, unsigned stride_words)
{
    unsigned pos = *position;
    uint64_t power = 0;
    uint32_t lanes[5];
    for (unsigned done = 0; done < samples;) {
        unsigned count = samples - done;
        if (count > QUAD_BLOCK)
            count = QUAD_BLOCK;
        if (count > ring_n - pos)
            count = ring_n - pos;
        const uint32_t *rec = ring + pos * stride_words;
        uint32_t level = quad8_weights(state, rec, count, stride_words);
        quad8_lanes(state->weights, lanes);
        if (stride_words == 4)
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
 * in IQ8X4 every byte is a sample. Also reject repeated compact records, a lane that never
 * changes and two chains that are always identical. A 16-byte record (stride 4) is bw=5's
 * 30.72 Msps: two consecutive samples (upstream tinkerglass averages them; the kernel here
 * takes the first), or a duplicate; both pass. rk_analogd streams at bw=4 (stride 2). */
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
     * Every lane must still change (a constant lane is a dead chain or a stale window), and the
     * strongest lane must carry signal (mean |byte| >= 1). */
    uint32_t high = 0;
    for (unsigned b = 0; b < 8; ++b)
        if (magnitude[b] > high) high = magnitude[b];
    quad8_layout_high = high;
    for (unsigned b = 0; b < 8; ++b) {
        quad8_layout_why = 3u + b;
        if (changes[b] < 8)
            return 0;
    }
    quad8_layout_why = 11u;
    if (high < QUAD_LAYOUT_RECORDS)
        return 0;
    for (unsigned a = 0; a < 4; ++a) {
        uint32_t i_mag = magnitude[2 * a], q_mag = magnitude[2 * a + 1];
        uint32_t lo = i_mag < q_mag ? i_mag : q_mag, hi = i_mag < q_mag ? q_mag : i_mag;
        quad8_layout_why = 12u + a;
        if (hi >= 4u * QUAD_LAYOUT_RECORDS && lo * 8u < hi)
            return 0;
    }
    for (unsigned pair = 0; pair < 6; ++pair) {
        quad8_layout_why = 16u + pair;
        if (identical[pair] >= 60)
            return 0;
    }
    quad8_layout_why = 0u;
    return 1;
}

#endif

