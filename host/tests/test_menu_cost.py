"""The open menu must not cost the picture: what lies behind the card is not scaled, and the menu is
only drawn again when something on it changed. The result on the panel stays the same, bit for bit."""

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
MOD = ROOT / "tinkerglass" / "twotoz_analog"
RUNTIME = ROOT / "standalone" / "runtime"

PICTURE = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "rk_canvas.h"
#include "ui/raven_overlay.h"
#include "video0_scale.h"

enum { W = 1920, H = 1080 };
static uint32_t canvas[W*H];
static struct raven_ovl ovl;
static uint8_t src[2][960*288], uvs[2][960*144];
static uint8_t out[2][W*H], outc[2][W*H/2];
static struct v0_bilinear_rows rows[2][2];
static struct v0_history hist[2];
static struct v0_bilinear_map map;
static uint8_t bars[2][H];
static unsigned width, covered, seed = 5;
static unsigned rnd(unsigned n) { seed = seed * 1664525u + 1013904223u; return (seed >> 12) % n; }

/* as v0_active and v0_blend in video0_plane.h */
static int active(void *ctx, unsigned y, unsigned uv)
{
    (void)ctx;
    if (!(uv ? raven_ovl_uv_active(&ovl, y) : raven_ovl_y_active(&ovl, y))) return 0;
    const unsigned shown = raven_ovl_shown(&ovl, y, uv, (W + width) / 2);
    covered += shown < W;
    return (int)shown;
}
static void blend(void *ctx, unsigned y, unsigned uv, uint8_t *row)
{
    (void)ctx;
    if (uv) raven_ovl_uv_row(&ovl, y, row);
    else raven_ovl_y_row(&ovl, y, row);
}
static void rect(int x0, int y0, int x1, int y1, uint32_t c)
{
    for (int y = y0; y < y1; ++y) for (int x = x0; x < x1; ++x) canvas[y*W + x] = c;
}

/* The blocks against each pixel on its own. */
static void encoded(void)
{
    static uint8_t row[W];
    raven_ovl_build(&ovl, canvas, 0, H);
    for (unsigned y = 0; y < H; ++y) {
        const uint32_t *p = canvas + y*W;
        for (unsigned x = 0; x < W; ++x) row[x] = (uint8_t)(x*7 + y);
        if (raven_ovl_y_active(&ovl, y)) raven_ovl_y_row(&ovl, y, row);
        for (unsigned x = 0; x < W; ++x) {
            uint8_t pre, ia;
            raven_px_y(p[x], &pre, &ia);
            assert(row[x] == (uint8_t)(pre + raven_div255((uint8_t)(x*7 + y) * (unsigned)ia)));
        }
        if (y & 1) continue;
        for (unsigned x = 0; x < W; ++x) row[x] = (uint8_t)(x*5 + y);
        if (raven_ovl_uv_active(&ovl, y/2)) raven_ovl_uv_row(&ovl, y/2, row);
        for (unsigned x = 0; x < W; x += 2) {
            uint8_t u, v, ia;
            raven_px_uv(p, p + W, x, &u, &v, &ia);
            assert(row[x] == (uint8_t)(u + raven_div255((uint8_t)(x*5 + y) * (unsigned)ia)));
            assert(row[x+1] == (uint8_t)(v + raven_div255((uint8_t)((x+1)*5 + y) * (unsigned)ia)));
        }
    }
}

