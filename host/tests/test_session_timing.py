"""Regression tests for Issue #79: session-scoped 59.94 Hz startup & debounced panel timing."""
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


def test_session_timing_lifecycle_and_phase_acquisition(tmp_path):
    stubs = tmp_path / "stubs"
    _write_stubs(stubs)

    src = tmp_path / "test_session_timing.c"
    exe = tmp_path / ("test_session_timing.exe" if sys.platform == "win32" else "test_session_timing")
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

#include "video0_plane.h"
#include "video0_beam.h"

static uint32_t g_panel_w[64];
static uint32_t g_panel_mode = V0_MODE_PANEL;
static int g_timing_set_calls = 0;
static int g_mode_set_restore_calls = 0;
static int g_fail_timing_get = 0;
static int g_fail_timing_set = 0;
static int g_output_state = 1;

static int mock_timing_get(void *d, void *out) {
    (void)d;
    if (g_fail_timing_get) return -1;
    memcpy(out, g_panel_w, sizeof(g_panel_w));
    return 0;
}
static int mock_timing_set(void *d, void *in) {
    (void)d;
    if (g_fail_timing_set) return -1;
    memcpy(g_panel_w, in, sizeof(g_panel_w));
    g_panel_mode = V0_MODE_OWN;
    g_timing_set_calls++;
    return 0;
}
static int mock_mode_get(void *d, void *out) {
    (void)d;
    memset(out, 0, sizeof(g_panel_w));
    *(uint32_t *)out = g_panel_mode;
    return 0;
}
static int mock_mode_set(void *d, void *in) {
    (void)d;
    g_panel_mode = *(uint32_t *)in;
    if (g_panel_mode == V0_MODE_PANEL) g_mode_set_restore_calls++;
    return 0;
}
static int mock_output_ctrl(void *d, uint8_t on) { (void)d; g_output_state = on; return 0; }
static int mock_wait_sync(void *d) { (void)d; return 0; }
static int mock_release_plane(void *d, int8_t p) { (void)d; (void)p; return 0; }
static int mock_disp_close(void *dev, void **disp) { (void)dev; if (disp) *disp = NULL; return 0; }
static int mock_dev_close(void *dev) { (void)dev; return 0; }

static void reset_mock_panel(const char *build) {
    test_build_id = build;
    memset(&V0, 0, sizeof(V0));
    V0.plane = -1;
    V0.lease = -1;
    V0.return_fd = -1;
    V0.timing_allow_sync = 1;
    g_panel_mode = V0_MODE_PANEL;
    memset(g_panel_w, 0, sizeof(g_panel_w));
    g_panel_w[0] = RK_BEAM_PIXEL_KHZ;
    g_panel_w[1] = V0_PANEL_W;
    g_panel_w[4] = 2200u; /* stock ~100 Hz horizontal */
    g_panel_w[6] = V0_PANEL_H;
    g_panel_w[7] = 1090u;
    g_panel_w[9] = 1092u;
    g_timing_set_calls = 0;
    g_mode_set_restore_calls = 0;
    g_fail_timing_get = 0;
    g_fail_timing_set = 0;
    g_output_state = 1;

    V0H.timing_get = mock_timing_get;
    V0H.timing_set = mock_timing_set;
    V0H.mode_get = mock_mode_get;
    V0H.mode_set = mock_mode_set;
    V0H.output_ctrl = mock_output_ctrl;
    V0H.wait_sync = mock_wait_sync;
    V0H.release_plane = mock_release_plane;
    V0H.display_close = mock_disp_close;
    V0H.device_close = mock_dev_close;
}

