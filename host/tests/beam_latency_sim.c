/* SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Discrete-event model of PhaseLock: camera, USB blocks, decoder, stripe worker, viewer and panel
 * around the real v0_beam_update, VSync tracker and pacer (video0_beam.h, rk_beam.h). Each panel
 * row carries the time its content left the camera; the age is taken when the panel scans it.
 * Jitter, stalls and fades are assumptions, so compare runs, do not read them as goggles timing.
 *
 * beam_latency_sim key=value ...  (times in us, rates per second; see main)
 */
#include <errno.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <BaseTsd.h>
#include <fcntl.h>
#include <io.h>
typedef SSIZE_T ssize_t;
static inline int pipe(int fds[2]) { (void)fds; return -1; }
static inline int usleep(unsigned us) { (void)us; return 0; }
static inline int fcntl(int fd, int cmd, ...) { (void)fd; (void)cmd; return 0; }
#define O_NONBLOCK 0
#define F_SETFL 0
#define F_SETFD 0
#define FD_CLOEXEC 0
#else
#include <fcntl.h>
#include <unistd.h>
#endif

#define NEVER 1e18
static double now_us;                    /* simulated time */

/* the clock thread's pipe */
static uint8_t clock_msgs[256][64];
static unsigned clock_r, clock_w;
static ssize_t sim_read(int fd, void *buf, size_t n)
{
    (void)fd;
    if (clock_r == clock_w) { errno = EAGAIN; return -1; }
    memcpy(buf, clock_msgs[clock_r++ & 255u], n);
    return (ssize_t)n;
}
static ssize_t sim_write(int fd, const void *buf, size_t n) { (void)fd; (void)buf; return (ssize_t)n; }
static int sim_close(int fd) { (void)fd; return 0; }
#define read sim_read
#define write sim_write
#define close sim_close

/* VIDEO0: the last buffer pushed before a VSync goes on screen at it */
#define V0_PANEL_W 1920u
#define V0_PANEL_H 1080u
#define V0_T_WORDS 13
#define V0_T_H 4
#define V0_T_VSYNC 7
#define V0_T_VSYNC_END 8
#define V0_T_V 9
enum { FREE, OURS, QUEUED, FRONT };
typedef struct v0_buf {
    uint8_t *y, *uv;
    unsigned stride;
    int state;
    uint32_t seq;
    double shot[V0_PANEL_H];             /* when the camera sent what stands in this row */
} v0_buf_t;
static v0_buf_t bufs[5], *on_screen, *next_up;
static uint32_t pushed, returned;
static uint32_t timing[64];
static struct { void *disp; int timing_ready, timing_modified; void *bench; } V0;
static struct {
    int (*wait_sync)(void *); int (*output_ctrl)(void *, uint8_t);
    int (*timing_get)(void *, void *); int (*timing_set)(void *, void *);
} V0H;
static uint64_t v0_now_us(void) { return (uint64_t)now_us; }
static void v0_restore_panel_mode(void) {}
static int set_timing(void *d, void *w) { (void)d; memcpy(timing, w, sizeof timing); return 0; }
static int get_timing(void *d, void *w) { (void)d; memcpy(w, timing, sizeof timing); return 0; }
static v0_buf_t *v0_borrow_free_buf(void)
{
    for (int i = 0; i < 5; i++)
        if (bufs[i].state == FREE) { bufs[i].state = OURS; return &bufs[i]; }
    return NULL;
}
static void v0_return_free_buf(v0_buf_t *b) { if (b && b->state == OURS) b->state = FREE; }
static void v0_retire_beam_front(v0_buf_t *b) { if (b && b->state == FRONT) b->state = QUEUED; }
static int v0_push_stage_ex(v0_buf_t *b, int as_front, v0_buf_t *old, uint64_t *us, uint32_t *ret)
{
    if (!b) return -1;
    if (old && old->state == FRONT) old->state = QUEUED;
    b->state = as_front ? FRONT : QUEUED;
    b->seq = pushed++;
    next_up = b;
    if (us) *us = v0_now_us();
    if (ret) *ret = returned;
    return 0;
}
static int v0_push_stage_frame(v0_buf_t *b) { return v0_push_stage_ex(b, 0, NULL, NULL, NULL); }
static int queued_against(const v0_buf_t *front, int newer)
{
    for (int i = 0; i < 5; i++) {
        int32_t d = (int32_t)(bufs[i].seq - front->seq);
        if (bufs[i].state == QUEUED && (newer ? d > 0 : d < 0)) return 1;
    }
    return 0;
}
static int v0_beam_front_covered(const v0_buf_t *front) { return queued_against(front, 1); }
static int v0_beam_front_active(const v0_buf_t *front, uint64_t push_us, uint32_t push_ret, uint64_t edge_us)
{
    return !queued_against(front, 0) && (returned != push_ret || edge_us > push_us);
}