int main(void)
{
    for (int turn = 0; turn < 10; ++turn) {
        memset(canvas, 0, sizeof canvas);
        const int x = turn < 4 ? 1196 : 16 + (int)rnd(1300), y = turn < 4 ? 96 : (int)rnd(400);
        const int w = turn < 4 ? 660 : 40 + (int)rnd((unsigned)(W-40-x)), h = 200 + (int)rnd(480);
        if (turn & 1) rect(0, 0, W, 84, 0xa60a0d10u);
        if (turn == 9) rect(0, 90, W, 700, 0xff101419u);        /* all of the picture */
        rect(x, y, x+w, y+h, 0xff101419u);
        rect(x, y, x+9, y+9, 0x55101419u);                      /* corners */
        rect(x+w-9, y+h-9, x+w, y+h, 0);
        for (int i = 0; i < 300; ++i) canvas[(y+20+(int)rnd(60))*W + x+10+(int)rnd(30)] = 0xff000000u | rnd(1u<<20)*13u;
        rect(x+3, y+100, x+w-3, y+140, 0xc0ffffffu);            /* video shows through these rows */
        encoded();

        const unsigned height = turn & 2 ? 288 : 240, noise = turn % 3 * 14;
        for (int p = 0; p < 2; ++p)
            for (unsigned i = 0; i < 960*height; ++i) {
                const unsigned px = i%960, py = 2*(i/960) + (unsigned)p;
                src[p][i] = (uint8_t)(((2*px + 3*py)/150 & 1 ? 170 : 60) + (noise ? rnd(2*noise+1) : 0));
                if (i < 960*height/2) uvs[p][i] = (uint8_t)(100 + (px + 3*py)/40 + rnd(5));
            }
        v0_src_width = 960;
        v0_smooth = turn % 4 != 3;
        width = turn % 5 == 4 ? 1920 : 1440;
        v0_pq_level = noise * 12;
        v0_bilinear_map_init(&map, width);
        memset(bars, 0, sizeof bars);
        memset(hist, 0, sizeof hist);
        covered = 0;
        for (unsigned gen = 1; gen <= 5; ++gen) {
            const unsigned lower = gen & 1;
            v0_vshift = lower ? 1 : -1;
            if (gen == 4) for (unsigned i = 0; i < 960*60; ++i) src[lower][i] = (uint8_t)rnd(256);   /* moves */
            const unsigned step = 2*(4 + rnd(60));
            for (int with = 0; with < 2; ++with) {
                for (int uv = 0; uv < 2; ++uv) {
                    v0_bilinear_rows_reset(&rows[with][uv]);
                    if (with) rows[with][uv].bars = bars[uv];
                    if (!uv) rows[with][uv].history = &hist[with];
                    for (unsigned t = 0; t < (unsigned)H >> uv; t += step >> uv) {
                        const unsigned b = t + (step >> uv) < (unsigned)H >> uv ? t + (step >> uv) : (unsigned)H >> uv;
                        v0_resample_bilinear_with_cache(width, uv ? uvs[lower] : src[lower], height >> uv, 0, height >> uv,
                            t, b, (unsigned)uv, uv ? outc[with] : out[with], W, NULL, with ? active : NULL,
                            with ? blend : NULL, &map, &rows[with][uv], gen);
                    }
                }
            }
            /* without the layer, and the layer over the finished rows */
            for (unsigned r = 0; r < H; ++r) if (raven_ovl_y_active(&ovl, r)) raven_ovl_y_row(&ovl, r, out[0] + r*W);
            for (unsigned r = 0; r < H/2; ++r) if (raven_ovl_uv_active(&ovl, r)) raven_ovl_uv_row(&ovl, r, outc[0] + r*W);
            assert(!memcmp(out[0], out[1], sizeof out[0]));
            assert(!memcmp(outc[0], outc[1], sizeof outc[0]));
        }
        if (turn < 4) assert((covered > 1000) == (width == 1440));     /* the menu's place: right of a 4:3 picture */
        if (turn == 9) assert(covered > 1000);
    }
    puts("ok");
    return 0;
}
"""


def test_picture_with_the_menu_over_it(tmp_path):
    src = tmp_path / "picture.c"
    src.write_text(PICTURE, encoding="utf-8")
    exe = tmp_path / "picture.exe"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-w", f"-I{ROOT / 's2'}", f"-I{MOD}",
                    str(src), "-o", str(exe)], check=True)
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stdout + run.stderr


THREAD = r"""
#include <assert.h>
#include <stdarg.h>
#include "analog_conf.h"
#include "rk_canvas.h"
#include "tg_ui.h"
#include "ui_internal.h"
#include "video0_plane.h"
#include "ui/raven_ui.c"
static int menus, bars_drawn, moves;
#define raven_draw_menu(...) (menus++, raven_draw_menu(__VA_ARGS__))
#define raven_draw_receiver(...) (menus++, raven_draw_receiver(__VA_ARGS__))
#define raven_draw_experimental(...) (menus++, raven_draw_experimental(__VA_ARGS__))
#define raven_draw_topbar(...) (bars_drawn++, raven_draw_topbar(__VA_ARGS__))
#define raven_draw_rapid_osd(...) (bars_drawn++, raven_draw_rapid_osd(__VA_ARGS__))
#define raven_draw_moved(...) (moves++, raven_draw_moved(__VA_ARGS__))
#include "view_menu.h"

