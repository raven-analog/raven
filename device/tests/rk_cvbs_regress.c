/*
 * rk_cvbs_regress.c — #23 regression and per-stage timing harness for the CVBS decoder.
 *
 * Feeds one FM_S8 file (the hook's stream format 5: signed FM, 127 codes per pi) through the
 * decoder's public stream API exactly as rk_analogd does: each block is copied into the next slot
 * of a receive ring and handed to rk_cvbs_feed where it lies, and a slot is reused only once the
 * decoder has released it. It prints one hash per decoded field plus per-block timings. Build it
 * twice from the same source to compare implementations on identical input:
 *
 *   NEON build       (aarch64, default)                          the shipped paths
 *   plain-C build    -DRK_NO_NEON -fno-vectorize -fno-slp-vectorize   the scalar reference
 *
 * On a PC (x86) only the plain-C paths exist; it checks the recorded golden output, ground-truth
 * sync edges, determinism, block-size and gap handling. host/raven_analog/neon_regress.py builds,
 * runs and compares it.
 *
 *   rk_cvbs_regress in=FILE [color=0|1] [std=auto|ntsc|pal] [blk=N] [ring=K] [split=SEED]
 *                   [gaps=OFF:LEN,...] [repeat=N] [async=0|1|2] [workers=N] [out=packed|nv12] [edges=FILE]
 *                   [dump=FILE] [lead=N] [gapsfile=FILE]
 *
 * blk=N: samples per block (default 32736, one hook block); split=S: block sizes 1..blk drawn
 * from seed S instead, as uneven USB delivery. ring=K: receive slots (default 48). A block never
 * crosses a gap: the samples OFF..OFF+LEN are dropped and the next block carries gap=LEN, like
 * the daemon after a lost block. Every released slot is overwritten with a pattern at once, so a
 * read after release changes the output.
 *
 * Output (key=value lines): "field n=.. rows=.. color=.. hash=.. nv12=..", a "job_ns" summary of
 * the per-block feed time and a final "summary" line. Copyright (C) 2026 the Raven
 * authors.
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#define _GNU_SOURCE /* syscall() on glibc */
#define _POSIX_C_SOURCE 200809L
#include "fm_cvbs_demod.h"
#include "rk_cvbs_stream.h"
#include "../../s2/rk_canvas.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define MAX_GAPS 8192   /* gapsfile=: a goggles recording (raven_analog.fmrec) */
#define MAX_JOBS 262144

static fm_cvbs_demod_t g_d;

/* per-field FNV-1a 64 over (row index, row pixels) in decode order */
static uint64_t g_hash = 1469598103934665603ull;
static unsigned g_rows, g_fields, g_field_color, g_last_field = ~0u;
static int g_field_vshift;

static uint64_t fnv(uint64_t h, const void *p, size_t n)
{
    const uint8_t *b = p;
    for (size_t i = 0; i < n; i++) h = (h ^ b[i]) * 1099511628211ull;
    return h;
}

/* Phase B: every field is also hashed as the NV12 rows the display gets ("nv12=" in the field
 * line). out=packed (default) derives them from the packed fb rows the way the daemon's sink did
 * before Phase B (luma byte, rounded pixel-pair chroma, rounded mean of the row pair; a row
 * whose partner is missing carries its own chroma); out=nv12 lets the decoder write them itself
 * (rk_cvbs_set_nv12_target). Both must give the same nv12 hash. */
static int g_out_nv12;
static unsigned g_width = CVBS_OUT_W;   /* width=N (out=nv12 only) */
static uint8_t g_fy[CVBS_OUT_H_MAX][RK_FIELD_MAX_WIDTH], g_fuv[CVBS_OUT_H_MAX / 2][RK_FIELD_MAX_WIDTH];
static uint8_t g_pair_uv[CVBS_OUT_H_MAX][CVBS_OUT_W], g_have[CVBS_OUT_H_MAX];

