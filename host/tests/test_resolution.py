# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the real FM_S8 decoder and VIDEO0 maps at each experimental width."""
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
from raven_analog import neon_regress as nr


def test_field_widths(tmp_path, monkeypatch):
    src = tmp_path / "resolution.c"
    exe = tmp_path / ("resolution.exe" if sys.platform == "win32" else "resolution")
    src.write_text(r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "rk_cvbs_stream.h"
#include "rk_canvas.h"
#include "video0_scale.h"

static fm_cvbs_demod_t d;
static unsigned width, height, lines, chroma;
static uint8_t input[4000000], y[RK_FIELD_MAX_WIDTH+2], uv[RK_FIELD_MAX_WIDTH+2];

static int target(const struct rk_cvbs_line *l, uint8_t **py, uint8_t **puv)
{
    assert(l->out_h == height && l->row < height);
    memset(y, 0, sizeof y);
    memset(uv, 0, sizeof uv);
    *py = y + 1;
    *puv = uv + 1;
    return 1;
}

static void sink(const struct rk_cvbs_line *l)
{
    assert(!y[0] && !uv[0] && !y[width+1] && !uv[width+1]);
    assert(y[1] && y[width]);
    if (uv[width]) ++chroma;
    ++lines;
}

static void scale(unsigned panel)
{
    struct v0_filter f = {0};
    struct v0_bilinear_map map = {0};
    static struct rk_nv12_pixels src;
    static uint8_t a[1920*1080], b[1920*1080];
    v0_src_width = width;
    v0_filter_init(&f, panel);
    v0_bilinear_map_init(&map, panel);
    assert(map.neon_valid);
    /* one table register wherever the panel is 1920 wide */
    assert(panel != 1920 || (map.window[0] == 16 && map.window[1] == 16));
    for (unsigned plane = 0; plane <= 1; ++plane) {
        for (unsigned g = 0; g < panel/16; ++g) {
#ifdef __aarch64__
            if (panel == 1920 && width == 640) break; /* dedicated 3x kernel */
#endif
            const struct v0_taps *t = &f.taps[plane][g];
            assert(t->offset + f.window[plane] <= width);
            for (int k = 0; k < 4; ++k)
                for (int i = 0; i < 16; ++i) assert(t->tap[k][i] < f.window[plane]);
        }
        unsigned h = height >> plane, end = 1080 >> plane;
        uint8_t *p = plane ? src.uv : src.y;
        for (unsigned i = 0; i < width*h; ++i) p[i] = (uint8_t)(i*11 + i/width);
        /* Opposite fields repeat different phases. Poison the destination
         * each time so a missing store cannot pass on stale pixels. */
        for (int shift = -1; shift <= 1; ++shift) {
            v0_vshift = shift;
            memset(a, 0x55, end*1920);
            memset(b, 0xaa, end*1920);
            v0_resample_bilinear_cached(panel,p,h,0,h,0,end,plane,a,1920,NULL,NULL,NULL,&map);
            v0_resample_bilinear_cached(panel,p,h,0,h,0,end,plane,b,1920,NULL,NULL,NULL,NULL);
            assert(!memcmp(a,b,end*1920));
        }
        v0_vshift = 0;
        v0_resample(&f,p,h,0,h,0,end,plane,a,1920,NULL,NULL,NULL);
    }
}

/* Smooth Scaling against its definition, pixel by pixel. */
static int step(int a, int b) { return a < b ? b - a : a - b; }
static int clip(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }
static void weights(int soft, int t, int w[4])       /* Mitchell-Netravali, 2C + B = 1, /64 */
{
    const double B = soft / 4., C = (1 - B) / 2;
    double k[4];
    for (int i = 0; i < 4; ++i) {
        const double d = t / 32. + 1 - i, x = d < 0 ? -d : d;
        k[i] = x < 1 ? ((12-9*B-6*C)*x*x*x + (-18+12*B+6*C)*x*x + 6-2*B) / 6
             : x < 2 ? ((-B-6*C)*x*x*x + (6*B+30*C)*x*x + (-12*B-48*C)*x + 8*B+24*C) / 6 : 0;
    }
    const int sign = k[0] + k[3] > 0 ? 1 : -1;
    for (int i = 0; i < 4; i += 3) w[i] = k[i]*sign > 0 ? sign * (int)(k[i]*sign*64 + .5) : 0;
    w[2] = (int)(k[2]*64 + .5);
    w[1] = 64 - w[0] - w[2] - w[3];
}
static int cubic(int soft, int z, int a, int b, int c, int t)
{
    static int known[5][32], tables[5][32][4];
    int *w = tables[soft][t];
    if (!known[soft][t]) { weights(soft, t, w); known[soft][t] = 1; }
    const int v = (z*w[0] + a*w[1] + b*w[2] + c*w[3] + 32) >> 6;
    return w[0] + w[3] > 0 ? v : clip(v, a < b ? a : b, a < b ? b : a);
}
/* pixel x of a row at 1/scale of the width, the outer ones repeated */
static int across;                                  /* the source's width, at most the panel's */
struct pixels { uint8_t at[5][1600 + 128]; };
static void shrink(struct pixels *p, const uint8_t *row)
{
    for (int scale = 1; scale <= 4; scale *= 2)
        for (int i = 0, n = across/scale; i < n + 128; ++i) {
            const int x = clip(i - 64, 0, n-1);
            p->at[scale][i] = scale == 1 ? row[x]
                            : (uint8_t)((p->at[scale/2][64+2*x] + p->at[scale/2][64+2*x+1] + 1) / 2);
        }
}
static inline int shrunk(const struct pixels *p, int x, int scale) { return p->at[scale][64+x]; }
/* the best of eight directions for one block of four of those pixels: returns its level */
static int direction(const struct pixels *a, const struct pixels *b, int block, int scale, int around, int least, int *slant)
{
    static const int near[] = {1, 2, 3, 4}, far[] = {3, 4, 6, 8};
    static const int limit[] = {12, 10, 9, 7};
    int straight = 0, best = 1 << 30, level = 0;
    for (int k = -1; k < 8; ++k) {
        const int d = k < 0 ? 0 : (k & 1 ? 1 : -1) * (scale == 2 ? near : far)[k/2];
        int sum = 0;
        for (int x = 4*(block-around); x < 4*(block+around+1); ++x) sum += step(shrunk(a, x+d, scale), shrunk(b, x-d, scale));
        if (k < 0) straight = sum;
        else if (sum < best) { best = sum; *slant = d*scale/2; }
    }
    if (straight < least*4*(2*around+1)) return 0;
    if (scale == 4) { best = (best + best*3/16) / 2; straight /= 2; }
    for (int i = 0; i < 4; ++i) level += 16*best < limit[i]*straight;
    return level;
}
/* the pixel at t/32 on the line through x whose edge moves 4*slant pixels per row */
static int along(const struct pixels *a, const struct pixels *b, int x, int slant, int t, int leave)
{
    const int at = slant*t + 4096, i = at/8 - 512, f = at%8, w1 = ((32-t)*f + 1)/2, w3 = (t*f + 1)/2;
    const int v = (shrunk(a, x+i, 1)*(4*(32-t)-w1) + shrunk(a, x+i+1, 1)*w1 +
                   shrunk(b, x+i-4*slant, 1)*(4*t-w3) + shrunk(b, x+i-4*slant+1, 1)*w3 + 64) >> 7;
    const int p = shrunk(a, x, 1), q = shrunk(b, x, 1), lo = (p < q ? p : q) - leave, hi = (p < q ? q : p) + leave;
    return clip(v, lo < 0 ? 0 : lo, hi > 255 ? 255 : hi);
}
static void stretched(const uint8_t *row, int n, int panel, uint8_t *line)
{
    for (int x = 0; x < panel; ++x) {
        const int xq = (x*n*32 + panel/2) / panel, i = xq / 32, f = xq % 32;
        line[x] = (uint8_t)((row[i < n ? i : n-1]*(32-f) + row[i+1 < n ? i+1 : n-1]*f + 16) / 32);
    }
}
static int layer(void *ctx, unsigned y, unsigned uv) { (void)ctx; assert(!uv); return y % 11 == 3 || (y > 500 && y < 520); }
static void invert(void *ctx, unsigned y, unsigned uv, uint8_t *row)
{
    (void)ctx; (void)y; (void)uv;
    for (int x = 0; x < 1920; ++x) row[x] ^= 255;
}

static uint8_t field[8][1600*288];              /* as wide as `across` */
static uint8_t still[2][288][202];
static unsigned ways[6];
static struct { int h, p, shift, gen, soft, least, leave, r, group[202], level[202], slant[202]; struct pixels up, down; } now;

static int panel_at(int y) { return clip((2*y+1)*now.h*16/1080 + ((2*y+1)*now.h*16%1080 >= 540) - 8*(2+now.shift), 0, (now.h-1)*32); }
/* Panel row y, before the stretch, from its definition; whether any of it is still. */
static int source_row(int y, uint8_t *row)
{
    const int q = panel_at(y), r = q / 32, t = q % 32, p = now.p, soft = now.soft, blocks = across/8;
    const uint8_t *a = field[now.gen] + r*across, *b = r+1 < now.h ? a + across : a;
    const uint8_t *z = r ? a - across : a, *c = r+2 < now.h ? b + across : b;
    const uint8_t *other = field[now.gen-1] + (r+p)*across;
    int any = 0, *level = now.level, *slant = now.slant, *group = now.group;
    if (now.r != r) {
        now.r = r;
        shrink(&now.up, a);
        shrink(&now.down, b);
        for (int g = 0; g < blocks; ++g)
            group[g] = b != a && still[p][r][g+1] && still[p][r+1][g+1] && still[1-p][r+p][g+1];
        for (int g = 0; g < blocks; ++g) {
            int s2 = 0, l2;
            level[g] = direction(&now.up, &now.down, g, 2, 1, now.least, &slant[g]);
            l2 = direction(&now.up, &now.down, g/2, 4, 2, now.least, &s2);
            if (l2 > level[g] || (l2 == level[g] && (slant[g] == 4 || slant[g] == -4))) { level[g] = l2; slant[g] = s2; ++ways[3]; }
            if (b == a || (group[g] && group[g ? g-1 : 0] && group[g+1 < blocks ? g+1 : g])) level[g] = 0;
        }
    }
    for (int x = 0; x < across; ++x) {
        int v;
        if (group[x/8]) {
            const int u = r+p ? other[x-across] : a[x], w = r+p+1 < now.h ? other[x+across] : b[x];
            v = t < 16 ? cubic(soft, u, a[x], other[x], b[x], 2*t) : cubic(soft, a[x], other[x], b[x], w, 2*t-32);
            ++ways[0];
            any = 1;
        } else {
            v = cubic(soft, z[x], a[x], b[x], c[x], t);
            ++ways[1];
        }
        if (t || soft) {        /* between the middles of two blocks: from the one to the other */
            const int g = (x+4)/8 - 1, f = 2*((x+4)%8) + 1;
            const int g0 = g < 0 ? 0 : g, g1 = g+1 < blocks ? g+1 : g;
            const int u0 = level[g0]*(16-f), u1 = level[g1]*f;
            v = (v*(64-u0-u1) + along(&now.up, &now.down, x, slant[g0], t, now.leave)*u0 +
                 along(&now.up, &now.down, x, slant[g1], t, now.leave)*u1 + 32) >> 6;
            ways[2] += u0 || u1;
            ways[4] += u0 && u1 && slant[g0] != slant[g1];
        }
        row[x] = (uint8_t)v;
    }
    return any;
}

static void fine_rows(unsigned panel, unsigned h, int slow)
{
    static uint8_t src[8][1600*288], out[3][1920*1080];
    static struct v0_bilinear_map map;
    static struct v0_bilinear_rows rows;
    static struct v0_history hist;
    unsigned seed = 9;
    across = (int)(width < panel ? width : panel);
    memset(ways, 0, sizeof ways);
    v0_src_width = width;
    v0_smooth = 1;
    v0_bilinear_map_init(&map, panel);
    assert(map.neon_valid);
    hist.width = 0;
    for (unsigned gen = 1; gen <= 7; ++gen) {
        static const int levels[] = {0, 0, 0, 0, 90, 0, 230, 140}, softs[] = {0, 0, 0, 0, 2, 0, 4, 3};
        const int shift = gen & 1 ? -1 : 1, p = shift > 0, noise = levels[gen];
        v0_vshift = shift;
        v0_pq_level = noise;
        for (unsigned i = 0; i < width*h; ++i) {
            seed = seed * 1664525u + 1013904223u;
            const unsigned x = i % width, y = i / width, part = x * 4 / width;
            /* each part a slant of its own, the third of them flat, and changing down the picture */
            const unsigned slant = part == 1 ? (4 + y/40)*y : part == 2 ? 20000 - (9 + y/16)*y : y;
            src[gen][i] = (uint8_t)(((x + slant + (part == 3 ? 5*gen : 0)) / (part == 2 ? 90 : 23) & 1 ? 180 : 40) +
                               (part ? 0 : 60 * (y + p) % 90) + (seed >> 24) % (x & 32 ? 4 : 16) +
                               (gen == 7 ? 20 : 0));        /* nothing still in the last one */
        }
        for (unsigned r = 0; r < h; ++r) {
            uint8_t *s = still[p][r] + 1, *f = field[gen] + (int)r*across;
            stretched(src[gen] + r*width, (int)width, across, f);
            for (int g = 0; g < across/8; ++g) {
                int sum = gen > 2 ? 0 : 2040;
                for (int x = 8*g; gen > 2 && x < 8*g+8; ++x) {
                    const int d = step(f[x], field[gen-2][(int)r*across+x]);
                    sum += d;
                }
                s[g] = sum <= 64 + (noise < 256 ? noise : 256) / 8;
            }
        }
        memset(out[0], 0xab, sizeof out[0]);
        /* whole, then in stripes with only their rows ready, then with a layer over some rows */
        for (int cut = 0; cut < 3; ++cut) {
            uint8_t *dst = out[cut];
            v0_bilinear_rows_reset(&rows);
            rows.history = &hist;
            for (unsigned y = 0, end = 8; y < 1080; end += 8) {
                const unsigned to = cut == 1 ? rk_scale_ready_bottom(end, h, 1080, shift) :
                                    cut == 2 && end*13 < 1080 ? end*13 : 1080;
                if (to > y) v0_resample_bilinear_with_cache(panel, src[gen], h, 0, cut == 1 && end < h ? end : h, y, to, 0,
                                                dst, 1920, NULL, cut == 2 ? layer : NULL, invert, &map, &rows, gen);
                v0_pq_level = 77;               /* one field, one level */
                y = to > y ? to : y;
            }
            v0_pq_level = noise;
        }
        assert(!memcmp(out[0], out[1], sizeof out[0]));
        for (unsigned y = 0; y < 1080; ++y) {
            if (layer(NULL, y, 0)) invert(NULL, y, 0, out[2] + y*1920);
            assert(!memcmp(out[0] + y*1920, out[2] + y*1920, 1920));
        }
        if (gen < 3 || (!slow && gen < 5)) continue;
        now.h = (int)h; now.p = p; now.shift = shift; now.gen = (int)gen; now.soft = softs[gen]; now.r = -1;
        now.leave = 2 + noise/12;
        now.least = 8 + (noise > 192 ? (noise-192)/2 : 0);
        for (int y = 0; y < 1080; y += slow ? 1 : 7) {
            uint8_t row[1602], line[2][1920];
            const int r = panel_at(y) / 32;
            int nth = 0;
            while (nth < y && panel_at(y-1-nth) / 32 == r) ++nth;
            int still_here = source_row(y, row);
            stretched(row, across, (int)panel, line[0]);
            /* in noise, every second panel row between two source rows: the mean of its neighbours */
            if (now.soft >= 3 && !still_here && nth % 2 && y+1 < 1080 && panel_at(y+1) / 32 == r) {
                source_row(y-1, row);
                stretched(row, across, (int)panel, line[0]);
                source_row(y+1, row);
                stretched(row, across, (int)panel, line[1]);
                for (unsigned x = 0; x < panel; ++x) line[0][x] = (uint8_t)((line[0][x] + line[1][x] + 1) / 2);
                ways[5] += 100;
            }
            assert(!memcmp(line[0], out[0] + y*1920 + (1920-panel)/2, panel));
        }
    }
    for (int i = 0; i < 6; ++i) assert(ways[i] > 500);
    v0_smooth = 0;
    v0_vshift = 0;
    v0_pq_level = 0;
}

static void smooth_scaling(void)
{
    static uint8_t src[1600*288], plain[1920*1080], smooth[1920*1080];
    static struct v0_bilinear_map map;
    static struct v0_bilinear_rows rows;
    static struct v0_history hist;
    static uint8_t out[1920];
    uint8_t *dst[] = {out};
    unsigned half = 16;
#define FINE(first, end, r, shift, gen, t) do { v0_bilinear_rows_reset(&rows); rows.level = noise; rows.history = history; \
        v0_fine_vertical(&map, src, first, end, r, 240, shift, gen, t, dst, 1, 0, 1440, &rows); } while (0)
    struct v0_history *history = NULL;
    unsigned noise = 0;
    v0_smooth = 1;
    v0_src_width = 1440;            /* as wide as the panel: the rows come out unstretched */
    v0_bilinear_map_init(&map, 1440);
    /* A diagonal step moves some pixels from one row to the next. At each phase between them its
     * edge should have moved that part of the way, without the grey staircase. */
    static const int moves[] = {4, 8, 16, 32, 64};
    for (unsigned k = 0; k < 10; ++k) {
        const int move = k & 1 ? -moves[k/2] : moves[k/2];
        for (int i = 0; i < 4*1440; ++i) src[i] = i % 1440 < 700 + i/1440*move ? 0 : 255;
        for (unsigned t = 8; t <= 24; t += 8) {
            const int edge = 700 + move + move*(int)t/32;
            FINE(0, 4, 1, 0, 1, &t);
            for (int x = 0; x < 1440; ++x) if (x < edge-1 || x > edge) assert(out[x] == (x < edge ? 0 : 255));
        }
    }
    /* Four uniform rows, all 32 phases, each softness: the cubic. */
    static const unsigned sample[] = {215, 37, 173, 74}, levels[] = {0, 24, 64, 110, 150, 256};
    for (unsigned i = 0; i < 4; ++i) memset(src + 1440*i, sample[i], 1440);
    for (unsigned k = 0; k < 6; ++k)
        for (unsigned t = 0; t < 32; ++t) {
            noise = levels[k];
            FINE(0, 4, 1, 0, 1, &t);
            for (unsigned x = 0; x < 1440; ++x) assert(out[x] == cubic(k < 4 ? (int)k : 4, 215, 37, 173, 74, (int)t));
        }
    noise = 0;
    /* No read through either end of the available rows. */
    FINE(1, 3, 1, 0, 1, &half);
    assert(out[32] == 105);
    /* Only valid, still, alternating history may supply the missing row. */
    history = &hist;
    for (unsigned gen = 1; gen <= 5; ++gen) {
        memset(src, gen & 1 ? 30 : 170, 1440*8);
        for (unsigned r = 2; r <= 5; ++r) {
            FINE(0, 240, r, gen & 1 ? -1 : 1, gen, &half);
            assert(out[32] == ((gen & 1) ^ (gen >= 4) ? 30 : 170));
        }
    }
    FINE(0, 240, 4, -1, 9, &half);
    assert(out[32] == 30);          /* a gap */
    FINE(0, 240, 4, -1, 11, &half);
    assert(out[32] == 30);          /* these rows are still, but the other field's are too old */
#undef FINE

    v0_src_width = 800;
    for (unsigned i = 0; i < sizeof src; ++i) src[i] = (uint8_t)(i*19 + i/800);
    for (unsigned w = 1440; w <= 1920; w += 480)
        for (unsigned uv = 0; uv < 2; ++uv) {       /* the colour does not change */
            unsigned n = 240 >> uv, end = 1080 >> uv;
            v0_smooth = 0;
            v0_bilinear_map_init(&map, w);
            v0_resample_bilinear_cached(w,src,n,0,n,0,end,uv,plain,1920,NULL,NULL,NULL,&map);
            v0_smooth = 1;
            v0_bilinear_map_init(&map, w);
            v0_resample_bilinear_cached(w,src,n,0,n,0,end,uv,smooth,1920,NULL,NULL,NULL,&map);
            assert((memcmp(plain,smooth,1920*end) == 0) == uv);
        }
    v0_smooth = 0;
}

