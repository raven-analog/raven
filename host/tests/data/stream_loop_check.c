/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* The hook's stream loop (run_iq_stream_blk, cut out of rk_s2_hook.c by the test into
 * stream_loop.inc) on a simulated Sparrow2: the DMA pointer, the CP and the USB write run on one
 * virtual clock. Sample n of the stream carries its own number, so each block sent is checked
 * for its header, its order and every byte. Built 32-bit: jobs hold 32-bit addresses.
 *   stream_loop_check rate(0/1/2) block(1/2/3) cp phase send(cycles) blocks jitter */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t now;                  /* 600 MHz core cycles */
static uint32_t cp_cost, phase_cost, send_cost, jitter, sb_sim;
static unsigned bad;
#define BAD(why) ((void)(bad++ < 5u && printf("%s ", why)))
static void cp_run(void);
static uint32_t rng = 1u;
static uint32_t rnd(uint32_t n) { rng = rng * 1664525u + 1013904223u; return n ? (rng >> 8) % n : 0u; }
static uint32_t ring_bytes_per_1000;  /* DMA bytes per 1000 cycles, x 10 */
static uint64_t dma_bytes(uint64_t t) { return t * ring_bytes_per_1000 / 10000u & ~7ull; }

#include "rk_ring_gen.h"
#define SIM_BASE 0x50000000u
#define SIM_BW 0x71200010u
#define SIM_CYCCNT 0xe0001004u
static volatile uint32_t *sim_reg(uint32_t a)
{
    static volatile uint32_t v;
    now += a == SIM_CYCCNT ? 4u : 40u;
    v = a == SIM_BASE + 0x5cu ? RK_RING_BASE + (uint32_t)(dma_bytes(now) % RK_RING_LEN)
      : a == SIM_CYCCNT ? (uint32_t)now : a == SIM_BW ? 5u : 0u;
    return &v;
}
#define REG32(a) (*sim_reg(a))
#define RK_QUIET_RING_BASE RK_RING_BASE
#define RK_QUIET_RING_LEN RK_RING_LEN
#define RK_OUT_CACHED_BASE RK_OUT_BASE
#include "stream_loop_prof.inc"       /* the profiler structs and cycle counter of rk_m7_cache.h */
#include "rk_stream_math.h"
#include "rk_demod_mode.h"
#include "rk_bench.h"
#include "rk_cp_fusion.h"
#include "quad.h"