static uint64_t nv12_hash(void)
{
    uint64_t h = 1469598103934665603ull;
    for (unsigned row = 0; row < CVBS_OUT_H_MAX; row++) {
        if (!g_have[row]) continue;
        h = fnv(h, &row, sizeof row);
        h = fnv(h, g_fy[row], g_width);
    }
    for (unsigned k = 0; k < CVBS_OUT_H_MAX / 2; k++) {
        unsigned top = g_have[2 * k], bottom = g_have[2 * k + 1];
        if (!top && !bottom) continue;
        if (!g_out_nv12) {
            for (unsigned x = 0; x < CVBS_OUT_W; x++) {
                unsigned a = g_pair_uv[2 * k][x], b = g_pair_uv[2 * k + 1][x];
                g_fuv[k][x] = (uint8_t)(top && bottom ? (a + b + 1u) >> 1 : top ? a : b);
            }
        }
        h = fnv(h, &k, sizeof k);
        h = fnv(h, g_fuv[k], g_width);
    }
    return h;
}

static FILE *g_dump;   /* dump=FILE: every row as (field, row, CVBS_OUT_W packed YUV words) */
static void emit_field(void)
{
    if (!g_rows) return;
    if (g_dump && g_out_nv12) {     /* the finished rows, each chroma row for both its lines */
        for (uint32_t row = 0; row < CVBS_OUT_H_MAX; row++) {
            if (!g_have[row]) continue;
            uint32_t rec[2 + RK_FIELD_MAX_WIDTH] = { g_last_field, row };
            const uint8_t *uv = g_fuv[row / 2];
            for (unsigned x = 0; x < g_width; x++)
                rec[2 + x] = g_fy[row][x] | (uint32_t)uv[x & ~1u] << 8 | (uint32_t)uv[x | 1u] << 16;
            fwrite(rec, sizeof *rec, 2 + g_width, g_dump);
        }
    }
    printf("field n=%u rows=%u color=%u hash=%016llx nv12=%016llx pq_level=%d pq_snr_cdb=%d pq_clicks=%u vshift=%d\n",
           g_fields++, g_rows, g_field_color,
           (unsigned long long)(g_out_nv12 ? 0 : g_hash), (unsigned long long)nv12_hash(),
           rk_cvbs_pq_level(), rk_cvbs_pq_snr_cdb(), rk_cvbs_pq_clicks(), g_field_vshift);
    g_hash = 1469598103934665603ull;
    g_rows = g_field_color = 0;
    memset(g_have, 0, sizeof g_have);
}

static void field_check(const struct rk_cvbs_line *l)
{
    if (l->frames_completed != g_last_field) {
        emit_field();
        g_last_field = l->frames_completed;
    }
    g_field_vshift = l->vshift;
}

/* fieldend=1 (with async=2): field ends come through rk_cvbs_set_field_end, on the decode
 * workers, instead of the drain. Each must come after every line of its field and before any line
 * of the next (else exit 3); the field is emitted there, so the output equals the drain's. */
static unsigned g_fe_bad, g_fe_count;
static void field_end_cb(const struct rk_cvbs_field_end *f)
{
    g_fe_count++;
    if (g_last_field != ~0u && (int32_t)(g_last_field - f->frames_completed) >= 0) g_fe_bad++;
    emit_field();
}

/* out=nv12: the decoder writes into this field's rows (runs before line_sink for the line) */
static int nv12_target(const struct rk_cvbs_line *l, uint8_t **y, uint8_t **uv)
{
    if (l->row >= CVBS_OUT_H_MAX) return 0;
    field_check(l);
    *y = g_fy[l->row];
    *uv = g_fuv[l->row / 2];
    return 1;
}

static unsigned g_slow_us;   /* slow=US: the sink takes this long a line (an overloaded decoder) */
/* rt=1: per decoded line the time from its samples' arrival to its sink, in us (lat_* in summary) */
static int g_rt;
static uint64_t g_rt_t0;
static double g_hiccup_ms, g_hiccup_every_ms;
#define MAX_LAT (1u << 18)
static uint32_t g_lat[MAX_LAT];
static unsigned g_nlat;
static double arrival_ms(double at)
{
    if (g_hiccup_every_ms > 0.0) {
        double m = at - g_hiccup_every_ms * (double)(uint64_t)(at / g_hiccup_every_ms);
        if (m < g_hiccup_ms) at += g_hiccup_ms - m;
    }
    return at;
}
static int cmp_u32(const void *a, const void *b)
{
    uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b;
    return x < y ? -1 : x > y;
}
static uint64_t now_ns(void);
static uint64_t harness_now_us(void) { return now_ns() / 1000u; }

