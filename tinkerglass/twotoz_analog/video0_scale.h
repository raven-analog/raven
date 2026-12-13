// SPDX-License-Identifier: AGPL-3.0-or-later
#ifndef RK_VIDEO0_SCALE_H
#define RK_VIDEO0_SCALE_H
#include <stdint.h>
#include <string.h>
#ifdef __aarch64__
#include <arm_neon.h>
#endif

/* Catmull-Rom cubic (docs/PICTURE-PLAN.md, "Scaler"): four taps p[-1], p[0], p[1], p[2] at
 * fraction t, in 1/64. The outer two are never positive, so they are kept as magnitudes:
 * out = (w1*p0 + w2*p1 - w0*p[-1] - w3*p2) / 64, saturated to 0..255. */
static inline void v0_cubic(double t, uint8_t w[4])
{
    double t2 = t*t, t3 = t2*t;
    w[0] = (uint8_t)(-(-t3 + 2*t2 - t) * 32 + 0.5);
    w[2] = (uint8_t)((-3*t3 + 4*t2 + t) * 32 + 0.5);
    w[3] = (uint8_t)(-(t3 - t2) * 32 + 0.5);
    w[1] = (uint8_t)(64 + w[0] + w[3] - w[2]);
}

static inline uint8_t v0_cubic_px(int m, int a, int b, int p, const uint8_t w[4], int shift)
{
    int v = (a*w[1] + b*w[2] - m*w[0] - p*w[3] + (1 << (shift-1))) >> shift;
    return (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
}

/* Horizontal taps for 640 -> 1440 or 1920. Each group of 16 output bytes
 * comes from one bounded vector load. Interleaved chroma uses pair indices. */
struct v0_taps {
    uint8_t tap[4][16], weight[4][16];
    unsigned offset;
};

struct v0_filter {
    unsigned width;
    struct v0_taps taps[2][1920 / 16];
};

static inline void v0_filter_init(struct v0_filter *f, unsigned width)
{
    if (f->width == width) return;
    f->width = width;
#ifdef __aarch64__
    if (width == 1920) return;
#endif
    for (unsigned uv = 0; uv <= 1; ++uv) {
        int step = 1 + uv, count = 640 / step, dest = (int)width / step;
        for (int x = 0; x < (int)width; x += 16) {
            struct v0_taps *t = &f->taps[uv][x / 16];
            for (int i = 0; i < 16; ++i) {
                int pos = (2 * ((x + i) / step) + 1) * count - dest;
                if (pos < 0) pos = 0;
                int a = pos / (2 * dest);
                if (!i) {
                    int first = (a > 0 ? a - 1 : 0) * step;
                    t->offset = first < 624 ? first : 624;
                }
                uint8_t w[4];
                v0_cubic((double)(pos % (2 * dest)) / (2 * dest), w);
                for (int k = 0; k < 4; ++k) {
                    int n = a - 1 + k;
                    if (n < 0) n = 0;
                    if (n > count - 1) n = count - 1;
                    t->tap[k][i] = (uint8_t)(n * step + i % step - t->offset);
                    t->weight[k][i] = w[k];
                }
            }
        }
    }
}

#ifdef __aarch64__
/* (w1*b + w2*c - w0*a - w3*d) / 2^shift, saturated: the positive pair cannot pass 16 bits */
#define V0_CUBIC_NEON(a, b, c, d, w0, w1, w2, w3, shift) __extension__ ({                       \
    uint16x8_t plo = vmlal_u8(vmull_u8(vget_low_u8(b), vget_low_u8(w1)), vget_low_u8(c), vget_low_u8(w2)); \
    uint16x8_t phi = vmlal_high_u8(vmull_high_u8(b, w1), c, w2);                                \
    uint16x8_t nlo = vmlal_u8(vmull_u8(vget_low_u8(a), vget_low_u8(w0)), vget_low_u8(d), vget_low_u8(w3)); \
    uint16x8_t nhi = vmlal_high_u8(vmull_high_u8(a, w0), d, w3);                                \
    vqrshrn_high_n_u16(vqrshrn_n_u16(vqsubq_u16(plo, nlo), shift), vqsubq_u16(phi, nhi), shift); })