void ui_log(tg_ui *ui, char l, const char *f, ...) { (void)ui; (void)l; (void)f; }
uint32_t *tg_ui_pixels(tg_ui *ui) { return ui->px; }

static struct view_menu vm;
static struct raven_ovl *want;
static tg_ui ref;

/* Ask, wait, and compare what is shown with the same scene drawn from nothing. */
static void show(const char *what, int menu_draws, int bar_draws)
{
    menus = bars_drawn = moves = 0;
    vm.last_req_ms = 0;
    vm_render(&vm);
    for (;;) {
        pthread_mutex_lock(&vm.mu);
        const int ready = vm.req == vm.done;
        pthread_mutex_unlock(&vm.mu);
        if (ready) break;
        usleep(200);
    }
    const int m = menus, b = bars_drawn;
    if (m != menu_draws || b != bar_draws) {
        fprintf(stderr, "%s: menu drawn %d times, not %d; bar %d, not %d\n", what, m, menu_draws, b, bar_draws);
        exit(1);
    }
    memset(ref.px, 0, (size_t)TG_UI_W * TG_UI_H * 4u);
    if (vm_topbar_visible(&vm)) {
        if (vm.m.topbar == RAVEN_TOPBAR_RAPID) raven_draw_rapid_osd(&ref, &vm.m);
        else raven_draw_topbar(&ref, &vm.m);
    }
    int t, e;
    if (vm.open) vm_draw_screen(&ref, &vm.m, vm.screen, vm.sel, vm_cur(&vm), &vm.diag, &t, &e);
    if (memcmp(ref.px, vm.ui->px, (size_t)TG_UI_W * TG_UI_H * 4u)) { fprintf(stderr, "%s: canvas differs\n", what); exit(1); }
    raven_ovl_build(want, ref.px, 0, TG_UI_H);
    static uint8_t p[1920], q[1920];
    for (unsigned y = 0; y < 1080; ++y) {
        memset(p, 90, sizeof p);
        memset(q, 90, sizeof q);
        if (raven_ovl_y_active(want, y)) raven_ovl_y_row(want, y, p);
        if (raven_ovl_y_active(v0_menu, y)) raven_ovl_y_row(v0_menu, y, q);
        if (memcmp(p, q, sizeof p)) { fprintf(stderr, "%s: row %u differs\n", what, y); exit(1); }
    }
}

