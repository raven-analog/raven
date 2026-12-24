"""Every USB block reaches the decoder, and a gap in the signal costs its own rows only.

The functions under test are taken out of rk_analogd.c as they are; around them stands only what they
call. Real threads for the ring, no goggles."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DAEMON = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")


def function(name: str) -> str:
    """A static function of the daemon, whole."""
    at = re.search(rf"^static [^\n;]*\b{name}\([^;{{]*\)\n\{{\n", DAEMON, re.M)
    assert at, name
    return DAEMON[at.start():DAEMON.index("\n}\n", at.start()) + 3]


def run(tmp_path: Path, code: str) -> str:
    src, exe = tmp_path / "t.c", tmp_path / ("t.exe" if sys.platform == "win32" else "t")
    src.write_text(code, encoding="utf-8")
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
           "-Wno-unused-function", f"-I{ROOT / 'third_party' / 'opendji' / 'sdr'}",
           f"-I{ROOT / 's2'}", f"-I{ROOT / 'device'}", str(src), "-o", str(exe)]
    if sys.platform != "win32":
        cmd += ["-D_GNU_SOURCE", "-lpthread"]
    built = subprocess.run(cmd, capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    return ran.stdout


COMMON = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
typedef uint8_t u8; typedef uint16_t u16; typedef int16_t s16; typedef uint32_t u32;
typedef uint64_t u64; typedef int64_t s64;
static u32 ld_acq(const u32 *p) { return __atomic_load_n(p, __ATOMIC_ACQUIRE); }
static void st_rel(u32 *p, u32 v) { __atomic_store_n(p, v, __ATOMIC_RELEASE); }
static u64 now_us(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return (u64)t.tv_sec * 1000000u + (u64)t.tv_nsec / 1000u; }
'''


def test_the_reader_waits_for_a_slow_decoder(tmp_path):
    out = run(tmp_path, COMMON + r'''
#include <pthread.h>
#define CAP_URBS 32u
#define SB_N 96u
static u8 g_free_stack[CAP_URBS + SB_N], g_sring_idx[SB_N];
static u32 g_free_n, g_reclaimed, g_sw, g_sr, st_ring_waits, g_seq[SB_N];
static volatile int g_quit;
static u64 now_ms(void) { return now_us() / 1000u; }
static void nap_us(u32 us) { struct timespec t = { 0, us * 1000l }; nanosleep(&t, 0); }
static void count_work(u32 *c, u32 n) { __atomic_add_fetch(c, n, __ATOMIC_RELAXED); }
#define RING_WAIT_MS 1000u
''' + function("cap_reclaim") + function("ring_room") + r'''
static u32 wrong;
static void *decoder(void *arg)
{
    for (u32 rd = 0; rd < *(u32 *)arg; rd++) {
        while (ld_acq(&g_sw) == rd) nap_us(20);
        if (rd % 400u == 100u) nap_us(30000);           /* stands still for longer than the ring holds */
        wrong += g_seq[rd % SB_N] != rd;
        st_rel(&g_sr, rd + 1u);
    }
    return 0;
}
int main(void)
{
    u32 n = 4000u;
    for (u32 i = 0; i < SB_N; i++) g_free_stack[g_free_n++] = (u8)i;
    pthread_t t;
    pthread_create(&t, 0, decoder, &n);
    u64 deadline = 5000u, before = deadline;
    for (u32 k = 0; k < n; k++) {
        assert(ring_room(&deadline));                    /* never "no room": nothing is dropped */
        g_sring_idx[g_sw % SB_N] = g_free_stack[--g_free_n];
        g_seq[g_sw % SB_N] = k;
        st_rel(&g_sw, g_sw + 1u);
    }
    pthread_join(t, 0);
    assert(!wrong && st_ring_waits > 0u);
    assert(deadline >= before + 100u);                   /* waiting is not a USB timeout */
    for (u32 i = 0; i < SB_N; i++) st_rel(&g_sw, g_sw + 1u);
    u64 t0 = now_ms();
    assert(!ring_room(&deadline) && now_ms() - t0 >= 900u);   /* a dead decoder does not hang the reader */
    g_quit = 1;
    t0 = now_ms();
    assert(!ring_room(&deadline) && now_ms() - t0 < 100u);
    puts("OK");
}
''')
    assert "OK" in out


def test_the_decoder_takes_the_blocks_one_by_one():
    """The only way on through the ring is the next block. The sync waits only at a restart: with
    drawing behind, queued lines go, after the block went through the sync."""
    loop = function("demod_main")
    assert re.findall(r"\brd\s*(?:=|\+=|\+\+)[^=]", loop.split("while (!g_quit)")[1]) == ["rd++;"]
    assert DAEMON.count("rk_cvbs_set_nonblocking(1)") == 1
    assert DAEMON.count("rk_cvbs_decode_cancel()") == 1
    assert loop.index("rk_cvbs_feed(&g_demod") < loop.index("rk_cvbs_decode_cancel()")
    assert re.findall(r"if \((\w+)\) \{\n\s*rk_cvbs_decode_drain\(\)", loop) == ["begin"]
    assert loop.count("rk_cvbs_decode_drain()") == 1
    # nor for an empty block or two; only a run that would fill the ring ends the line in progress
    assert re.findall(r"if \((.*)\) \{\n\s*rk_cvbs_feed_flush\(", loop)[-1] == \
        "++empties >= SB_N / 4u && rk_cvbs_feed_released() != fed"
    assert loop.count("empties = 0") == 2
    # the decoder's block map and the daemon's list hold every slot of the ring
    ring, fifo = (int(re.search(rf"#define {n}\s+(\d+)u", DAEMON)[1]) for n in ("SB_N", "FEED_FIFO"))
    demod = (ROOT / "device" / "rk_cvbs_demod.c").read_text(encoding="utf-8")
    fmap = int(re.search(r"#define RK_FEED_MAP (\d+)u", demod)[1])
    assert fifo > ring and fmap > ring and not fifo & (fifo - 1) and not fmap & (fmap - 1)
    assert "rk_cvbs_behind(" in loop


SHED = r'''
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <time.h>
#include "rk_cvbs_demod.c"
static volatile int quit_, stuck = 1;
static unsigned ends, whole, rows, broken;
static void nap(long us) { struct timespec t = { 0, us * 1000l }; nanosleep(&t, 0); }
static void w_wait(uint32_t *w, uint32_t seen) { (void)w; (void)seen; nap(50); }
static void w_wake(uint32_t *w) { (void)w; }
static void line(const struct rk_cvbs_line *l) { (void)l; while (stuck) nap(100); rows++; }
static void end(const struct rk_cvbs_field_end *f) { ends++; if (f->rendered) { whole++; broken += rows < 150u; } rows = 0; }
static void *work(void *a) { (void)a; rk_cvbs_decode_worker(&quit_); return 0; }
enum { LEN = 976, LINES = 263 * 12 };
static uint8_t fm[LEN * LINES];
int main(void)
{
    for (unsigned i = 0; i < sizeof fm; i++) fm[i] = (uint8_t)(i % LEN < 72u ? -80 : i % LEN < 145u ? -30 : 40);
    static fm_cvbs_demod_t d;
    fm_cvbs_init(&d, 15360000u, 0);
    rk_cvbs_set_line_sink(line);
    rk_cvbs_set_field_end(end);
    assert(!rk_cvbs_decode_async(2, w_wait, w_wake));
    rk_cvbs_set_nonblocking(1);
    pthread_t t;
    pthread_create(&t, 0, work, 0);
    /* drawing hangs on its first line; the sync gets through ten fields all the same */
    const unsigned blk = 8160u;
    unsigned n = 0, total = sizeof fm / blk;
    for (; n < total; n++) {
        rk_cvbs_set_load(n > 60u ? 2 : 0);
        rk_cvbs_feed(&d, fm + n * blk, blk, !n, 0);
        if (n + 1u - rk_cvbs_feed_released() > 88u) rk_cvbs_decode_cancel();
        if (n == 110u) { assert(!ends && d.frames_completed >= 2); stuck = 0; }
    }
    rk_cvbs_decode_drain();
    assert(d.frames_completed >= 9 && ends == (unsigned)d.frames_completed);     /* every field counted */
    assert(!broken);                          /* a field shown is whole */
    assert(rk_cvbs_fields_skipped() + 3u >= (unsigned)d.frames_completed);   /* load 2: none drawn after two in a row either */
    quit_ = 1;
    pthread_join(t, 0);
    puts("OK");
}
'''


def test_the_sync_goes_on_when_drawing_stands_still(tmp_path):
    out = run(tmp_path, SHED)
    assert "OK" in out


def test_a_burst_that_clears_quickly_sheds_nothing(tmp_path):
    out = run(tmp_path, COMMON + r'''
#include "rk_cvbs_stream.h"
int main(void)
{
    /* 20 ms of 16 KiB blocks (19) at 25 us a line: 8 ms of work */
    assert(!rk_cvbs_behind(0u, 19u, 48u, 17u, 25000u, 12000u));
    assert(!rk_cvbs_behind(3000u, 19u, 48u, 17u, 25000u, 12000u));
    assert(rk_cvbs_behind(5000u, 19u, 48u, 17u, 25000u, 12000u));
    assert(rk_cvbs_behind(0u, 19u, 48u, 17u, 50000u, 12000u));     /* a slow decoder */
    assert(rk_cvbs_behind(0u, 19u, 48u, 17u, 0u, 12000u));         /* its rate not known yet */
    assert(rk_cvbs_behind(12001u, 0u, 48u, 17u, 25000u, 12000u) == 1);
    assert(rk_cvbs_behind(24001u, 0u, 48u, 17u, 25000u, 12000u) == 2);  /* drawing piles up */
    assert(rk_cvbs_behind(0u, 48u, 48u, 17u, 60000u, 12000u) == 1);     /* the sync does: the floor holds */
    assert(rk_cvbs_behind(0u, 37u, 48u, 17u, 1000u, 12000u));      /* the ring nearly full */
    puts("OK");
}
''')
    assert "OK" in out


def test_low_latency_goes_on_after_a_gap(tmp_path):
    """Rows 100..116 of a field are lost, then the end of one and the start of the next."""
    names = ("fill_missing_row", "beam_break_field", "beam_offer_rows", "beam_offer_missing", "beam_offer_row",
             "finish_direct_field")
    out = run(tmp_path, COMMON + r'''
#include "rk_beam.h"
#define W 16u
struct rk_nv12_pixels { u8 y[288 * W], uv[144 * W]; };
struct rk_cvbs_line { int hsync_locked, missed_hsync, vshift; };
static struct { struct rk_beam_ring beam; } shared, *g_shared_canvas = &shared;
static struct rk_nv12_pixels px[2];
static struct rk_nv12_pixels *direct_field_pixels(unsigned slot) { return &px[slot]; }
static u8 g_field_written[288];
static u32 g_field_width = W, g_field_source_id, g_beam_field, g_beam_source_frame, g_beam_unlocked_fields;
static unsigned g_beam_row;
static int g_field_prev = -1, g_field_vshift, g_beam_filled, g_beam_growing, g_beam_follows, g_beam_enabled = 1,
           g_stream_synced = 1, g_canvas_event = -1;
static struct { int have_origins, is_pal; } g_beam_rate;
static int g_field_work = -1, held;
static u32 g_rows_from_prev, g_rows_black, g_canvas_reserved[5];
static int begin_direct_field(u32 id) { (void)id; return 1; }
static void drop_prev_field(void) { }
static void rk_canvas_hold_slot(u32 *r, unsigned slot) { (void)r; held = (int)slot; }
static void rk_beam_rate_none(void *r) { (void)r; }
#define rk_beam_rate_reset rk_beam_rate_none
static void beam_update_camera_rate(const struct rk_cvbs_line *l, unsigned r, unsigned h) { (void)l; (void)r; (void)h; }
static int ldi(const int *p) { return *p; }
static int sys_write(int fd, const void *b, u64 n) { (void)fd; (void)b; (void)n; return 0; }
''' + "".join(function(n) for n in names) + r'''
static unsigned at, stripes, loose;
static void drain(unsigned slot, u8 mine, unsigned from, unsigned to)    /* the viewer; [from, to) was lost */
{
    const struct rk_beam_stripe *s;
    while ((s = rk_beam_peek(&shared.beam)) != 0) {
        assert(s->row == at && s->end == at + 8u && s->slot == slot + 1u);
        if (shared.beam.invalid_field != s->field) stripes++;
        int old = 0;
        for (unsigned r = s->row; r < s->end; r++) {
            const int gone = r >= from && r < to;
            old |= gone;
            assert(px[slot].y[r * W] == (gone ? 7u : mine));
            /* a pair of rows shares its colour: the old one only when both are gone */
            const int pair_gone = (r & ~1u) >= from && (r | 1u) < to;
            assert(px[slot].uv[r / 2u * W] == (pair_gone ? 7u : mine));
        }
        assert(s->loose == old);                /* old rows say nothing about the camera's phase */
        loose += (unsigned)old;
        at = s->end;
        rk_beam_consume(&shared.beam);
    }
}
static void field(u32 id, unsigned height, unsigned from, unsigned to)
{
    const struct rk_cvbs_line l = { 1, 0, 0 };
    const u8 mine = (u8)(100u + id);
    memset(&px[0], 7, sizeof px[0]);           /* the field before */
    memset(&px[1], 0, sizeof px[1]);
    memset(g_field_written, 0, sizeof g_field_written);
    g_field_source_id = id;
    at = stripes = loose = 0u;
    for (unsigned r = 0; r < height; r++) {
        if (r >= from && r < to) continue;
        memset(px[1].y + r * W, mine, W);
        memset(px[1].uv + r / 2u * W, mine, W);
        g_field_written[r] = 1u;
        beam_offer_row(&l, 1u, r, height, id);
        drain(1u, mine, from, to);
    }
    const int prev = g_field_prev;
    assert(finish_direct_field(height, id) == 1 && held == 2 && g_field_prev == 1);
    g_field_prev = prev;
    drain(1u, mine, from, to);
}
int main(void)
{
    shared.beam.enabled = 1u;
    field(1u, 240u, 0u, 0u);                    /* whole, and no field before yet */
    assert(stripes == 30u && !loose && !g_beam_growing);
    g_field_prev = 0;
    for (unsigned h = 240u; h <= 288u; h += 48u) {
        field(3u + h, h, 100u, 117u);
        assert(at == h && stripes == h / 8u && loose == 3u && !g_beam_growing);
        field(4u + h, h, h - 21u, h);            /* the last rows */
        assert(at == h && stripes == h / 8u && loose == 3u && !g_beam_growing);
        field(5u + h, h, 0u, 13u);               /* the first ones */
        assert(at == h && stripes == h / 8u && loose == 2u && !g_beam_growing);
        field(6u + h, h, 33u, 34u);              /* one row */
        assert(at == h && stripes == h / 8u && loose == 1u);
    }
    shared.beam.enabled = 0u;                   /* a viewer that comes back half way a field */
    for (unsigned r = 0; r < 100u; r++) beam_offer_row(&(struct rk_cvbs_line){ 1, 0, 0 }, 1u, r, 240u, 900u);
    shared.beam.enabled = 1u;
    for (unsigned r = 100; r < 240u; r++) beam_offer_row(&(struct rk_cvbs_line){ 1, 0, 0 }, 1u, r, 240u, 900u);
    assert(!rk_beam_peek(&shared.beam));
    field(901u, 240u, 0u, 0u);
    assert(at == 240u && !loose);
    assert(!shared.beam.overflow);
    puts("OK");
}
''')
    assert "OK" in out