/* At 3x the centre output is the input itself; the two side samples sit a third of a pixel
 * out: cubic weights 5, 50, 21, 2 (v0_cubic(1/3)), mirrored for the left one. */
static inline void v0_wide(const uint8_t *in, uint8_t *out, unsigned uv)
{
    const uint8x16_t w5 = vdupq_n_u8(5), w50 = vdupq_n_u8(50), w21 = vdupq_n_u8(21), w2 = vdupq_n_u8(2);
    uint8x16_t cur = vld1q_u8(in);
    uint8x16_t prev = uv ? vreinterpretq_u8_u16(vdupq_laneq_u16(vreinterpretq_u16_u8(cur), 0))
                         : vdupq_laneq_u8(cur, 0);
    for (unsigned x = 0; x < 640; x += 16) {
        uint8x16_t next;
        if (x < 624) next = vld1q_u8(in+x+16);
        else next = uv ? vreinterpretq_u8_u16(vdupq_laneq_u16(vreinterpretq_u16_u8(cur), 7))
                       : vdupq_laneq_u8(cur, 15);
        if (uv) {
            uint8x16_t l1 = vextq_u8(prev,cur,14), l2 = vextq_u8(prev,cur,12);
            uint8x16_t r1 = vextq_u8(cur,next,2), r2 = vextq_u8(cur,next,4);
            uint16x8x3_t triplet = {{
                vreinterpretq_u16_u8(V0_CUBIC_NEON(r1, cur, l1, l2, w5, w50, w21, w2, 6)),
                vreinterpretq_u16_u8(cur),
                vreinterpretq_u16_u8(V0_CUBIC_NEON(l1, cur, r1, r2, w5, w50, w21, w2, 6))}};
            vst3q_u16((uint16_t *)(out+3*x), triplet);
        } else {
            uint8x16_t l1 = vextq_u8(prev,cur,15), l2 = vextq_u8(prev,cur,14);
            uint8x16_t r1 = vextq_u8(cur,next,1), r2 = vextq_u8(cur,next,2);
            uint8x16x3_t triplet = {{V0_CUBIC_NEON(r1, cur, l1, l2, w5, w50, w21, w2, 6), cur,
                                    V0_CUBIC_NEON(l1, cur, r1, r2, w5, w50, w21, w2, 6)}};
            vst3q_u8(out+3*x, triplet);
        }
        prev = cur;
        cur = next;
    }
    /* the first output sits left of pixel 0: clamped to it, as the table does */
    out[0] = in[0];
    if (uv) out[1] = in[1];
}
#endif

static inline void v0_horizontal(const struct v0_filter *f, const uint8_t *in,
                                 uint8_t *out, unsigned uv)
{
#ifdef __aarch64__
    if (f->width == 1920) {
        v0_wide(in, out, uv);
        return;
    }
#endif
    for (unsigned x = 0; x < f->width; x += 16) {
        const struct v0_taps *t = &f->taps[uv][x / 16];
        const uint8_t *src = in + t->offset;
#ifdef __aarch64__
        uint8x16_t s = vld1q_u8(src);
        uint8x16_t a = vqtbl1q_u8(s, vld1q_u8(t->tap[0])), b = vqtbl1q_u8(s, vld1q_u8(t->tap[1]));
        uint8x16_t c = vqtbl1q_u8(s, vld1q_u8(t->tap[2])), d = vqtbl1q_u8(s, vld1q_u8(t->tap[3]));
        vst1q_u8(out + x, V0_CUBIC_NEON(a, b, c, d, vld1q_u8(t->weight[0]), vld1q_u8(t->weight[1]),
                                        vld1q_u8(t->weight[2]), vld1q_u8(t->weight[3]), 6));
#else
        for (unsigned i = 0; i < 16; ++i) {
            uint8_t w[4] = {t->weight[0][i], t->weight[1][i], t->weight[2][i], t->weight[3][i]};
            out[x+i] = v0_cubic_px(src[t->tap[0][i]], src[t->tap[1][i]], src[t->tap[2][i]],
                                   src[t->tap[3][i]], w, 6);
        }
#endif
    }
}