struct v0_bilinear_rows { uint8_t *bars; };
struct v0_bilinear_map { int unused; };
static struct v0_bilinear_map v0_bilinear_filter_g;
static unsigned v0_width = V0_PANEL_W;
static int v0_vshift;
static void v0_bilinear_map_init(struct v0_bilinear_map *m, unsigned w) { (void)m; (void)w; }
static void v0_bilinear_rows_reset(struct v0_bilinear_rows *c) { (void)c; }
#include "rk_canvas.h"
static void v0_scale_nv12_span_bilinear_cached(const uint8_t *, const uint8_t *, unsigned, unsigned, unsigned,
    unsigned, unsigned, unsigned, unsigned, uint8_t *, uint8_t *, unsigned, struct v0_bilinear_rows *, uint32_t);
static void v0_flush_rows(const uint8_t *p, unsigned stride, unsigned first, unsigned end, uint8_t *bars)
{ (void)p; (void)stride; (void)first; (void)end; (void)bars; }
#include "video0_beam.h"

/* ---- parameters ---- */
static struct { const char *name; double value; } par[] = {
    {"height", 240}, {"secs", 60}, {"warm", 1}, {"seed", 1}, {"ppm", 0}, {"phase", -1},
    {"worker_jitter", 40}, {"vsync_jitter", 60}, {"vsync_stalls", 0.005}, {"vsync_gap", 0},
    {"margin_us", 1200}, {"block_kib", 8}, {"trim_ppm", 100}, {"stalls", 0}, {"stall_max", 3000}, {"fades", 0}, {"fade_us", 3000}, {"viewer_early", 0},
    {"drops", 0}, {"drop_us", 200000}, {"drift", 0},   /* static: how often a second, how long, us a field it runs late */
    {"retime", 1}, {"gaps", 0}, {"gap_rows", 17},
};
static double get(const char *name)
{
    for (unsigned i = 0; i < sizeof par / sizeof *par; i++)
        if (!strcmp(par[i].name, name)) return par[i].value;
    fprintf(stderr, "no parameter %s\n", name);
    exit(2);
}
static uint64_t rng;
static double uniform(void)
{
    rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17;
    return (double)(rng >> 11) / 9007199254740992.0;
}
static double tail(double mean) { return -mean * log(1.0 - uniform()); }

/* ---- state ---- */
#define SCALE_US   (1730.0 / V0_PANEL_H) /* a panel row, luma and chroma */
#define TOP_LINES  22.0                  /* vertical blanking before the first row */
static unsigned H;
static double field_us, line_us, warm_us, block_us;   /* block_us: a USB block of FM_S8 at 15.36 MS/s */
static struct v0_beam_state beam;
static struct rk_beam_ring ring;
static struct v0_beam_vsync vsync;
static double edge_at, scan_at = NEVER, seen_at = NEVER, clock_at = NEVER, trim, period;
static unsigned scan_seg;
static uint32_t cam_field, source_field = ~0u, beam_field, shot_of[4096], unlocked;
static double coast, coast_of[4096], drop_from = NEVER, drop_to;   /* the flywheel's error in static */
static unsigned vs_miss;
static struct rk_canvas_header canvas;   /* the last field as the daemon published it */
static unsigned cam_row, beam_row;
static int beam_filled, follows;
static uint8_t lost_row[8][288];
static double gap_from = NEVER, gap_to;   /* signal that never reached the decoder */
static double seg_shot[36];               /* per piece of the panel: which moment it last showed */
static unsigned segs, stale;
static int growing, rate_wait, published;
static double row_at, last_row_at, block_at, block_rows, fade_from = NEVER, fade_to;
static uint64_t block_no;
static int woken;
static double wake_at, viewer_at = NEVER;
static unsigned done_slot;
static double *ages, scan_sum, last_scan = -1.0;
static unsigned age_n, age_max, scan_n, scans, whole, jumps, repeats, retimes;
static double last_mid;

