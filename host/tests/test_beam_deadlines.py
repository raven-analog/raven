"""Host regression tests for active scanout write deadline enforcement (issue #60 P0-1).

Verifies:
1. Failed field-start target (`!rk_beam_target_window`) skips the unsafe field instead of
   falling back onto the currently running refresh, preserves front buffer bytes, counts
   `incomplete_fields` separately from `shown`, and recovers cleanly on the next field.
2. Mid-field `rk_beam_can_write_lead` miss skips unsafe stripe writes into `beam->front`,
   preserves existing pixels, aborts only the incomplete field (`incomplete_fields++`,
   no `shown++`), and recovers on the next safe field boundary.
3. Scale + cache-flush cost (`stripe_cost_us` + `rk_beam_required_lead_us`) raises the
   required pre-write lead and treats post-flush deadline overruns as incomplete fields.
4. Skipped late fields feed observations via `rk_beam_pacer_note_late_field` so the pacer
   widens adaptive `aim_lead_us` instead of remaining blind.
"""

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "tinkerglass" / "twotoz_analog"
S2_DIR = ROOT / "s2"


def _write_platform_stubs(stubs: Path):
    sp_dir = stubs / "sys"
    sp_dir.mkdir(parents=True, exist_ok=True)
    (sp_dir / "system_properties.h").write_text(
        "#define PROP_VALUE_MAX 92\nstatic inline int __system_property_get(const char *k, char *v) { (void)k; v[0]=0; return 0; }\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        (stubs / "sched.h").write_text("#ifndef TEST_SCHED_H\n#define TEST_SCHED_H\nstruct sched_param { int sched_priority; };\n#endif\n", encoding="utf-8")
        (stubs / "pthread.h").write_text(
            """
#ifndef TEST_PTHREAD_STUB_H
#define TEST_PTHREAD_STUB_H
#include <sched.h>
#define SCHED_FIFO 1
typedef int pthread_t;
typedef int pthread_mutex_t;
static inline int pthread_mutex_init(pthread_mutex_t *m, const void *a) { (void)a; *m = 0; return 0; }
static inline int pthread_mutex_destroy(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_mutex_lock(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_mutex_unlock(pthread_mutex_t *m) { (void)m; return 0; }
static inline int pthread_create(pthread_t *t, const void *a, void *(*f)(void *), void *arg) { (void)t; (void)a; (void)f; (void)arg; return -1; }
static inline int pthread_join(pthread_t t, void **r) { (void)t; (void)r; return 0; }
static inline pthread_t pthread_self(void) { return 0; }
static inline int pthread_setschedparam(pthread_t t, int p, const struct sched_param *s) { (void)t; (void)p; (void)s; return -1; }
#endif
""",
            encoding="utf-8",
        )
        (sp_dir / "resource.h").write_text(
            "#define PRIO_PROCESS 0\nstatic inline int setpriority(int w, int who, int p) { (void)w; (void)who; (void)p; return 0; }\n",
            encoding="utf-8",
        )
    # Replace dlopen-based timing helpers + provide deterministic fake clock & memory pipe stubs.
    (stubs / "rk_pll_trim.h").write_text(
        """
#ifndef RK_PLL_TRIM_H
#define RK_PLL_TRIM_H
struct rk_pll_trim { void *reg; };
static inline int rk_pll_trim_open(struct rk_pll_trim *p) { p->reg = 0; return -1; }
static inline void rk_pll_trim_close(struct rk_pll_trim *p) { (void)p; }
static inline void rk_pll_trim_set(struct rk_pll_trim *p, double ppm) { (void)p; (void)ppm; }
#endif
""",
        encoding="utf-8",
    )


def _compile_and_run(src_c: Path, exe: Path, include_dirs: list[Path]):
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra",
        *[f"-I{d}" for d in include_dirs],
        str(src_c),
        "-o", str(exe),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"compile failed:\n{res.stdout}\n{res.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, f"binary failed ({run.returncode}):\n{run.stdout}\n{run.stderr}"


def test_beam_active_write_deadlines_enforced_and_recover(tmp_path):
    stubs = tmp_path / "stubs"
    _write_platform_stubs(stubs)

    src = tmp_path / "test_deadlines.c"
    exe = tmp_path / ("test_deadlines.exe" if sys.platform == "win32" else "test_deadlines")

    src.write_text(
        r"""
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <BaseTsd.h>
typedef SSIZE_T ssize_t;
typedef unsigned useconds_t;
static inline int mock_close(int fd) { (void)fd; return 0; }
#ifdef close
#undef close
#endif
#define close mock_close
static inline int pipe(int fds[2]) { (void)fds; return -1; }
static inline int usleep(unsigned u) { (void)u; return 0; }
#define EFD_NONBLOCK 0
#define EFD_CLOEXEC 0
#define O_NONBLOCK 0
#define F_SETFL 0
#define F_SETFD 0
#define FD_CLOEXEC 0
static inline int fcntl(int f, int c, ...) { (void)f; (void)c; return 0; }
#else
#include <unistd.h>
#endif

/* Redirect read/write for the in-process beam clock queue in host test harness */
#define MAX_MOCK_MSGS 8
static uint8_t g_msg_buf[MAX_MOCK_MSGS * 64];
static size_t g_msg_len[MAX_MOCK_MSGS];
static int g_msg_r, g_msg_w;

static ssize_t mock_read(int fd, void *buf, size_t n) {
    (void)fd;
    if (g_msg_r >= g_msg_w) { errno = EAGAIN; return -1; }
    size_t sz = g_msg_len[g_msg_r];
    if (sz > n) sz = n;
    memcpy(buf, g_msg_buf + g_msg_r * 64, sz);
    g_msg_r++;
    return (ssize_t)sz;
}
static ssize_t mock_write(int fd, const void *buf, size_t n) { (void)fd; (void)buf; return (ssize_t)n; }
#ifdef read
#undef read
#endif
#ifdef write
#undef write
#endif
#define read mock_read
#define write mock_write

#define V0_PANEL_W 1920u
#define V0_PANEL_H 1080u
#define V0_T_WORDS 13
#define V0_T_H 4
#define V0_T_VSYNC 7
#define V0_T_VSYNC_END 8
#define V0_T_V 9

typedef struct v0_buf {
    uint8_t *y, *uv;
    unsigned stride;
} v0_buf_t;

struct v0_row_cache { int valid; };
static void v0_row_cache_reset(struct v0_row_cache *c) { if (c) c->valid = 0; }
static int v0_vshift;
static v0_buf_t *v0_borrow_free_buf(void) { return NULL; }
static int v0_push_stage_frame(v0_buf_t *b) { (void)b; return -1; }

static struct {
    void *disp;
    int timing_ready, timing_modified;
    void *bench;
} V0;

static struct {
    int (*wait_sync)(void *);
    int (*output_ctrl)(void *, uint8_t);
    int (*timing_get)(void *, void *);
    int (*timing_set)(void *, void *);
} V0H;

static uint64_t g_now_us = 1000000u;
static uint32_t g_scale_calls = 0;
static uint32_t g_scale_advance_us = 0;

static uint64_t v0_now_us(void) { return g_now_us; }
static void v0_restore_panel_mode(void) {}
static void v0_return_free_buf(v0_buf_t *b) { (void)b; }
static void v0_retire_beam_front(v0_buf_t *b) { (void)b; }

#include "rk_canvas.h"

static void v0_scale_nv12_span_cached(const uint8_t *sy, const uint8_t *suv, unsigned h, unsigned end,
                                      unsigned from_y, unsigned ready_y,
                                      unsigned from_uv, unsigned ready_uv,
                                      uint8_t *dy, uint8_t *duv, unsigned stride,
                                      struct v0_row_cache *cache, uint32_t field)
{
    (void)sy; (void)suv; (void)h; (void)end; (void)cache; (void)field;
    g_scale_calls++;
    for (unsigned r = from_y; r < ready_y; r++) memset(dy + (size_t)r * stride, 0x33, V0_PANEL_W);
    for (unsigned r = from_uv; r < ready_uv; r++) memset(duv + (size_t)r * stride, 0x44, V0_PANEL_W);
    g_now_us += g_scale_advance_us;
}

#include "video0_beam.h"

static void push_clock_msg(uint64_t edge_us, uint32_t period_us) {
    assert(g_msg_w < MAX_MOCK_MSGS);
    struct v0_beam_clock_msg msg = {
        .clock = { edge_us, period_us, 1144u, 16u },
    };
    memcpy(g_msg_buf + g_msg_w * 64, &msg, sizeof msg);
    g_msg_len[g_msg_w++] = sizeof msg;
}

static void push_stripe(struct rk_beam_ring *ring, uint32_t field, uint16_t row, uint16_t end,
                        uint16_t height, uint16_t slot, uint32_t sgen) {
    struct rk_beam_stripe *s = rk_beam_reserve(ring);
    assert(s != NULL);
    *s = (struct rk_beam_stripe){
        .field = field, .slot_gen = sgen, .row = row, .end = end, .height = height, .slot = slot,
    };
    rk_beam_submit(ring);
}

int main(void) {
    static uint8_t y_plane[V0_PANEL_H * V0_PANEL_W];
    static uint8_t uv_plane[(V0_PANEL_H / 2u) * V0_PANEL_W];
    static struct rk_nv12_frame slots[RK_BEAM_CANVAS_SLOTS];
    v0_buf_t front = { .y = y_plane, .uv = uv_plane, .stride = V0_PANEL_W };

    struct rk_beam_ring ring = {0};
    ring.slot_gen[0] = 1u;
    ring.field_ns = 16683333u;

    struct v0_beam_state beam = {0};
    v0_beam_start_mode(&beam, 0, 2);
    beam.clock_fd = 10;
    beam.frames = slots;
    beam.front = &front;
    beam.pacer.phase_aligned = 1u;

    const uint32_t T = 16683u;
    uint64_t edge = 1000000u;

    /* --- Case 1: !target at row=0 must skip field cleanly and preserve front buffer --- */
    memset(y_plane, 0x5A, sizeof y_plane);
    memset(uv_plane, 0x5A, sizeof uv_plane);
    /* Place now at edge + 500us: too late for edge (deadline ~233us) and >6.5ms early for edge+T */
    g_now_us = edge + 500u;
    beam.ready_after = edge;
    push_clock_msg(edge, T);
    push_stripe(&ring, 1u, 0u, 8u, 240u, 1u, 1u);
    push_stripe(&ring, 1u, 8u, 16u, 240u, 1u, 1u);
    v0_beam_update(&beam, &ring, 240u);

    assert(g_scale_calls == 0u);
    assert(ring.shown == 0u);
    assert(ring.incomplete_fields == 1u);
    assert(ring.late_stripes >= 1u);
    assert(beam.target == 0u && beam.aborted_field == 1u);
    for (size_t i = 0; i < sizeof y_plane; i++) assert(y_plane[i] == 0x5A);

    /* Next field arriving at valid scanout lead across realistic 16-row stripes (900 blocks/s) recovers */
    uint64_t next_edge = edge + T;
    for (uint16_t r = 0u; r < 240u; r += RK_BEAM_ROWS) {
        g_now_us = (next_edge - 1800u) + (uint64_t)r * T / 240u;
        push_stripe(&ring, 2u, r, r + RK_BEAM_ROWS, 240u, 1u, 1u);
        v0_beam_update(&beam, &ring, 240u);
    }

    assert(g_scale_calls == 240u / RK_BEAM_ROWS);
    assert(ring.shown == 1u);
    assert(ring.incomplete_fields == 1u);
    assert(beam.target == 0u);
    assert(y_plane[0] == 0x33);

    /* --- Case 2: Mid-field missed write deadline aborts remainder cleanly (no mixed prev-field bands) --- */
    memset(y_plane, 0xA5, sizeof y_plane);
    memset(uv_plane, 0xA5, sizeof uv_plane);
    g_scale_calls = 0u;
    edge = next_edge;
    next_edge = edge + T;
    g_now_us = next_edge - 2000u;
    push_clock_msg(edge, T);
    push_stripe(&ring, 3u, 0u, RK_BEAM_ROWS, 240u, 1u, 1u);
    v0_beam_update(&beam, &ring, 240u);
    assert(g_scale_calls == 1u && beam.target == next_edge && beam.next_row == RK_BEAM_ROWS);

    /* Transient stall: stripe [16..32) misses pre-write deadline -> aborts field cleanly */
    g_now_us = next_edge + 500u;
    push_stripe(&ring, 3u, RK_BEAM_ROWS, 2u * RK_BEAM_ROWS, 240u, 1u, 1u);
    v0_beam_update(&beam, &ring, 240u);
    assert(g_scale_calls == 1u);
    assert(beam.aborted_field == 3u && beam.target == 0u && beam.deadline_misses >= 1u);

    /* Later stripe [32..48) in aborted field 3 must also be dropped (never stitches stale band above new band) */
    g_now_us = next_edge - 1800u + 2u * RK_BEAM_ROWS * T / 240u;
    push_stripe(&ring, 3u, 2u * RK_BEAM_ROWS, 3u * RK_BEAM_ROWS, 240u, 1u, 1u);
    v0_beam_update(&beam, &ring, 240u);
    assert(g_scale_calls == 1u);
    assert(y_plane[500u * V0_PANEL_W] == 0xA5);
    assert(ring.shown == 1u);
    assert(ring.incomplete_fields == 2u);

    /* --- Case 3: Outlier cost (>1200us) is NOT clamped & triggers conservative recovery --- */
    beam.recovery_fields = 0u;
    beam.recovery_cost_us = 0u;
    beam.stripe_cost_us = 0u;
    edge = next_edge;
    next_edge = edge + T;
    /* Place now at next_edge - 1500us (passes initial 600us lead); stall takes 2100us during scale,
     * pushing post_flush past edge -> post-flush overrun + 2100us cost (>1200us!). */
    g_now_us = next_edge - 1500u;
    g_scale_advance_us = 2100u;
    push_clock_msg(edge, T);
    push_stripe(&ring, 4u, 0u, RK_BEAM_ROWS, 240u, 1u, 1u);
    v0_beam_update(&beam, &ring, 240u);

    assert(beam.stripe_cost_us >= 2100u);
    assert(beam.recovery_fields == RK_BEAM_RECOVERY_FIELDS);
    assert(beam.recovery_cost_us >= 2100u);
    assert(v0_beam_req_lead(&beam) >= RK_BEAM_POST_FLUSH_LEAD_US + 2100u + 100u + RK_BEAM_RECOVERY_MARGIN_US);
    assert(ring.incomplete_fields == 3u);
    assert(ring.shown == 1u);

    /* --- Case 4: Field-boundary overlap: row=0 of next field aborts trailing unfinished field --- */
    g_scale_advance_us = 0u;
    edge = next_edge;
    next_edge = edge + T;
    g_now_us = next_edge - 4000u;
    push_clock_msg(edge, T);
    push_stripe(&ring, 5u, 0u, RK_BEAM_ROWS, 240u, 1u, 1u);
    v0_beam_update(&beam, &ring, 240u);
    assert(beam.target == next_edge && beam.next_row == RK_BEAM_ROWS);
    /* Field 6 row=0 arrives while field 5 only reached row RK_BEAM_ROWS -> field 5 incomplete, field 6 starts */
    edge = next_edge;
    next_edge = edge + T;
    g_now_us = next_edge - 4000u;
    push_clock_msg(edge, T);
    push_stripe(&ring, 6u, 0u, RK_BEAM_ROWS, 240u, 1u, 1u);
    v0_beam_update(&beam, &ring, 240u);
    assert(ring.incomplete_fields == 4u && beam.field == 6u && beam.target == next_edge);
    for (uint16_t r = RK_BEAM_ROWS; r < 240u; r += RK_BEAM_ROWS) {
        g_now_us = (next_edge - 4000u) + (uint64_t)r * T / 240u;
        push_stripe(&ring, 6u, r, r + RK_BEAM_ROWS, 240u, 1u, 1u);
        v0_beam_update(&beam, &ring, 240u);
    }
    assert(ring.shown == 2u);

    /* --- Case 5: Adaptive aim widens on repeated missed deadlines --- */
    int32_t initial_aim = beam.pacer.aim_lead_us;
    uint32_t before_misses = beam.deadline_misses;
    for (uint32_t f = 7u; f < 42u; f++) {
        edge += T;
        g_now_us = edge + 400u;
        g_msg_r = 0; g_msg_w = 0;
        push_clock_msg(edge, T);
        push_stripe(&ring, f, 0u, RK_BEAM_ROWS, 240u, 1u, 1u);
        v0_beam_update(&beam, &ring, 240u);
    }
    assert(beam.pacer.aim_lead_us > initial_aim);
    assert(beam.deadline_misses > before_misses);

    /* --- Case 6: Large +10ms offset with PLL locked triggers clean fast resync instead of 80s slew,
     *     while moderate +3.5ms offset stays blink-free and lets media0_pll slew smoothly --- */
    struct rk_beam_pacer p = {0};
    rk_beam_pacer_init(&p);
    rk_beam_pacer_set_pll(&p, 1);
    p.phase_aligned = 1u;
    struct rk_beam_clock clk = { .edge_us = 2000000u, .period_us = 20000u, .total_rows = 1280u, .blank_rows = 16u };
    uint64_t r0_off = rk_beam_row_time(&clk, 0u, 0u);

    /* 3.5 ms offset: <= RK_BEAM_PLL_RESYNC_MAX_US (5 ms) -> stays blink-free across 5 windows */
    for (unsigned w = 0u; w < 5u; w++) {
        for (unsigned f = 0u; f < RK_BEAM_WINDOW_FIELDS; f++) {
            rk_beam_pacer_begin_field(&p);
            uint64_t scan_t = clk.edge_us + (uint64_t)(w * 30u + f + 1u) * clk.period_us + r0_off;
            rk_beam_pacer_observe_row(&p, &clk, 0u, scan_t - 3500u);
            rk_beam_pacer_finish_field(&p, clk.period_us);
        }
        assert(!p.need_phase_sync && p.pll_trim_ppm > 0.0);
    }

    /* +10 ms offset: > RK_BEAM_PLL_RESYNC_MAX_US -> triggers single phase_sync within 2 windows (~1.2s) */
    for (unsigned w = 0u; w < 2u; w++) {
        for (unsigned f = 0u; f < RK_BEAM_WINDOW_FIELDS; f++) {
            rk_beam_pacer_begin_field(&p);
            uint64_t scan_t = clk.edge_us + (uint64_t)(w * 30u + f + 1u) * clk.period_us + r0_off;
            rk_beam_pacer_observe_row(&p, &clk, 0u, scan_t - 10000u);
            rk_beam_pacer_finish_field(&p, clk.period_us);
        }
    }
    assert(p.need_phase_sync == 1u);
    uint64_t cam_ready = clk.edge_us + clk.period_us + r0_off - 10000u;
    clk.edge_us += p.phase_shift_us;
    rk_beam_pacer_mark_synced(&p);
    /* Resulting lead after shift lands right near aim (~1600 us) */
    rk_beam_pacer_begin_field(&p);
    int32_t post_lead = rk_beam_pacer_observe_row(&p, &clk, 0u, cam_ready);
    assert(post_lead >= 1400 && post_lead <= 1800);

    return 0;
}
""",
        encoding="utf-8",
    )

    _compile_and_run(src, exe, [stubs, MOD, S2_DIR])
