# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the real FM_S8 decoder and VIDEO0 maps at each experimental width."""
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "host"))
from raven_analog import neon_regress as nr


def test_field_widths(tmp_path):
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
static uint8_t input[2000000], y[RK_FIELD_MAX_WIDTH+2], uv[RK_FIELD_MAX_WIDTH+2];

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
    for (unsigned plane = 0; plane <= 1; ++plane) {
        for (unsigned g = 0; g < panel/16; ++g) {
#ifdef __aarch64__
            if (panel == 1920 && width == 640) break; /* dedicated 3x kernel */
#endif
            const struct v0_taps *t = &f.taps[plane][g];
            assert(t->offset + 16 <= width);
            for (int k = 0; k < 4; ++k)
                for (int i = 0; i < 16; ++i) assert(t->tap[k][i] < 16);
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

int main(int argc, char **argv)
{
    assert(argc == 4);
    width = atoi(argv[1]);
    int pal = atoi(argv[2]);
    height = pal ? 288 : 240;
    FILE *file = fopen(argv[3], "rb");
    assert(file);
    unsigned n = fread(input, 1, sizeof input, file);
    assert(n && n < sizeof input);
    fclose(file);
    fm_cvbs_init(&d, 15360000, 1);
    d.force_std = d.detected_std = pal ? CVBS_STD_PAL : CVBS_STD_NTSC;
    if (pal) d.nom_line_samples = 983.04f;
    assert(rk_cvbs_set_width(800) == 640); /* packed fb */
    rk_cvbs_set_nv12_target(target);
    assert(rk_cvbs_set_width(799) == 640);
    assert(rk_cvbs_set_width(width) == width);
    rk_cvbs_set_line_sink(sink);
    for (unsigned i = 0; i < n; i += 4064)
        rk_cvbs_feed(&d, input+i, n-i > 4064 ? 4064 : n-i, !i, 0);
    rk_cvbs_feed_flush(&d);
    assert(lines > height*2 && chroma > height);
    scale(1440);
    scale(1920);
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
    for pal in (False, True):
        sample = tmp_path / "test.fm8"
        nr.to_fm_s8(nr.composite(pal, 5)).tofile(sample)
        for width in (640, 704, 720, 768, 800):
            for runner in runners:
                subprocess.run([*runner, str(width), str(int(pal)), str(sample)], check=True)
