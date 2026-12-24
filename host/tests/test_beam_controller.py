"""Regression tests for beam controller pacing, fast >5ms PLL resync, and late feedback."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "tinkerglass" / "twotoz_analog"
S2_DIR = ROOT / "s2"


def _write_stubs(stubs: Path) -> None:
    (stubs / "sys").mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        (stubs / "pthread.h").write_text(
            "#pragma once\n"
            "typedef int pthread_t;\n"
            "typedef int pthread_mutex_t;\n"
            "typedef int pthread_attr_t;\n"
            "struct sched_param { int sched_priority; };\n"
            "#define PTHREAD_MUTEX_INITIALIZER 0\n"
            "#define SCHED_FIFO 1\n"
            "#define PTHREAD_CREATE_DETACHED 0\n"
            "static inline int pthread_mutex_init(pthread_mutex_t *m, const void *a){(void)m;(void)a;return 0;}\n"
            "static inline int pthread_mutex_destroy(pthread_mutex_t *m){(void)m;return 0;}\n"
            "static inline int pthread_mutex_lock(pthread_mutex_t *m){(void)m;return 0;}\n"
            "static inline int pthread_mutex_unlock(pthread_mutex_t *m){(void)m;return 0;}\n"
            "static inline int pthread_create(pthread_t *t, const void *a, void *(*f)(void *), void *arg)"
            "{(void)t;(void)a;(void)f;(void)arg;return -1;}\n"
            "static inline int pthread_join(pthread_t t, void **r){(void)t;(void)r;return 0;}\n"
            "static inline pthread_t pthread_self(void){return 0;}\n"
            "static inline int pthread_setschedparam(pthread_t t, int p, const struct sched_param *s){(void)t;(void)p;(void)s;return 0;}\n"
            "static inline int pthread_attr_init(pthread_attr_t *a){(void)a;return 0;}\n"
            "static inline int pthread_attr_destroy(pthread_attr_t *a){(void)a;return 0;}\n"
            "static inline int pthread_attr_setdetachstate(pthread_attr_t *a, int d){(void)a;(void)d;return 0;}\n",
            encoding="utf-8",
        )
        (stubs / "poll.h").write_text(
            "#pragma once\nstruct pollfd { int fd; short events; short revents; };\n#define POLLIN 1\n"
            "static inline int poll(struct pollfd *p, unsigned long n, int t){(void)p;(void)n;(void)t;return 0;}\n",
            encoding="utf-8",
        )
        (stubs / "sched.h").write_text("#pragma once\n", encoding="utf-8")
        (stubs / "sys" / "eventfd.h").write_text(
            "#pragma once\n#define EFD_NONBLOCK 0\n#define EFD_CLOEXEC 0\n"
            "static inline int eventfd(unsigned int i, int f){(void)i;(void)f;return -1;}\n",
            encoding="utf-8",
        )
        (stubs / "sys" / "resource.h").write_text(
            "#pragma once\n#define PRIO_PROCESS 0\n"
            "static inline int setpriority(int w, int who, int p){(void)w;(void)who;(void)p;return 0;}\n",
            encoding="utf-8",
        )
    (stubs / "sys" / "system_properties.h").write_text(
        "#pragma once\n#define PROP_VALUE_MAX 92\n"
        "static inline int __system_property_get(const char *k, char *v){(void)k;v[0]=0;return 0;}\n",
        encoding="utf-8",
    )


def test_beam_controller_fast_resync_and_consistent_late_feedback(tmp_path):
    stubs = tmp_path / "stubs"
    _write_stubs(stubs)

    src = tmp_path / "test_ctrl.c"
    exe = tmp_path / ("test_ctrl.exe" if sys.platform == "win32" else "test_ctrl")
    src.write_text(
        r"""
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#include <BaseTsd.h>
typedef SSIZE_T ssize_t;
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
static inline int mock_close(int fd) { (void)fd; return 0; }
#ifdef close
#undef close
#endif
#define close mock_close

