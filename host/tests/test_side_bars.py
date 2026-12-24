"""The black bars beside a 4:3 picture stand in the front buffer once drawn. The PhaseLock and JIT
workers draw them, and write them back to memory, only when they changed. What the panel reads from
memory must be the same as with everything drawn and written back every field."""

import importlib.util
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "tinkerglass" / "twotoz_analog"
_spec = importlib.util.spec_from_file_location("jit_scanout_stubs", Path(__file__).with_name("test_jit_scanout.py"))
_jit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_jit)

PROGRAM = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
const char *test_build_id = "none";
#ifdef _WIN32
#include <BaseTsd.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <time.h>
typedef SSIZE_T ssize_t;
static inline int pipe(int fds[2]) { (void)fds; return -1; }
static inline int usleep(unsigned u) { (void)u; return 0; }
#define O_NONBLOCK 0
#define O_CLOEXEC 0
#define F_SETFL 0
#define F_SETFD 0
#define FD_CLOEXEC 0
static inline int fcntl(int f, int c, ...) { (void)f; (void)c; return 0; }
static ssize_t pwrite(int fd, const void *buf, size_t n, long off) { (void)fd;(void)buf;(void)off;return (ssize_t)n; }
#else
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#endif

enum { STRIDE = 2048, LINES = 1620, SIZE = STRIDE * LINES, BUFS = 3 };
static uint8_t cpu_side[BUFS*SIZE] __attribute__((aligned(64)));     /* as the CPU sees them */
static uint8_t panel_side[BUFS*SIZE] __attribute__((aligned(64)));   /* as the panel does */
static uint8_t plain[SIZE] __attribute__((aligned(64)));             /* everything drawn, every time */
#define cached(b) (cpu_side + (size_t)(b)*SIZE)
#define memory(b) (panel_side + (size_t)(b)*SIZE)
static unsigned cleaned;
static void clean_line(const void *p)
{
    const uint8_t *q = p;
    if (q < cpu_side || q >= cpu_side + sizeof cpu_side) return;     /* the plain picture */
    memcpy(panel_side + (q - cpu_side), q, 64);
    ++cleaned;
}
#define V0_CLEAN_LINE(p) clean_line(p)
#define V0_CLEAN_DONE() (void)0
#include "video0_plane.h"
#include "video0_beam.h"
#include "video0_jit.h"

static unsigned seed = 7;
static unsigned rnd(unsigned n) { seed = seed * 1664525u + 1013904223u; return (seed >> 12) % n; }
static struct rk_canvas_shared shared;
static struct raven_ovl ovl;
static uint32_t canvas[1920*1080];
static v0_buf_t bufs[BUFS], plain_buf = { .y = plain, .uv = plain + STRIDE*1080, .stride = STRIDE };

static void check(unsigned b, const char *what, unsigned field)
{
    for (unsigned r = 0; r < LINES; ++r)
        if (memcmp(memory(b) + r*STRIDE, plain + r*STRIDE, 1920)) {
            fprintf(stderr, "%s, field %u: row %u differs in memory\n", what, field, r);
            exit(1);
        }
}
/* A buffer that others drew in, the same rubbish for the plain picture. */
static unsigned borrow(unsigned b)
{
    b = (b + 1 + rnd(2)) % BUFS;
    for (unsigned i = 0; i < SIZE; i += 4) *(uint32_t *)(plain + i) = rnd(1u << 20) * 4097u;
    memcpy(cached(b), plain, SIZE);
    memcpy(memory(b), plain, SIZE);
    return b;
}
static void source(unsigned field, unsigned height)
{
    struct rk_nv12_pixels *px = &shared.frames[field & 1].pixels;
    for (unsigned i = 0; i < 960*height; ++i) px->y[i] = (uint8_t)(16 + rnd(220));
    for (unsigned i = 0; i < 960*height/2; ++i) px->uv[i] = (uint8_t)(40 + rnd(170));
}
static void layer(void)
{
    memset(canvas, 0, sizeof canvas);
    const unsigned y0 = rnd(500), y1 = y0 + 100 + rnd(480), x0 = rnd(3) ? 1196 : 30, x1 = 1700 + rnd(200);
    for (unsigned y = y0; y < y1; ++y)
        for (unsigned x = x0; x < x1; ++x) canvas[y*1920 + x] = (y / 50 & 3) == 3 ? 0x80ffffffu : 0xff101419u;
    raven_ovl_build(&ovl, canvas, 0, 1080);
}

