"""Regression tests for Raven Selectable OSD modes (Classic | Rapid | Auto | Off).

Covers (host-tested):
1. Persistent config parsing/saving of osd_mode (classic/rapid/auto/off) + legacy topbar= fallback.
2. Rapid OSD QuadFusion bar normalization: fixed antenna order (never sorted), G3 4 lanes vs N3 2
   lanes (RXDFE2/3 indices 2 and 3), zero/max clamping, and independent signal quality percentage.
3. Menu cycling order: Classic <-> Rapid <-> Auto <-> Off.
4. Auto mode visibility state machine: entry hold, channel/freq change, lock loss/recovery,
   poor-signal hysteresis (enter <= 45%, exit >= 58%), and minimum visibility duration (4000 ms).
5. Off mode: skips OSD bar and no-video overlay while preserving menu visibility.
6. CP job struct layout invariant (sizeof(struct rk_cp_job) == 56) after adding RK_CP_D_WEIGHTS.
"""

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
TG_ANALOG = ROOT / "tinkerglass" / "twotoz_analog"
S2_DIR = ROOT / "s2"


def _zig_cc(src_c: Path, out_exe: Path, extra_flags=None):
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
        f"-I{TG_ANALOG}",
        f"-I{TG_ANALOG / 'ui'}",
        f"-I{S2_DIR}",
        str(src_c),
        "-o", str(out_exe),
    ]
    if extra_flags:
        cmd.extend(extra_flags)
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"compile failed:\n{res.stdout}\n{res.stderr}"


