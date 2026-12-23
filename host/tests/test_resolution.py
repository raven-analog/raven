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
static int cubic(int z, int a, int b, int c, unsigned t)
{
    uint8_t w[4];
    v0_cubic(t / 32., w);
    const int v = v0_cubic_px(z, a, b, c, w, 6), lo = a < b ? a : b, hi = a < b ? b : a;
    return v < lo ? lo : v > hi ? hi : v;
}
static int edge_cost(const uint8_t *a, const uint8_t *b, int x, int d)
{
    int sum = 0;
    for (int k = -1; k <= 1; ++k) sum += step(a[x+d+k], b[x-d+k]) >> 2;
    return sum;
}
static void fine_rows(unsigned panel, unsigned h, int slow)
{
    static uint8_t field[9][1600*288], out[2][1920*1080];
    static uint8_t still[2][288][200];
    static struct v0_bilinear_map map;
    static struct v0_bilinear_rows rows;
    static struct v0_history hist;
    unsigned ways[3] = {0}, seed = 9;
    v0_src_width = width;
    v0_smooth = 1;
    v0_bilinear_map_init(&map, panel);
    assert(map.neon_valid);
    hist.width = 0;
    for (unsigned gen = 1; gen <= 6; ++gen) {
        const int shift = gen & 1 ? -1 : 1, p = shift > 0;
        uint8_t *src = field[gen];
        v0_vshift = shift;
        for (unsigned i = 0; i < width*h; ++i) {
            seed = seed * 1664525u + 1013904223u;
            const unsigned x = i % width, y = i / width, part = x * 4 / width;
            const unsigned slant = part == 1 ? 4*y : part == 2 ? 2000 - 2*y : y;
            src[i] = (uint8_t)(((x + slant + (part == 3 ? 5*gen : 0)) / 23 & 1 ? 200 : 40) +
                               (part ? 0 : 60 * (y + p) % 90) + (seed >> 24) % (x & 32 ? 4 : 16));
        }
        for (unsigned r = 0; r < h; ++r)
            for (unsigned g = 0; g < width/8; ++g) {
                int max = gen > 2 ? 0 : 255;
                for (unsigned x = 8*g; gen > 2 && x < 8*g+8; ++x) {
                    const int d = step(src[r*width+x], field[gen-2][r*width+x]);
                    if (d > max) max = d;
                }
                still[p][r][g] = max <= 10;
            }
        memset(out[0], 0xab, sizeof out[0]);
        for (int cut = 0; cut < 2; ++cut) {     /* whole, then in stripes with only their rows ready */
            uint8_t *dst = out[cut];
            v0_bilinear_rows_reset(&rows);
            rows.history = &hist;
            for (unsigned y = 0, end = 8; y < 1080; end += 8) {
                const unsigned to = cut ? rk_scale_ready_bottom(end, h, 1080, shift) : 1080;
                if (to > y) v0_resample_bilinear_with_cache(panel, src, h, 0, cut && end < h ? end : h, y, to, 0,
                                                dst, 1920, NULL, NULL, NULL, &map, &rows, gen);
                y = to > y ? to : y;
            }
        }
        assert(!memcmp(out[0], out[1], sizeof out[0]));
        if (gen < 3 || (!slow && gen != 5)) continue;
        for (unsigned y = 0; y < 1080; y += slow ? 1 : 7) {
            int q = (int)(((2*y+1)*h*16 + 540) / 1080) - 8*(2+shift);
            q = q < 0 ? 0 : q > (int)(h-1)*32 ? (int)(h-1)*32 : q;
            const unsigned r = q / 32, t = q % 32, near = t < 16 ? t : 32 - t;
            const uint8_t *a = src + r*width, *b = r+1 < h ? a + width : a;
            const uint8_t *z = r ? a - width : a, *c = r+2 < h ? b + width : b;
            const uint8_t *other = field[gen-1] + (r+p)*width;
            uint8_t row[1602];
            for (unsigned x = 0; x < width; ++x) {
                const unsigned g = x / 8;
                if (b != a && still[p][r][g] && still[p][r+1][g] && still[1-p][r+p][g]) {
                    const int u = r+p ? other[(int)x-(int)width] : a[x], v = r+p+1 < h ? other[x+width] : b[x];
                    row[x] = (uint8_t)(t < 16 ? cubic(u, a[x], other[x], b[x], 2*t) : cubic(a[x], other[x], b[x], v, 2*t-32));
                    ++ways[0];
                    continue;
                }
                int mid = -1;
                if (x >= 16 && x < width-16 && step(a[x], b[x]) >= 48) {
                    static const int slant[] = {-1, 1, -2, 2};
                    int best = edge_cost(a, b, (int)x, 0) / 2;
                    for (int k = 0; k < 4; ++k)
                        if (edge_cost(a, b, (int)x, slant[k]) < best) {
                            best = edge_cost(a, b, (int)x, slant[k]);
                            mid = (a[(int)x+slant[k]] + b[(int)x-slant[k]] + 1) / 2;
                        }
                }
                if (mid >= 0 && t) row[x] = (uint8_t)(((t < 16 ? a[x] : b[x])*(16-near) + mid*near + 8) / 16);
                else row[x] = (uint8_t)cubic(z[x], a[x], b[x], c[x], t);
                ++ways[1 + (mid >= 0)];
            }
            const uint8_t *line = out[0] + y*1920 + (1920-panel)/2;
            for (unsigned x = 0; x < panel; ++x) {
                const unsigned xq = (x*width*32 + panel/2) / panel, i = xq / 32, f = xq % 32;
                const unsigned l = row[i < width ? i : width-1], n = row[i+1 < width ? i+1 : width-1];
                assert(line[x] == (l*(32-f) + n*f + 16) / 32);
            }
        }
    }
    assert(ways[0] > 1000 && ways[1] > 1000 && ways[2] > 1000);
    v0_smooth = 0;
    v0_vshift = 0;
}