static void phaselock(void)
{
    static struct v0_beam_state beam;
    static struct v0_bilinear_rows rows[2];
    static struct v0_history hist[2];
    v0_beam_start_mode(&beam, 0, 2, 1200, NULL);
    beam.frames = shared.frames;
    beam.scale_cache[0].history = &hist[0];
    v0_bilinear_rows_reset(&rows[0]);
    v0_bilinear_rows_reset(&rows[1]);
    rows[0].history = &hist[1];
    unsigned b = borrow(0), steady = 0;
    shared.beam.slot_gen[0] = shared.beam.slot_gen[1] = 5;
    for (unsigned f = 1; f <= 120; ++f) {
        const unsigned height = f > 80 ? 288 : 240, slot = f & 1;
        int calm = f % 40 > 30;                                 /* nothing over the picture, nothing new */
        if (!calm && !rnd(5)) { b = borrow(b); if (rnd(2)) beam.bars_dst = NULL; }  /* both: another buffer is enough */
        if (!calm && !rnd(9)) { b = borrow(b + BUFS - 1); beam.bars_dst = NULL; }
        if (!calm && !rnd(6)) v0_width = v0_width == 1440 ? 1920 : 1440;
        if (calm && f % 40 == 31) { v0_width = 1440; v0_menu = NULL; }
        v0_bilinear_map_init(&v0_bilinear_filter_g, v0_width);
        source(f, height);
        const int shift = slot ? 1 : -1;
        const unsigned was = cleaned, step = 2*(12 + rnd(60));
        const int untouched = f % 40 > 32;
        if (untouched) for (unsigned r = 0; r < LINES; ++r) cached(b)[r*STRIDE + r % 240] = cached(b)[r*STRIDE + 1680 + r % 240] = 99;
        for (unsigned t = 0; t < 1080; t += step) {
            const unsigned e = t + step < 1080 ? t + step : 1080;
            if (!calm && !rnd(12)) { if (v0_menu) v0_menu = NULL; else { layer(); v0_menu = &ovl; } }
            if (!calm && !rnd(15)) continue;                    /* late: these rows keep the last field */
            assert(v0_beam_scale_stripe(&beam, &shared.beam, &bufs[b], f, (uint16_t)(slot + 1), 5, height, height, shift,
                                        t, e, t/2, e/2));
            const struct rk_nv12_pixels *px = &shared.frames[slot].pixels;
            v0_scale_nv12_span_bilinear_cached(px->y, px->uv, height, 0, height, t, e, t/2, e/2,
                                               plain_buf.y, plain_buf.uv, STRIDE, rows, f);
        }
        if (untouched) {                                        /* the CPU left the bars alone ... */
            for (unsigned r = 0; r < LINES; ++r) {
                assert(cached(b)[r*STRIDE + r % 240] == 99 && cached(b)[r*STRIDE + 1680 + r % 240] == 99);
                cached(b)[r*STRIDE + r % 240] = cached(b)[r*STRIDE + 1680 + r % 240] = r < 1080 ? 16 : 128;
                for (unsigned x = 192; x < 240; ++x) memory(b)[r*STRIDE + x] = cached(b)[r*STRIDE + x];   /* shares a line with the picture */
                for (unsigned x = 1680; x < 1728; ++x) memory(b)[r*STRIDE + x] = cached(b)[r*STRIDE + x];
            }
            steady = cleaned - was;
        }
        check(b, "PhaseLock", f);
    }
    assert(steady == LINES * 24);                               /* ... and wrote back only the picture */
    printf("steady 4:3 field: %u line cleans (was %u), 0 bytes of bars drawn (was %u)\n", steady, LINES * 30, LINES * 480);
}

