// SPDX-License-Identifier: AGPL-3.0-or-later
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include "video0_aspect.h"
#include "video0_scale.h"

static struct v0_filter filter;
static uint8_t src[360][640], dst[1080][1936];

static void check_aspect(unsigned h)
{
    struct v0_aspect s = {0};
    memset(src, 16, sizeof src);
    for (int i = 0; i < 50; ++i) v0_aspect_update(&s, 0, 5806, h, *src);
    assert(!s.crop && s.width == 1440);
    memset(src[h/8], 150, 640 * (h - 2*(h/8)));
    for (int i = 0; i < 29; ++i) v0_aspect_update(&s, 0, 5806, h, *src);
    assert(!s.crop);
    v0_aspect_update(&s, 0, 5806, h, *src);
    assert(s.crop == h/8 && s.width == 1920);
    memset(src, 150, sizeof src);
    for (int i = 0; i < 29; ++i) v0_aspect_update(&s, 0, 5806, h, *src);
    assert(s.crop);
    v0_aspect_update(&s, 0, 5806, h, *src);
    assert(!s.crop && s.width == 1440);
    v0_aspect_update(&s, 2, 5806, h, *src);
    assert(!s.crop && s.width == 1920);
    v0_aspect_update(&s, 1, 5806, h, *src);
    assert(!s.crop && s.width == 1440);
    s.evidence = 30;
    v0_aspect_update(&s, 0, 5865, h, *src);
    assert(!s.evidence);
    v0_aspect_update(&s, 0, 5865, 0, NULL);
    assert(!s.crop && s.width == 1920);
}

static double pattern(double x, double y)
{
    return 125 + 95 * sin(0.61*x + 0.73*y);
}

static void check_filter(unsigned h, unsigned width)
{
    v0_filter_init(&filter, width);
    unsigned pad = (1920-width)/2;
    for (unsigned uv = 0; uv < 2; ++uv) {
#ifdef __aarch64__
        if (width == 1920) break; /* 3x uses no table on ARM. */
#endif
        for (unsigned i = 0; i < width/16; ++i) {
            struct v0_taps *t = &filter.taps[uv][i];
            assert(t->offset <= 624);
            for (int j = 0; j < 16; ++j)
                for (int k = 0; k < 4; ++k) assert(t->tap[k][j] < 16);
        }
    }
    /* Cross-check every horizontal output against the pixel-centre formula,
     * including both clamped ends and alternating UV byte lanes. */
    for (unsigned uv = 0; uv <= 1; ++uv) {
        for (int i = 0; i < 640; ++i) src[0][i] = (i*73 + i/7) & 255;
        v0_horizontal(&filter, src[0], dst[0], uv);
        int step = 1 + uv;
        for (unsigned i = 0; i < width; ++i) {
            double pos = ((i / step) + 0.5) * 640 / width - 0.5;
            if (pos < 0) pos = 0;
            int n = (int)pos, px[4];
            for (int k = 0; k < 4; ++k) {
                int c = n - 1 + k;
                if (c < 0) c = 0;
                if (c > 640/step-1) c = 640/step-1;
                px[k] = src[0][c * step + (int)(i % step)];
            }
            uint8_t w[4];
            v0_cubic(pos - n, w);
            assert(dst[0][i] == v0_cubic_px(px[0], px[1], px[2], px[3], w, 6));
        }
    }
    memset(dst, 7, sizeof dst);
    for (unsigned y = 0; y < h; ++y)
        for (unsigned x = 0; x < 640; ++x)
            src[y][x] = (uint8_t)(pattern(x,y)+0.5);
    v0_resample(&filter,*src,h,0,h,0,1080,0,*dst,1936,NULL,NULL,NULL);
    double old = 0, now = 0;
    for (unsigned y = 0; y < 1080; ++y) {
        assert(dst[y][1920] == 7);
        if (pad) assert(dst[y][pad-1] == 16 && dst[y][pad+width] == 16);
        for (unsigned x = 0; x < width; x += 7) {
            double ideal = pattern((x+0.5)*640/width-0.5, (y+0.5)*h/1080-0.5);
            old += fabs(ideal - src[y*h/1080][x*640/width]);
            now += fabs(ideal - dst[y][x+pad]);
        }
    }
    printf("%u -> %u, diagonal luma MAE reduction %.1f%%\n", h,width,100*(1-now/old));
    assert(now < old*0.5);
    for (unsigned y = 0; y < h/2; ++y)
        for (unsigned x = 0; x < 640; ++x) src[y][x] = x%2 ? 211 : 41;
    v0_resample(&filter,*src,h/2,0,h/2,0,540,1,*dst,1936,NULL,NULL,NULL);
    for (unsigned y = 0; y < 540; ++y)
        for (unsigned x = 0; x < 1920; ++x)
            assert(dst[y][x] == (x < pad || x >= pad+width ? 128 : x%2 ? 211 : 41));
}