static uint8_t g_msg_buf[8 * 64];
static size_t g_msg_len[8];
static int g_msg_r, g_msg_w;
static ssize_t mock_read(int fd, void *buf, size_t n) {
    (void)fd;
    if (g_msg_r >= g_msg_w) { errno = EAGAIN; return -1; }
    size_t sz = g_msg_len[g_msg_r] < n ? g_msg_len[g_msg_r] : n;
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
typedef struct v0_buf { uint8_t *y, *uv; unsigned stride; } v0_buf_t;
struct v0_bilinear_rows { int valid; uint8_t *bars; };
struct v0_bilinear_map { unsigned width; };
static struct v0_bilinear_map v0_bilinear_filter_g;
static unsigned v0_width = 1920;
static void v0_bilinear_map_init(struct v0_bilinear_map *m, unsigned w) { m->width = w; }
static void v0_bilinear_rows_reset(struct v0_bilinear_rows *c) { if (c) { c->valid = 0; c->bars = NULL; } }
static int v0_vshift;
static uint64_t g_now_us = 1000000u;
static uint32_t g_scale_calls = 0;
static uint32_t g_bars_drawn, g_flushed;     /* rows whose side bars were drawn, and written to memory */
static uint32_t g_stage_pushes = 0;
static int g_allow_stage = 0;
static int g_mock_front_active = 1;
static uint8_t g_pixels[3];                /* never written: only tells the buffers apart */
static v0_buf_t g_stage_pool[2] = {{ .y = &g_pixels[0] }, { .y = &g_pixels[1] }};
static int g_stage_idx = 0;
static v0_buf_t *v0_borrow_free_buf(void) {
    if (!g_allow_stage) return NULL;
    return &g_stage_pool[(g_stage_idx++) & 1];
}
static int v0_push_stage_ex(v0_buf_t *b, int as_front, v0_buf_t *old_front,
                            uint64_t *out_push_us, uint32_t *out_ret) {
    (void)as_front; (void)old_front;
    if (!g_allow_stage || !b) return -1;
    g_stage_pushes++;
    if (out_push_us) *out_push_us = g_now_us;
    if (out_ret) *out_ret = 0u;
    return 0;
}
static int v0_push_stage_frame(v0_buf_t *b) { return v0_push_stage_ex(b, 0, NULL, NULL, NULL); }
static int v0_beam_front_active(const v0_buf_t *front, uint64_t push_us,
                                uint32_t push_ret, uint64_t edge_us) {
    (void)front; (void)push_ret;
    return g_mock_front_active && edge_us > push_us;
}
static int g_mock_front_covered = 0;
static int v0_beam_front_covered(const v0_buf_t *front) { (void)front; return g_mock_front_covered; }
static struct { void *disp; int timing_ready, timing_modified; void *bench; } V0;
static struct {
    int (*wait_sync)(void *); int (*output_ctrl)(void *, uint8_t);
    int (*timing_get)(void *, void *); int (*timing_set)(void *, void *);
} V0H;
static uint64_t v0_now_us(void) { return g_now_us; }
static unsigned restores, writes_count;
static uint32_t timing[64];
static void v0_restore_panel_mode(void) { restores++; }
static int set_timing(void *d, void *w) {
    (void)d; writes_count++; memcpy(timing, w, sizeof timing); return 0;
}
static int get_timing(void *d, void *w) {
    (void)d; memcpy(w, timing, sizeof timing); return 0;
}
static void v0_return_free_buf(v0_buf_t *b) { (void)b; }
static void v0_retire_beam_front(v0_buf_t *b) { (void)b; }

#include "rk_canvas.h"

static void v0_scale_nv12_span_bilinear_cached(const uint8_t *sy, const uint8_t *suv, unsigned h,
                                      unsigned first, unsigned end,
                                      unsigned fy, unsigned ry, unsigned fuv, unsigned ruv,
                                      uint8_t *dy, uint8_t *duv, unsigned stride,
                                      struct v0_bilinear_rows *cache, uint32_t field) {
    (void)first;(void)sy;(void)suv;(void)h;(void)end;(void)dy;(void)duv;(void)stride;(void)field;
    g_scale_calls++;
    for (unsigned y = fy; y < ry; ++y) if (!cache[0].bars[y]) { cache[0].bars[y] = 1; g_bars_drawn++; }
    for (unsigned y = fuv; y < ruv; ++y) if (!cache[1].bars[y]) { cache[1].bars[y] = 1; g_bars_drawn++; }
}
static void v0_flush_rows(const uint8_t *plane, unsigned stride, unsigned first, unsigned end, uint8_t *bars) {
    (void)plane;(void)stride;
    for (unsigned y = first; y < end; ++y) { g_flushed += bars[y] == 1; if (bars[y]) bars[y] = 2; }
}

#include "video0_beam.h"

static void push_clock_msg(uint64_t edge_us, uint32_t period_us) {
    struct v0_beam_clock_msg msg = { .clock = { edge_us, period_us, 1144u, 16u } };
    memcpy(g_msg_buf + g_msg_w * 64, &msg, sizeof msg);
    g_msg_len[g_msg_w++] = sizeof msg;
}
static void push_stripe(struct rk_beam_ring *ring, uint32_t field, uint16_t row, uint16_t end,
                        uint16_t height, uint16_t slot, uint32_t sgen) {
    struct rk_beam_stripe *s = rk_beam_reserve(ring);
    assert(s != NULL);
    *s = (struct rk_beam_stripe){ .field = field, .slot_gen = sgen, .row = row, .end = end, .height = height, .slot = slot, .ready_us = g_now_us };
    rk_beam_submit(ring);
}

/* Closed loop with an accurate rate estimate, 50 us jitter and occasional
 * 700 us scheduling stalls. Exercise both pull directions and both clocks. */
static void simulate_safe(int period) {
    for (int drift = -40; drift <= 40; drift += 40) {
        for (int start = -5000; start <= 5000; start += 1000) {
            struct rk_beam_pacer p;
            rk_beam_pacer_init(&p);
            rk_beam_pacer_set_pll(&p, 1);
            double lead = RK_BEAM_AIM_LEAD_US + start, clock = 0.0;
            for (int i = 1; i <= 9000; ++i) {
                rk_beam_pacer_begin_field(&p);
                p.cur_has_obs = 1;
                p.cur_min_lead = (int)lead + i * 37 % 101 - 50 - (i % 31 == 0 ? 700 : 0);
                int update = rk_safe_window(&p, period);
                assert(update == (i >= 12 && i % 4 == 0));
                if (update) {
                    p.pll_fit_ppm = drift;
                    p.pll_trim_ppm = rk_safe_predict(&p, period, clock);
                    assert(rk_beam_absd(p.pll_trim_ppm) <= 100.0);
                }
                double step = p.pll_trim_ppm - clock;   /* the clock thread's slew */
                clock += step > RK_BEAM_PLL_STEP_PPM ? RK_BEAM_PLL_STEP_PPM :
                         step < -RK_BEAM_PLL_STEP_PPM ? -RK_BEAM_PLL_STEP_PPM : step;
                lead -= (clock - drift) * period * 1.e-6;
                assert(!p.need_phase_sync && !p.fallback_whole);
                assert(p.aim_lead_us == RK_BEAM_AIM_LEAD_US);
                if (i > 8500) assert(p.phase_aligned && rk_beam_absd(lead - 1600) < 110);
            }
        }
    }
}

int main(void) {
    assert(__builtin_offsetof(struct rk_beam_ring, stripe) == 88);
    /* A VSync wakeup earlier than the tracked edge never leaves an edge in the future. */
    struct v0_beam_vsync vs = {0};
    for (uint64_t i = 1; i < 400; ++i) {
        uint64_t seen = i * 16683u + 1000u + (i % 7 == 0 ? 20u : 150u + i % 5 * 90u);
        v0_beam_vsync_seen(&vs, 16683u, seen);
        uint64_t edge = v0_beam_vsync_edge(&vs);
        assert(edge <= seen);
        if (i > 8) assert(vs.stable >= 4u && seen - edge < 700u);
    }
    /* One wakeup at a wrong time moves neither the edge nor the lock. */
    for (unsigned off = 1000; off < 16000; off += 1000) {
        memset(&vs, 0, sizeof vs);
        for (uint64_t i = 1; i < 60; ++i) {
            uint64_t sync = 1000000u + i * 16683u;
            v0_beam_vsync_seen(&vs, 16683u, sync + 60u);
            if (i == 30) v0_beam_vsync_seen(&vs, 16683u, sync + off);
            uint64_t seen = i == 30 ? sync + off : sync + 60u, edge = v0_beam_vsync_edge(&vs);
            assert(edge <= seen);
            if (i > 8) assert(vs.stable >= 4u && (edge - sync < 200u || edge + 16683u - sync < 200u));
        }
    }
    /* A front that races from a large lead is not given up because the clock fit drifts. */
    struct rk_beam_pacer wide = {0};
    rk_beam_pacer_init(&wide);
    rk_beam_pacer_set_phaselock(&wide, 1);
    assert(rk_beam_base_aim(&wide) == 1200);
    rk_beam_set_margin(&wide, 400);
    assert(wide.aim_lead_us == 400 && rk_beam_write_guard(&wide) > RK_BEAM_POST_FLUSH_LEAD_US);
    wide.phase_aligned = 1;
    for (unsigned i = 0; i < 12; ++i) {
        rk_beam_pacer_note_late_field(&wide, 300);
        rk_safe_window(&wide, 16683);
    }
    assert(wide.aim_lead_us == 400 + RK_BEAM_ADAPT_UP_STEP);
    rk_beam_set_margin(&wide, 400);
    assert(wide.aim_lead_us == 600);
    rk_beam_pacer_reset_signal(&wide);
    assert(wide.aim_lead_us == 400);
    rk_beam_set_margin(&wide, 1200);
    assert(wide.aim_lead_us == 1200 && rk_beam_write_guard(&wide) == RK_BEAM_ACTIVE_LEAD_US);
    wide.pll_fit_ppm = 59.0;
    wide.phase_aligned = 1;
    int32_t most = rk_safe_max_lead(&wide, 16683);
    wide.pll_fit_ppm = 61.0;
    assert(rk_safe_max_lead(&wide, 16683) == most);
    wide.phase_aligned = 0;
    assert(rk_safe_max_lead(&wide, 16683) < 16683 / 2 + 1000);
    /* A fade at the start of a field keeps the camera's rate, a lasting loss does not. */
    uint32_t unlocked = 0;
    assert(!rk_beam_rate_expired(&unlocked, 1));
    for (unsigned i = 0; i < RK_BEAM_HOLD_FIELDS; ++i) assert(!rk_beam_rate_expired(&unlocked, 0));
    assert(rk_beam_rate_expired(&unlocked, 0) && rk_beam_rate_expired(&unlocked, 0));
    assert(!rk_beam_rate_expired(&unlocked, 1) && !unlocked);
    V0.timing_ready = 1;
    V0H.timing_set = set_timing;
    V0H.timing_get = get_timing;
    for (unsigned h = 240; h <= 288; h += 48) {
        struct v0_beam_state safe = { .clock_fd = 10, .mode = 2 };
        struct rk_beam_ring sr = {0};
        unsigned period = h == 240 ? 16683 : 20000;
        simulate_safe(period);
        uint32_t wait = rk_safe_start_wait(100u, UINT32_MAX - 899u, period * 1000u,
                                           h, 1200u, 350u, RK_BEAM_LOCK_AIM_US);
        assert(wait < period);
        assert((wait + 1000u + 350u + 16u * period / 1200u) % period == RK_BEAM_LOCK_AIM_US);
        assert(!rk_safe_start_wait(100000u, 1u, period * 1000u, h, 1200u, 0u, RK_BEAM_LOCK_AIM_US));
        assert(!rk_safe_start_wait(1000u, 999u, period * 1000u, 528u - h, 1200u, 0u, RK_BEAM_LOCK_AIM_US));
        writes_count = restores = 0;
        rk_beam_pacer_init(&safe.pacer);
        rk_beam_pacer_set_pll(&safe.pacer, 1);
        assert(v0_beam_fixed_start(&safe, h));
        assert(safe.set_h * (uint64_t)safe.set_v * 1000 / RK_BEAM_PIXEL_KHZ >= period - 1);
        assert(safe.set_h * (uint64_t)safe.set_v * 1000 / RK_BEAM_PIXEL_KHZ <= period + 1);
        safe.clock.period_us = period;
        for (int sign = -1; sign <= 1; sign += 2) {
            safe.pacer.last_third_lead = RK_BEAM_AIM_LEAD_US + sign * 5500;
            safe.pacer.need_phase_sync = 1;
            v0_beam_handle_window_decision(&safe, &sr, h);
            assert(!safe.pacer.need_phase_sync && !safe.pacer.phase_aligned);
            assert(sign * safe.pacer.pll_trim_ppm == RK_BEAM_PLL_MOST_PPM);
        }
        safe.pll_trim_req = 100.0;
        safe.hold_ppm = -15.0;
        safe.phase_sample_us = 1000000u;
        assert(v0_beam_trim_target(&safe, 1600000u) == 100.0);
        assert(v0_beam_trim_target(&safe, 2300000u) == -15.0);
        struct v0_standard_watch watch = {0};
        unsigned other = 528 - h;
        uint32_t ns = other == 288 ? 20000000u : 16683333u;
        for (unsigned i = 1; i < 40; ++i) {
            assert(v0_confirm_standard(&watch, h, other, ns, 1, i * 20000u) == h);
            assert(v0_confirm_standard(&watch, h, other, 0, i, i * 20000u) == h);
        }
        for (unsigned i = 1; i <= 16; ++i)
            assert(v0_confirm_standard(&watch, h, other, ns, i + 50, 900000u + i * 20000u)
                   == (i == 16 ? other : h));
        unsigned heights[] = {h, 0, 528 - h, h};
        for (unsigned i = 0; i < 4; ++i) {
            g_msg_r = g_msg_w = 0;
            g_now_us = 10000000u * (i + 1);
            push_clock_msg(g_now_us - 10, period);
            sr.field_ns = heights[i] ? period * 1000 : 0;
            sr.reset++;
            v0_beam_update(&safe, &sr, heights[i]);
            assert(!safe.pending_op && !safe.cooldown_until);
            assert(safe.tracing == (heights[i] == h));
        }
        v0_beam_disarm(&safe, &sr, 1, 1);
        assert(writes_count == 1 && !restores && !sr.panel_syncs);
    }
    struct rk_beam_pacer route;
    rk_beam_pacer_init(&route);
    route.pll_fit_ppm = 40;
    route.last_third_lead = 8600;   /* can be raced at once: down */
    assert(rk_safe_predict(&route, 16683, 0) == 100.0);
    route.acquisition_dir = 0;
    route.last_third_lead = 14000;  /* too close to the scan before: the short way up */
    assert(rk_safe_predict(&route, 16683, 0) == -100.0);
    route.phase_aligned = 1;
    route.last_third_lead = 1600;
    assert(rk_safe_predict(&route, 16683, 40) == 40.0);
    /* Racing at a large lead: always down, never up through the scan. */
    route.last_third_lead = 13000;
    route.pll_trim_ppm = 0;
    assert(rk_safe_predict(&route, 16683, 40) == RK_BEAM_PLL_MOST_PPM);
    route.phase_aligned = 0;
    route.pll_fit_ppm = 0;
    assert(rk_safe_max_lead(&route, 16683) == 13383 && rk_safe_max_lead(&route, 20000) == 16700);
    /* The menu's larger trim, at most what the PLL has room for. */
    route.last_third_lead = 13000;
    route.phase_aligned = 1;
    route.pll_most_ppm = 300;
    assert(rk_safe_predict(&route, 16683, 40) == 300.0);
    route.phase_aligned = 0;
    route.pll_most_ppm = 0;
    assert(rk_pll_trim_room(99.0, 0.5) == 300.0);
    assert(rk_pll_trim_room(99.0, 0.98) > 200.0 && rk_pll_trim_room(99.0, 0.98) < 200.1);
    route.pll_fit_ppm = 80;   /* hardly any pull left to come down with */
    assert(rk_safe_max_lead(&route, 16683) == 16683 / 2 + 1000);

    /* One late field in twelve does not raise the margin; three do. */
    struct rk_beam_pacer hic;
    rk_beam_pacer_init(&hic);
    hic.phase_aligned = 1;
    for (unsigned i = 0; i < 48; ++i) {
        rk_beam_pacer_begin_field(&hic);
        hic.cur_has_obs = 1;
        hic.cur_min_lead = 1600;
        if (i % 12 == 5) rk_beam_pacer_note_late_field(&hic, 100);
        rk_safe_window(&hic, 16683);
        assert(hic.phase_aligned && hic.aim_lead_us == RK_BEAM_AIM_LEAD_US);
    }
    for (unsigned i = 0; i < 4; ++i) {
        rk_beam_pacer_begin_field(&hic);
        hic.cur_has_obs = 1;
        hic.cur_min_lead = 1600;
        if (i < 3) rk_beam_pacer_note_late_field(&hic, 100);
        rk_safe_window(&hic, 16683);
    }
    assert(hic.phase_aligned && hic.aim_lead_us == RK_BEAM_AIM_LEAD_US + RK_BEAM_ADAPT_UP_STEP);
    assert(v0_scaler_margin(240, 1178, 16683333) == 197);
    assert(v0_scaler_margin(288, 1171, 20000000) == 205);

    struct rk_beam_ring measured = {.field_ns = 16682666u, .first_ready_us = 990000u};
    struct v0_beam_state startup = {.startup_ring = &measured};
    g_now_us = 1000000u;
    writes_count = 0;
    assert(v0_beam_fixed_start(&startup, 240));
    assert(startup.set_h == 3362 && startup.set_v == 1179 && writes_count == 1);
    g_now_us += 100000;
    assert(v0_beam_fixed_start(&startup, 240));
    assert(startup.set_h == 3365 && startup.set_v == 1178 && writes_count == 2);
    V0.timing_ready = 0;
    g_now_us = 0;
    /* 1. Large +10ms PLL-locked offset triggers resync within 2 windows (~1.2s) instead of 80s slew,
     *    while +3.5ms stays blink-free on PLL slew. */
    struct rk_beam_pacer p;
    rk_beam_pacer_init(&p);
    rk_beam_pacer_set_pll(&p, 1);
    p.phase_aligned = 1u;
    struct rk_beam_clock clk = { .edge_us = 2000000u, .period_us = 20000u, .total_rows = 1280u, .blank_rows = 16u };
    uint64_t r0 = rk_beam_row_time(&clk, 0u, 0u);

    for (unsigned w = 0u; w < 5u; w++) {
        for (unsigned f = 0u; f < RK_BEAM_WINDOW_FIELDS; f++) {
            rk_beam_pacer_begin_field(&p);
            uint64_t st = clk.edge_us + (uint64_t)(w * 30u + f + 1u) * clk.period_us + r0;
            rk_beam_pacer_observe_row(&p, &clk, 0u, st - 3500u);
            rk_beam_pacer_finish_field(&p, clk.period_us);
        }
        assert(!p.need_phase_sync && p.pll_trim_ppm > 0.0);
    }

    for (unsigned w = 0u; w < 2u; w++) {
        for (unsigned f = 0u; f < RK_BEAM_WINDOW_FIELDS; f++) {
            rk_beam_pacer_begin_field(&p);
            uint64_t st = clk.edge_us + (uint64_t)(w * 30u + f + 1u) * clk.period_us + r0;
            rk_beam_pacer_observe_row(&p, &clk, 0u, st - 10000u);
            rk_beam_pacer_finish_field(&p, clk.period_us);
        }
    }
    assert(p.need_phase_sync == 1u);

    /* 2. Adaptive aim tightens every RK_BEAM_ADAPT_DOWN_WINDOWS (6, much faster than 20) and resets cleanly */
    assert(RK_BEAM_ADAPT_DOWN_WINDOWS == 6u);
    rk_beam_pacer_set_aim(&p, RK_BEAM_AIM_LEAD_US + 600);
    rk_beam_pacer_reset_signal(&p);
    assert(p.aim_lead_us == RK_BEAM_AIM_LEAD_US);

    /* 3. Missed active write deadline feeds note_late_field (widens aim) WITHOUT aborting the field */
    static struct rk_nv12_frame slots[RK_BEAM_CANVAS_SLOTS];
    v0_buf_t front = { .y = &g_pixels[2] };
    struct rk_beam_ring ring = {0};
    ring.slot_gen[0] = 1u;
    struct v0_beam_state beam = {0};
    v0_beam_start_mode(&beam, 0, 2, 1200, NULL);
    beam.clock_fd = 10;
    beam.frames = slots;
    beam.front = &front;
    beam.pacer.phase_aligned = 1u;

    const uint32_t T = 16683u;
    uint64_t edge = 1000000u;
    int32_t init_aim = beam.pacer.aim_lead_us;
    g_msg_r = 0; g_msg_w = 0;
    push_clock_msg(edge, T);
    edge += T;
    /* Run one field of 30 stripes where stripe [8..16) misses active write lead (edge + 400us)
     * while remaining stripes are timely: field still completes (`shown == 1`) AND pacer widens aim! */
    for (uint16_t r = 0u; r < 240u; r += 8u) {
        g_now_us = (r == 8u) ? (edge + 400u) : ((edge - 1800u) + (uint64_t)r * T / 240u);
        push_stripe(&ring, 1u, r, r + 8u, 240u, 1u, 1u);
        v0_beam_update(&beam, &ring, 240u);
    }
    assert(g_scale_calls == 30u);
    assert(ring.shown == 1u);
    assert(ring.late_stripes >= 1u);
    assert(beam.pacer.window_lates == 1u);
    assert(g_bars_drawn == 1620u && g_flushed == 1620u);

    /* Finish window cleanly -> window_lates triggers +RK_BEAM_ADAPT_UP_STEP */
    for (uint32_t f = 2u; f <= RK_BEAM_WINDOW_FIELDS; f++) {
        edge += T;
        g_msg_r = 0; g_msg_w = 0;
        push_clock_msg(edge - T, T);
        for (uint16_t r = 0u; r < 240u; r += 8u) {
            g_now_us = (edge - 1800u) + (uint64_t)r * T / 240u;
            push_stripe(&ring, f, r, r + 8u, 240u, 1u, 1u);
            v0_beam_update(&beam, &ring, 240u);
        }
    }
    assert(beam.pacer.aim_lead_us == init_aim + RK_BEAM_ADAPT_UP_STEP);
    /* The same front all along: its side bars stood already. Another width moves them. */
    assert(g_bars_drawn == 1620u && g_flushed == 1620u);
    v0_width = 1440;
    for (unsigned i = 0; i < 2; ++i) {
        assert(v0_beam_scale_stripe(&beam, &ring, &front, 99, 1, 1, 240, 240, 0, 0, 1080, 0, 540));
        assert(g_bars_drawn == 3240u && g_flushed == 3240u);
    }
    v0_width = 1920;
    g_bars_drawn = g_flushed = 0;

    /* 4. Seamless 3-state handover (Whole -> Arming -> Racing):
     *    - While front is NOT yet confirmed on display, Arming stages full live fields instead of freezing.
     *    - As soon as display confirms front (edge_us > arming_push_us), Racing begins immediately at row == 0
     *      with zero 2*period_us stall.
     *    - Sustained unconfirmed Arming (>250ms) cleanly releases back to Whole-field. */
    struct rk_beam_ring hring = {0};
    hring.slot_gen[0] = 1u;
    struct v0_beam_state hbeam = {0};
    v0_beam_start_mode(&hbeam, 0, 2, 1200, NULL);
    hbeam.clock_fd = 10;
    hbeam.frames = slots;
    hbeam.pacer.phase_aligned = 1u;
    hbeam.front = &front;
    hbeam.handover = V0_BEAM_ARMING;
    hbeam.arming_push_us = 2000000u;
    g_allow_stage = 1;
    g_stage_pushes = 0;
    g_scale_calls = 0;

    /* Field 1: VSync hasn't flipped past arming_push_us yet (edge == 2000000) -> stays in ARMING & stages live frame! */
    g_mock_front_active = 0;
    g_msg_r = 0; g_msg_w = 0;
    push_clock_msg(2000000u, T);
    for (uint16_t r = 0u; r < 240u; r += 8u) {
        g_now_us = (2000000u + T - 1800u) + (uint64_t)r * T / 240u;
        push_stripe(&hring, 1u, r, r + 8u, 240u, 1u, 1u);
        v0_beam_update(&hbeam, &hring, 240u);
    }
    assert(hbeam.handover == V0_BEAM_ARMING);
    assert(g_stage_pushes == 1u);
    assert(hring.shown == 1u);

    /* Field 2 (~2ms after push, well under old 2*T=33.4ms wait!): VSync confirms front -> enters RACING immediately at row==0! */
    g_mock_front_active = 1;
    uint64_t next_edge = hbeam.arming_push_us + 2000u;
    g_msg_r = 0; g_msg_w = 0;
    push_clock_msg(next_edge, T);
    uint64_t race_edge = next_edge + T;
    for (uint16_t r = 0u; r < 240u; r += 8u) {
        g_now_us = (race_edge - 1800u) + (uint64_t)r * T / 240u;
        push_stripe(&hring, 2u, r, r + 8u, 240u, 1u, 1u);
        v0_beam_update(&hbeam, &hring, 240u);
    }
    assert(hbeam.handover == V0_BEAM_RACING);
    assert(hring.shown == 2u);
    assert(g_stage_pushes == 1u); /* Field 2 went directly to beam front, not stage! */
    /* It is the buffer field 1 was staged in, by this worker. */
    assert(hbeam.front == &g_stage_pool[0] && hbeam.bars_dst == hbeam.front->y && g_bars_drawn == 1620u);

    /* A real late stripe costs its own rows: the front, the fit and the window stay, and the
     * stripes after it are written in the same field. */
    hbeam.fixed_height = 240;
    hring.field_ns = 16683333;
    hbeam.pacer.pll_locked = 1;
    hbeam.pacer.pll_fit_ppm = 17;
    hbeam.pacer.window_count = 6;
    unsigned before = g_scale_calls;
    v0_buf_t *raced = hbeam.front;
    g_msg_r = g_msg_w = 0;
    push_clock_msg(race_edge, T);
    for (unsigned r = 0; r < 240; r += 8) {
        g_now_us = r == 8 ? race_edge + T + 400u : race_edge + T - 1800u + r * 63556u / 1000u;
        push_stripe(&hring, 3, r, r + 8, 240, 1, 1);
        v0_beam_update(&hbeam, &hring, 240);
    }
    assert(raced && hbeam.front == raced && hbeam.handover == V0_BEAM_RACING);
    assert(g_scale_calls == before + 29 && hring.late_stripes == 1);
    assert(hbeam.pacer.phase_aligned && hbeam.pacer.window_count == 7);
    assert(hbeam.pacer.pll_fit_ppm == 17 && hbeam.pacer.aim_lead_us == RK_BEAM_AIM_LEAD_US);
    assert(!rk_beam_lost_total(&hring));

    /* A whole field pushed over the front: the stripes would go into a hidden buffer. */
    g_mock_front_covered = 1;
    race_edge += T;
    g_msg_r = g_msg_w = 0;
    push_clock_msg(race_edge, T);
    g_now_us = race_edge + T - 1800u;
    push_stripe(&hring, 4, 0, 8, 240, 1, 1);
    v0_beam_update(&hbeam, &hring, 240);
    assert(!hbeam.front && hbeam.seed && hring.lost[RK_BEAM_LOST_COVERED] == 1);
    g_mock_front_covered = 0;

    /* Acquisition shows each staged field once; the last one becomes the front. */
    hbeam.seed = 0;
    hbeam.pacer.phase_aligned = 0;
    hbeam.pacer.window_count = 6;
    for (unsigned i = 0; i < 6; ++i) hbeam.pacer.window_leads[i] = 1600;
    for (unsigned f = 5; f <= 10; ++f) {
        race_edge += T;
        g_msg_r = g_msg_w = 0;
        push_clock_msg(race_edge, T);
        for (unsigned r = 0; r < 240; r += 8) {
            g_now_us = race_edge + T - 1800u + r * 63556u / 1000u;
            push_stripe(&hring, f, r, r + 8, 240, 1, 1);
            v0_beam_update(&hbeam, &hring, 240);
        }
        assert(!hbeam.seed && g_stage_pushes == f - 3 && hring.shown == f - 1);
        /* a borrowed buffer holds anything, also when this worker had it two fields ago */
        assert(g_bars_drawn == 1620u * (f - 3) && g_flushed == g_bars_drawn);
        assert(v0_beam_field_shown(&hbeam, &hring, 1) && !v0_beam_field_shown(&hbeam, &hring, 2));
        assert(!!hbeam.front == (f == 10));
        assert(hbeam.handover == (f == 10 ? V0_BEAM_ARMING : V0_BEAM_WHOLE));
    }
    assert(hbeam.pacer.window_count == 8 && !hring.panel_syncs);
    uint32_t aged = 0;
    for (unsigned i = 0; i < RK_BEAM_AGE_BINS; ++i) aged += hring.age_hist[i];
    assert(aged > 0);
    /* The slot went back to the decoder: its next field is not the shown one. */
    hring.slot_gen[0]++;
    assert(!v0_beam_field_shown(&hbeam, &hring, 1));
    hring.slot_gen[0]--;
    /* In phase no VSync falls between that push and the next field's first stripe. Racing still
     * starts on that very field, ahead of the VSync that latches the front. */
    g_mock_front_active = 0;
    race_edge += T;
    g_msg_r = g_msg_w = 0;
    push_clock_msg(race_edge, T);
    for (unsigned r = 0; r < 240; r += 8) {
        g_now_us = race_edge + T - 1800u + r * 63556u / 1000u;
        push_stripe(&hring, 11, r, r + 8, 240, 1, 1);
        v0_beam_update(&hbeam, &hring, 240);
        assert(hbeam.handover == V0_BEAM_RACING);
    }
    assert(g_stage_pushes == 7 && hring.shown == 10);
    assert(g_bars_drawn == 1620u * 7);
    /* A push too close to that VSync to be latched by it still waits. */
    hbeam.handover = V0_BEAM_ARMING;
    race_edge += T;
    hbeam.arming_started_us = hbeam.arming_push_us = race_edge + T - 500u;
    g_msg_r = g_msg_w = 0;
    push_clock_msg(race_edge, T);
    g_now_us = race_edge + T - 1800u;
    push_stripe(&hring, 12, 0, 8, 240, 1, 1);
    v0_beam_update(&hbeam, &hring, 240);
    assert(hbeam.handover == V0_BEAM_ARMING);
    v0_beam_release_front(&hbeam);
    g_mock_front_active = 1;
    hbeam.fixed_height = 0;
    /* Stalled Arming (>250ms from arming_started_us, even with fresh stage pushes advancing
     * arming_push_us) must still trigger the watchdog and release back to Whole-field cleanly. */
    hbeam.front = &front;
    hbeam.handover = V0_BEAM_ARMING;
    hbeam.arming_started_us = 3000000u;
    hbeam.arming_push_us = 3240000u; /* Recent stage push only 60ms ago, but arming started 300ms ago! */
    hbeam.completed_us = 3240000u;
    g_mock_front_active = 0;
    g_msg_r = 0; g_msg_w = 0;
    push_clock_msg(3000000u, T);
    g_now_us = 3300000u;
    v0_beam_update(&hbeam, &hring, 240u);
    assert(hbeam.front == NULL && hbeam.handover == V0_BEAM_WHOLE && hbeam.arming_started_us == 0);
    return 0;
}
""",
        encoding="utf-8",
    )
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra",
        f"-I{stubs}", f"-I{MOD}", f"-I{S2_DIR}",
        str(src), "-o", str(exe),
    ]
    if sys.platform != "win32":
        cmd.extend(["-D_GNU_SOURCE", "-lpthread"])
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"compile failed:\n{res.stdout}\n{res.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, f"binary failed ({run.returncode}):\n{run.stdout}\n{run.stderr}"


def test_live_receiver_continuous_no_fake_static_no_hold():
    daemon = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")
    vm = (MOD / "view_menu.h").read_text(encoding="utf-8")

    # Never synthesize fake PRNG static or artificially freeze the last locked picture on sync loss.
    assert "static_slot" not in daemon
    assert "LOCK_HOLD_MS" not in daemon
    assert "if (hold) return;" not in daemon
    assert "if (!S.locked) {" not in daemon
    # Unlocked raw decoded fields must still publish directly and report honest lock state on OSD.
    assert "int synced = ldi(&g_stream_synced);" in daemon
    assert "osd_state(osd, S.locked, S.std);" in daemon
    # Blocking center "No video" popup must stay disabled.
    assert "sc.novideo = 0;" in vm