#define TICK 600000u
static uint64_t armed_at;             /* `now` counts from the DMA's start, the tick runs on */
static uint32_t XTASK_GET_TICK(void) { now += 10u; return (uint32_t)((armed_at + now) / TICK); }
static void VTASK_DELAY(uint32_t n) { now = (now / TICK + n) * TICK + 2000u; cp_run(); }
#ifndef RK_STREAM_YIELD_MS
#define RK_STREAM_YIELD_MS 20
#endif
#define ODJI_MAGIC 0x494a444fu
#define CMD_IQ_STREAM_BLK 18u
#define ST_OK 0u
#define ST_UNKNOWN 0xdead0001u
#define LAYOUT_N3 1u
#define LAYOUT_G3 2u
struct odji_rsp { uint32_t magic, cmd, status, len; };
static struct { uint32_t layout, slot[5]; } g_cfg = { LAYOUT_G3, { 0, 0, SIM_BW, 0, 0 } };
static struct rk_prof_stats g_prof;
static struct rk_prof_stats_v2 g_prof_v2;
#include "stream_loop_look.inc"        /* LOOK_* */
static uint32_t g_probe_silent, silent_blocks, silent_then, looks;   /* a ring without signal, and what follows */
static uint32_t g_probe_observed, g_probe_kbpms, g_probe_outside, g_probe_wait_ms, g_probe_dbg[32];
static uint32_t g_search_held = 1u, g_gate_on;
uint32_t quad8_layout_why, quad8_layout_high;
static struct { uint32_t on, known, why; } g_fg;
static _Alignas(32) uint8_t g_scratch[65536];
static uint8_t *rk_stream_scratch(void) { return g_scratch; }
static const uint8_t g_rk_cache_on = 0;
static void rk_cache_on(void) {}
static void rk_cache_off(void) {}
static void rk_dcache_inv(uint32_t a, uint32_t n) { (void)a; (void)n; cp_run(); }
static void rk_dcache_clean(uint32_t a, uint32_t n) { (void)a; (void)n; cp_run(); }
static int cfg_ok(void) { return 1; }
static uint32_t get_live_dump_base(void) { return SIM_BASE; }
static uint32_t rk_agc_code(void) { return 0; }
static void search_release(void) {}
static uint32_t search_hold(uint32_t s) { now += 100u * TICK; return s; }   /* two windows */
static void gate_reassert(void) {}
static void wait_active_rx_phase(uint32_t ms) { (void)ms; }
static void dump_arm_dst(uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e, uint32_t f, uint32_t g)
{ (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g; armed_at += now; now = 1000u; }
static void dump_stop(uint32_t b) { (void)b; }
static void rk_cal_align(void) {}
static void rk_stamp(uint32_t *s) { now += 60u; s[0] = s[1] = s[2] = s[3] = 0; }
static void fg_look(uint32_t n) { (void)n; }
#define RK_GAIN_CHAINS 4u
static unsigned fg_starts, fg_refuse; /* fresh windows looked at; how many to refuse first */
static int fg_start(void) { now += 2u * TICK; return ++fg_starts > fg_refuse; }
static uint32_t fg_ring_behind(uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e)
{ (void)a; (void)b; (void)c; (void)d; (void)e; return 0; }
static uint64_t block_end;            /* the position the gain loop is told must be the block's end */
static uint32_t fg_block(uint32_t a, uint32_t b, uint32_t c, uint32_t rd_byte, uint32_t sb, uint32_t lv,
                         uint32_t n, uint32_t clip, uint32_t peak, uint32_t wide)
{ (void)a; (void)b; (void)lv; (void)n; (void)clip; (void)peak; (void)wide; block_end = rd_byte / sb % (c / sb); return 0; }
static unsigned sent_blocks;
static uint32_t look_layout(uint32_t a, uint32_t b, uint32_t c, unsigned stride)
{
    (void)a; (void)b; (void)c;
    if (stride != (ring_bytes_per_1000 == 4096u ? 4u : 2u)) BAD("stride");
    now += 8000u;
    looks++;
    return sent_blocks < silent_blocks ? LOOK_SILENT : silent_then;
}
static unsigned probe_quad_stride(uint32_t a, uint32_t b, uint32_t len, uint32_t c, uint32_t *offset)
{
    (void)a; (void)b; (void)c;
    now += 100000u;
    *offset = (uint32_t)(dma_bytes(now) % len);
    if (sent_blocks >= silent_blocks && silent_then == LOOK_WRONG && silent_blocks) return 0;    /* refused */
    g_probe_silent = sent_blocks < silent_blocks;
    return ring_bytes_per_1000 == 4096u ? 4u : 2u;
}

#include "stream_loop_hdr.inc"        /* struct rk_blk_hdr, RK_BLK_MAGIC, RK_FMT_FM_S8, rk_log2q3 */

/* ---- the CP ---- */
static struct rk_cp_job g_box, g_queue[8];
static _Alignas(32) uint32_t g_slots[8][QUAD_BLOCK];
static uint32_t g_diag[RK_CP_D_N];
#define RK_CP_JOB (&g_box)
#define RK_CP_QUEUE g_queue
#define RK_CP_OUT ((uintptr_t)g_slots)
#undef RK_CP_DIAG
#define RK_CP_DIAG ((uint32_t)(uintptr_t)g_diag)
static uint64_t cp_free, cp_sent[8], cp_busy;
static uint32_t cp_seen;
static uint64_t in_ring(uint32_t p, uint64_t written, uint32_t ring_n)
{   /* the number of the newest whole sample at ring position p */
    uint64_t last = written - 1u;
    return last - (last % ring_n + ring_n - p) % ring_n;
}
static void cp_run(void)
{
    static uint32_t extra, extra_for;
    while (cp_seen != g_box.request) cp_sent[++cp_seen % 8u] = now;
    while (g_box.done != g_box.request) {
        const uint32_t r = g_box.done + 1u;
#ifdef SIM_ONE_JOB
        struct rk_cp_job *j = &g_box;
#else
        struct rk_cp_job *j = &g_queue[r % 8u];
#endif
        if (extra_for != r) { extra_for = r; extra = rnd(100u) < 2u ? rnd(jitter) : 0u; }   /* stock interrupts */
        const uint64_t start = cp_free > cp_sent[r % 8u] ? cp_free : cp_sent[r % 8u];
        const uint64_t end = start + (uint64_t)cp_cost * j->count / QUAD_BLOCK + extra;
        if (end > now) return;
        uint32_t *out = g_slots[j->out_slot];
        for (uint32_t k = 0; k < j->count; ++k) {
            const uint32_t p = (j->position + k) % j->ring_n;
            const uint64_t a = in_ring(p, dma_bytes(start) / sb_sim, j->ring_n);
            const uint64_t z = in_ring(p, dma_bytes(end) / sb_sim, j->ring_n);
            out[k] = a == z ? (uint32_t)a : 0xdeadbeefu;    /* overwritten while it was read */
        }
        j->error = 0;
        j->power = (uint64_t)(j->count / 4u) << 18;
        cp_busy += end - start;
        cp_free = end;
        g_box.done = r;
    }
}
static uint8_t code(uint32_t n) { return (uint8_t)(n * 2654435761u >> 24); }
void quad_iq16_phase(const uint32_t *iq, uint8_t *fm, unsigned n, uint32_t *previous)
{
    if (*previous && iq[0] <= *previous) BAD("order");    /* a skip may leave a gap */
    for (unsigned k = 0; k < n; ++k) fm[k] = code(iq[k]);
    *previous = iq[n - 1u];
    now += (uint64_t)phase_cost * n / QUAD_BLOCK;
    cp_run();
}
void quad_phase_carry(const uint32_t *iq, uint8_t *fm, unsigned n, uint32_t state[2], unsigned shift)
{
    (void)shift;
    quad_iq16_phase(iq, fm, n, state);
    now += (uint64_t)phase_cost * n / QUAD_BLOCK / 7u;    /* its loop: 8.1 cycles a sample, not 7.3 */
}

/* ---- USB ---- */
static uint64_t next_abs, lost, sent_samples;
static unsigned blank_blocks, restarts, refusals;
static uint32_t block_len;
static int usb_send_all_profiled(void *dev, const uint8_t *src, uint32_t len, uint64_t *a, uint64_t *b)
{
    (void)dev; (void)a; (void)b;
    if (len == sizeof(struct odji_rsp) && ((const struct odji_rsp *)(const void *)src)->status) refusals++;
    if (len != block_len) { now += 3000u; return (int)len; }
    const struct rk_blk_hdr *h = (const void *)src;
    const uint64_t abs = (uint64_t)h->abs_hi << 32 | h->abs_lo;
    if (h->magic != RK_BLK_MAGIC) BAD("magic");
    if (!h->nsamp) { blank_blocks++; return (int)len; }
    if (h->nsamp != len - 32u || ((h->info >> 16) & 255u) != rk_log2q3(1u << 10)) BAD("level");
    if (next_abs && abs != next_abs) {
        if (abs < next_abs || !(h->info >> 24 & 1u)) BAD("gap");
        else lost += abs - next_abs;
    }
    for (uint32_t k = 0; k < h->nsamp; ++k) if (src[32u + k] != code((uint32_t)abs + k)) { BAD("sample"); break; }
    next_abs = abs + h->nsamp;
    if (block_end != next_abs % (RK_RING_LEN / sb_sim)) BAD("end");
    sent_samples += h->nsamp;
    sent_blocks++;
    now += send_cost;
    cp_run();
    return (int)len;
}
static int usb_send_all(void *dev, const uint8_t *src, uint32_t len) { return usb_send_all_profiled(dev, src, len, NULL, NULL); }

#include "stream_loop.inc"

int main(int argc, char **argv)
{
    if (argc < 8) return 2;
    const unsigned rate = atoi(argv[1]), block = atoi(argv[2]);
    cp_cost = strtoul(argv[3], NULL, 0); phase_cost = strtoul(argv[4], NULL, 0);
    send_cost = strtoul(argv[5], NULL, 0); jitter = strtoul(argv[7], NULL, 0);
    fg_refuse = argc > 8 ? strtoul(argv[8], NULL, 0) : 0u;
    const uint32_t pause_us = argc > 9 ? strtoul(argv[9], NULL, 0) : 0u;
    silent_blocks = argc > 10 ? strtoul(argv[10], NULL, 0) : 0u;
    silent_then = argc > 11 ? strtoul(argv[11], NULL, 0) : LOOK_IQ8X4;
    const unsigned want_blocks = strtoul(argv[6], NULL, 0);
    /* rate 0: Standard at 10 MHz, 3: Standard at 20 MHz, 1: High, 2: Full */
    ring_bytes_per_1000 = rate ? 4096u : 2048u;
    sb_sim = rate == 1u ? 12u : rate == 3u ? 16u : 8u;
    const uint32_t modes = 1u | RK_FM_IQ8X4_FLAG | RK_FM_FAST_GAIN_FLAG |
        (rate == 1u ? RK_FM_HIGH_FLAG : rate == 2u ? RK_FM_FULL_FLAG : 0u) |
        (block == 1u ? RK_FM_SHORT_BLOCK_FLAG : block == 2u ? RK_FM_TINY_BLOCK_FLAG : block == 3u ? RK_FM_4K_BLOCK_FLAG : 0u);
    block_len = rk_fm_block_bytes(modes);
    g_box.ready = RK_CP_READY;
    g_prof.cpt = TICK;
    now = 1000u;
    while (sent_blocks < want_blocks && !bad && restarts < 100u && !refusals) {
        const unsigned was = sent_blocks;
        run_iq_stream_blk(NULL, 3u, RK_FMT_FM_S8, 128u * block_len, modes, 0);
        if (!g_sp.on) { restarts++; next_abs = 0; cp_free = 0; cp_run(); }
        if (sent_blocks == was) restarts++;
        now += 6000u + pause_us * 600ull;     /* the command task takes the next request, after a gain write */
        cp_run();
    }
    printf("blocks=%u lost=%.3f%% cp=%.0f%% overruns=%u blank=%u restarts=%u bad=%u windows=%u looks=%u refusals=%u\n", sent_blocks,
           100.0 * (double)lost / (double)(lost + sent_samples + !sent_samples),
           100.0 * (double)cp_busy / (double)now, g_prof.overruns, blank_blocks, restarts, bad, fg_starts, looks, refusals);
    return bad != 0;
}