/* Field parity: a field drawn with v0_vshift = +1 is the same picture a quarter field line
 * lower, so its rows match the unshifted field's rows above them, interpolated. Check on a
 * vertical ramp (cubic is exact on it): row y of +1 equals row y of 0 minus a quarter source
 * line, and -1 the other way. */
static void check_parity(void)
{
    static uint8_t ref[1080][1936], up[1080][1936];
    v0_filter_init(&filter, 1920);
    for (unsigned y = 0; y < 240; ++y)
        for (unsigned x = 0; x < 640; ++x) src[y][x] = (uint8_t)(20 + y * 4 / 5);
    v0_vshift = 0;
    v0_resample(&filter,*src,240,0,240,0,1080,0,*ref,1936,NULL,NULL,NULL);
    v0_vshift = 1;
    v0_resample(&filter,*src,240,0,240,0,1080,0,*dst,1936,NULL,NULL,NULL);
    v0_vshift = -1;
    v0_resample(&filter,*src,240,0,240,0,1080,0,*up,1936,NULL,NULL,NULL);
    v0_vshift = 0;
    for (unsigned y = 20; y < 1060; ++y) {
        double r = ref[y][960], quarter = 0.25 * 4 / 5;
        assert(fabs(dst[y][960] - (r - quarter)) <= 1.0);
        assert(fabs(up[y][960] - (r + quarter)) <= 1.0);
    }
    /* and the two fields of a frame are half a source line apart on average */
    double sum = 0;
    for (unsigned y = 20; y < 1060; ++y) sum += (double)up[y][960] - dst[y][960];
    sum /= 1040;
    printf("parity: +1 / -1 fields %.3f source lines apart\n", sum * 5 / 4);
    assert(fabs(sum * 5 / 4 - 0.5) < 0.1);
}

/* A repeated phase may have an overlay on either row, both or neither.
 * Rendering one output row per call disables reuse and gives the reference. */
static int overlay_active(void *ctx, unsigned y, unsigned uv)
{
    (void)ctx;
    return ((y + uv) % 4) < 2;
}

static void overlay_blend(void *ctx, unsigned y, unsigned uv, uint8_t *row)
{
    (void)ctx;
    row[801] ^= (uint8_t)(y + uv + 1);
}

static void check_repeated_rows(void)
{
    for (unsigned y = 0; y < 240; y++)
        for (unsigned x = 0; x < 640; x++) src[y][x] = (uint8_t)(y*17 + x*31);
    for (unsigned uv = 0; uv <= 1; uv++) {
        unsigned top = 72 >> uv, bottom = 216 >> uv;
        v0_filter_init(&filter, uv ? 1440 : 1920);
        for (int shift = -1; shift <= 1; shift++) {
            v0_vshift = shift;
            v0_resample(&filter, *src, 240 >> uv, 16 >> uv, 48 >> uv, top, bottom,
                        uv, *dst, 1936, NULL, overlay_active, overlay_blend);
            for (unsigned y = top; y < bottom; y++) {
                uint8_t expected[1920];
                memcpy(expected, dst[y], sizeof expected);
                memset(dst[y], 0, sizeof expected);
                v0_resample(&filter, *src, 240 >> uv, 16 >> uv, 48 >> uv, y, y+1,
                            uv, *dst, 1936, NULL, overlay_active, overlay_blend);
                assert(memcmp(expected, dst[y], sizeof expected) == 0);
            }
        }
    }
    v0_vshift = 0;
}

static void check_detail(void)
{
    uint8_t in[640], out[640];
    for (unsigned x = 0; x < 640; ++x) in[x] = 100 + x%4;
    v0_detail(in, out);
    assert(memcmp(in, out, sizeof in) == 0);
    memset(in, 40, 320);
    memset(in+320, 200, 320);
    v0_detail(in, out);
    assert(memcmp(in, out, sizeof in) == 0);
    /* A blurred edge gains contrast without a halo. */
    in[319] = 85;
    in[320] = 155;
    v0_detail(in, out);
    assert(out[319] == 73 && out[320] == 167);
    for (unsigned x = 0; x < 640; ++x) assert(out[x] >= 40 && out[x] <= 200);
}

int main(void)
{
    check_detail();
    check_repeated_rows();
    check_parity();
    check_aspect(240);
    check_aspect(288);
    unsigned heights[] = {180,216,240,288,360};
    for (int i = 0; i < 5; ++i) {
        check_filter(heights[i],1440);
        check_filter(heights[i],1920);
    }
    return 0;
}