int main(void) {
    /* 1. Standard tracker: starts at 240 (59.94 Hz), debounces PAL <-> NTSC, preserves on noise/loss */
    struct rk_beam_std_tracker st;
    rk_beam_std_init(&st);
    assert(st.active_h == 240u && st.confirmed == 0u);
    for (int i = 0; i < 20; i++) assert(rk_beam_std_update(&st, 288u, 0u) == 0);
    assert(st.active_h == 240u && st.confirmed == 0u); /* static / unlocked preserves 59.94 Hz */
    assert(rk_beam_std_update(&st, 288u, 16683333u) == 0); /* wrong field_ns rejected */
    assert(st.active_h == 240u);

    for (unsigned i = 0; i < RK_BEAM_STD_DEBOUNCE_FIELDS - 1u; i++)
        assert(rk_beam_std_update(&st, 288u, 20000000u) == 0);
    assert(st.active_h == 240u);
    assert(rk_beam_std_update(&st, 288u, 20000000u) == 1);
    assert(st.active_h == 288u && st.confirmed == 1u);

    /* Temporary signal loss / noisy NTSC glitch preserves confirmed PAL (288u) */
    assert(rk_beam_std_update(&st, 240u, 16683333u) == 0);
    assert(rk_beam_std_update(&st, 0u, 0u) == 0);
    assert(rk_beam_std_update(&st, 240u, 16683333u) == 0);
    assert(st.active_h == 288u);

    /* Confirmed switch back to NTSC after full debounce */
    for (unsigned i = 0; i < RK_BEAM_STD_DEBOUNCE_FIELDS; i++)
        (void)rk_beam_std_update(&st, 240u, 16683333u);
    assert(st.active_h == 240u);

    /* Duplicate wakeups must not count as distinct camera field observations. */
    rk_beam_std_init(&st);
    for (unsigned i = 0; i < 50u; ++i)
        assert(!rk_beam_std_observe(&st, 1u, 42u, 288u, 20000000u));
    assert(st.active_h == 240u && st.cand_count == 1u);
    for (unsigned i = 43u; i < 49u; ++i)
        assert(!rk_beam_std_observe(&st, 1u, i, 288u, 20000000u));
    assert(rk_beam_std_observe(&st, 1u, 49u, 288u, 20000000u));
    assert(st.active_h == 288u);
    assert(!rk_beam_std_observe(&st, 2u, 49u, 240u, 16683333u));
    assert(st.cand_count == 1u && st.active_h == 288u);

    /* 2. Target-relative initial window rejects 4.3ms lead, accepts near aim, and predicts target phase */
    int32_t wmin = 0, wmax = 0;
    rk_beam_init_window_bounds(RK_BEAM_AIM_LEAD_US, 1, &wmin, &wmax);
    assert(wmin >= RK_BEAM_INIT_OK_MIN_US && wmax <= 2500);
    struct rk_beam_pacer p;
    rk_beam_pacer_init(&p);
    rk_beam_pacer_set_pll(&p, 1);
    rk_beam_pacer_set_init_window(&p, RK_BEAM_INIT_WINDOW_FIELDS);
    struct rk_beam_clock clk = { .edge_us = 1000000u, .period_us = 16683u, .total_rows = 1144u, .blank_rows = 16u };
    uint64_t r0 = rk_beam_row_time(&clk, clk.edge_us, 0u);
    for (unsigned f = 0; f < RK_BEAM_INIT_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&p);
        rk_beam_pacer_observe_row(&p, &clk, 0u, r0 - 4300u);
        rk_beam_pacer_finish_field(&p, clk.period_us);
    }
    assert(!p.phase_aligned && p.need_phase_sync == 1u);

    uint64_t pred = rk_beam_predict_phase_target(1000000u, 16683333u, 1600, 1050000u);
    assert(pred >= 1050000u);
    assert((pred - (1000000u + 1600u)) % 16683u < 10u);

    /* 3. Session timing startup on G3 (38460): establishes nominal 59.94 Hz before active video */
    reset_mock_panel("38460");
    V0.disp = (void *)0x1234;
    v0_init_panel_timing_state();
    assert(V0.timing_required == 1 && V0.timing_ready == 1);
    assert(v0_establish_session_timing() == 0);
    assert(g_timing_set_calls == 1);
    assert(V0.timing_owner == 1 && V0.timing_modified == 1);
    assert(V0.session_h == RK_BEAM_NTSC_H_NOM && V0.session_v == RK_BEAM_NTSC_V_NOM);
    assert(g_panel_w[V0_T_H] == RK_BEAM_NTSC_H_NOM && g_panel_w[V0_T_V] == RK_BEAM_NTSC_V_NOM);
    assert(g_output_state == 1);

    /* Analog beam start/disarm/stop keep 59.94 Hz active; ONLY v0_close_plane restores stock 100 Hz */
    struct v0_beam_state beam = {0};
    struct rk_beam_ring ring = {0};
    v0_beam_start_mode(&beam, 1, 2);
    v0_beam_disarm(&beam, &ring, 1, 1);
    assert(g_mode_set_restore_calls == 0);
    v0_beam_stop(&beam, &ring);
    assert(g_mode_set_restore_calls == 0);
    assert(g_panel_mode == V0_MODE_OWN);
    v0_close_plane();
    assert(g_mode_set_restore_calls == 1 && g_panel_mode == V0_MODE_PANEL);

    /* 4. Profile 38460 failure refuses silent fallback to stock 100 Hz timing */
    reset_mock_panel("38460");
    V0.disp = (void *)0x1234;
    g_fail_timing_set = 1;
    v0_init_panel_timing_state();
    assert(v0_establish_session_timing() < 0);
    assert(V0.timing_owner == 0);

    /* A write can change the panel even when timing readback then fails. */
    reset_mock_panel("38460");
    V0.disp = (void *)0x1234;
    v0_init_panel_timing_state();
    g_fail_timing_get = 1;
    assert(v0_establish_session_timing() < 0);
    assert(g_timing_set_calls > 0);
    assert(g_mode_set_restore_calls == 1 && g_panel_mode == V0_MODE_PANEL);
    assert(V0.timing_owner == 0 && g_output_state == 1);

    /* 5. N3 profile (29024) succeeds cleanly with timing_required == 0 */
    reset_mock_panel("29024");
    V0.disp = (void *)0x1234;
    v0_init_panel_timing_state();
    assert(V0.timing_required == 0 && V0.timing_ready == 0);
    assert(v0_establish_session_timing() == 0);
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
    assert run.returncode == 0, f"binary failed ({run.returncode}):\n{run.stdout}\n{run.stderr}"