int main(int argc, char **argv)
{
    (void)argc;
    vm_brain_init(&vm, 0);
    vm.ui = calloc(1, sizeof *vm.ui);
    vm.ui->px = calloc((size_t)TG_UI_W * TG_UI_H, 4);
    ref.px = calloc((size_t)TG_UI_W * TG_UI_H, 4);
    vm.ovl[0] = calloc(1, sizeof *want);
    vm.ovl[1] = calloc(1, sizeof *want);
    want = calloc(1, sizeof *want);
    assert(!ui_fonts_load(vm.ui, argv[1]) && !ui_fonts_load(&ref, argv[1]));
    pthread_mutex_init(&vm.mu, NULL);
    pthread_cond_init(&vm.cv, NULL);
    assert(!pthread_create(&vm.th, NULL, vm_thread, &vm));
    vm.ready = 1;
    vm.m.topbar = RAVEN_TOPBAR_CLASSIC;
    vm.m.locked = 1;
    vm.m.std = RAVEN_STD_NTSC;
    vm.m.dbm = -60;
    show("bar", 0, 1);
    vm.open = 1;
    vm.dirty = 1;
    show("open", 1, 0);
    for (int i = 0; i < 5; ++i) {
        vm.m.dbm--;
        vm.m.fps_out = 55 + i;
        show("signal and frame rate", 0, 1);
    }
    vm.m.display_state ^= 1;
    vm.dirty = 1;
    show("nothing new", 0, 0);
    snprintf(vm.diag.display_info, sizeof vm.diag.display_info, "act");
    vm.m.dbm--;
    show("a diagnostic that is not on the screen", 0, 1);
    vm.sel = RAVEN_ROW_RECEIVER;
    show("next row", 0, 0);
    assert(moves == 1);
    vm.m.nscan = 1;
    vm.m.scan[0] = (raven_scan_ent){4, 4, 5806, -50, 1};
    vm.dirty = 1;
    show("best signal", 1, 0);
    vm.screen = VM_SCR_RX;
    show("receiver page", 1, 0);
    vm.m.aspect = 1;
    vm.dirty = 1;
    show("aspect", 1, 0);
    vm.m.locked = 0;
    show("lock lost", 1, 1);
    vm.screen = VM_SCR_MENU;
    vm.m.topbar = RAVEN_TOPBAR_RAPID;
    vm.m.signal_pct = 80;
    vm.m.fusion_w[0] = 255;
    show("rapid", 1, 1);
    vm.m.fusion_w[1] = 200;
    show("rapid bars with the menu open", 0, 1);
    /* closed and opened again while the drawing thread still has the open menu */
    vm.m.topbar = RAVEN_TOPBAR_OFF;
    vm.dirty = 1;
    show("bar off", 1, 0);
    vm.open = 0;
    vm_render(&vm);
    assert(!v0_menu);
    vm.open = 1;
    vm.dirty = 1;
    show("open again", 0, 0);
    /* every step on every list page, also from the last row to the first */
    static const struct { int screen, n, *sel; } pages[] = {
        {VM_SCR_MENU, RAVEN_ROW_COUNT, &vm.sel}, {VM_SCR_RX, RAVEN_RX_COUNT, &vm.rx_sel}, {VM_SCR_EXP, RAVEN_EXP_COUNT, &vm.exp_sel}};
    for (int set = 0; set < 4; ++set) {
        vm.m.decode_width = set & 1 ? 1280 : 960;
        vm.m.rf_bw = set >> 1;
        vm.m.nscan = set & 1;
        vm.m.disabled = set == 3 ? 1u << RAVEN_ROW_SCAN : 0;
        for (int p = 0; p < 3; ++p) {
            vm.screen = pages[p].screen;
            *pages[p].sel = 0;
            vm.dirty = 1;
            show("page", 1, 0);
            for (int i = 1; i <= 2*pages[p].n; ++i) {
                *pages[p].sel = i <= pages[p].n ? i % pages[p].n : (i * 5 + 3) % pages[p].n;
                const int same = vm_scene_now(&vm).cur == vm.want.cur && vm_scene_now(&vm).sel == vm.want.sel;
                show("move", 0, 0);
                assert(moves == !same);
            }
        }
    }
    puts("ok");
    return 0;
}
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the viewer's headers need Linux")
def test_menu_is_drawn_only_when_it_changes(tmp_path):
    stubs = tmp_path / "stubs" / "sys"
    stubs.mkdir(parents=True)
    (stubs / "system_properties.h").write_text(
        "#pragma once\n#define PROP_VALUE_MAX 92\n"
        "static inline int __system_property_get(const char *n, char *v) { (void)n; v[0] = 0; return 0; }\n"
        "static inline int __system_property_set(const char *n, const char *v) { (void)n; (void)v; return 0; }\n",
        encoding="utf-8")
    src = tmp_path / "thread.c"
    src.write_text(THREAD, encoding="utf-8")
    exe = tmp_path / "thread"
    ui = RUNTIME / "lib" / "ui"
    includes = [f"-I{p}" for p in (stubs.parent, MOD, MOD / "ui", ui, RUNTIME / "sdk", RUNTIME / "common", ROOT / "s2", ROOT / "device")]
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-w", "-D_GNU_SOURCE", *includes, str(src),
                    str(ui / "draw.c"), "-o", str(exe), "-lm", "-ldl", "-lpthread"], check=True)
    run = subprocess.run([str(exe), str(ui / "font")], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stdout + run.stderr