static void adaptive(void)
{
    static struct v0_history hist;
    uint16_t a[32], b[32];
    uint8_t values[4][32], *out[] = {values[0], values[1], values[2], values[3]};
    unsigned phase[] = {0, 1, 2, 3};
    /* Alternating static detail. Opposite fields are offset by half
     * a line. Require both parities before the missing row is used. */
    for (unsigned gen = 1; gen <= 6; ++gen) {
        int upper = gen & 1;
        for (unsigned x = 0; x < 32; ++x) {
            a[x] = 4 * (upper ? 20 : 100);
            b[x] = 4 * (upper ? 80 : 160);
            if (gen == 5 && x == 0) a[x] = 4*60;
        }
        v0_adaptive_vertical(&hist, gen, upper ? -1 : 1, upper ? 1 : 0,
                             a, b, 32, phase, out, 4);
        if (gen <= 3) assert(values[2][0] == (upper ? 50 : 130));
        if (gen == 4) assert(values[2][0] == 20 && values[1][0] == 60 && values[3][0] == 90);
        if (gen == 5) assert(values[2][0] == 70 && values[2][16] == 160);
        if (gen == 6) assert(values[2][0] == 130 && values[2][16] == 20);
    }
    v0_adaptive_vertical(&hist, 10, 1, 0, a, b, 32, phase, out, 4);
    assert(values[2][16] == 130); /* gap invalidates history */
}