static FILE *g_edges;  /* edges=FILE: "field row edge_valid edge_samp" per decoded line */
static void line_sink(const struct rk_cvbs_line *l)
{
    unsigned row = l->row;
    field_check(l);
    if (g_slow_us) {
        const uint64_t until = now_ns() + (uint64_t)g_slow_us * 1000u;
        while (now_ns() < until) {}
    }
    if (g_rt && l->edge_valid && g_nlat < MAX_LAT) {
        const double due = arrival_ms((double)(l->edge_samp + 976u) / 15.36e6 * 1000.0);
        const double now = (double)(now_ns() - g_rt_t0) / 1e6;
        g_lat[g_nlat++] = now > due ? (uint32_t)((now - due) * 1000.0) : 0u;
    }
    if (g_edges)
        fprintf(g_edges, "%u %u %d %llu\n", l->frames_completed, row, l->edge_valid,
                (unsigned long long)l->edge_samp);
    if (!g_out_nv12) {
        const uint32_t *p = l->fb + row * CVBS_OUT_W;
        g_hash = fnv(g_hash, &row, sizeof row);
        g_hash = fnv(g_hash, p, CVBS_OUT_W * sizeof(uint32_t));
        for (unsigned x = 0; x < CVBS_OUT_W; x += 2) {
            g_fy[row][x] = (uint8_t)p[x];
            g_fy[row][x + 1] = (uint8_t)p[x + 1];
            g_pair_uv[row][x] = (uint8_t)(((p[x] >> 8 & 255u) + (p[x + 1] >> 8 & 255u) + 1u) >> 1);
            g_pair_uv[row][x + 1] = (uint8_t)(((p[x] >> 16 & 255u) + (p[x + 1] >> 16 & 255u) + 1u) >> 1);
        }
        if (g_dump) {
            uint32_t hdr[2] = { l->frames_completed, row };
            fwrite(hdr, sizeof hdr, 1, g_dump);
            fwrite(p, sizeof(uint32_t), CVBS_OUT_W, g_dump);
        }
    }
    g_have[row] = 1;
    g_rows++;
    g_field_color += l->color_locked != 0;
}

/* async=2: real decode threads (workers=N of them; pthread + futex, elsewhere a short sleep) */
#if defined(__linux__)
#include <pthread.h>
#include <linux/futex.h>
#include <sys/syscall.h>
#include <unistd.h>
static void lq_wait(uint32_t *word, uint32_t seen)
{
    struct timespec to = { 0, 50000000 };
    syscall(SYS_futex, word, FUTEX_WAIT_PRIVATE, seen, &to, 0, 0);
}
static void lq_wake(uint32_t *word) { syscall(SYS_futex, word, FUTEX_WAKE_PRIVATE, 1, 0, 0, 0); }
#define HAVE_DECODE_THREAD 1
#elif defined(_WIN32)
#include <pthread.h>
#include <windows.h>
static void lq_wait(uint32_t *word, uint32_t seen)
{
    if (__atomic_load_n(word, __ATOMIC_SEQ_CST) == seen) Sleep(0);
}
static void lq_wake(uint32_t *word) { (void)word; }
#define HAVE_DECODE_THREAD 1
#else
#define HAVE_DECODE_THREAD 0
#endif
#if HAVE_DECODE_THREAD
static volatile int g_worker_quit;
static void *lq_worker(void *arg) { (void)arg; rk_cvbs_decode_worker(&g_worker_quit); return 0; }
#define MAX_WORKERS 4
#endif

static uint64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

static uint32_t g_lcg;
static uint32_t rnd(void) { return g_lcg = g_lcg * 1664525u + 1013904223u; }

