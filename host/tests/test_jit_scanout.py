"""Regression tests and discrete-event simulation for Issue #80:
Experimental frameless JIT scanout renderer on stock 100 Hz panel timing.
"""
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
            "typedef int pthread_cond_t;\n"
            "typedef int pthread_attr_t;\n"
            "struct sched_param { int sched_priority; };\n"
            "#define PTHREAD_MUTEX_INITIALIZER 0\n"
            "#define PTHREAD_COND_INITIALIZER 0\n"
            "#define SCHED_FIFO 1\n"
            "#define PTHREAD_CREATE_DETACHED 0\n"
            "static inline int pthread_mutex_init(pthread_mutex_t *m, const void *a){(void)m;(void)a;return 0;}\n"
            "static inline int pthread_mutex_destroy(pthread_mutex_t *m){(void)m;return 0;}\n"
            "static inline int pthread_mutex_lock(pthread_mutex_t *m){(void)m;return 0;}\n"
            "static inline int pthread_mutex_unlock(pthread_mutex_t *m){(void)m;return 0;}\n"
            "static inline int pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m){(void)c;(void)m;return 0;}\n"
            "static inline int pthread_cond_broadcast(pthread_cond_t *c){(void)c;return 0;}\n"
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
        (stubs / "dlfcn.h").write_text(
            "#pragma once\n#define RTLD_NOW 0\n#define RTLD_GLOBAL 0\n"
            "static inline void *dlopen(const char *p, int m){(void)p;(void)m;return 0;}\n"
            "static inline void *dlsym(void *h, const char *n){(void)h;(void)n;return 0;}\n",
            encoding="utf-8",
        )
        (stubs / "sys" / "file.h").write_text(
            "#pragma once\n#define LOCK_EX 2\n#define LOCK_NB 4\n"
            "static inline int flock(int fd, int op){(void)fd;(void)op;return 0;}\n",
            encoding="utf-8",
        )
    (stubs / "sys" / "system_properties.h").write_text(
        "#pragma once\n#define PROP_VALUE_MAX 92\n"
        "extern const char *test_build_id;\n"
        "static inline int __system_property_get(const char *k, char *v) {\n"
        "    if (k && !strcmp(k, \"ro.build.version.incremental\") && test_build_id) {\n"
        "        strcpy(v, test_build_id); return (int)strlen(v);\n"
        "    }\n"
        "    v[0] = 0; return 0;\n"
        "}\n",
        encoding="utf-8",
    )