static void jit_mode(void)
{
    static struct v0_jit_state jit, ref;
    v0_jit_start(&jit, &shared.jit);
    v0_jit_start(&ref, &shared.jit);
    jit.frames = ref.frames = shared.frames;
    jit.clock = ref.clock = (struct rk_beam_clock){1, 10000, 1144, 16};
    ref.front = &plain_buf;
    unsigned b = borrow(0), steady = 0;
    v0_menu = NULL;
    shared.beam.slot_gen[0] = shared.beam.slot_gen[1] = 5;
    for (unsigned f = 1; f <= 90; ++f) {
        const unsigned height = f > 60 ? 288 : 240, slot = f & 1;
        const int calm = f % 30 > 25;
        if (f == 1 || (!calm && !rnd(6))) { v0_jit_release_front(&jit); b = borrow(b); jit.front = &bufs[b]; }
        if (!calm && !rnd(6)) v0_width = v0_width == 1440 ? 1920 : 1440;
        if (calm && f % 30 == 26) { v0_width = 1440; v0_menu = NULL; }
        v0_bilinear_map_init(&v0_bilinear_filter_g, v0_width);
        source(f, height);
        const unsigned was = cleaned;
        for (unsigned row = 0; row < height; row += RK_JIT_SPAN_ROWS_MIN) {
            if (!calm && !rnd(40)) { if (v0_menu) v0_menu = NULL; else { layer(); v0_menu = &ovl; } }
            if (!calm && !rnd(40)) continue;
            const enum rk_jit_quality q = calm || rnd(8) ? RK_JIT_BILINEAR : rnd(2) ? RK_JIT_CAUSAL : RK_JIT_CUBIC;
            struct rk_jit_band band = { .field = f, .slot_gen = 5, .slot = (uint16_t)(slot + 1), .row = (uint16_t)row,
                .end = (uint16_t)(row + RK_JIT_SPAN_ROWS_MIN), .height = (uint16_t)height, .vshift = slot ? 1 : -1 }, got;
            rk_jit_band_write(&shared.jit, row / RK_JIT_SPAN_ROWS_MIN, &band);
            assert(rk_jit_band_read(&shared.jit, row / RK_JIT_SPAN_ROWS_MIN, &got));
            const uint64_t late = v0_now_us() + 10000000u;
            assert(v0_jit_render_band(&jit, &shared.jit, &shared.beam, &got, height, q, late, late) == 1);
            memset(ref.bars, 0, sizeof ref.bars);               /* draw all */
            assert(v0_jit_render_band(&ref, &shared.jit, &shared.beam, &got, height, q, late, late) == 1);
        }
        if (f % 30 > 27) steady = cleaned - was;
        check(b, "JIT", f);
    }
    assert(steady == LINES * 24);
}

int main(void)
{
    for (unsigned i = 0; i < BUFS; ++i) bufs[i] = (v0_buf_t){ .y = cached(i), .uv = cached(i) + STRIDE*1080, .stride = STRIDE };
    v0_src_width = 960;
    for (unsigned smooth = 0; smooth < 2; ++smooth) {
        v0_smooth = (int)smooth;
        v0_width = 1440;
        phaselock();
        jit_mode();
    }
    puts("ok");
    return 0;
}
"""


def test_side_bars_left_alone_look_the_same_in_memory(tmp_path):
    stubs = tmp_path / "stubs"
    _jit._write_stubs(stubs)
    src = tmp_path / "bars.c"
    src.write_text(PROGRAM, encoding="utf-8")
    exe = tmp_path / "bars.exe"
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-w", "-D_GNU_SOURCE", f"-I{stubs}", f"-I{MOD}",
           f"-I{ROOT / 's2'}", f"-I{ROOT / 'standalone' / 'runtime' / 'sdk'}", str(src), "-o", str(exe)]
    if sys.platform != "win32":
        cmd += ["-lpthread", "-ldl"]
    subprocess.run(cmd, check=True)
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=240)
    print(run.stdout)
    assert run.returncode == 0 and run.stdout.endswith("ok\n"), run.stdout + run.stderr


def test_a_front_the_viewer_drew_starts_without_bars():
    view = (MOD / "analog_view.c").read_text(encoding="utf-8").split()
    assert " ".join(view).count("beam.front = seeded_front; beam.bars_dst = NULL;") == 1
    assert " ".join(view).count("beam.front =") == 1