/* The one-pass adaptive rows against their definition: a row on the outer quarter interpolates
 * towards the midpoint, which is the preceding field's row where all three rows stood still. */
static void adaptive_reference(void)
{
    static struct v0_history hist;
    static uint16_t a[1920], b[1920];
    static uint8_t got[V0_BILINEAR_GROUP][1920 + 64] __attribute__((aligned(64)));
    static const unsigned phases[][5] = {{0,1,2,3,3}, {0,0,1,2,3}, {0,1,2,3}, {1,2,3}, {2}, {0,1,1,2,3}, {0,1,2,2,3}};
    static const unsigned counts[] = {5, 5, 4, 3, 1, 5, 5};
    uint32_t seed = 3;
    unsigned moving = 0, still = 0;
    memset(&hist, 0, sizeof hist);
    for (unsigned gen = 1; gen < 260; ++gen) {
        const unsigned w = gen & 2 ? 1440 : 1920, pad = w == 1440 ? 48 : 0, upper = gen & 1;
        const unsigned k = gen % 7;
        uint8_t *out[V0_BILINEAR_GROUP];
        for (unsigned i = 0; i < counts[k]; ++i) out[i] = got[i] + pad;
        for (unsigned x = 0; x < 1920; ++x) {
            seed = seed * 1664525u + 1013904223u;
            /* steps around the limit of 10 in some groups, larger ones in others */
            unsigned noise = (seed >> 24) % (x / 16 % 5 == gen % 5 ? 200u : 43u);
            a[x] = (uint16_t)(300 + (x * 7) % 400 + noise);
            b[x] = (uint16_t)(200 + (x * 5) % 500 + noise);
        }
        v0_adaptive_vertical(&hist, gen, upper ? -1 : 1, upper ? 1 : 0, a, b, w, phases[k], out, counts[k]);
        const struct v0_history_line *cur = hist.line[!upper] + upper;
        const struct v0_history_line *prev = hist.line[upper] + 1;
        const int use = prev->valid && gen - prev->field == 1;
        for (unsigned x = 0; x < w; ++x) {
            const int s = use && cur[0].still[x/16] && cur[1].still[x/16] && prev->still[x/16];
            const unsigned mid = s ? prev->y[x] * 4u : (a[x] + b[x]) >> 1;
            if (s) ++still; else ++moving;
            for (unsigned i = 0; i < counts[k]; ++i) {
                const unsigned p = phases[k][i], lo = p < 2 ? a[x] : mid, hi = p < 2 ? mid : b[x], f = (p & 1) * 2;
                assert(out[i][x] == (uint8_t)((lo * (4 - f) + hi * f + 8) >> 4));
            }
        }
    }
    assert(still > 10000 && moving > 10000);
}