/* A lost row shows what the field before had there. */
static double shot_at(uint32_t field, unsigned y)
{
    for (unsigned i = 0; i < 7u && field && lost_row[field & 7u][y * H / V0_PANEL_H]; i++) field--;
    return field * field_us + coast_of[field & 4095u] + (TOP_LINES + (double)y * H / V0_PANEL_H) * line_us;
}

static double row_decoded(uint32_t field, unsigned row)
{
    double end = field * field_us + coast_of[field & 4095u] + (TOP_LINES + row + 1u) * line_us + 6.0;
    uint64_t block = (uint64_t)(end / block_us) + 1u;
    if (block != block_no) {
        double at = (double)block * block_us + 300.0 + tail(40.0);
        block_no = block;
        block_at = at > block_at ? at : block_at;
        block_rows = 0.0;
    }
    double at = block_at + 120.0 + ++block_rows * 22.0 + tail(6.0);
    return last_row_at = at > last_row_at ? at : last_row_at;
}

static void next_fade(double from)
{
    fade_from = NEVER;
    if (get("fades") <= 0.0) return;
    fade_from = from + tail(1e6 / get("fades"));
    fade_to = fade_from + get("fade_us") * (0.5 + uniform());
}

static void next_drop(double from)
{
    drop_from = NEVER;
    if (get("drops") <= 0.0) return;
    drop_from = from + tail(1e6 / get("drops"));
    drop_to = drop_from + get("drop_us") * (0.5 + uniform());
}

static void next_gap(double from)
{
    gap_from = NEVER;
    if (get("gaps") <= 0.0) return;
    gap_from = from + tail(1e6 / get("gaps"));
    gap_to = gap_from + get("gap_rows") * line_us;
}

/* rk_analogd: beam_offer_rows. The rows before `filled` were lost: those of the field before. */
static void offer_rows(unsigned to, unsigned filled, int locked)
{
    unsigned end;
    int old;
    while ((end = rk_beam_next_stripe(&beam_row, to, filled, &beam_filled, &old)) != 0u) {
        struct rk_beam_stripe *s = rk_beam_reserve(&ring);
        if (!s) {
            ring.invalid_field = beam_field;
            growing = 0;
            return;
        }
        const unsigned slot = cam_field % 5u;
        *s = (struct rk_beam_stripe){ .field = beam_field, .slot = (uint16_t)(slot + 1u),
            .slot_gen = ring.slot_gen[slot], .row = (uint16_t)(end - RK_BEAM_ROWS),
            .end = (uint16_t)end, .height = (uint16_t)H, .loose = !locked || old,
            .ready_us = v0_now_us() };
        const uint32_t before = ring.write;
        rk_beam_submit(&ring);
        if (end == H) growing = 0;
        if ((before == ring.read || end == H) && !woken) {
            woken = 1;
            wake_at = now_us + 25.0 + tail(get("worker_jitter"));
            if (uniform() < get("stalls")) wake_at += 300.0 + uniform() * (get("stall_max") - 300.0);
        }
    }
}