static void smooth_scaling(void)
{
    static uint8_t src[1600*288], plain[1920*1080], smooth[1920*1080];
    static struct v0_bilinear_map map;
    static struct v0_history hist;
    static uint8_t out[1920];
    uint8_t *dst[] = {out};
    unsigned half = 16;
    v0_smooth = 1;
    v0_src_width = 1440;            /* as wide as the panel: the rows come out unstretched */
    v0_bilinear_map_init(&map, 1440);
    /* A diagonal step moves four pixels from one row to the next.
     * Its halfway edge should move two, without the grey staircase. */
    for (unsigned i = 0; i < 4*1440; ++i) src[i] = i % 1440 < 98 + i/1440*4 ? 0 : 255;
    v0_fine_vertical(&map, src, 0, 4, 1, 240, 0, 1, &half, dst, 1, NULL);
    assert(out[103] == 0 && out[104] == 255);
    /* Four uniform rows, all 32 phases: clamped Catmull-Rom. */
    static const unsigned sample[] = {215, 37, 173, 74};
    for (unsigned i = 0; i < 4; ++i) memset(src + 1440*i, sample[i], 1440);
    for (unsigned t = 0; t < 32; ++t) {
        v0_fine_vertical(&map, src, 0, 4, 1, 240, 0, 1, &t, dst, 1, NULL);
        for (unsigned x = 0; x < 1440; ++x) assert(out[x] == cubic(215, 37, 173, 74, t));
    }
    /* No read through either end of the available rows. */
    v0_fine_vertical(&map, src, 1, 3, 1, 240, 0, 1, &half, dst, 1, NULL);
    assert(out[32] == 105);
    /* Only valid, still, alternating history may supply the missing row. */
    for (unsigned gen = 1; gen <= 5; ++gen) {
        memset(src, gen & 1 ? 30 : 170, 1440*8);
        for (unsigned r = 2; r <= 5; ++r) {
            v0_fine_vertical(&map, src, 0, 240, r, 240, gen & 1 ? -1 : 1, gen, &half, dst, 1, &hist);
            assert(out[32] == ((gen & 1) ^ (gen >= 4) ? 30 : 170));
        }
    }
    v0_fine_vertical(&map, src, 0, 240, 4, 240, -1, 9, &half, dst, 1, &hist);
    assert(out[32] == 30);          /* a gap */
    v0_fine_vertical(&map, src, 0, 240, 4, 240, -1, 11, &half, dst, 1, &hist);
    assert(out[32] == 30);          /* these rows are still, but the other field's are too old */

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