/* A camera that stands still, interlaced: the two fields are drawn in the same place, sharp edges in
 * noise and soft colour too. (They hopped by 1.5 and 2.3 panel rows.) */
static void field_hop(void)
{
    static uint8_t src[1600*288], uvs[1600*144], out[2][1920*1080], outc[2][1920*540];
    static struct v0_bilinear_map map;
    static struct v0_bilinear_rows rows, crows;
    static struct v0_history hist;
    unsigned seed = 5;
    v0_src_width = 960;
    v0_smooth = 1;
    v0_bilinear_map_init(&map, 1440);
    v0_pq_level = 256;
    for (unsigned gen = 1; gen <= 8; ++gen) {
        const int shift = gen & 1 ? -1 : 1, lower = shift > 0;
        for (int i = 0; i < 960*240; ++i) {
            seed = seed * 1664525u + 1013904223u;
            const int row = 2*(i/960) + lower;                      /* of the frame's 480 */
            src[i] = (uint8_t)((row/61 & 1 ? 170 : 60) + (int)((seed >> 24) % 21) - 10);
        }
        for (int i = 0; i < 960*120; ++i) uvs[i] = (uint8_t)(20 + (4*(i/960) + 1 + lower)*200/480);
        v0_vshift = shift;
        v0_bilinear_rows_reset(&rows);
        rows.history = &hist;
        v0_bilinear_rows_reset(&crows);
        v0_resample_bilinear_with_cache(1440, src, 240, 0, 240, 0, 1080, 0, out[lower], 1920, NULL, NULL, NULL, &map, &rows, gen);
        v0_resample_bilinear_with_cache(1440, uvs, 120, 0, 120, 0, 540, 1, outc[lower], 1920, NULL, NULL, NULL, &map, &crows, gen);
    }
    double hop = 0, colour = 0;             /* panel rows the edges and the ramp move between fields */
    for (unsigned y = 50; y < 490; ++y)
        for (unsigned x = 240; x < 1680; ++x) colour += outc[1][y*1920+x] - outc[0][y*1920+x];
    for (int e = 1; e <= 6; ++e) {
        const unsigned mid = (unsigned)e*61*1080/480;
        double d = 0;
        for (unsigned y = mid-20; y < mid+20; ++y)
            for (unsigned x = 240; x < 1680; ++x) d += out[1][y*1920+x] - out[0][y*1920+x];
        d /= 1440*110.;
        hop += d < 0 ? -d : d;
    }
    hop /= 6;
    colour /= 1440*440 * (200/1080.);
    printf("hop: luma %.2f, colour %.2f panel rows\n", hop, colour);
    assert(hop < 0.4 && colour < 0.7 && colour > -0.7);
    v0_smooth = 0;
    v0_vshift = 0;
    v0_pq_level = 0;
}