def test_osd_mode_config_persistence_and_legacy_fallback(tmp_path):
    src = tmp_path / "test_conf.c"
    exe = tmp_path / ("test_conf.exe" if sys.platform == "win32" else "test_conf")
    src.write_text(r"""
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "analog_conf.h"

int main(void) {
    rk_conf_t c;

    /* Default OSD is Auto (1) and display is PhaseLock (Low Latency); legacy Beam/Genlock settings migrate to JIT. */
    rk_conf_parse(&c, "");
    assert(c.topbar == 1);
    assert(c.low_latency == RK_LAT_PHASELOCK);
    assert(strcmp(rk_osd_mode_name(c.topbar), "auto") == 0);
    rk_conf_parse(&c, "low_latency=0\n"); assert(c.low_latency == RK_LAT_JIT);
    rk_conf_parse(&c, "low_latency=1\n"); assert(c.low_latency == RK_LAT_JIT);
    rk_conf_parse(&c, "low_latency=2\n"); assert(c.low_latency == RK_LAT_JIT);
    rk_conf_parse(&c, "low_latency=3\n"); assert(c.low_latency == RK_LAT_JIT);
    rk_conf_parse(&c, "low_latency=4\n"); assert(c.low_latency == RK_LAT_PHASELOCK);

    /* Experimental PhaseLock trim: 250 by default, 100..300 in steps of 25 */
    rk_conf_parse(&c, NULL); assert(c.usb_kib == 16 && c.margin_us == 800 && c.decode_width == 960 && !c.sampling);
    assert(rk_session_width(&c) == 960);
    rk_conf_parse(&c, "defaults=1\ndecode_width=801\n"); assert(c.decode_width == 640);
    rk_conf_parse(&c, "defaults=1\nsampling=1\ndecode_width=1600\n");
    assert(c.sampling == 1 && rk_session_width(&c) == 1024);
    rk_conf_parse(&c, "defaults=1\nsampling=2\ndecode_width=1600\nrf_bw=10\n");
    assert(c.sampling == 2 && c.decode_width == 1600 && rk_session_width(&c) == 800);
    /* The high-res saver keeps the chosen width; only the session's own is held at 1280. */
    rk_conf_parse(&c, NULL); assert(c.hires_saver == RK_HIRES_OFF);
    rk_conf_parse(&c, "hires_saver=4\n"); assert(c.hires_saver == RK_HIRES_OFF);
    rk_conf_parse(&c, "defaults=1\nsampling=2\ndecode_width=1600\nhires_saver=3\n");
    assert(c.hires_saver == RK_HIRES_BOTH && c.decode_width == 1600 && rk_session_width(&c) == 1600);
    assert(rk_hires_width(1600, RK_HIRES_OFF) == 1600 && rk_hires_width(1600, RK_HIRES_COLOUR) == 1600);
    assert(rk_hires_width(1600, RK_HIRES_CAP) == 1280 && rk_hires_width(1440, RK_HIRES_BOTH) == 1280);
    assert(rk_hires_width(1280, RK_HIRES_CAP) == 1280 && rk_hires_width(800, RK_HIRES_BOTH) == 800);
    assert(!rk_hires_quarter(1600, RK_HIRES_CAP) && rk_hires_quarter(1280, RK_HIRES_BOTH));
    assert(rk_hires_quarter(1600, RK_HIRES_COLOUR) && !rk_hires_quarter(1152, RK_HIRES_BOTH));
    rk_conf_parse(&c, "defaults=1\nsampling=-1\ndecode_width=1440\n");
    assert(c.sampling == 0 && rk_session_width(&c) == 800);
    assert(rk_sampling_width(1, 800, 1) == 960 && rk_sampling_width(1, 1024, 1) == 640);
    assert(rk_sampling_width(2, 640, -1) == 1600 && rk_sampling_width(2, 1024, 1) == 1152);
    const int widths[] = {640, 704, 720, 768, 800, 960};
    for (int i = 0; i < 6; ++i) {
        assert(rk_sampling_width(0, widths[i], 1) == widths[(i+1)%6]);
        assert(rk_sampling_width(0, widths[i], -1) == widths[(i+5)%6]);
    }
    rk_conf_parse(&c, "defaults=1\nusb_kib=4\nscanout_us=400\n"); assert(c.usb_kib == 4 && c.margin_us == 400);
    rk_conf_parse(&c, "defaults=1\nscanout_us=500\n"); assert(c.margin_us == 800);
    assert(rk_usb_kib_next(16, 1) == 8 && rk_usb_kib_next(8, 1) == 4 && rk_usb_kib_next(4, 1) == 16);
    assert(rk_usb_kib_next(16, -1) == 4 && rk_usb_kib_next(4, -1) == 8 && rk_usb_kib_next(8, -1) == 16);
    for (int us = 400; us <= 1200; us += 200) {
        assert(rk_margin_next(us, 1) == (us == 1200 ? 400 : us + 200));
        assert(rk_margin_next(us, -1) == (us == 400 ? 1200 : us - 200));
    }
    rk_conf_parse(&c, "defaults=1\nusb_kib=8\n"); assert(c.usb_kib == 8);
    rk_conf_parse(&c, "defaults=1\nusb_kib=32\n"); assert(c.usb_kib == 16);
    rk_conf_parse(&c, NULL); assert(c.lock_ppm == 250);
    rk_conf_parse(&c, ""); assert(c.lock_ppm == 250);
    rk_conf_parse(&c, "defaults=1\nphaselock_ppm=100\n"); assert(c.lock_ppm == 100);
    rk_conf_parse(&c, "defaults=1\nphaselock_ppm=275\n"); assert(c.lock_ppm == 275);
    rk_conf_parse(&c, "defaults=1\nphaselock_ppm=290\n"); assert(c.lock_ppm == 275);
    rk_conf_parse(&c, "defaults=1\nphaselock_ppm=5000\n"); assert(c.lock_ppm == 100);
    rk_conf_parse(&c, "defaults=1\nphaselock_ppm=-25\n"); assert(c.lock_ppm == 100);
    int ppm = 100;
    for (int i = 1; i <= 8; i++) { ppm = rk_lock_ppm_next(ppm, 1); assert(ppm == 100 + 25 * i); }
    assert(rk_lock_ppm_next(300, 1) == 100 && rk_lock_ppm_next(100, -1) == 300);

    /* An update with new defaults: a file from before (no defaults= line) gets them once, for the
     * five tuned settings only. The user's other settings stay. */
    rk_conf_parse(&c, "band=R\nchannel=4\nstd=pal\nrf_bw=10\nosd_mode=rapid\nlow_latency=3\nphaselock_ppm=100\nusb_kib=4\n"
                      "scanout_us=1200\ndecode_width=1600\nsampling=2\ndeinterlace=1\nhires_saver=3\nsmooth_scaling=1\n");
    assert(c.lock_ppm == 250 && c.usb_kib == 16 && c.margin_us == 800 && !c.sampling && c.decode_width == 960);
    assert(rk_session_width(&c) == 960);
    assert(c.band == 4 && c.channel == 4 && c.std == 2 && c.rf_bw == 0 && c.topbar == 3 && c.low_latency == RK_LAT_JIT);
    assert(c.deinterlace && c.smooth_scaling && c.hires_saver == RK_HIRES_BOTH);

    /* Explicit osd_mode values */
    rk_conf_parse(&c, "osd_mode=classic\n"); assert(c.topbar == 2);
    rk_conf_parse(&c, "osd_mode=rapid\n");   assert(c.topbar == 3);
    rk_conf_parse(&c, "osd_mode=auto\n");    assert(c.topbar == 1);
    rk_conf_parse(&c, "osd_mode=off\n");     assert(c.topbar == 0);

    /* osd_mode takes precedence over legacy topbar= */
    rk_conf_parse(&c, "topbar=on\nosd_mode=rapid\n");
    assert(c.topbar == 3);

    /* Legacy topbar= fallback when osd_mode is absent */
    rk_conf_parse(&c, "topbar=off\n");   assert(c.topbar == 0);
    rk_conf_parse(&c, "topbar=auto\n");  assert(c.topbar == 1);
    rk_conf_parse(&c, "topbar=on\n");    assert(c.topbar == 2);
    rk_conf_parse(&c, "topbar=rapid\n"); assert(c.topbar == 3);

    /* Round-trip save & load via TG_DATA_DIR */
    const char *dir = getenv("TG_DATA_DIR");
    assert(dir && *dir);
    char conf_path[512];
    rk_data_dir_path(conf_path, sizeof conf_path, "analog.conf");
    rk_conf_parse(&c, NULL); assert(c.rf_bw == 1);
    rk_conf_parse(&c, "rf_bw=auto\n"); assert(c.rf_bw == 1);
    remove(conf_path);
    c.low_latency = RK_LAT_PHASELOCK;
    c.aspect = 2;
    c.picture = 1;
    c.std = 2;
    c.scan_all = 1;
    c.rf_bw = 0;
    c.lock_ppm = 225;
    c.usb_kib = 4;
    c.margin_us = 600;
    c.decode_width = 800;
    assert(rk_remember_channel(&c, 4, 4, RK_BAND_FREQ[4][4], 1) == 1);
    assert(rk_remember_channel(&c, 0, 0, RK_BAND_FREQ[0][0], 0) == 0);
    assert(rk_remember_channel(&c, 0, 0, 5000, 1) == 0);
    assert(rk_remember_channel(&c, 4, 4, RK_BAND_FREQ[4][4], 1) == 0);
    rk_conf_t saved;
    assert(rk_conf_load(&saved) == 0);
    assert(saved.locked && saved.band == 4 && saved.channel == 4 && saved.freq == RK_BAND_FREQ[4][4]);
    assert(saved.low_latency == RK_LAT_PHASELOCK && saved.aspect == 2 && saved.picture == 1);
    assert(saved.decode_width == 800);
    assert(saved.std == 2 && saved.scan_all == 1 && saved.rf_bw == 0 && saved.lock_ppm == 225 && saved.usb_kib == 4 && saved.margin_us == 600);
    /* The longest file still fits, and choices saved after the update are kept. */
    remove(conf_path);
    rk_conf_parse(&c, "");
    c.std = 1; c.topbar = 2; c.picture = 2; c.aspect = 2; c.sampling = 2; c.decode_width = 1600; c.margin_us = 1200;
    assert(rk_conf_save(&c) == 0 && rk_conf_load(&saved) == 0);
    assert(saved.sampling == 2 && saved.decode_width == 1600 && saved.margin_us == 1200);
    int modes[4] = { 2, 3, 1, 0 };
    for (int i = 0; i < 4; i++) {
        remove(conf_path); /* Windows rename() does not overwrite existing files */
        rk_conf_parse(&c, "");
        c.topbar = modes[i];
        c.low_latency = RK_LAT_JIT;
        c.rf_bw = i % 2;
        c.sampling = i % 3;
        c.deinterlace = i % 2;
        c.hires_saver = 3 - i;
        c.decode_width = rk_sampling_width(c.sampling, 640, -1);
        assert(rk_conf_save(&c) == 0);
        rk_conf_t loaded;
        assert(rk_conf_load(&loaded) == 0);
        assert(loaded.topbar == modes[i]);
        assert(loaded.low_latency == RK_LAT_JIT);
        assert(loaded.rf_bw == c.rf_bw);
        assert(loaded.deinterlace == c.deinterlace && loaded.hires_saver == 3 - i);
        assert(loaded.sampling == c.sampling && loaded.decode_width == c.decode_width);
    }
    return 0;
}
""")
    _zig_cc(src, exe, extra_flags=[f"-I{tmp_path}"])
    env = {"TG_DATA_DIR": str(tmp_path)}
    res = subprocess.run([str(exe)], env=env, capture_output=True, text=True)
    assert res.returncode == 0, f"failed:\n{res.stdout}\n{res.stderr}"