def test_jit_scanout_scheduler_ownership_and_simulation(tmp_path):
    stubs = tmp_path / "stubs"
    _write_stubs(stubs)

    src = tmp_path / "test_jit.c"
    exe = tmp_path / ("test_jit.exe" if sys.platform == "win32" else "test_jit")
    src.write_text(
        r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

const char *test_build_id = "38460";

#ifdef _WIN32
#include <BaseTsd.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <time.h>
typedef SSIZE_T ssize_t;
static inline int pipe(int fds[2]) { (void)fds; return -1; }
static inline int usleep(unsigned u) { (void)u; return 0; }
#define EFD_NONBLOCK 0
#define EFD_CLOEXEC 0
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

#include "video0_plane.h"
#include "video0_jit.h"

static uint8_t g_dst_y[V0_PANEL_H][2048];
static uint8_t g_dst_uv[V0_PANEL_H / 2][2048];

int main(void) {
    /* Version cache and sparse iteration: no lost newest generation, including
     * an interrupted snapshot and the final PAL band. */
    /* Only bridge a bounded hole, with luma and interleaved chroma from this field. */
    static struct rk_nv12_pixels repair;
    uint8_t rows[288] = {1,1,0,0,1,1};
    const unsigned w = RK_CANVAS_WIDTH;
    memset(repair.y + w, 30, w);
    memset(repair.y + 4*w, 90, w);
    memset(repair.uv, 64, w);
    memset(repair.uv + 2*w, 100, w);
    repair.uv[1] = 160;
    assert(!rk_canvas_bridge_pair(&repair, rows, 240, 0));
    assert(!rk_canvas_bridge_pair(&repair, rows, 240, 238));
    assert(!rk_canvas_bridge_pair(&repair, rows, 288, 286));
    assert(rk_canvas_bridge_pair(&repair, rows, 240, 2));
    assert(repair.y[2*w] == 50 && repair.y[4*w-1] == 70);
    assert(repair.uv[w] == 82 && repair.uv[w+1] == 130);
    assert(rk_jit_pair_ready(rows, 240, 2, 4));
    assert(!rk_canvas_bridge_pair(&repair, rows, 240, 2));
    rows[4] = rows[5] = 0;
    rows[6] = rows[7] = 1;
    assert(!rk_canvas_bridge_pair(&repair, rows, 288, 4)); /* never chain */
    rows[2] = rows[3] = 1;
    rows[4] = 1;
    assert(rk_canvas_bridge_pair(&repair, rows, 288, 4));
    assert(repair.y[4*w] == 90); /* preserve the good line */

    uint32_t pq20 = rk_canvas_pq(1, 256, -3) | RK_CANVAS_PQ_BW20;
    assert(rk_canvas_bw20(pq20) && !rk_canvas_bw20(rk_canvas_pq(1, 256, -3)));
    assert(rk_canvas_pq_level(pq20) == 256 && rk_canvas_pq_vshift(pq20) == -3);
    assert(!rk_canvas_bw20(RK_CANVAS_PQ_BW20));
    static struct rk_jit_ring meta;
    struct rk_jit_band local = {0};
    struct rk_jit_band src = { .slot = 1u, .row = 286u, .end = 288u, .height = 288u, .field = 1u };
    assert(!rk_jit_band_refresh(&meta, 143u, &local));
    rk_jit_band_write(&meta, 143u, &src);
    assert(rk_jit_band_refresh(&meta, 143u, &local) && local.gen == 1u);
    assert(!rk_jit_band_refresh(&meta, 143u, &local) && local.gen == 1u);
    __atomic_store_n(&meta.bands[143].seq, 3u, __ATOMIC_RELAXED);
    assert(!rk_jit_band_refresh(&meta, 143u, &local) && !local.gen);
    src.bw20 = 1;
    src.field = 2u;
    rk_jit_band_write(&meta, 143u, &src);
    assert(rk_jit_band_refresh(&meta, 143u, &local) && local.gen == 2u && local.field == 2u && local.bw20);
    uint32_t mask[RK_JIT_MASK_WORDS] = {0};
    rk_jit_pending_mark(mask, 31u);
    rk_jit_pending_mark(mask, 32u);
    rk_jit_pending_mark(mask, 143u);
    assert(rk_jit_pending_next(mask, 0u, 144u) == 31u);
    assert(rk_jit_pending_next(mask, 32u, 144u) == 32u);
    rk_jit_pending_clear(mask, 32u);
    assert(rk_jit_pending_next(mask, 32u, 144u) == 143u);
    assert(rk_jit_pending_next(mask, 32u, 120u) == 120u);

    /* Double buffer limits active owners, not allocation/retirement. */
    assert(v0_double_buffer_available());
    V0.buf[0].state = V0_QUEUED;
    assert(v0_double_buffer_available());
    V0.buf[1].state = V0_BEAM_FRONT;
    assert(!v0_double_buffer_available());
    V0.buf[1].state = V0_FREE;
    assert(v0_double_buffer_available());
    V0.buf[0].state = V0_FREE;
    /* Bit-exact cached horizontal coordinates for actual panel widths and 2x,
     * including interleaved chroma and vertical parity. */
    static uint8_t test_input[640u * 288u], ref_out[1920u * 1080u], map_out[1920u * 1080u];
    for (unsigned i = 0; i < sizeof(test_input); ++i) test_input[i] = (uint8_t)(i * 13u + i / 83u);
    struct v0_bilinear_map map = {0};
    for (unsigned widx = 0; widx < 3u; ++widx) {
        unsigned w = widx == 0 ? 1440u : (widx == 1 ? 1920u : 1280u);
        v0_bilinear_map_init(&map, w);
        assert(map.width == w && map.neon_valid);
        for (unsigned uv = 0; uv <= 1u; ++uv) {
            unsigned step = 1u + uv, count = 640u / step;
            const uint16_t *q = uv ? map.uv_q : map.y_q;
            for (unsigned x = 0; x < w; x += 16u) {
                const struct v0_bilinear_taps *t = &map.taps[uv][x / 16u];
                assert(t->offset <= 624u);
                for (unsigned i = 0; i < 16u; ++i) {
                    unsigned sx = q[(x+i)/step] >> 2;
                    if (sx >= count) sx = count - 1u;
                    unsigned sx1 = sx + 1u < count ? sx + 1u : sx;
                    assert(t->a[i] < 16u && t->b[i] < 16u);
                    assert(t->offset + t->a[i] == sx * step + i % step);
                    assert(t->offset + t->b[i] == sx1 * step + i % step);
                    assert(t->frac[i] == (q[(x+i)/step] & 3u));
                }
            }
            unsigned H = 288u >> uv;
            for (int shift = -3; shift <= 3; shift += 3) {
                v0_vshift = shift;
                v0_resample_bilinear(w, test_input, H, H, 36u, 48u, uv, ref_out, 1920u, NULL, NULL, NULL);
                v0_resample_bilinear_cached(w, test_input, H, 0u, H, 36u, 48u, uv, map_out, 1920u, NULL, NULL, NULL, &map);
                assert(!memcmp(ref_out + 36u * 1920u, map_out + 36u * 1920u, 12u * 1920u));
                /* Cross-band persistent bilinear row cache matches uncached bilinear bit-for-bit. */
                struct v0_bilinear_rows bcache;
                v0_bilinear_rows_reset(&bcache);
                memset(map_out, 0, sizeof map_out);
                v0_resample_bilinear_with_cache(w, test_input, H, 0u, H, 36u, 42u, uv, map_out, 1920u, NULL, NULL, NULL, &map, &bcache, 1u);
                v0_resample_bilinear_with_cache(w, test_input, H, 0u, H, 42u, 48u, uv, map_out, 1920u, NULL, NULL, NULL, &map, &bcache, 1u);
                assert(!memcmp(ref_out + 36u * 1920u, map_out + 36u * 1920u, 12u * 1920u));
                /* A growing JIT source clamps to the actual published row;
                 * repeated cached rows must not read future pixels. */
                unsigned avail = 11u;
                v0_resample_bilinear(w, test_input, H, avail, 0u, 72u, uv, ref_out, 1920u, NULL, NULL, NULL);
                v0_resample_bilinear_cached(w, test_input, H, 0u, avail, 0u, 72u, uv, map_out, 1920u, NULL, NULL, NULL, &map);
                assert(!memcmp(ref_out, map_out, 72u * 1920u));
            }
        }
    }
    /* Poison unavailable rows: causal sampling may only use the published pair,
     * even if output geometry normally samples earlier/later source lines. */
    memset(test_input, 0xEE, sizeof test_input);
    memset(test_input + 10u*640u, 81, 2u*640u);
    for (unsigned widx = 0; widx < 3u; ++widx) {
        unsigned w = widx == 0 ? 1440u : (widx == 1 ? 1920u : 1280u);
        v0_bilinear_map_init(&map, w);
        memset(map_out, 0, sizeof map_out);
        v0_resample_causal(w, test_input, 288u, 10u, 12u, 35u, 50u, 0u,
                           map_out, 1920u, NULL, NULL, NULL, &map);
        for (unsigned y = 35; y < 50; ++y)
            for (unsigned x = 0; x < w; ++x)
                assert(map_out[y*1920u + (1920u-w)/2u+x] == 81u);
        assert(map_out[34u*1920u+500u] == 0u && map_out[50u*1920u+500u] == 0u);
        for (unsigned x = 0; x < 640u; x += 2u) {
            test_input[10u*640u+x] = 90u;
            test_input[10u*640u+x+1u] = 166u;
        }
        v0_resample_causal(w, test_input, 144u, 10u, 11u, 35u, 50u, 1u,
                           map_out, 1920u, NULL, NULL, NULL, &map);
        for (unsigned y = 35; y < 50; ++y)
            for (unsigned x = 0; x < w; ++x)
                assert(map_out[y*1920u + (1920u-w)/2u+x] == (x&1u ? 166u : 90u));
        memset(test_input + 10u*640u, 81, 2u*640u);
    }
    v0_vshift = 0;
    assert(rk_jit_cost_bound_us(180u, 90u) == 260u);
    assert(rk_jit_cost_bound_us(180u, 600u) == 680u);
    assert(rk_jit_cost_bound_us(180u, UINT32_MAX) == UINT32_MAX);
    /* Preemption outliers are capped and decay back toward normal span cost. */
    uint32_t peak = 0u, ema = 80u;
    rk_jit_cost_sample(&peak, &ema, 7500u, RK_JIT_COST_CAP_US);
    assert(peak == RK_JIT_COST_CAP_US);
    for (unsigned i = 0; i < 120u; ++i)
        rk_jit_cost_sample(&peak, &ema, 80u, RK_JIT_COST_CAP_US);
    assert(peak < 400u && ema < 120u);
    /* Incomplete source rows and support must not publish a stale slot. */
    uint8_t written[288] = {0};
    written[0] = written[1] = 1u;
    assert(rk_jit_rows_ready(written, 288u, 0u, 2u));
    written[3] = 1u;
    assert(!rk_jit_rows_ready(written, 288u, 2u, 4u));
    written[2] = 1u;
    assert(rk_jit_rows_ready(written, 288u, 2u, 4u));
    written[4] = written[5] = 1u;
    written[0] = 0u;
    assert(!rk_jit_rows_ready(written, 288u, 4u, 6u));
    assert(rk_jit_pair_ready(written, 288u, 4u, 6u));
    written[5] = 0u;
    assert(!rk_jit_pair_ready(written, 288u, 4u, 6u));
    written[5] = 1u;
    written[0] = 1u;
    assert(rk_jit_rows_ready(written, 288u, 4u, 6u));
    /* 1. Dekker zero-copy pin safety between rk_canvas_reserve and jit.reader_slot */
    static struct rk_canvas_shared shared;
    uint32_t reserved[RK_CANVAS_SLOTS] = {0};
    shared.jit.reader_slot = 1u;
    unsigned got = rk_canvas_reserve(&shared, reserved);
    assert(got != 1u && got >= 2u);
    rk_canvas_release_slot(reserved, got);
    shared.jit.reader_slot = 0u;

    /* 2. G3 vs N3 qualification & read-only timing invariance */
    struct v0_jit_state jit;
    test_build_id = "29024";
    v0_jit_start(&jit, &shared.jit);
    assert(!jit.g3_qualified && shared.jit.enabled == 0u);
    v0_jit_stop(&jit, &shared.jit);

    test_build_id = "38460";
    v0_jit_start(&jit, &shared.jit);
    assert(jit.g3_qualified && shared.jit.enabled == 1u);
    v0_jit_stop(&jit, &shared.jit);

    /* 3. Deadline-aware bilinear fallback produces accurate span pixels when bicubic slack is tight */
    struct rk_beam_clock clk = { .edge_us = 1000000u, .period_us = 10000u, .total_rows = 1092u, .blank_rows = 12u };
    unsigned top = 500u, bot = 520u;
    uint64_t next_scan = rk_beam_row_time(&clk, 1010000u, top);
    /* Place now such that cubic (220us) violates guard, while bilinear (70us) fits cleanly */
    uint64_t guard = RK_JIT_PREFETCH_GUARD_US + RK_JIT_JITTER_BASE_US;
    uint64_t dl = next_scan - guard;
    struct rk_jit_opportunity opp = {0};
    assert(rk_jit_safe_opportunity(&clk, dl - 100u, top, bot, 220u, 70u, RK_JIT_JITTER_BASE_US, &opp) == 1);
    assert(opp.safe_now == 1 && opp.use_bilinear == 1 && opp.edge_us == 1010000u);
    assert(rk_jit_safe_opportunity_tiers(&clk, dl - 100u, top, bot, 220u, 150u, 70u, 0,
                                         RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.safe_now && opp.edge_us == 1010000u && opp.quality == RK_JIT_CAUSAL);
    assert(rk_jit_safe_opportunity_tiers(&clk, dl - 500u, top, bot, 220u, 150u, 70u, 1,
                                         RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.safe_now && opp.quality == RK_JIT_CAUSAL);
    assert(rk_jit_safe_opportunity_tiers(&clk, dl - 500u, top, bot, 220u, 150u, 70u, 0,
                                         RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.quality == RK_JIT_CUBIC);
    assert(rk_jit_safe_opportunity_tiers(&clk, dl - 50u, top, bot, 220u, 150u, 70u, 0,
                                         RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.edge_us == 1020000u && !opp.safe_now);
    /* Early VSync wakeup (edge_us slightly ahead of now_us) remains a valid clock. */
    struct rk_beam_clock ahead_clk = clk;
    ahead_clk.edge_us = 1010000u;
    assert(rk_jit_safe_opportunity_tiers(&ahead_clk, 1009750u, 800u, 820u, 220u, 150u, 70u, 0,
                                         RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.safe_now == 1 && opp.edge_us == 1010000u);
    assert(!rk_jit_safe_opportunity_tiers(&ahead_clk, 999000u, 800u, 820u, 220u, 150u, 70u, 0,
                                          RK_JIT_JITTER_BASE_US, &opp));

    /* Pin/selection overhead may consume the initially selected tier's slack.
     * The final admission must fall back in the same window, never upgrade,
     * and still decline when no tier fits. */
    enum rk_jit_quality admitted;
    uint32_t admitted_cost;
    assert(rk_jit_fit_quality(RK_JIT_CUBIC, 150u, 220u, 150u, 70u, &admitted, &admitted_cost));
    assert(admitted == RK_JIT_BILINEAR && admitted_cost == 150u);
    assert(rk_jit_fit_quality(RK_JIT_BILINEAR, 100u, 220u, 150u, 70u, &admitted, &admitted_cost));
    assert(admitted == RK_JIT_CAUSAL && admitted_cost == 70u);
    assert(rk_jit_fit_quality(RK_JIT_BILINEAR, 300u, 220u, 150u, 70u, &admitted, NULL));
    assert(admitted == RK_JIT_BILINEAR);
    assert(rk_jit_fit_quality(RK_JIT_CAUSAL, 300u, 220u, 150u, 70u, &admitted, NULL));
    assert(admitted == RK_JIT_CAUSAL);
    assert(!rk_jit_fit_quality(RK_JIT_BILINEAR, 69u, 220u, 150u, 70u, &admitted, NULL));
    assert(!rk_jit_fit_quality(RK_JIT_CAUSAL, 100u, 220u, 150u, UINT32_MAX, &admitted, NULL));

    struct rk_jit_band fixed = { .bw20 = 1u };
    /* 20 MHz prefers fast bilinear, falling back to causal on tight slack or pair_only. */
    fixed.pair_only = 0;
    assert(rk_jit_band_window(&fixed, &clk, dl - 300u, top, bot,
                              220u, 150u, 40u, RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.safe_now && opp.quality == RK_JIT_BILINEAR);
    assert(rk_jit_band_window(&fixed, &clk, dl - 100u, top, bot,
                              220u, 150u, 40u, RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.safe_now && opp.quality == RK_JIT_CAUSAL);
    fixed.pair_only = 1;
    assert(rk_jit_band_window(&fixed, &clk, dl - 300u, top, bot,
                              220u, 150u, 40u, RK_JIT_JITTER_BASE_US, &opp));
    assert(opp.safe_now && opp.quality == RK_JIT_CAUSAL);

    static struct rk_nv12_pixels src_px;
    memset(src_px.y, 180, sizeof(src_px.y));
    memset(src_px.uv, 112, sizeof(src_px.uv));
    memset(g_dst_y, 0, sizeof(g_dst_y));
    memset(g_dst_uv, 0, sizeof(g_dst_uv));
    memset(src_px.y, 0, 24u * 640u);
    memset(src_px.uv, 0, 12u * 640u);
    v0_scale_nv12_span_bilinear(src_px.y, src_px.uv, 240u, 24u, 40u,
                                108u, 144u, 54u, 72u,
                                &g_dst_y[0][0], &g_dst_uv[0][0], 2048u);
    assert(g_dst_y[108][500] == 180 && g_dst_uv[54][500] == 112);
    assert(g_dst_y[120][500] == 180 && g_dst_uv[60][500] == 112);
    assert(g_dst_y[107][500] == 0 && g_dst_y[144][500] == 0);

    /* 4. Out-of-order / cross-field execution + stale coalescing (never blocks FIFO on missing band 0) */
    memset(&shared, 0, sizeof(shared));
    test_build_id = "38460";
    v0_jit_start(&jit, &shared.jit);
    jit.frames = shared.frames;
    static v0_buf_t front_buf = { .y = &g_dst_y[0][0], .uv = &g_dst_uv[0][0], .stride = 2048u };
    jit.front = &front_buf;
    jit.active = 1;
    assert(!v0_jit_recent(&jit, 1000000u));
    jit.completed_us = 1000020u;
    assert(v0_jit_recent(&jit, 1000000u));
    assert(v0_jit_recent(&jit, 1500019u));
    assert(!v0_jit_recent(&jit, 1500020u));
    jit.active = 0;
    assert(!v0_jit_recent(&jit, 1000021u));
    jit.active = 1;
    jit.completed_us = 0;
    uint64_t base_us = v0_now_us();
    jit.clock = clk;
    /* Choose the middle of a safe post-scan window rather than relying on
     * the first few hundred microseconds after VSync on the host. */
    jit.clock.edge_us = base_us - 3000u;
    shared.beam.slot_gen[0] = 7u;
    memset(shared.frames[0].pixels.y, 200, sizeof(shared.frames[0].pixels.y));
    memset(shared.frames[0].pixels.uv, 128, sizeof(shared.frames[0].pixels.uv));
    /* Publish band 10 twice before band 0 ever arrives -> band 10 renders latest gen without waiting! */
    struct rk_jit_band b10 = { .field = 1u, .slot_gen = 7u, .slot = 1u, .row = 20u, .end = 24u, .height = 240u, .ready_us = base_us - 1000u };
    rk_jit_band_write(&shared.jit, 20u / RK_JIT_SPAN_ROWS_MIN, &b10);
    struct rk_jit_band superseded;
    assert(rk_jit_band_read(&shared.jit, 10u, &superseded));
    b10.field = 2u; b10.pair_only = 1u; b10.ready_us = base_us - 200u;
    rk_jit_band_write(&shared.jit, 20u / RK_JIT_SPAN_ROWS_MIN, &b10);
    assert(v0_jit_render_band(&jit, &shared.jit, &shared.beam, &superseded, 240u,
                              RK_JIT_CAUSAL, base_us + 10000u, base_us) == 0);
    assert(!shared.jit.reader_slot && !shared.jit.shown_spans && !g_dst_y[90][400]);
    assert(jit.stale_metadata_spans == 1u && !jit.stale_slot_spans && !jit.late_spans);
    v0_jit_update(&jit, &shared.jit, &shared.beam, 240u);
    assert(shared.jit.shown_spans == 1u && jit.causal_spans == 1u);
    assert(jit.rendered_gen[20u / RK_JIT_SPAN_ROWS_MIN] == 2u);
    assert(g_dst_y[90][400] > 0);
    assert(jit.output_rows == 18u && !v0_jit_take_output(&jit));
    /* Slightly future tracked edge does not trigger spurious clock loss in v0_jit_update. */
    jit.clock.edge_us = v0_now_us() + 250u;
    b10.field = 3u; b10.row = 180u; b10.end = 184u; b10.ready_us = v0_now_us() - 100u;
    rk_jit_band_write(&shared.jit, 180u / RK_JIT_SPAN_ROWS_MIN, &b10);
    unsigned shown_ahead = shared.jit.shown_spans;
    v0_jit_update(&jit, &shared.jit, &shared.beam, 240u);
    assert(shared.jit.shown_spans == shown_ahead + 1u);
    memset(&shared.jit.bands[180u / RK_JIT_SPAN_ROWS_MIN], 0, sizeof(shared.jit.bands[0]));
    jit.output_rows = 18u;
    jit.output_rows += 60u * V0_PANEL_H;
    assert(v0_jit_take_output(&jit) == 60u && jit.output_rows == 18u);
    jit.output_rows += V0_PANEL_H - 18u;
    assert(v0_jit_take_output(&jit) == 1u && !v0_jit_take_output(&jit));
    v0_jit_stop(&jit, &shared.jit);

    /* 5. Jitter and late writes retain the selected JIT front until a fresh safe edge. */
    test_build_id = "38460";
    v0_jit_start(&jit, &shared.jit);
    jit.clock = clk;
    jit.jitter_ema_us = RK_JIT_JITTER_MAX_US + 500u;
    jit.front = &front_buf;
    for (unsigned k = 0; k < 100u; k++) {
        jit.clock.edge_us = v0_now_us();
        v0_jit_update(&jit, &shared.jit, &shared.beam, 240u);
    }
    assert(jit.front == &front_buf && shared.jit.enabled && !shared.jit.fallback_frames);
    jit.active = 1;
    jit.frames = shared.frames;
    jit.jitter_ema_us = RK_JIT_JITTER_BASE_US;
    jit.resume_after_us = v0_now_us();
    jit.clock.edge_us = jit.resume_after_us - 1u;
    unsigned shown_before = shared.jit.shown_spans;
    v0_jit_update(&jit, &shared.jit, &shared.beam, 240u);
    assert(shared.jit.shown_spans == shown_before && jit.front == &front_buf);
    jit.resume_after_us = v0_now_us() - 4000u;
    jit.clock.edge_us = v0_now_us() - 3000u;
    v0_jit_update(&jit, &shared.jit, &shared.beam, 240u);
    assert(shared.jit.shown_spans == shown_before + 1u && jit.front == &front_buf);
    assert(!jit.resume_after_us && shared.jit.enabled);
    v0_jit_stop(&jit, &shared.jit);
    assert(!shared.jit.enabled && !jit.front);

    v0_jit_start(&jit, &shared.jit);
    jit.resume_after_us = v0_now_us();
#ifndef _WIN32
    int fds[2];
    assert(pipe(fds) == 0 && fcntl(fds[0], F_SETFL, O_NONBLOCK) == 0);
    jit.clock_fd = fds[0];
    struct v0_jit_clock_msg clock_sample = { .clock = clk };
    assert(write(fds[1], &clock_sample, sizeof clock_sample) == sizeof clock_sample);
#endif
    v0_jit_update(&jit, &shared.jit, &shared.beam, 240u);
    assert(shared.jit.enabled && !shared.jit.fallback_frames);
#ifndef _WIN32
    assert(read(fds[0], &clock_sample, sizeof clock_sample) < 0 && errno == EAGAIN);
    close(fds[1]);
#endif
    v0_jit_stop(&jit, &shared.jit);

    /* 6. Discrete-event simulation across PAL & NTSC, all phases (0..9ms), micro-stripes (2/4/8),
     *    dropped rows, CPU jitter, motion (SAD) and VTX signal loss -> verify 0 unsafe writes. */
    const unsigned span_opts[3] = { 2u, 4u, 8u };
    const unsigned heights[2] = { 240u, 288u };
    const uint32_t cam_periods[2] = { 16683u, 20000u };
    uint32_t global_hazards = 0u;
    for (int hi = 0; hi < 2; hi++) {
        unsigned H = heights[hi];
        uint32_t cam_T = cam_periods[hi];
        for (int si = 0; si < 3; si++) {
            unsigned S = span_opts[si];
            uint32_t hist[RK_JIT_AGE_BINS] = {0};
            uint32_t scan_hist[RK_JIT_AGE_BINS] = {0};
            uint32_t total_writes = 0u, total_bilin = 0u, total_causal = 0u, max_wait = 0u;
            uint32_t cubic_cost = (S == 2u) ? 95u : (S == 4u ? 140u : 240u);
            uint32_t bilin_cost = (S == 2u) ? 45u : (S == 4u ? 65u : 110u);
            uint32_t causal_cost = (S == 2u) ? 30u : (S == 4u ? 40u : 65u);

            for (unsigned phase_ms = 0u; phase_ms < 10u; phase_ms++) {
                struct rk_jit_band sim_bands[RK_JIT_MAX_BANDS];
                uint32_t ren_gen[RK_JIT_MAX_BANDS];
                memset(sim_bands, 0, sizeof(sim_bands));
                memset(ren_gen, 0, sizeof(ren_gen));
                unsigned nb = H / S;
                uint64_t t_cam0 = 1000000u + (uint64_t)phase_ms * 1000u;
                struct rk_beam_clock sim_clk = { .edge_us = 1000000u, .period_us = 10000u, .total_rows = 1092u, .blank_rows = 12u };
                uint64_t sim_end = 1000000u + 250000u; /* 250 ms = ~12-15 camera fields, 25 panel refreshes */
                uint32_t field_idx = 0u;
                uint64_t t = 1000000u;
                unsigned next_cam_band = 0u;
                while (t < sim_end) {
                    /* Advance camera arrivals */
                    while (t_cam0 + (uint64_t)field_idx * cam_T + (uint64_t)next_cam_band * cam_T / nb <= t) {
                        uint64_t arrival = t_cam0 + (uint64_t)field_idx * cam_T + (uint64_t)next_cam_band * cam_T / nb;
                        /* Inject dropped/static band on field 4, band 3 */
                        int drop = (field_idx == 4u && next_cam_band == 3u);
                        if (!drop) {
                            unsigned row = next_cam_band * S;
                            unsigned end = row + S;
                            if (end > H) end = H;
                            sim_bands[next_cam_band].gen++;
                            sim_bands[next_cam_band].field = field_idx + 1u;
                            sim_bands[next_cam_band].row = (uint16_t)row;
                            sim_bands[next_cam_band].end = (uint16_t)end;
                            sim_bands[next_cam_band].height = (uint16_t)H;
                            sim_bands[next_cam_band].ready_us = arrival;
                            sim_bands[next_cam_band].pair_only = field_idx == 4u && next_cam_band == 4u;
                            sim_bands[next_cam_band].luma_sad = (field_idx % 2u) ? 260u : 20u;
                        }
                        if (++next_cam_band >= nb) { next_cam_band = 0u; field_idx++; }
                    }
                    sim_clk.edge_us = 1000000u + ((t - 1000000u) / sim_clk.period_us) * sim_clk.period_us;
                    /* Add deterministic CPU scaling jitter on even refreshes */
                    uint32_t jit_cpu = ((sim_clk.edge_us / 10000u) & 1u) ? 40u : 0u;
                    struct rk_jit_opportunity sopp = {0};
                    uint32_t wait_us = 500u;
                    int pick = rk_jit_pick_next_pending_tiers(sim_bands, ren_gen, NULL, nb, H, &sim_clk, t,
                                                     cubic_cost + jit_cpu, bilin_cost + jit_cpu, causal_cost + jit_cpu,
                                                     RK_JIT_JITTER_BASE_US, 1, &sopp, &wait_us);
                    uint32_t p_mask[RK_JIT_MASK_WORDS] = {0};
                    for (unsigned bi = 0u; bi < nb; ++bi)
                        if (sim_bands[bi].gen && sim_bands[bi].gen != ren_gen[bi])
                            rk_jit_pending_mark(p_mask, bi);
                    struct rk_jit_opportunity sparse = {0};
                    uint32_t sparse_wait = 500u;
                    int sparse_pick = rk_jit_pick_next_pending_tiers(sim_bands, ren_gen, p_mask, nb, H, &sim_clk, t,
                        cubic_cost + jit_cpu, bilin_cost + jit_cpu, causal_cost + jit_cpu, RK_JIT_JITTER_BASE_US, 1, &sparse, &sparse_wait);
                    assert(sparse_pick == pick && sparse_wait == wait_us);
                    if (pick >= 0) {
                        assert(sparse.deadline_us == sopp.deadline_us && sparse.quality == sopp.quality);
                        uint32_t dur = (sopp.quality == RK_JIT_CAUSAL ? causal_cost : sopp.use_bilinear ? bilin_cost : cubic_cost) + jit_cpu;
                        assert(!sim_bands[pick].pair_only || sopp.quality == RK_JIT_CAUSAL);
                        unsigned wtop = rk_scale_row_start(sim_bands[pick].row, H, RK_BEAM_PANEL_ROWS);
                        unsigned wbot = rk_scale_row_start(sim_bands[pick].end, H, RK_BEAM_PANEL_ROWS);
                        /* Verify strict scanout hazard guard: [t, t+dur] never intersects [prev_scan_done-after .. scan_at] */
                        uint64_t scan_at = rk_beam_row_time(&sim_clk, sopp.edge_us, wtop);
                        uint64_t prev_end = rk_beam_row_time(&sim_clk, sopp.edge_us - sim_clk.period_us, (wbot+1u)&~1u);
                        if (t < prev_end + RK_JIT_AFTER_GUARD_US || t + dur > scan_at - RK_JIT_PREFETCH_GUARD_US - RK_JIT_JITTER_BASE_US)
                            global_hazards++;
                        t += dur;
                        ren_gen[pick] = sim_bands[pick].gen;
                        uint32_t age = (t > sim_bands[pick].ready_us) ? (uint32_t)(t - sim_bands[pick].ready_us) : 0u;
                        unsigned bin = age / RK_JIT_AGE_BIN_US;
                        if (bin >= RK_JIT_AGE_BINS) bin = RK_JIT_AGE_BINS - 1u;
                        hist[bin]++;
                        uint32_t scan_age = (scan_at > sim_bands[pick].ready_us) ? (uint32_t)(scan_at - sim_bands[pick].ready_us) : 0u;
                        unsigned sbin = scan_age / RK_JIT_AGE_BIN_US;
                        if (sbin >= RK_JIT_AGE_BINS) sbin = RK_JIT_AGE_BINS - 1u;
                        scan_hist[sbin]++;
                        if (age > max_wait) max_wait = age;
                        total_writes++;
                        if (sopp.use_bilinear) total_bilin++;
                        if (sopp.quality == RK_JIT_CAUSAL) total_causal++;
                    } else {
                        uint32_t step = (wait_us > 0u && wait_us < 500u) ? wait_us : 200u;
                        t += step;
                    }
                }
            }
            uint32_t p50 = rk_jit_hist_pct_us(hist, 5000u);
            uint32_t p95 = rk_jit_hist_pct_us(hist, 9500u);
            uint32_t p99 = rk_jit_hist_pct_us(hist, 9900u);
            uint32_t sp50 = rk_jit_hist_pct_us(scan_hist, 5000u);
            uint32_t sp95 = rk_jit_hist_pct_us(scan_hist, 9500u);
            uint32_t sp99 = rk_jit_hist_pct_us(scan_hist, 9900u);
            printf("SIM std=%s span=%u writes=%u bilin=%u causal=%u hazards=%u write_p50/p95/p99=%u/%u/%uus scan_p50/p95/p99=%u/%u/%uus max_w=%uus\n",
                   H == 240u ? "NTSC" : "PAL", S, total_writes, total_bilin, total_causal, global_hazards,
                   p50, p95, p99, sp50, sp95, sp99, max_wait);
            assert(global_hazards == 0u);
            assert(total_writes > 500u && total_causal > 0u);
            assert(p50 <= 9000u && p99 <= 14500u);
            assert(sp50 >= 4000u && sp99 <= 14000u);
        }
    }
    return 0;
}
""",
        encoding="utf-8",
    )
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra",
        f"-I{stubs}", f"-I{MOD}", f"-I{S2_DIR}", f"-I{ROOT / 'standalone' / 'runtime' / 'sdk'}",
        str(src), "-o", str(exe),
    ]
    if sys.platform != "win32":
        cmd.extend(["-D_GNU_SOURCE", "-lpthread", "-ldl"])
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"compile failed:\n{res.stdout}\n{res.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, f"binary failed ({run.returncode}):\n{run.stdout}\n{run.stderr}\n{res.stderr}"
    assert run.stdout.count("hazards=0") == 6
    print(run.stdout.strip())


def test_jit_invariants_and_isolation():
    jit_h = (S2_DIR / "rk_jit.h").read_text(encoding="utf-8")
    v0_jit = (MOD / "video0_jit.h").read_text(encoding="utf-8")
    conf = (MOD / "analog_conf.h").read_text(encoding="utf-8")
    ui_c = (MOD / "ui" / "raven_ui.c").read_text(encoding="utf-8")
    view_c = (MOD / "analog_view.c").read_text(encoding="utf-8")

    # Zero panel timing changes, zero PLL trimming, zero output_ctrl calls in stock-100Hz JIT renderer
    assert "V0H.timing_set" not in jit_h
    assert "V0H.timing_set" not in v0_jit
    assert "V0H.output_ctrl" not in v0_jit
    assert "rk_pll_trim_set" not in v0_jit
    assert "rk_pll_trim_open" not in v0_jit
    # G3 always uses stock 100 Hz JIT; Double Buffer selector is removed.
    assert "c->low_latency = rk_latency_normalize(RK_LAT_JIT);" in conf
    assert "c->low_latency = rk_latency_normalize(ll);" in conf
    assert "JIT 100Hz" in ui_c
    assert '"Double Buffer"' not in ui_c and "RAVEN_RX_DISPLAY" not in ui_c
    assert '"/beam_racing"' not in view_c
    assert "const int use_beam = rk_latency_normalize(RK_LAT_JIT);" in view_c
    assert "v0_double_buffer = 0;" in view_c
    assert "start_jit_mode" in view_c and "v0_jit_worker_start" in view_c


def test_jit_presentation_and_telemetry_regressions():
    view = (MOD / "analog_view.c").read_text(encoding="utf-8")
    jit = (MOD / "video0_jit.h").read_text(encoding="utf-8")
    assert "worker_owns_field = (jit.front != NULL);" in view
    render = jit[jit.index("static int v0_jit_render_band"):jit.index("static void v0_jit_publish_age_stats")]
    assert "rk_jit_hist_record(ring, age);" in render
    assert "rk_jit_hist_pct_us" not in render
    assert "v0_jit_publish_age_stats(&jit, &shared_canvas->jit, snapshot_us);" in view
    assert "now - jit->age_report_us < 1000000u" in jit


def test_jit_canonical_publication():
    device = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")
    offer = device[device.index("static void jit_offer_row"):device.index("static void scale_decoded_line")]
    assert "const uint32_t span = RK_JIT_SPAN_ROWS_MIN;" in offer
    assert "rk_jit_pair_ready(g_field_written, height, first, end)" in offer
    assert ".pair_only = !rk_jit_rows_ready(g_field_written, height, first, end)" in offer
    assert "__atomic_load_n(&g_shared_canvas->jit.span_rows" not in offer


def test_jit_deadline_cost_is_not_ema_only():
    jit = (MOD / "video0_jit.h").read_text(encoding="utf-8")
    view = (MOD / "analog_view.c").read_text(encoding="utf-8")
    menu = (MOD / "view_menu.h").read_text(encoding="utf-8")
    device = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")
    assert "now, cubic_bound, bilin_bound," in jit
    assert "rk_jit_fit_quality(requested, deadline_us - t0," in jit
    assert "if (rendered < 0)" in jit
    assert "if (t1 > deadline_us) {" in jit
    assert "jit->resume_after_us = t1;" in jit
    assert "jit_late_spans_total=" in view
    assert "jit_admission_misses_total=" in view
    assert "jit_admission_downgrades_total=" in view
    assert "jit_stale_metadata_total=" in view
    assert "jit_stale_slot_total=" in view
    assert "rk_jit_cost_sample(" in jit
    assert "if (est_edge > now) est_edge = now;" in jit
    assert "fallback_whole" not in jit
    assert "unsigned jit_height = (native_frame && native_frame->hdr.mode == MODE_ANALOG &&" in view
    assert "if (!jit.front)" in view and "v0_vshift = rk_canvas_pq_vshift(" in view
    assert "m.rf_bw != prev_m.rf_bw" in menu
    assert "if (synced && (!l->hsync_locked || l->missed_hsync >= 2)) return;" in device
    assert "l->hsync_locked && l->missed_hsync < 2 && ldi(&g_stream_synced)" in device