/* rk_analogd: beam_offer_row for one decoded row */
static void decoder_row(void)
{
    const double end = cam_field * field_us + (TOP_LINES + cam_row + 1u) * line_us;
    const int dropped = end > drop_from + 10.0 * line_us && end < drop_to;
    if (end > drop_to && drop_from < NEVER) next_drop(end);
    const int locked = !dropped && vs_miss < 3u && !(end > fade_from + 10.0 * line_us && end < fade_to);
    if (end > fade_to && fade_from < NEVER) next_fade(end);
    if (!cam_row) {
        if (rk_beam_rate_expired(&unlocked, locked)) { ring.field_ns = 0u; rate_wait = 11; }
        else if (locked && rate_wait && !--rate_wait) ring.field_ns = (uint32_t)(field_us * 1000.0);
    }
    const int lost = end > gap_from && end <= gap_to;
    if (end > gap_to && gap_from < NEVER) next_gap(end);
    lost_row[cam_field & 7u][cam_row] = (uint8_t)lost;
    if (ring.enabled && (locked || growing || beam_field)) {
        if (!lost && (!cam_row || (cam_field != source_field && follows))) {
            follows = 1;
            if (growing) ring.invalid_field = beam_field;
            beam_field++;
            beam_row = 0u;
            beam_filled = 0;
            growing = 1;
            source_field = cam_field;
            shot_of[beam_field & 4095u] = cam_field;
        }
        if (!lost && growing) offer_rows(cam_row + 1u, cam_row, locked);
        /* rk_analogd: beam_offer_missing, at the end of the field */
        if (lost && growing && cam_row == H - 1u) offer_rows(H, H, 0);
    } else {
        growing = follows = 0;
    }
    if (cam_row == H - 1u) {
        published = 1;
        canvas.mode = 1u;
        canvas.h = H;
        rk_canvas_mark_field(&canvas, cam_field + 1u, vs_miss < 3u);   /* rk_cvbs_sync_current */
        vs_miss = dropped ? vs_miss + 1u : 0u;
        coast = dropped ? coast + get("drift") : 0.0;
        done_slot = cam_field % 5u + 1u;
        if (uniform() < get("viewer_early")) viewer_at = now_us + 5.0 + uniform() * 40.0;
    }
    if (++cam_row == H) {
        cam_row = 0u;
        cam_field++;
        coast_of[cam_field & 4095u] = coast;
        ring.slot_gen[cam_field % 5u]++;
    }
    row_at = row_decoded(cam_field, cam_row);
}

static void panel_vsync(void)
{
    if (next_up) {
        for (int i = 0; i < 5; i++)
            if (&bufs[i] != next_up && bufs[i].state == QUEUED) { bufs[i].state = FREE; returned++; }
        on_screen = next_up;
        next_up = NULL;
    }
    if (scan_n) {
        double mean = scan_sum / scan_n;
        if (now_us > warm_us) {
            scans++;
            whole += !beam.front;
            jumps += last_scan >= 0.0 && fabs(mean - last_scan) > 4000.0;
        }
        last_scan = mean;
    }
    scan_sum = 0.0;
    scan_n = 0u;
    period = (double)timing[V0_T_H] * timing[V0_T_V] / 237.6 / (1.0 + trim * 1e-6);
    seen_at = now_us + 30.0 + tail(get("vsync_jitter"));
    if (uniform() < get("vsync_stalls")) seen_at += 200.0 + uniform() * 2500.0;
    if (seen_at > now_us + period - 50.0) seen_at = now_us + period - 50.0;
    if (now_us > warm_us && fmod(now_us, 5e6) < get("vsync_gap") * 1e3) seen_at = NEVER;   /* every 5 s */
    scan_seg = 0u;
    scan_at = now_us + (RK_BEAM_BLANK_ROWS + 15.0) * period / timing[V0_T_V];
    edge_at = now_us + period;
}

static void panel_scan(void)              /* the middle of a 30-row segment */
{
    const double shot = on_screen ? on_screen->shot[scan_seg * 30u + 15u] : 0.0;
    if (now_us > warm_us) {
        segs++;
        stale += shot == seg_shot[scan_seg];
    }
    seg_shot[scan_seg] = shot;
    if (scan_seg == 18u) {
        repeats += now_us > warm_us && shot == last_mid;
        last_mid = shot;
    }
    if (shot > 0.0) {
        scan_sum += now_us - shot;
        scan_n++;
        if (now_us > warm_us && age_n < age_max) ages[age_n++] = now_us - shot;
    }
    scan_at = ++scan_seg < 36u ? scan_at + 30.0 * period / timing[V0_T_V] : NEVER;
}

static void clock_thread(void)            /* v0_beam_clock_thread for one VSync */
{
    const uint64_t t = v0_now_us();
    const double nominal = (double)timing[V0_T_H] * timing[V0_T_V] / 237.6;
    const uint32_t est_period = (uint32_t)(nominal / (1.0 + trim * 1e-6) + 0.5);
    v0_beam_vsync_seen(&vsync, est_period, t);
    double d = v0_beam_trim_target(&beam, t) - trim;
    trim += d > RK_BEAM_PLL_STEP_PPM ? RK_BEAM_PLL_STEP_PPM : d < -RK_BEAM_PLL_STEP_PPM ? -RK_BEAM_PLL_STEP_PPM : d;
    beam.applied_ppm = beam.pll_clock_ppm = trim;
    struct v0_beam_clock_msg msg = {
        .clock = { vsync.stable >= 4u ? v0_beam_vsync_edge(&vsync) : 0u, est_period, timing[V0_T_V], RK_BEAM_BLANK_ROWS },
        .cur_h = timing[V0_T_H], .cur_v = timing[V0_T_V],
    };
    memcpy(clock_msgs[clock_w & 255u], &msg, sizeof msg);
    seen_at = NEVER;
    clock_at = now_us + 15.0;
}