/* Vertical Catmull-Rom on quarter phases, in 1/128: rows m (above), a, b, p (below). Phase 0 is
 * row a itself. Writes directly to VIDEO0 unless a menu or OSD needs a cached row for blending. */
static const uint8_t v0_vw[4][4] = {{0, 128, 0, 0}, {9, 111, 29, 3}, {8, 72, 72, 8}, {3, 29, 111, 9}};

static __attribute__((noinline)) void v0_vertical(const uint8_t *m, const uint8_t *a, const uint8_t *b,
                                                  const uint8_t *p, unsigned phase, uint8_t *out, unsigned width)
{
    if (!phase) {
        memcpy(out, a, width);
        return;
    }
    const uint8_t *w = v0_vw[phase];
#ifdef __aarch64__
    const uint8x16_t w0 = vdupq_n_u8(w[0]), w1 = vdupq_n_u8(w[1]), w2 = vdupq_n_u8(w[2]), w3 = vdupq_n_u8(w[3]);
    /* Both active widths are multiples of 96 bytes. */
    for (unsigned x = 0; x < width; x += 16) {
        uint8x16_t r = V0_CUBIC_NEON(vld1q_u8(m+x), vld1q_u8(a+x), vld1q_u8(b+x), vld1q_u8(p+x),
                                     w0, w1, w2, w3, 7);
        vst1q_u8(out+x, r);
    }
#else
    for (unsigned x = 0; x < width; ++x)
        out[x] = v0_cubic_px(m[x], a[x], b[x], p[x], w, 7);
#endif
}

/* docs/PICTURE-PLAN.md: the picture level of the field being scaled (0..256, from the canvas
 * header). Sharpening a noisy field sharpens its noise, so it fades out with the level. */
static unsigned v0_pq_level;

/* Recover contrast on soft transitions before enlargement. Use samples two
 * columns away to match the horizontal CVBS blur. Flat areas, isolated
 * peaks and whole-row offsets get no boost. Keep within the local range.
 * floor: differences up to it are left alone; cap: the most a pixel moves. */
static inline void v0_detail_k(const uint8_t *in, uint8_t *out, unsigned floor_v, unsigned cap_v)
{
    unsigned x = 2;
    out[0] = in[0];
    out[1] = in[1];
#ifdef __aarch64__
    const uint8x16_t floor = vdupq_n_u8((uint8_t)floor_v), cap = vdupq_n_u8((uint8_t)cap_v);
    for (; x + 16 <= 638; x += 16) {
        uint8x16_t a = vld1q_u8(in+x-2), b = vld1q_u8(in+x+2), c = vld1q_u8(in+x);
        uint8x16_t avg = vrhaddq_u8(a,b);
        uint8x16_t d = vminq_u8(cap, vshrq_n_u8(vqsubq_u8(vabdq_u8(c,avg),floor),1));
        uint8x16_t up = vqsubq_u8(vmaxq_u8(a,b),c);
        uint8x16_t down = vqsubq_u8(c,vminq_u8(a,b));
        uint8x16_t plus = vaddq_u8(c,vminq_u8(d,up));
        uint8x16_t minus = vsubq_u8(c,vminq_u8(d,down));
        vst1q_u8(out+x,vbslq_u8(vcgtq_u8(c,avg),plus,minus));
    }
#endif
    for (; x < 638; ++x) {
        int a = in[x-2], b = in[x+2], c = in[x];
        int delta = c - (a+b+1)/2;
        int d = ((delta < 0 ? -delta : delta) - (int)floor_v)/2;
        if (d > (int)cap_v) d = (int)cap_v;
        int room = delta > 0 ? (a > b ? a : b) - c : c - (a < b ? a : b);
        if (d > room) d = room;
        out[x] = d <= 0 ? c : delta > 0 ? c+d : c-d;
    }
    out[638] = in[638];
    out[639] = in[639];
}

