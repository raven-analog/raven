"""Phase A display path (docs/PIPELINE-SIMPLIFICATION-PLAN.md).

The daemon publishes decoded fields unchanged and the OSD as values (s2/rk_osd.h); the viewer
composes the OSD into each row while it scales into VIDEO0 (tinkerglass/twotoz_analog/video0_plane.h), writing the
uncached VIDEO0 buffer only. These tests run the real header code on the host (scalar paths).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _run_c(tmp_path: Path, name: str, source: str, extra_includes: list[Path] = ()) -> None:
    src = tmp_path / f"{name}.c"
    src.write_text(source, encoding="utf-8")
    exe = tmp_path / name
    includes = [f"-I{p}" for p in (ROOT / "s2", ROOT / "tinkerglass" / "twotoz_analog", *extra_includes)]
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-Wno-unused-function", "-UNDEBUG", "-D_GNU_SOURCE", *includes, str(src), "-o", str(exe), "-ldl",
                    "-lpthread"], check=True)
    subprocess.run([str(exe)], check=True)


def test_osd_state_seqlock_and_raster(tmp_path):
    _run_c(tmp_path, "osd", r'''
#include <assert.h>
#include <string.h>
#include "rk_canvas.h"

static struct rk_osd_raster r;

int main(void)
{
    static struct rk_canvas_shared shared;
    struct rk_osd_state *s = &shared.osd, copy;
    assert(rk_osd_read(s, &copy) == 0u || !(copy.flags & RK_OSD_VALID));
    rk_osd_write_begin(s);
    assert(rk_osd_read(s, &copy) == 0u);           /* writer busy: keep the old copy */
    s->flags = RK_OSD_VALID | RK_OSD_LOCK;
    s->freq_mhz = 5806; s->std = 1; s->dbm = -50;
    strcpy(s->band, "R5"); strcpy(s->ant, "ANT 2");
    rk_osd_write_end(s);
    uint32_t seq = rk_osd_read(s, &copy);
    assert(seq && !(seq & 1u) && copy.freq_mhz == 5806 && !strcmp(copy.band, "R5"));

    /* locked: toolbar only (rows 0..25), no NO VIDEO text, no scan panel */
    rk_osd_rasterize(&copy, &r);
    for (unsigned y = 0; y < 26; y++) assert(rk_osd_row_active(&r, y) && r.x0[y] == 0 && r.x1[y] == 640);
    for (unsigned y = 26; y < RK_OSD_H; y++) assert(!rk_osd_row_active(&r, y));
    assert(r.op[0][0] == RK_OSD_OP_SHADE);
    assert(r.op[6][8] >= 2u && r.pal_argb[r.op[6][8]] == RK_OSD_ACCENT);   /* 'R' of the band label */

    /* not locked: NO VIDEO (rows 70..90) and SEARCH */
    copy.flags = RK_OSD_VALID;
    rk_osd_rasterize(&copy, &r);
    assert(rk_osd_row_active(&r, 75) && !rk_osd_row_active(&r, 100));

    /* scanner panel: the bottom 70 rows, best bar in the accent colour */
    copy.flags = RK_OSD_VALID | RK_OSD_LOCK | RK_OSD_SCAN;
    copy.scan_n = 8; copy.scan_best = 3;
    for (unsigned i = 0; i < 8; i++) copy.scan_dbm[i] = (int16_t)(-90 + 5 * (int)i);
    copy.scan_dbm[3] = -40;
    strcpy(copy.best, "BEST R5 5806MHZ");
    rk_osd_rasterize(&copy, &r);
    for (unsigned y = RK_OSD_H - 70; y < RK_OSD_H; y++) assert(rk_osd_row_active(&r, y));
    unsigned w = (640 - 16) / 8, bar_x = 8 + 3 * w;
    assert(r.pal_argb[r.op[RK_OSD_H - 7][bar_x]] == RK_OSD_ACCENT);

    /* compose: shade and colours, both planes */
    uint8_t y[640], uv[640];
    memset(y, 200, sizeof y);
    for (unsigned i = 0; i < 640; i += 2) { uv[i] = 100; uv[i + 1] = 160; }
    rk_osd_compose_y(&r, 0, y);
    rk_osd_compose_uv(&r, 0, uv);
    assert(y[0] == 16 + (200 - 16) * 3 / 8);
    assert(uv[0] == 128 + (100 - 128) * 3 / 8 && uv[1] == 128 + (160 - 128) * 3 / 8);
    memset(y, 200, sizeof y);
    rk_osd_compose_y(&r, 100, y);                   /* inactive row: untouched */
    for (unsigned i = 0; i < 640; i++) assert(y[i] == 200);
    return 0;
}
''')


def _viewer_stubs(tmp_path):
    stubs = tmp_path / "stubs"
    (stubs / "sys").mkdir(parents=True)
    (stubs / "sys" / "system_properties.h").write_text(
        "#pragma once\n#define PROP_VALUE_MAX 92\n"
        "static inline int __system_property_get(const char *n, char *v) { (void)n; v[0] = 0; return 0; }\n"
        "static inline int __system_property_set(const char *n, const char *v) { (void)n; (void)v; return 0; }\n",
        encoding="utf-8")
    (stubs / "tg_contract.h").write_text(
        '#define TG_PATH_RUN "/tmp"\n#define TG_FILE_GUI_HIDE "gui_hide"\n#define TG_FILE_GUI_HIDDEN "gui_hidden"\n',
        encoding="utf-8")
    return stubs


def test_video0_scaler_composes_the_osd_and_writes_only_its_rows(tmp_path):
    stubs = _viewer_stubs(tmp_path)
    _run_c(tmp_path, "scale", r'''
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include "video0_plane.h"

enum { W = V0_PANEL_W, H = V0_PANEL_H, SRC_H = 240 };
static struct rk_osd_raster raster;
static struct rk_nv12_pixels src;

static void scale(uint8_t *y, uint8_t *uv, unsigned first, unsigned end, unsigned mask)
{
    memset(y, 0, (size_t)W * H);
    memset(uv, 0, (size_t)W * H / 2);
    v0_scale_nv12_rows(src.y + first * RK_CANVAS_WIDTH, src.uv + first / 2 * RK_CANVAS_WIDTH,
                       SRC_H, first, end, mask, y, uv, W);
}

int main(void)
{
    uint8_t *y = malloc((size_t)W * H), *uv = malloc((size_t)W * H / 2);
    memset(src.y, 200, sizeof src.y);
    for (unsigned i = 0; i < sizeof src.uv; i += 2) { src.uv[i] = 100; src.uv[i + 1] = 160; }

    /* no OSD: the plain video */
    v0_osd = NULL;
    scale(y, uv, 0, SRC_H, 0);
    for (unsigned r = 0; r < H; r += 7) assert(y[(size_t)r * W] == 200 && y[(size_t)r * W + W - 1] == 200);
    for (unsigned r = 0; r < H / 2; r += 7) assert(uv[(size_t)r * W] == 100 && uv[(size_t)r * W + 1] == 160);

    /* toolbar: OSD rows 0..25 are panel rows 0..77, shaded, with the band label in teal */
    struct rk_osd_state s = {0};
    s.flags = RK_OSD_VALID | RK_OSD_LOCK;
    s.freq_mhz = 5806; s.std = 1; s.dbm = -50;
    strcpy(s.band, "R5"); strcpy(s.ant, "ANT 2");
    rk_osd_rasterize(&s, &raster);
    v0_osd = &raster;
    scale(y, uv, 0, SRC_H, 0);
    uint8_t ty, tu, tv;
    rk_osd_argb_yuv(RK_OSD_ACCENT, &ty, &tu, &tv);
    const uint8_t shaded = 16 + (200 - 16) * 3 / 8;
    for (unsigned r = 0; r < 78; r++) assert(y[(size_t)r * W] == shaded);
    for (unsigned r = 78; r < H; r++) assert(y[(size_t)r * W] == 200);
    for (unsigned r = 18; r < 24; r++)                      /* OSD (8, 6) at scale 2 -> panel (24..29, 18..23) */
        for (unsigned x = 24; x < 30; x++) assert(y[(size_t)r * W + x] == ty);
    assert(uv[(size_t)9 * W + 24] == tu && uv[(size_t)9 * W + 25] == tv);
    assert(uv[0] == 128 + (100 - 128) * 3 / 8 && uv[(size_t)39 * W] == 100);

    /* a beam stripe: only its own rows below the mask are written */
    scale(y, uv, 16, 32, 80);   /* panel rows 72..143, rows < 80 masked */
    unsigned top = rk_scale_row_start(16, SRC_H, H), bottom = rk_scale_row_start(32, SRC_H, H);
    for (unsigned r = 0; r < H; r++) {
        int inside = r >= top && r < bottom && r >= 80;
        assert((y[(size_t)r * W + 5] != 0) == inside);
    }
    free(y);
    free(uv);
    return 0;
}
''', extra_includes=[stubs])


def test_n3_standalone_presentation(tmp_path):
    stubs = _viewer_stubs(tmp_path)
    (stubs / "sys" / "system_properties.h").write_text(
        '#pragma once\n#define PROP_VALUE_MAX 92\n'
        'static const char *service_state = "";\n'
        'static inline int __system_property_get(const char *n, char *v) {\n'
        '    if (strcmp(n, "init.svc.dji_glasses")) return 0;\n'
        '    strcpy(v, service_state); return (int)strlen(v);\n}\n',
        encoding="utf-8")
    _run_c(tmp_path, "standalone", r'''
#include <assert.h>
#include <unistd.h>
#define RK_N3 1
static unsigned waits;
static int fake_sleep(unsigned us) { if (us == 20000) waits++; return 0; }
#define usleep fake_sleep
#include "video0_plane.h"

enum { STRIDE = 2048, H = V0_PANEL_H };
static uint8_t y[H][STRIDE], uv[H/2][STRIDE];
static uint32_t src[640*360], menu[H * V0_PANEL_W];
static struct raven_ovl overlay;
static uint8_t fb[V0_FRM_SZ];
static int sync_mem(void *mem, uint32_t op) { (void)mem; (void)op; return 0; }
static int submit(void *d, int8_t plane, void *f) {
    (void)d;
    assert(plane == V0_VIDEO0 && f == fb);
    return 0;
}

int main(void)
{
    char tmp[] = "/tmp/raven-view-XXXXXX";
    assert(mkdtemp(tmp) && !setenv("TG_RUN_ROOT", tmp, 1));
    unsetenv("TG_MOD_ID");
    /* A missing core.display must not block every successive frame. */
    V0.active = 1;
    V0.plane = V0_VIDEO0;
    assert(!v0_menu_allowed());
    for (int i = 0; i < 60; i++) assert(!v0_after_submit());
    assert(waits == 50 && V0.standalone && V0.lease == -1);
    assert(!v0_menu_allowed());
    service_state = "stopped";
    assert(v0_menu_allowed());
    service_state = "running";
    assert(!v0_menu_allowed());

    /* The menu also has to be present in file-canvas pictures. */
    for (int row = 10; row < 20; row++)
        for (int x = 20; x < 80; x++) menu[row * V0_PANEL_W + x] = 0xffffffffu;
    raven_ovl_build(&overlay, menu, 10, 20);
    v0_menu = &overlay;
    V0H.mem_sync = sync_mem;
    V0H.push_frame = submit;
    V0.buf[0] = (v0_buf_t){.y = y, .uv = &uv[0][0], .stride = STRIDE, .fb = fb};
    V0.marker_until_us = v0_now_us() + 5000000u;
    assert(v0_present_frame(src, NULL, 360, 0, NULL, NULL, 0, NULL) == 0);
    assert(y[12][25] > 200 && y[12][100] == 16);
    assert(y[108][56] == 235 && uv[54][56] == 128 && y[108][1920] == 0);
    assert(V0.returned == 0);
    v0_on_pop(NULL, V0_VIDEO0, fb, NULL);
    assert(V0.returned == 1);
    V0.marker_until_us = 1;
    assert(v0_present_frame(src, NULL, 360, 0, NULL, NULL, 0, NULL) == 0);
    assert(y[108][56] == 16);
    v0_on_pop(NULL, V0_VIDEO0, fb, NULL);
    static struct rk_nv12_pixels native;
    memset(native.y, 72, sizeof native.y);
    memset(native.uv, 128, sizeof native.uv);
    v0_scale_one_thread = 1;
    V0.marker_until_us = v0_now_us() + 5000000u;
    assert(!v0_present_frame(NULL, &native, 240, 0, NULL, NULL, 0, NULL));
    assert(y[108][56] == 235 && y[200][900] == 72 && y[12][25] > 200);
    v0_on_pop(NULL, V0_VIDEO0, fb, NULL);
    assert(V0.returned == 3);
    v0_menu = NULL;
    /* A stripe with no menu or fonts touches only its assigned output rows. */
    memset(y, 0, sizeof y);
    memset(uv, 0, sizeof uv);
    v0_scale_nv12_rows(native.y, native.uv, 240, 24, 28, 0, &y[0][0], &uv[0][0], STRIDE);
    assert(!y[107][56] && y[108][56] == 235 && !y[126][56]);
    assert(!uv[53][56] && uv[54][56] == 128 && !uv[63][56]);
    v0_close_plane();
    assert(!V0.standalone && !v0_menu_allowed() && !V0.marker_until_us);

    /* A stale acknowledgement cannot hand buttons to a standalone viewer. */
    V0.active = 1;
    FILE *f = fopen(V0.ack_path, "w");
    assert(f && !fclose(f));
    assert(!v0_after_submit() && V0.standalone && !v0_menu_allowed());
    v0_close_plane();
    /* An acknowledged lease must still work in an integrated app session. */
    V0.active = 1;
    assert(!setenv("TG_MOD_ID", "twotoz_analog", 1));
    assert(!v0_after_submit() && V0.lease >= 0 && !V0.standalone);
    assert(v0_menu_allowed());
    v0_close_plane();
    assert(!unlink(V0.ack_path) && !rmdir(tmp));
    return 0;
}
''', extra_includes=[stubs])


def test_video0_buffer_wake_and_verified_panel_sync(tmp_path):
    _run_c(tmp_path, "panel", r'''
#include <assert.h>
#include <sys/eventfd.h>
#include "video0_plane.h"
#include "video0_beam.h"

static int restored;
static int restore(void *disp, void *mode)
{
    assert(disp == &V0 && *(uint32_t *)mode == V0_MODE_PANEL);
    restored++;
    return 0;
}

int main(void)
{
    int fd = eventfd(0, EFD_NONBLOCK);
    assert(fd >= 0);
    v0_observe_returns(fd, NULL);
    V0.buf[0].fb = &V0;
    V0.buf[0].state = V0_QUEUED;
    v0_on_pop(NULL, 0, &V0, NULL);
    uint64_t wake;
    assert(read(fd, &wake, sizeof wake) < 0 && errno == EAGAIN);
    V0.buf[0].state = V0_QUEUED;
    V0.waiting_for_buffer = 1;
    v0_on_pop(NULL, 0, &V0, NULL);
    assert(!V0.waiting_for_buffer);
    assert(read(fd, &wake, sizeof wake) == sizeof wake && wake == 1);
    assert(V0.buf[0].state == V0_FREE);
    v0_observe_returns(-1, NULL);
    close(fd);

    static struct rk_beam_ring ring;
    V0.disp = &V0;
    V0H.mode_set = restore;
    for (int test = 0; test < 4; test++) {
        int fds[2];
        assert(pipe2(fds, O_NONBLOCK) == 0);
        V0.timing_modified = 1;
        struct v0_beam_state b = {
            .clock_fd = fds[0], .cmd_fd = -1, .cmd_gen = 2,
            .pending_op = V0_BEAM_CMD_PHASE, .last_cmd_us = v0_now_us(),
            .set_h = 3465, .set_v = 1144,
        };
        rk_beam_pacer_init(&b.pacer);
        b.pacer.need_phase_sync = 1;
        struct v0_beam_clock_msg m = {
            .clock = {v0_now_us(), 16683, 1144, 16},
            .ack_gen = 1, .ack_ok = 1, .cur_h = 3465, .cur_v = 1144,
        };
        assert(write(fds[1], &m, sizeof m) == sizeof m);
        v0_beam_update(&b, &ring, 240);
        assert(!b.pacer.phase_aligned && !ring.enabled);
        m.ack_gen = 2;
        m.clock.edge_us = 0;
        assert(write(fds[1], &m, sizeof m) == sizeof m);
        v0_beam_update(&b, &ring, 240);
        assert(!b.pacer.phase_aligned && !ring.enabled);
        m.clock.edge_us = v0_now_us();
        if (test == 1) m.ack_ok = 0;
        if (test == 2) m.cur_h++;
        if (test == 3) b.last_cmd_us -= 1600000;
        assert(write(fds[1], &m, sizeof m) == sizeof m);
        v0_beam_update(&b, &ring, 240);
        if (!test) {
            assert(b.pacer.phase_aligned && ring.enabled && !restored);
            b.pacer.fallback_whole = 1;
            v0_beam_handle_window_decision(&b, &ring, 240);
        } else {
            assert(b.failed && !b.pacer.phase_aligned);
        }
        /* Session panel timing stays active across fallback & disarm; only v0_close_plane restores stock mode. */
        assert(restored == 0 && !ring.enabled);
        if (b.clock_fd >= 0) close(b.clock_fd);
        close(fds[1]);
    }
    /* A live clock with no usable stripes must disarm beam without restoring stock 100 Hz mid-session. */
    int stuck[2];
    assert(pipe2(stuck, O_NONBLOCK) == 0);
    V0.timing_modified = 1;
    struct v0_beam_state stalled = {
        .clock_fd = stuck[0], .cmd_fd = -1, .height = 240,
        .syncing_since = v0_now_us() - 3100000,
    };
    rk_beam_std_init(&stalled.std_tracker);
    ring.enabled = 1;
    v0_beam_update(&stalled, &ring, 240);
    assert(!stalled.failed && !ring.enabled && restored == 0);
    assert(stalled.cooldown_until > v0_now_us());

    /* Holdover: unlocked panel (!field_ns) or active cooldown must NOT send CMD_RATE blinks. */
    V0.timing_ready = 1;
    int cmd_fds[2];
    assert(pipe2(cmd_fds, O_NONBLOCK) == 0);
    stalled.cmd_fd = cmd_fds[1];
    stalled.panel_sync_allowed = 1;
    stalled.clock.period_us = 10000u; /* stock 100 Hz */
    ring.field_ns = 0u;
    v0_beam_update(&stalled, &ring, 240);
    assert(!stalled.pending_op && !ring.panel_syncs);
    ring.field_ns = 16683333u; /* signal returns, still in cooldown */
    v0_beam_update(&stalled, &ring, 240);
    assert(!stalled.pending_op && !ring.panel_syncs);
    stalled.cooldown_until = 0u;
    close(cmd_fds[0]);
    close(cmd_fds[1]);
    stalled.cmd_fd = -1;

    /* Fallback whole-field mode must also auto-retry after RK_BEAM_FALLBACK_RETRY_US. */
    stalled.pacer.fallback_whole = 1;
    stalled.fallback_since = v0_now_us() - RK_BEAM_FALLBACK_RETRY_US - 1000u;
    v0_beam_update(&stalled, &ring, 240);
    assert(!stalled.failed && !stalled.pacer.fallback_whole && stalled.fallback_since == 0);
    close(stuck[1]);
    return 0;
}
''', extra_includes=[_viewer_stubs(tmp_path)])