/* Everything that does not wait for the worker, up to `until`. */
static void advance(double until)
{
    for (;;) {
        double *at[] = { &edge_at, &scan_at, &seen_at, &clock_at, &row_at };
        unsigned first = 0u;
        for (unsigned i = 1; i < 5u; i++) if (*at[i] < *at[first]) first = i;
        if (*at[first] > until) break;
        if (*at[first] > now_us) now_us = *at[first];
        switch (first) {
        case 0: panel_vsync(); break;
        case 1: panel_scan(); break;
        case 2: clock_thread(); break;
        case 3: clock_w++; clock_at = NEVER; break;
        default: decoder_row(); break;
        }
    }
    if (until > now_us) now_us = until;
}

static void v0_scale_nv12_span_bilinear_cached(const uint8_t *sy, const uint8_t *suv, unsigned h,
    unsigned first, unsigned end, unsigned from_y, unsigned to_y, unsigned from_uv, unsigned to_uv,
    uint8_t *dy, uint8_t *duv, unsigned stride, struct v0_bilinear_rows *cache, uint32_t field)
{
    (void)sy; (void)suv; (void)h; (void)first; (void)end; (void)from_uv; (void)to_uv;
    (void)duv; (void)stride; (void)cache;
    advance(now_us + (to_y - from_y) * SCALE_US);
    for (unsigned y = from_y; y < to_y; y++)
        ((v0_buf_t *)(void *)dy)->shot[y] = shot_at(shot_of[field & 4095u], y);
}

static int by_value(const void *a, const void *b)
{
    const double x = *(const double *)a, y = *(const double *)b;
    return x < y ? -1 : x > y;
}