static int cmp_u64(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

static void pct(const char *name, uint64_t *v, unsigned n)
{
    if (!n) return;
    qsort(v, n, sizeof *v, cmp_u64);
    printf("job_ns stage=%s n=%u p50=%llu p95=%llu p99=%llu max=%llu\n", name, n,
           (unsigned long long)v[n / 2], (unsigned long long)v[(n * 95) / 100],
           (unsigned long long)v[(n * 99) / 100], (unsigned long long)v[n - 1]);
}

static uint64_t g_run_ns[MAX_JOBS];

/* the q-th percentile of the line latencies (us), 0 without rt=1 */
static unsigned lat(unsigned q)
{
    static int sorted;
    if (!g_nlat) return 0;
    if (!sorted) { qsort(g_lat, g_nlat, sizeof g_lat[0], cmp_u32); sorted = 1; }
    unsigned i = (unsigned)((uint64_t)(g_nlat - 1u) * q / 100u);
    return g_lat[i];
}

int main(int argc, char **argv)
{
    const char *in = NULL, *std = "auto";
    int color = 1, repeat = 1, async = 0, workers = 1, fieldend = 0, rt = 0;
    double hiccup_ms = 0.0, hiccup_every_ms = 0.0;
    unsigned shed_us = 0, shed_lines = 0, shed_ring_us = 51000u, shed_mean_ns = 0;
    uint32_t blk = 32736u, ring = 48u, split = 0;
#if HAVE_DECODE_THREAD
    pthread_t worker[MAX_WORKERS];
    int worker_up = 0;
#endif
    static uint64_t gap_off[MAX_GAPS], gap_len[MAX_GAPS];
    unsigned ngaps = 0;
    int acc = 1;
    uint32_t fs = 15360000u;   /* fs=20480000, 30720000: High, Full */
    unsigned width = 0, d960 = 0, quarter = 0;
    int pq = 0, pql = -1;   /* picture: 0 sharp (the goldens), 1 auto, 2 rescue; pql pins the level */
    int setup_mode = -1, clickw = -1, lift = -1, core = -1, colhi = -1, collo = -1, chroma = -1, narrow = 0, wide = 0, dark = -1;
    uint32_t lead = 0;   /* a known gap of N samples after the first block: a long-running stream */
    for (int i = 1; i < argc; i++) {
        char *a = argv[i];
        if (!strncmp(a, "in=", 3)) in = a + 3;
        else if (!strncmp(a, "std=", 4)) std = a + 4;
        else if (!strncmp(a, "color=", 6)) color = atoi(a + 6);
        else if (!strncmp(a, "split=", 6)) split = (uint32_t)strtoul(a + 6, NULL, 10);
        else if (!strncmp(a, "repeat=", 7)) repeat = atoi(a + 7);
        else if (!strncmp(a, "async=", 6)) async = atoi(a + 6);  /* decode: 0 inline, 1 queued, 2 thread */
        else if (!strncmp(a, "workers=", 8)) workers = atoi(a + 8);   /* async=2: decode threads */
        else if (!strncmp(a, "fieldend=", 9)) fieldend = atoi(a + 9);  /* async=2: field-end records */
        /* the daemon's timing: rt=1 feeds each block when its last sample has arrived at
         * 15.36 MS/s; hiccup=MS:EVERY holds the samples of the first MS of every EVERY ms back
         * until its end (a USB hiccup: they then arrive at once); shed_us=N / shed_lines=N shed
         * the next field as the daemon does (rk_cvbs_set_load); slow=US: the sink's time a line */
        else if (!strncmp(a, "rt=", 3)) rt = atoi(a + 3);
        else if (!strncmp(a, "hiccup=", 7)) sscanf(a + 7, "%lf:%lf", &hiccup_ms, &hiccup_every_ms);
        else if (!strncmp(a, "shed_us=", 8)) shed_us = (unsigned)atoi(a + 8);
        else if (!strncmp(a, "shed_ring=", 10)) shed_ring_us = (unsigned)atoi(a + 10);
        else if (!strncmp(a, "shed_lines=", 11)) shed_lines = (unsigned)atoi(a + 11);
        else if (!strncmp(a, "slow=", 5)) g_slow_us = (unsigned)atoi(a + 5);
        else if (!strncmp(a, "out=", 4)) g_out_nv12 = !strcmp(a + 4, "nv12");
        else if (!strncmp(a, "blk=", 4)) blk = (uint32_t)strtoul(a + 4, NULL, 10);
        else if (!strncmp(a, "ring=", 5)) ring = (uint32_t)strtoul(a + 5, NULL, 10);
        else if (!strncmp(a, "lead=", 5)) lead = (uint32_t)strtoul(a + 5, NULL, 10);
        else if (!strncmp(a, "acc=", 4)) acc = atoi(a + 4);   /* colour: 1 ACC + phase killer, 0 old */
        else if (!strncmp(a, "pq=", 3)) pq = atoi(a + 3);
        else if (!strncmp(a, "pql=", 4)) pql = atoi(a + 4);
        else if (!strncmp(a, "setup=", 6)) setup_mode = atoi(a + 6);
        else if (!strncmp(a, "clickw=", 7)) clickw = atoi(a + 7);
        else if (!strncmp(a, "lift=", 5)) lift = atoi(a + 5);
        else if (!strncmp(a, "core=", 5)) core = atoi(a + 5);
        else if (!strncmp(a, "colhi=", 6)) colhi = atoi(a + 6);
        else if (!strncmp(a, "collo=", 6)) collo = atoi(a + 6);
        else if (!strncmp(a, "chroma=", 7)) chroma = atoi(a + 7);
        else if (!strncmp(a, "narrow=", 7)) narrow = atoi(a + 7);
        else if (!strncmp(a, "wide=", 5)) wide = atoi(a + 5);
        else if (!strncmp(a, "fs=", 3)) fs = (uint32_t)strtoul(a + 3, NULL, 10);
        else if (!strncmp(a, "width=", 6)) width = (unsigned)atoi(a + 6);      /* with out=nv12 */
        else if (!strncmp(a, "d960=", 5)) d960 = (unsigned)atoi(a + 5);
        else if (!strncmp(a, "quarter=", 8)) quarter = (unsigned)atoi(a + 8);
        else if (!strncmp(a, "dark=", 5)) dark = atoi(a + 5);   /* less colour grain in the dark */
        else if (!strncmp(a, "edges=", 6)) {
            g_edges = fopen(a + 6, "wb");  /* hash identical LF bytes on Windows and Linux */
            if (!g_edges) { perror(a + 6); return 1; }
        }
        else if (!strncmp(a, "dump=", 5)) {
            g_dump = fopen(a + 5, "wb");
            if (!g_dump) { perror(a + 5); return 2; }
        }
        else if (!strncmp(a, "gapsfile=", 9)) {      /* one "OFF:LEN" per line, ascending */
            FILE *gf = fopen(a + 9, "r");
            if (!gf) { perror(a + 9); return 2; }
            unsigned long long o, l;
            while (ngaps < MAX_GAPS && fscanf(gf, "%llu:%llu", &o, &l) == 2) {
                gap_off[ngaps] = o;
                gap_len[ngaps++] = l;
            }
            fclose(gf);
        }
        else if (!strncmp(a, "gaps=", 5)) {
            for (char *p = a + 5; *p && ngaps < MAX_GAPS;) {
                gap_off[ngaps] = strtoull(p, &p, 10);
                if (*p++ != ':') return 2;
                gap_len[ngaps++] = strtoull(p, &p, 10);
                if (*p == ',') p++;
            }
        } else {
            fprintf(stderr, "unknown argument %s\n", a);
            return 2;
        }
    }
    if (!in || repeat < 1 || !ring || ring > 1024u || !blk || blk > 65536u) {
        fprintf(stderr, "usage: rk_cvbs_regress in=FILE [color=0|1] [std=auto|ntsc|pal] [blk=1..65536] "
                        "[ring=1..1024] [split=SEED] [gaps=OFF:LEN,...] [repeat=N] [async=0|1|2] "
                        "[out=packed|nv12] [edges=FILE] [dump=FILE] [lead=N]\n");
        return 2;
    }
    FILE *f = fopen(in, "rb");
    if (!f) { perror(in); return 1; }
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc((size_t)size + 1);
    if (!buf || fread(buf, 1, (size_t)size, f) != (size_t)size) { fclose(f); return 1; }
    fclose(f);

    static uint8_t *slots[1024];
    static uint32_t slot_n[1024];
    for (uint32_t i = 0; i < ring; i++)
        if (!(slots[i] = malloc(65536u))) return 1;

    unsigned jobs = 0;
    uint64_t samples = 0, wall = 0;
    for (int r = 0; r < repeat; r++) {
        fm_cvbs_init(&g_d, fs, color);
        rk_cvbs_set_acc(acc);
        rk_cvbs_set_picture(pq);
        rk_cvbs_force_level(pql);
        if (setup_mode >= 0) rk_cvbs_set_setup_mode(setup_mode);
        if (clickw >= 0) rk_cvbs_set_pq_click_w((unsigned)clickw);
        if (lift >= 0) rk_cvbs_set_black_lift((unsigned)lift);
        if (core >= 0) rk_cvbs_set_pq_core((unsigned)core);
        if (colhi >= 0) rk_cvbs_set_pq_col_hi((float)colhi / 10.0f);
        if (collo >= 0) rk_cvbs_set_pq_col_lo((float)collo / 10.0f);
        if (chroma >= 0) rk_cvbs_set_chroma_pct((unsigned)chroma);
        rk_cvbs_set_narrow(narrow);
        rk_cvbs_set_wide(wide);
        if (dark >= 0) rk_cvbs_set_dark_colour(dark);
        if (!strcmp(std, "pal")) g_d.force_std = g_d.detected_std = CVBS_STD_PAL;
        else if (!strcmp(std, "ntsc")) g_d.force_std = g_d.detected_std = CVBS_STD_NTSC;
        if (g_d.detected_std == CVBS_STD_PAL) g_d.nom_line_samples = (float)fs / 15625.0f;
        rk_cvbs_set_line_sink(line_sink);
        rk_cvbs_set_clock(harness_now_us);
        rk_cvbs_set_nv12_target(g_out_nv12 ? nv12_target : 0);
        if (width) g_width = rk_cvbs_set_width(width);
        rk_cvbs_set_detail960((int)d960);
        rk_cvbs_set_chroma_quarter((int)quarter);
        if (async == 2) {
#if HAVE_DECODE_THREAD
            if (!worker_up) {
                if (workers < 1) workers = 1;
                if (workers > MAX_WORKERS) workers = MAX_WORKERS;
                rk_cvbs_decode_async(2, lq_wait, lq_wake);
                if (fieldend) rk_cvbs_set_field_end(field_end_cb);
                for (int k = 0; k < workers; k++) pthread_create(&worker[k], 0, lq_worker, 0);
                worker_up = workers;
            }
#else
            fprintf(stderr, "async=2 needs threads\n");
            return 2;
#endif
        } else {
            rk_cvbs_decode_async(async, 0, 0);
        }
        g_lcg = split;
        uint64_t pos = 0, pending_gap = 0;
        unsigned gi = 0;
        int begin = 1;
        uint64_t t_all = now_ns();
        uint32_t fed0 = rk_cvbs_feed_count(), released = fed0, fed = fed0;
        while (pos < (uint64_t)size) {
            if (gi < ngaps && pos >= gap_off[gi]) {           /* drop a lost stretch */
                uint64_t skip = gap_len[gi++];
                if (pos + skip > (uint64_t)size) skip = (uint64_t)size - pos;
                pos += skip;
                pending_gap += skip;
                continue;
            }
            uint64_t n = split ? 1u + rnd() % blk : blk;
            if (pos + n > (uint64_t)size) n = (uint64_t)size - pos;
            if (gi < ngaps && pos + n > gap_off[gi]) n = gap_off[gi] - pos;
            for (;;) {   /* a free slot: wait for the decoder as the daemon's reader would */
                uint32_t rel = rk_cvbs_feed_released();
                for (; released != rel; released++) {
                    uint32_t k = (released - fed0) % ring;
                    memset(slots[k], 0xA5, slot_n[k]);
                }
                if (fed - released < ring) break;
                if (async == 1) rk_cvbs_decode_drain();
                else if (async == 2) { struct timespec t = { 0, 50000 }; nanosleep(&t, 0); }
                else { fprintf(stderr, "ring too small for one line\n"); return 1; }
            }
            if (rt) {
                g_rt = 1;
                g_rt_t0 = t_all;
                g_hiccup_ms = hiccup_ms;
                g_hiccup_every_ms = hiccup_every_ms;
                const double at = arrival_ms((double)(pos + n) / 15.36e6 * 1000.0);   /* ms */
                const uint64_t due = t_all + (uint64_t)(at * 1e6);
                while (now_ns() < due) {}
            }
            if (shed_us || shed_lines)
                rk_cvbs_set_load(shed_lines ? rk_cvbs_decode_pending() > shed_lines
                                            : rk_cvbs_decode_backlog_us() > shed_us +
                                              rk_cvbs_patience_us(&shed_mean_ns, rk_cvbs_decode_line_ns(), shed_ring_us));
            uint32_t k = (fed - fed0) % ring;
            memcpy(slots[k], buf + pos, n);
            slot_n[k] = (uint32_t)n;
            uint64_t t1 = now_ns();
            rk_cvbs_feed(&g_d, slots[k], (uint32_t)n, begin, (uint32_t)pending_gap);
            fed++;
            if (jobs < MAX_JOBS) g_run_ns[jobs] = now_ns() - t1;
            jobs++;
            pending_gap = begin ? lead : 0u;   /* lead: the stream index starts far in */
            begin = 0;
            samples += n;
            pos += n;
        }
        rk_cvbs_feed_flush(&g_d);
        wall += now_ns() - t_all;
        emit_field();
        g_last_field = ~0u;
    }
    unsigned nj = jobs < MAX_JOBS ? jobs : MAX_JOBS;
    pct("feed", g_run_ns, nj);
    uint64_t prof[RK_CVBS_PROF_COUNT], hz;
    rk_cvbs_prof_take(prof, &hz);
    printf("prof hz=%llu fm=%llu gate=%llu sync=%llu decode=%llu scale=%llu wait=%llu\n", (unsigned long long)hz,
           (unsigned long long)prof[RK_CVBS_PROF_FM], (unsigned long long)prof[RK_CVBS_PROF_GATE],
           (unsigned long long)prof[RK_CVBS_PROF_SYNC], (unsigned long long)prof[RK_CVBS_PROF_DECODE],
           (unsigned long long)prof[RK_CVBS_PROF_SCALE], (unsigned long long)prof[RK_CVBS_PROF_WAIT]);
    printf("summary neon=%d fields=%u jobs=%u samples=%llu hsync=%u vsync=%u frames=%u synced=%d "
           "std=%s burst_amp2=%.4f wall_ns=%llu msps=%.2f shed=%u line_ns=%u lat_p50=%u lat_p95=%u lat_p99=%u lat_max=%u\n",
#if defined(__aarch64__) && !defined(RK_NO_NEON)
           1,
#else
           0,
#endif
           g_fields, jobs, (unsigned long long)samples, g_d.hsync_count, g_d.vsync_count,
           g_d.frames_completed, rk_cvbs_stream_synced(), g_d.detected_std == CVBS_STD_PAL ? "pal" : "ntsc",
           (double)g_d.last_burst_amp, (unsigned long long)wall,
           wall ? (double)samples * 1000.0 / (double)wall : 0.0, rk_cvbs_fields_skipped(),
           rk_cvbs_decode_line_ns(), lat(50), lat(95), lat(99), lat(100));
#if HAVE_DECODE_THREAD
    if (worker_up) {
        g_worker_quit = 1;
        lq_wake((uint32_t *)&g_worker_quit);   /* not the word they sleep on: they time out */
        for (int k = 0; k < worker_up; k++) pthread_join(worker[k], 0);
    }
#endif
    for (uint32_t i = 0; i < ring; i++) free(slots[i]);
    free(buf);
    if (g_dump) fclose(g_dump);
    if (g_edges) fclose(g_edges);
    if (fieldend && async == 2 && (g_fe_bad || !g_fe_count)) {
        fprintf(stderr, "field ends: %u, out of order: %u\n", g_fe_count, g_fe_bad);
        return 3;
    }
    return 0;
}
