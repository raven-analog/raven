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

static void smooth_scaling(void)
{
    static uint8_t src[1600*288], plain[1920*1080], smooth[1920*1080];
    static struct v0_bilinear_map map;
    static struct v0_bilinear_rows rows;
    static struct v0_history hist;
    /* A diagonal step moves four panel pixels from one row to the next.
     * Its halfway edge should move two, without the grey staircase. */
    uint16_t a[64], b[64];
    uint8_t out[64], *dst[] = {out};
    unsigned phase[] = {16};
    for (unsigned i = 0; i < 64; ++i) {
        a[i] = i < 30 ? 0 : 1020;
        b[i] = i < 34 ? 0 : 1020;
    }
    v0_smooth_vertical(a, b, 64, phase, dst, 1, NULL);
    assert(out[31] == 0 && out[32] == 255);
    /* Interlaced still detail, then a gap in history. */
    v0_smooth = 1;
    for (unsigned gen = 1; gen <= 5; ++gen) {
        unsigned odd = gen & 1;
        for (unsigned i = 0; i < 64; ++i)
            a[i] = b[i] = odd ? 80 : 800;
        v0_adaptive_vertical(&hist, gen, odd ? -1 : 1, odd, a, b, 64, phase, dst, 1);
        assert(out[32] == (gen < 4 ? (odd ? 20 : 200) : (odd ? 200 : 20)));
    }
    v0_adaptive_vertical(&hist, 9, -1, 1, a, b, 64, phase, dst, 1);
    assert(out[32] == 20);

    v0_src_width = 800;
    for (unsigned i = 0; i < sizeof src; ++i) src[i] = (uint8_t)(i*19 + i/800);
    for (unsigned w = 1440; w <= 1920; w += 480)
        for (unsigned h = 240; h <= 288; h += 48)
            for (unsigned uv = 0; uv < 2; ++uv) {
                unsigned n = h >> uv, end = 1080 >> uv;
                v0_vshift = h == 240 ? -1 : 1;
                v0_smooth = 0;
                v0_bilinear_map_init(&map, w);
                v0_resample_bilinear_cached(w,src,n,0,n,0,end,uv,plain,1920,NULL,NULL,NULL,&map);
                v0_resample_bilinear_cached(w,src,n,0,n,0,end,uv,smooth,1920,NULL,NULL,NULL,NULL);
                assert(!memcmp(plain,smooth,1920*end));
                v0_smooth = 1;
                v0_bilinear_map_init(&map, w);
                assert(map.neon_valid);
                v0_resample_bilinear_cached(w,src,n,0,n,0,end,uv,smooth,1920,NULL,NULL,NULL,&map);
                assert((memcmp(plain,smooth,1920*end) == 0) == uv);
                memset(plain, 0xab, sizeof plain);
                v0_bilinear_rows_reset(&rows);
                for (unsigned y = 0; y < end; y += 17)
                    v0_resample_bilinear_with_cache(w,src,n,0,n,y,y+17 < end ? y+17 : end,
                        uv,plain,1920,NULL,NULL,NULL,&map,&rows,1);
                assert(!memcmp(plain,smooth,1920*end));
            }    v0_smooth = 0;
    v0_vshift = 0;
}

static void detail960(unsigned w, unsigned h)
{
    static uint8_t src[960*288], plain[1920*1080], band[1920*1080];
    static struct v0_bilinear_map map;
    static struct v0_bilinear_rows rows;
    static struct v0_history hist;
    uint16_t q2[1920];
    uint8_t fast[1920];
    v0_src_width = 960;
    v0_smooth = v0_detail960 = 1;
    v0_bilinear_map_init(&map, w);
    for (unsigned i = 0; i < sizeof src; ++i) src[i] = (uint8_t)(i*19 + i/960);
    v0_bilinear_horizontal(&map, src, 0, q2);
    v0_detail_horizontal(src, fast, w);
    for (unsigned x = 0; x < w; ++x) assert(fast[x] == (q2[x]+2)/4);
    v0_vshift = -1;
    v0_resample_bilinear_cached(w,src,h,0,h,0,1080,0,plain,1920,NULL,NULL,NULL,&map);
    v0_bilinear_rows_reset(&rows);
    memset(band, 0xab, sizeof band);
    for (unsigned y = 0; y < 1080; y += 13)
        v0_resample_bilinear_with_cache(w,src,h,0,h,y,y+13 < 1080 ? y+13 : 1080,
            0,band,1920,NULL,NULL,NULL,&map,&rows,1);
    assert(!memcmp(plain, band, sizeof plain));

    /* Four uniform source rows, comparing all 32 phases to clamped Catmull-Rom. */
    unsigned pad = (1920-w)/2;
    static const unsigned sample[] = {215, 37, 173, 74};
    for (unsigned i = 0; i < 4; ++i) memset(src+960*(i+4), sample[i], 960);
    v0_bilinear_rows_reset(&rows);
    uint8_t *out[] = {band+pad};
    for (unsigned t = 0; t < 32; ++t) {
        v0_detail_vertical(&map, src, &rows, 4, 8, 5, h, 0, 1, &t, out, 1, NULL);
        uint8_t coeff[4];
        v0_cubic(t/32., coeff);
        unsigned ref = v0_cubic_px(215,37,173,74,coeff,6);
        ref = ref < 37 ? 37 : ref > 173 ? 173 : ref;
        for (unsigned x = 0; x < w; ++x) assert(out[0][x] == ref);
    }
    /* No read through either boundary of the available stripe. */
    unsigned half = 16;
    v0_detail_vertical(&map,src,&rows,5,7,5,h,0,1,&half,out,1,NULL);
    assert(out[0][32] == 105);
    /* Four pixels of diagonal displacement, two at the midpoint. */
    if (w == 1920) {
        for (unsigned i = 0; i < 960; ++i) {
            src[5*960+i] = i < 101 ? 16 : 235;
            src[6*960+i] = i < 103 ? 16 : 235;
        }
        v0_bilinear_rows_reset(&rows);
        v0_detail_vertical(&map,src,&rows,4,8,5,h,0,1,&half,out,1,NULL);
        assert(out[0][202] == 16 && out[0][204] == 235);
    }
    /* Only valid, still, alternating history may supply a missing row. */
    hist.width = 0;
    for (unsigned gen = 1; gen <= 5; ++gen) {
        memset(src, gen&1 ? 30 : 170, 960*h);
        v0_bilinear_rows_reset(&rows);
        for (unsigned r = 2; r <= 7; ++r)
            v0_detail_vertical(&map,src,&rows,0,h,r,h,gen&1 ? -1 : 1,gen,&half,out,1,&hist);
        if (gen == 5) assert(out[0][32] == 170);
    }
    v0_detail_vertical(&map,src,&rows,0,h,4,h,-1,9,&half,out,1,&hist);
    assert(out[0][32] == 30);
    v0_smooth = v0_detail960 = 0;
    v0_vshift = 0;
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
    if (detail) { detail960(1440,height); detail960(1920,height); }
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