/* The viewer's start_beam_mode, the clock thread and the PLL replaced by the model's. */
static int start_worker(void)
{
    v0_beam_start_mode(&beam, 0, 2, (int)get("margin_us"), &ring);
    beam.clock_fd = 10;
    beam.frames = calloc(RK_BEAM_CANVAS_SLOTS, sizeof *beam.frames);
    rk_beam_pacer_set_pll(&beam.pacer, 1);
    rk_beam_pacer_set_phaselock(&beam.pacer, 1);
    rk_beam_set_margin(&beam.pacer, beam.margin_us);
    beam.pll.max_ppm = 300.0;
    beam.most_ppm = (int)get("trim_ppm");
    if (!v0_beam_fixed_start(&beam, H)) return 0;
    beam.clock_thread_up = 1;
    trim = 0.0;
    vsync = (struct v0_beam_vsync){0};
    return 1;
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        char *eq = strchr(argv[i], '=');
        unsigned k = 0;
        if (!eq) return 2;
        *eq = 0;
        while (k < sizeof par / sizeof *par && strcmp(par[k].name, argv[i])) k++;
        if (k == sizeof par / sizeof *par) return 2;
        par[k].value = atof(eq + 1);
    }
    rng = ((uint64_t)get("seed") + 1u) * 0x9E3779B97F4A7C15ull | 1u;
    H = (unsigned)get("height");
    field_us = (H == 288u ? 20000.0 : 16683.35) * (1.0 + get("ppm") * 1e-6);
    line_us = field_us / (H == 288u ? 312.5 : 262.5);
    warm_us = get("warm") * 1e6;
    block_us = (get("block_kib") * 1024.0 - 32.0) / 15.36;
    const double end_us = get("secs") * 1e6;
    age_max = (unsigned)(get("secs") * 61.0 * 36.0);
    ages = calloc(age_max, sizeof *ages);
    for (int i = 0; i < 5; i++) bufs[i].y = bufs[i].uv = (uint8_t *)(void *)&bufs[i];

    /* The panel already runs at the nominal rate; `ppm` is what the camera drifts away from it. */
    V0.timing_ready = 1;
    V0H.timing_set = set_timing;
    V0H.timing_get = get_timing;
    now_us = 1.0;
    if (!start_worker()) return 3;
    ring.field_ns = (uint32_t)(field_us * 1000.0);
    next_fade(warm_us);
    next_drop(warm_us);
    next_gap(warm_us);
    period = (double)timing[V0_T_H] * timing[V0_T_V] / 237.6;
    edge_at = 10.0 + (get("phase") < 0.0 ? uniform() * period : get("phase"));
    row_at = row_decoded(0u, 0u);

    double poll_at = 1000.0, push_at = NEVER;
    v0_buf_t *viewer_buf = NULL;
    int viewer_seeds = 0;
    unsigned viewer_height = H;
    while (now_us < end_us) {
        double next = woken && wake_at < poll_at ? wake_at : poll_at;
        int who = 0;
        if (viewer_at < next) { next = viewer_at; who = 1; }
        if (push_at < next) { next = push_at; who = 2; }
        if (now_us + 20.0 < next) { advance(now_us + 20.0); continue; }   /* a row may wake the worker */
        advance(next);
        if (!who) {
            woken = 0;
            v0_beam_update(&beam, &ring, H);
            poll_at = now_us + (rk_beam_peek(&ring) ? 1000.0 : 10000.0);
            if (published && viewer_at >= NEVER) viewer_at = now_us + 30.0 + tail(40.0);
        } else if (who == 1) {            /* the viewer: a whole field when the worker shows none */
            viewer_at = NEVER;
            published = 0;
            const unsigned height = rk_canvas_field_height(&canvas);
            if (get("retime") > 0.0 && beam.retime && rk_canvas_synced(&canvas)) {
                v0_beam_disarm(&beam, &ring, 0, 0);
                ring.first_ready_us = (uint32_t)v0_now_us();
                if (!start_worker()) return 3;
                retimes += now_us > warm_us;
                continue;
            }
            if (beam.front && (!height || height != viewer_height)) v0_beam_disarm(&beam, &ring, 1, 0);
            viewer_height = height;
            if (beam.front || v0_beam_field_shown(&beam, &ring, done_slot) || viewer_buf) continue;
            if (!(viewer_buf = v0_borrow_free_buf())) continue;
            viewer_seeds = beam.seed && rk_beam_clock_matches(&beam.clock, height);
            for (unsigned y = 0; y < V0_PANEL_H; y++)
                viewer_buf->shot[y] = shot_at(cam_field ? cam_field - 1u : 0u, y);
            push_at = now_us + 1300.0;
        } else {
            uint64_t us;
            uint32_t ret;
            push_at = NEVER;
            v0_push_stage_ex(viewer_buf, viewer_seeds, NULL, &us, &ret);
            if (viewer_seeds) {
                if (beam.front) v0_retire_beam_front(beam.front);
                beam.front = viewer_buf;
                beam.handover = V0_BEAM_ARMING;
                beam.arming_started_us = beam.arming_push_us = beam.last_progress = beam.completed_us = us;
                beam.arming_push_ret = ret;
                beam.height = H;
                beam.seed = 0;
            }
            viewer_buf = NULL;
        }
    }

    if (!age_n || !scans) return 4;
    double mean = 0.0, var = 0.0;
    for (unsigned i = 0; i < age_n; i++) mean += ages[i] / age_n;
    for (unsigned i = 0; i < age_n; i++) var += (ages[i] - mean) * (ages[i] - mean) / age_n;
    qsort(ages, age_n, sizeof *ages, by_value);
    printf("{\"mean\": %.3f, \"sd\": %.3f, \"p50\": %.3f, \"p99\": %.3f, \"max\": %.3f, \"jumps\": %u, "
           "\"whole\": %.4f, \"lost\": %u, \"covered\": %u, \"late\": %u, \"aim\": %d, "
           "\"stale\": %.4f, \"repeats\": %.4f, \"retimes\": %u}\n",
           mean / 1e3, sqrt(var) / 1e3, ages[age_n / 2u] / 1e3, ages[(unsigned)(age_n * 0.99)] / 1e3,
           ages[age_n - 1u] / 1e3, jumps, (double)whole / scans, rk_beam_lost_total(&ring),
           ring.lost[RK_BEAM_LOST_COVERED], ring.late_stripes, beam.pacer.aim_lead_us,
           (double)stale / segs, (double)repeats / scans, retimes);
    return 0;
}