/* However the stream is cut into blocks, the fields are the same (Full: groups of 8). */
static uint64_t decode_hash;
static void hash_sink(const struct rk_cvbs_line *l)
{
    (void)l;
    assert(!y[0] && !uv[0] && !y[width+1] && !uv[width+1]);
    for (unsigned x = 1; x <= width; ++x) decode_hash = (decode_hash ^ y[x]) * 1099511628211ull ^ uv[x];
}
static uint64_t decode(unsigned n, unsigned rate, int pal, unsigned seed)
{
    decode_hash = 1469598103934665603ull;
    fm_cvbs_init(&d, rate, 1);
    d.force_std = d.detected_std = pal ? CVBS_STD_PAL : CVBS_STD_NTSC;
    if (pal) d.nom_line_samples = rate / 15625.0f;
    rk_cvbs_set_line_sink(hash_sink);
    for (unsigned i = 0, k; i < n; i += k) {
        seed = seed * 1664525u + 1013904223u;
        k = seed & 1 ? 4064 : 401 + (seed >> 8) % 3000;
        if (k > n - i) k = n - i;
        rk_cvbs_feed(&d, input + i, k, !i, 0);
    }
    rk_cvbs_feed_flush(&d);
    return decode_hash;
}

int main(int argc, char **argv)
{
    adaptive();
    adaptive_reference();
    assert(argc == 5);
    width = atoi(argv[1]);
    int pal = atoi(argv[2]);
    height = pal ? 288 : 240;
    FILE *file = fopen(argv[3], "rb");
    assert(file);
    unsigned n = fread(input, 1, sizeof input, file);
    assert(n && n < sizeof input);
    fclose(file);
    unsigned rate = atoi(argv[4]);
    fm_cvbs_init(&d, rate, 1);
    d.force_std = d.detected_std = pal ? CVBS_STD_PAL : CVBS_STD_NTSC;
    if (pal) d.nom_line_samples = rate / 15625.0f;
    assert(rk_cvbs_set_width(800) == 640); /* packed fb */
    rk_cvbs_set_nv12_target(target);
    assert(rk_cvbs_set_width(799) == 640);
    assert(rk_cvbs_set_width(width) == width);
    int detail = width == 960 && rate == 15360000;
    if (width == 960) assert(rk_cvbs_set_detail960(detail) == (detail ? 480 : 960));
    rk_cvbs_set_line_sink(sink);
    for (unsigned i = 0; i < n; i += 4064)
        rk_cvbs_feed(&d, input+i, n-i > 4064 ? 4064 : n-i, !i, 0);
    rk_cvbs_feed_flush(&d);
    assert(lines > height*2 && chroma > height);
    if (rate != 15360000 && (width == 640 || width == 1152))
        assert(decode(n, rate, pal, 1) == decode(n, rate, pal, 77));
    if (detail) {
        const uint64_t filtered = decode(n, rate, pal, 1);
        assert(filtered == decode(n, rate, pal, 77));
        assert(rk_cvbs_set_detail960(0) == 960);
        assert(filtered != decode(n, rate, pal, 1));
        assert(rk_cvbs_set_detail960(1) == 480);
        assert(filtered == decode(n, rate, pal, 1));
    }
    if (width >= 1280) {                        /* the high-res saver's colour columns */
        const uint64_t pairs = decode(n, rate, pal, 1);
        rk_cvbs_set_chroma_quarter(1);
        const uint64_t quarter = decode(n, rate, pal, 1);
        assert(quarter != pairs && quarter == decode(n, rate, pal, 77));
        rk_cvbs_set_chroma_quarter(0);
        assert(decode(n, rate, pal, 1) == pairs);
    }
    scale(1440);
    scale(1920);
    if (width == 640 || rate == (width > 1024 ? 30720000u : 15360000u)) {
        fine_rows(1440, height, detail);
        fine_rows(1920, height, detail);
    }
    if (width == 800 && !pal && rate == 15360000) smooth_scaling();
    if (width == 960 && !pal && rate == 15360000) field_hop();
    return 0;
}
""")
    cc = [sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG",
          "-Idevice", "-Is2", "-Ithird_party/opendji/sdr",
          "-Itinkerglass/twotoz_analog", str(src), "device/rk_cvbs_demod.c"]
    subprocess.run([*cc, "-o", str(exe)], cwd=ROOT, check=True)
    runners = [[str(exe)]]
    if qemu := shutil.which("qemu-aarch64"):
        arm = tmp_path / "resolution-arm"
        subprocess.run([*cc, "-target", "aarch64-linux-musl", "-static", "-o", str(arm)],
                       cwd=ROOT, check=True)
        runners.append([qemu, str(arm)])
    for rate, widths in [(15360000, (640, 704, 720, 768, 800, 960, 1600)),
                         (20480000, (640, 800, 960, 1024)),
                         (30720000, (640, 800, 1152, 1280, 1440, 1600))]:
        monkeypatch.setattr(nr, "FS", rate)
        monkeypatch.setattr(nr, "DEV_CODES", 3.6e6 * 2.0 / rate * 127.0)
        for pal in (False, True):
            sample = tmp_path / "test.fm8"
            nr.to_fm_s8(nr.composite(pal, 5)).tofile(sample)
            for width in widths:
                for runner in runners:
                    subprocess.run([*runner, str(width), str(int(pal)), str(sample), str(rate)], check=True)
