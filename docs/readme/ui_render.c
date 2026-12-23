/*
 * ui_render: draws one Raven screen with the goggles' own UI code (raven_ui.c on the
 * tinkerglass tg_ui drawing library) into a raw 1920x1080 straight-alpha ARGB file.
 * docs/readme/render.py builds it on the PC and lays the result over a photo.
 *
 *   ui_render <font dir> <logo.rgba> <screen> <out.argb>
 *
 * The receiver data is made up: one quad on R5, a weaker VTX on F2.
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ui_internal.h"
#include "raven_ui.h"
#include "analog_conf.h"

void ui_log(tg_ui *ui, char level, const char *fmt, ...)
{
    (void)ui; (void)level; (void)fmt;
}

uint32_t *tg_ui_pixels(tg_ui *ui) { return ui->px; }

static void fill_scan(raven_model *m)
{
    static const struct { int band, ch, dbm, video; } s[] = {
        { 4, 4, -38, 1 }, { 3, 1, -71, 1 }, { 1, 3, -84, 0 }, { 0, 6, -88, 0 }, { 2, 5, -91, 0 },
    };
    m->nscan = (int)(sizeof s / sizeof s[0]);
    for (int i = 0; i < m->nscan; i++) {
        m->scan[i].band = s[i].band;
        m->scan[i].ch = s[i].ch;
        m->scan[i].freq = RK_BAND_FREQ[s[i].band][s[i].ch];
        m->scan[i].dbm = s[i].dbm;
        m->scan[i].video = s[i].video;
    }
}

int main(int argc, char **argv)
{
    if (argc != 5) {
        fprintf(stderr, "usage: ui_render <font dir> <logo.rgba> <screen> <out.argb>\n");
        return 2;
    }
    static struct tg_ui ui;
    ui.px = calloc((size_t)TG_UI_W * TG_UI_H, 4);
    if (!ui.px || ui_fonts_load(&ui, argv[1]) < 0) { fprintf(stderr, "fonts missing\n"); return 1; }
    if (raven_logo_load(argv[2]) < 0) fprintf(stderr, "logo missing: text header\n");

    raven_model m;
    memset(&m, 0, sizeof m);
    m.nbands = RK_NUM_BANDS;
    m.band_letters = RK_BAND_LETTERS;
    m.band_freq = RK_BAND_FREQ;
    m.band = 4; m.ch = 4; m.freq = RK_BAND_FREQ[4][4];
    m.dbm = -38; m.locked = 1; m.std = RAVEN_STD_NTSC;
    m.fps_feed = 60; m.fps_out = 60;
    m.topbar = RAVEN_TOPBAR_AUTO; m.aspect = 0;
    m.lock_ppm = 200;
    m.usb_kib = 16;
    m.margin_us = 1200;
    m.rf_bw = 1;
    m.decode_width = 640;
    fill_scan(&m);

    const char *s = argv[3];
    raven_clear(&ui);
    if (!strcmp(s, "menu")) {
        raven_draw_menu(&ui, &m, RAVEN_ROW_CHANNEL);
    } else if (!strcmp(s, "topbar")) {
        raven_draw_topbar(&ui, &m);
    } else if (!strcmp(s, "scan")) {
        raven_draw_scan(&ui, &m, 0);
    } else if (!strcmp(s, "scanning")) {
        m.nscan = 2;
        m.scan_running = 1; m.scan_progress = 31; m.scan_total = 56; m.scan_seconds = 3;
        raven_draw_scan(&ui, &m, 0);
    } else if (!strcmp(s, "receiver")) {
        raven_draw_receiver(&ui, &m, RAVEN_RX_ASPECT);
    } else if (!strcmp(s, "restart")) {
        raven_draw_restart(&ui, 0);
    } else if (!strcmp(s, "experimental")) {
        m.display_mode = 4;
        raven_draw_experimental(&ui, &m, RAVEN_EXP_SAMPLING);
    } else if (!strcmp(s, "grid")) {
        raven_draw_grid(&ui, &m, 4, 4);
    } else if (!strcmp(s, "diag")) {
        raven_diag d = { .valid = 1, .freq = m.freq, .dbm = -38, .link = 1, .fields = 60, .shown = 60,
                         .blocks = 939, .gain_db = 42, .gain_auto = 1, .demod_pct = 71, .decode_pct = 38,
                         .input_hz = 15360000, .uptime_s = 754, .std = RAVEN_STD_NTSC, .s2_usb = 1,
                         .demod = "QuadFusion", .workers = 2, .worker_pct = {52, 47} };
        raven_draw_diag(&ui, &m, &d);
    } else if (!strcmp(s, "toast")) {
        raven_draw_topbar(&ui, &m);
        raven_draw_toast(&ui, &m);
    } else if (!strcmp(s, "about")) {
        raven_draw_about(&ui, RAVEN_VERSION);
    } else if (!strcmp(s, "splash")) {   /* standalone/tools/gen_splash.py: tgd's start screen */
        raven_draw_message(&ui, "Starting RAVEN", "One moment: RAVEN is loading into your goggles");
    } else if (!strcmp(s, "message")) {
        raven_draw_message(&ui, "Starting analog", "Loading Sparrow2 & starting receiver... 4 s");
    } else if (!strcmp(s, "novideo")) {
        m.locked = 0; m.dbm = -97;
        raven_draw_novideo(&ui, &m);
    } else {
        fprintf(stderr, "unknown screen %s\n", s);
        return 2;
    }

    FILE *f = fopen(argv[4], "wb");
    if (!f || fwrite(ui.px, 4, (size_t)TG_UI_W * TG_UI_H, f) != (size_t)TG_UI_W * TG_UI_H) return 1;
    fclose(f);
    return 0;
}