static inline void v0_detail(const uint8_t *in, uint8_t *out)
{
    v0_detail_k(in, out, 3, 12);
}

/* Field parity (docs/PICTURE-PLAN.md): where the field being scaled sits, in quarter field lines
 * (+ lower), from the decoder. Interlaced fields are drawn a quarter line down and up, so the
 * two land half a field line apart, as they were filmed. Chroma rows are left in place. */
static int v0_vshift;

static inline void v0_resample(const struct v0_filter *f, const uint8_t *src,
                               unsigned height, unsigned first, unsigned end,
                               unsigned top, unsigned bottom, unsigned uv,
                               uint8_t *dst, unsigned stride,
                               void *ctx, int (*active)(void *, unsigned, unsigned),
                               void (*blend)(void *, unsigned, unsigned, uint8_t *))
{
    uint8_t cache[4][1920] __attribute__((aligned(64)));
    unsigned tag[4] = {~0u, ~0u, ~0u, ~0u};
    /* sharpening: full on a clean field, none from half the picture level up */
    const unsigned pq = v0_pq_level < 128u ? v0_pq_level : 128u;
    const unsigned d_floor = 3u + pq / 32u, d_cap = 12u * (128u - pq) / 128u;
    const int shift = uv ? 0 : v0_vshift < -3 ? -3 : v0_vshift > 3 ? 3 : v0_vshift;
    unsigned panel = 1080 >> uv, pad = (1920 - f->width) / 2;
    uint8_t scratch[1920] __attribute__((aligned(64)));
    int cached_q = -1;
    int next_q = (int)(((2*top+1)*height*2 + panel/2) / panel) - 2 - shift;
    for (unsigned y = top; y < bottom; ++y) {
        /* Centre aligned, clamp to published stripe boundaries. */
        int q = next_q;
        next_q = (int)(((2*y+3)*height*2 + panel/2) / panel) - 2 - shift;
        if (q < (int)first*4) q = first*4;
        if (q > (int)(end-1)*4) q = (end-1)*4;
        uint8_t *target = dst + y*stride;
        const int overlay = active && active(ctx, y, uv);
        if (q == cached_q) {
            if (overlay) {
                blend(ctx, y, uv, scratch);
                cached_q = -1;
            }
            memcpy(target, scratch, 1920);
            continue;
        }
        unsigned a = (unsigned)q / 4, rows[4];
        for (unsigned k = 0; k < 4; ++k) {
            int i = (int)a - 1 + (int)k;
            if (i < (int)first) i = first;
            if (i > (int)end - 1) i = end - 1;
            rows[k] = (unsigned)i;
        }
        for (unsigned k = (q & 3) ? 0 : 1; k < ((q & 3) ? 4u : 2u); ++k) {
            unsigned i = rows[k];
            if (tag[i&3] == i) continue;
            const uint8_t *line = src + (i-first)*640;
            uint8_t detail[640] __attribute__((aligned(64)));
            if (!uv && d_cap) {
                v0_detail_k(line, detail, d_floor, d_cap);
                line = detail;
            }
            v0_horizontal(f, line, cache[i&3], uv);
            tag[i&3] = i;
        }
        /* At 240 -> 1080 some output rows share a cubic phase. Reuse
         * only unblended pixels, never read back the VIDEO0 destination. */
        const int repeat = next_q == q && (q & 3) && !overlay && y + 1 < bottom;
        cached_q = repeat ? q : -1;
        uint8_t *row = overlay || repeat ? scratch : target;
        if (pad) {
            memset(row, uv ? 128 : 16, pad);
            memset(row+1920-pad, uv ? 128 : 16, pad);
        }
        v0_vertical(cache[rows[0]&3], cache[rows[1]&3], cache[rows[2]&3], cache[rows[3]&3],
                    q & 3, row+pad, f->width);
        if (row == scratch) {
            if (overlay) blend(ctx, y, uv, row);
            memcpy(target, row, 1920);
        }
    }
}
#endif