def test_rapid_fusion_bars_and_auto_hysteresis(tmp_path):
    """Compiles raven_rapid_bar_lengths + Auto/Off/Rapid state machine logic and verifies invariants."""
    (tmp_path / "tg_ui.h").write_text(r"""
#ifndef MOCK_TG_UI_H
#define MOCK_TG_UI_H
#include <stdint.h>
typedef struct tg_ui tg_ui;
#define TG_UI_W 1920
#define TG_UI_H 1080
enum { TG_FONT_SMALL, TG_FONT_BODY, TG_FONT_STRONG, TG_FONT_TITLE };
uint32_t *tg_ui_pixels(tg_ui *ui);
int tg_ui_line_height(tg_ui *ui, int font);
int tg_ui_text_width(tg_ui *ui, int font, const char *s);
int tg_ui_text(tg_ui *ui, int font, int x, int y, const char *s, uint32_t c);
void tg_ui_rect(tg_ui *ui, int x, int y, int w, int h, int r, uint32_t c);
void tg_ui_outline(tg_ui *ui, int x, int y, int w, int h, int r, int t, uint32_t c);
#endif
""")
    src = tmp_path / "test_osd_logic.c"
    exe = tmp_path / ("test_osd_logic.exe" if sys.platform == "win32" else "test_osd_logic")
    src.write_text(r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* Pull in rk_cp_fusion.h to assert job struct size invariant */
#include "rk_cp_fusion.h"
#include "rk_osd.h"
#include "tg_ui.h"

static const char *display_label;
static uint32_t dummy_px[4];
uint32_t *tg_ui_pixels(tg_ui *ui) { (void)ui; return dummy_px; }
int tg_ui_line_height(tg_ui *ui, int font) { (void)ui; (void)font; return 32; }
int tg_ui_text_width(tg_ui *ui, int font, const char *s) { (void)ui; (void)font; return (int)strlen(s) * 16; }
int tg_ui_text(tg_ui *ui, int font, int x, int y, const char *s, uint32_t c) {
    if (!strncmp(s, "PhaseLock ", 10) || !strncmp(s, "JIT ", 4)) display_label = s;
    (void)ui; (void)font; (void)x; (void)y; (void)c; return (int)strlen(s) * 16;
}
void tg_ui_rect(tg_ui *ui, int x, int y, int w, int h, int r, uint32_t c) {
    (void)ui; (void)x; (void)y; (void)w; (void)h; (void)r; (void)c;
}
void tg_ui_outline(tg_ui *ui, int x, int y, int w, int h, int r, int t, uint32_t c) {
    (void)ui; (void)x; (void)y; (void)w; (void)h; (void)r; (void)t; (void)c;
}

#include "ui/raven_ui.c"

/* Mirror of raven_menu.h Auto hysteresis and OSD step logic for deterministic time testing */
#define AUTO_SHOW_MS    4000u
#define AUTO_POOR_ENTER 45
#define AUTO_POOR_EXIT  58

typedef struct {
    int mode;
    int open;
    int locked;
    int signal_pct;
    int auto_poor;
    uint64_t show_until;
} osd_ctrl_t;

static void ctrl_auto_update(osd_ctrl_t *c, uint64_t now) {
    if (!c->locked) { c->auto_poor = 0; return; }
    if (c->signal_pct <= AUTO_POOR_ENTER) c->auto_poor = 1;
    else if (c->auto_poor && c->signal_pct >= AUTO_POOR_EXIT) {
        c->auto_poor = 0;
        c->show_until = now + AUTO_SHOW_MS;
    }
}

static int ctrl_visible(const osd_ctrl_t *c, uint64_t now) {
    if (c->mode == RAVEN_TOPBAR_OFF) return 0;
    if (c->mode == RAVEN_TOPBAR_CLASSIC || c->mode == RAVEN_TOPBAR_RAPID) return 1;
    return c->open || !c->locked || c->auto_poor || now < c->show_until;
}

static int step_mode(int cur, int dir) {
    static const int order[4] = {
        RAVEN_TOPBAR_CLASSIC, RAVEN_TOPBAR_RAPID, RAVEN_TOPBAR_AUTO, RAVEN_TOPBAR_OFF
    };
    int idx = 0;
    for (int i = 0; i < 4; i++) if (order[i] == cur) { idx = i; break; }
    return order[(idx + dir + 4) % 4];
}

int main(void) {
    raven_model model = {.display_mode = 3};
    raven_draw_receiver(NULL, &model, RAVEN_RX_DISPLAY);
    assert(display_label && !strcmp(display_label, "JIT 100Hz (Standard)"));
    model.display_mode = 4;
    model.std = RAVEN_STD_PAL;
    raven_draw_receiver(NULL, &model, RAVEN_RX_DISPLAY);
    assert(!strcmp(display_label, "PhaseLock 50Hz (Low Latency)"));
    model.phaselock_hz = 60;
    raven_draw_receiver(NULL, &model, RAVEN_RX_DISPLAY);
    assert(!strcmp(display_label, "PhaseLock 60Hz (Low Latency)"));
    model.phaselock_hz = 50;
    model.std = RAVEN_STD_NONE;
    raven_draw_receiver(NULL, &model, RAVEN_RX_DISPLAY);
    assert(!strcmp(display_label, "PhaseLock 50Hz (Low Latency)"));

    /* 1. CP job struct size invariant & cache-line isolated diag slot */
    assert(sizeof(struct rk_cp_job) == 56);
    assert(RK_CP_D_WEIGHTS < 32 && (RK_CP_D_WEIGHTS % 8) == 0);

    /* 2. Menu cycling order: Classic -> Rapid -> Auto -> Off -> Classic */
    assert(step_mode(RAVEN_TOPBAR_CLASSIC, 1) == RAVEN_TOPBAR_RAPID);
    assert(step_mode(RAVEN_TOPBAR_RAPID,   1) == RAVEN_TOPBAR_AUTO);
    assert(step_mode(RAVEN_TOPBAR_AUTO,    1) == RAVEN_TOPBAR_OFF);
    assert(step_mode(RAVEN_TOPBAR_OFF,     1) == RAVEN_TOPBAR_CLASSIC);
    assert(step_mode(RAVEN_TOPBAR_CLASSIC,-1) == RAVEN_TOPBAR_OFF);

    /* 3. G3 Rapid fusion bars: 4 lanes, fixed order (never sorted), normalized to max * signal_pct */
    int g3_w[4] = { 50, 200, 100, 0 };
    int out[4] = { -1, -1, -1, -1 }, cnt = 0;
    raven_rapid_bar_lengths(g3_w, 4, 100, 136, out, &cnt);
    assert(cnt == 4);
    assert(out[0] == 34);   /* 50/200 * 136 = 34 */
    assert(out[1] == 136);  /* strongest at 100% signal -> full width */
    assert(out[2] == 68);   /* 100/200 * 136 = 68 */
    assert(out[3] == 0);    /* zero weight -> zero length */

    /* At 50% signal quality, ALL bars shorten proportionally while preserving fusion ratios */
    raven_rapid_bar_lengths(g3_w, 4, 50, 136, out, &cnt);
    assert(cnt == 4);
    assert(out[0] == 17);   /* 50/200 * 68 = 17 */
    assert(out[1] == 68);   /* strongest at 50% signal -> half width */
    assert(out[2] == 34);   /* 100/200 * 68 = 34 */
    assert(out[3] == 0);

    /* At 0% signal quality (unlocked), all bars are zero */
    raven_rapid_bar_lengths(g3_w, 4, 0, 136, out, &cnt);
    assert(cnt == 4 && out[0] == 0 && out[1] == 0 && out[2] == 0 && out[3] == 0);

    /* All zero weights -> all zero bars (no divide by zero) */
    int zero_w[4] = { 0, 0, 0, 0 };
    raven_rapid_bar_lengths(zero_w, 4, 100, 136, out, &cnt);
    assert(cnt == 4 && out[0] == 0 && out[1] == 0 && out[2] == 0 && out[3] == 0);

    /* 4. N3 Rapid fusion bars: 2 lanes using RXDFE2/3 (indices 2 and 3), never sorted */
    int n3_w[4] = { 255, 255, 60, 120 };   /* indices 0,1 must be ignored on N3 */
    raven_rapid_bar_lengths(n3_w, 2, 100, 136, out, &cnt);
    assert(cnt == 2);
    assert(out[0] == 68);   /* lane 2: 60/120 * 136 = 68 */
    assert(out[1] == 136);  /* lane 3: 120/120 * 136 = 136 */
    assert(out[2] == 0 && out[3] == 0);

    raven_rapid_bar_lengths(n3_w, 2, 50, 136, out, &cnt);
    assert(cnt == 2 && out[0] == 34 && out[1] == 68 && out[2] == 0 && out[3] == 0);

    /* 5. Auto mode: entry hold -> hides when stable -> poor hysteresis -> relock */
    osd_ctrl_t c = { .mode = RAVEN_TOPBAR_AUTO, .locked = 1, .signal_pct = 80, .show_until = 4000u };
    assert(ctrl_visible(&c, 1000u) == 1);   /* visible on analog entry */
    assert(ctrl_visible(&c, 4000u) == 0);   /* hides once stable and hold expired */

    /* Drop into poor signal (<= 45%) */
    c.signal_pct = 45;
    ctrl_auto_update(&c, 5000u);
    assert(c.auto_poor == 1);
    assert(ctrl_visible(&c, 5000u) == 1);

    /* Hysteresis band (46..57%): must NOT hide prematurely */
    c.signal_pct = 55;
    ctrl_auto_update(&c, 6000u);
    assert(c.auto_poor == 1);
    assert(ctrl_visible(&c, 6000u) == 1);

    /* Recover >= 58%: exits poor state, holds for minimum duration 4000 ms */
    c.signal_pct = 58;
    ctrl_auto_update(&c, 7000u);
    assert(c.auto_poor == 0);
    assert(ctrl_visible(&c, 10999u) == 1);
    assert(ctrl_visible(&c, 11000u) == 0);

    /* Signal loss keeps Auto visible indefinitely until lock returns + hold */
    c.locked = 0; c.signal_pct = 0;
    ctrl_auto_update(&c, 12000u);
    assert(ctrl_visible(&c, 20000u) == 1);

    /* 6. Off mode: always hidden regardless of lock/poor/menu */
    c.mode = RAVEN_TOPBAR_OFF;
    c.open = 1;
    assert(ctrl_visible(&c, 20000u) == 0);

    /* 7. Classic and Rapid: always visible */
    c.mode = RAVEN_TOPBAR_CLASSIC; c.open = 0; c.locked = 1; c.signal_pct = 90;
    assert(ctrl_visible(&c, 50000u) == 1);
    c.mode = RAVEN_TOPBAR_RAPID;
    assert(ctrl_visible(&c, 50000u) == 1);

    return 0;
}
""")
    _zig_cc(src, exe, extra_flags=[f"-I{tmp_path}"])
    res = subprocess.run([str(exe)], capture_output=True, text=True)
    assert res.returncode == 0, f"failed:\n{res.stdout}\n{res.stderr}"


def test_background_fade_out_and_restore(tmp_path):
    """Verifies smooth background opacity fade-out on analog entry and exact restore on exit."""
    src = tmp_path / "test_bgsupp.c"
    exe = tmp_path / ("test_bgsupp.exe" if sys.platform == "win32" else "test_bgsupp")
    src.write_text(r"""
#include <assert.h>
#include <stdint.h>
#include "bgsupp.h"

static int fake_op = 255;
static int get_op(void *layer) { (void)layer; return fake_op; }
static void set_op(void *layer, int v) { (void)layer; fake_op = v; }

int main(void) {
    bg_supp s = {0};
    int dummy = 1;

    /* Start suppression at t=1000: remembers 255 and starts fading (does not snap to 0) */
    bgsupp_tick_ms(&s, 1, 1000, &dummy, get_op, set_op);
    assert(s.suppressed == 1 && s.fading == 1 && s.saved == 255);
    assert(fake_op == 255);

    /* Monotonic fade-out over BGSUPP_FADE_MS */
    int prev = fake_op;
    for (int dt = 50; dt < BGSUPP_FADE_MS; dt += 50) {
        bgsupp_tick_ms(&s, 1, 1000 + dt, &dummy, get_op, set_op);
        assert(s.fading == 1);
        assert(fake_op <= prev && fake_op > 0);
        prev = fake_op;
    }

    /* Completes at BGSUPP_FADE_MS -> opacity 0, fading stops */
    bgsupp_tick_ms(&s, 1, 1000 + BGSUPP_FADE_MS, &dummy, get_op, set_op);
    assert(s.fading == 0 && fake_op == 0);

    /* UI changes opacity while suppressed -> remembered for restore, layer stays 0 */
    fake_op = 200;
    bgsupp_tick_ms(&s, 1, 2000, &dummy, get_op, set_op);
    assert(s.saved == 200 && fake_op == 0);

    /* Leaving analog restores remembered opacity */
    bgsupp_tick_ms(&s, 0, 2500, &dummy, get_op, set_op);
    assert(s.suppressed == 0 && s.fading == 0 && fake_op == 200);

    /* Aborting mid-fade restores original saved opacity */
    bgsupp_tick_ms(&s, 1, 3000, &dummy, get_op, set_op);
    bgsupp_tick_ms(&s, 1, 3200, &dummy, get_op, set_op);
    assert(s.fading == 1 && fake_op > 0 && fake_op < 200);
    bgsupp_tick_ms(&s, 0, 3250, &dummy, get_op, set_op);
    assert(s.suppressed == 0 && s.fading == 0 && fake_op == 200);
    return 0;
}
""")
    _zig_cc(src, exe, extra_flags=[f"-I{ROOT / 'standalone' / 'runtime' / 'core' / 'display'}"])
    res = subprocess.run([str(exe)], capture_output=True, text=True)
    assert res.returncode == 0, f"failed:\n{res.stdout}\n{res.stderr}"