def test_session_timing_invariants():
    vp = (MOD / "video0_plane.h").read_text(encoding="utf-8")
    vb = (MOD / "video0_beam.h").read_text(encoding="utf-8")
    av = (MOD / "analog_view.c").read_text(encoding="utf-8")

    # v0_open_plane establishes nominal 59.94 Hz before V0.active = 1
    assert "v0_establish_session_timing()" in vp
    assert vp.index("v0_establish_session_timing()") < vp.index("V0.active = 1;")
    # v0_beam_stop / disarm / stalled path never call v0_restore_panel_mode or v0_beam_request_restore
    stop_fn = vb[vb.index("static void v0_beam_stop"):vb.index("static int v0_beam_send_panel_cmd")]
    assert "v0_restore_panel_mode();" not in stop_fn
    assert "v0_beam_request_restore(beam);" not in vb
    # Reset preserves confirmed PAL standard candidate debounce safely without clobbering active_h
    assert "int is_reset = (reset != beam->reset);" in vb
    # analog_view passes panel_sync flag before v0_open_plane
    assert av.index("V0.timing_allow_sync = allow_panel_sync;") < av.index("v0_open_plane(")


def test_session_timing_review_regressions():
    vp = (MOD / "video0_plane.h").read_text(encoding="utf-8")
    vb = (MOD / "video0_beam.h").read_text(encoding="utf-8")
    av = (MOD / "analog_view.c").read_text(encoding="utf-8")
    establish = vp[vp.index("static int v0_establish_session_timing"):vp.index("static v0_buf_t *v0_borrow_free_buf")]
    assert establish.index("V0.timing_modified = 1;") < establish.index("v0_apply_timing_words(")
    assert "rk_beam_std_observe(&beam.std_tracker, epoch, field, height, ns)" in av
    assert "rk_beam_std_update(&beam->std_tracker, height, field_ns)" not in vb
    assert "V0.session_h = sample.cur_h;" in vb
    assert "v0_beam_session_h" not in vb
