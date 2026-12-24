/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Host check of s2/rk_cp_pipe.h: a thread plays the CP (rk_cp_serve on the mailbox), the main
 * thread runs the AP pipeline (rk_cp_push / rk_cp_drain) over blocks of chunks, as the hook does.
 * The FM and the level must equal the serial path (quad8_iq_ring, then the phase, chunk by chunk
 * on one core) bit for bit.
 * The mailbox, outputs and ring sit below 4 GiB (MAP_32BIT): the job holds 32-bit addresses. */
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

#include "quad.h"
#include "rk_cp_fusion.h"

static struct rk_cp_job *g_job, *g_queue;
static uintptr_t g_out;
static uintptr_t g_ring_lo, g_ring_hi;

static uint32_t now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint32_t)(t.tv_sec * 1000u + t.tv_nsec / 1000000u);
}

#define RK_CP_JOB g_job
#define RK_CP_QUEUE g_queue
#define RK_CP_OUT g_out
#define RK_CP_INV(a, n) ((void)(a), (void)(n))
#define RK_CP_CLEAN(a, n) ((void)(a), (void)(n))
#define RK_CP_TICK() now_ms()
#define RK_CP_SPIN_DECL int rk_cp_spins = 0
#define RK_CP_SPIN() ((void)(++rk_cp_spins), sched_yield())
#include "rk_cp_pipe.h"

uint8_t quad8_phase_ref(uint32_t cur, uint32_t prev);
void quad_iq16_phase(const uint32_t *iq, uint8_t *fm, unsigned n, uint32_t *previous)
{
    uint32_t p = *previous;
    for (unsigned k = 0; k < n; ++k) { fm[k] = quad8_phase_ref(iq[k], p); p = iq[k]; }
    *previous = p;
}

void quad_phase_carry_ref(const uint32_t *, uint8_t *, unsigned, uint32_t *, unsigned);
static unsigned g_carried;
void quad_phase_carry(const uint32_t *iq, uint8_t *fm, unsigned n, uint32_t state[2], unsigned shift)
{
    ++g_carried;
    quad_phase_carry_ref(iq, fm, n, state, shift);
}

static volatile int g_quit;
static struct quad_state g_fusion;

static void *cp_main(void *arg)
{
    (void)arg;
    uint32_t done = 0;
    __atomic_store_n(&g_job->ready, RK_CP_READY, __ATOMIC_RELEASE);
    while (!g_quit) {
        uint32_t request = __atomic_load_n(&g_job->request, __ATOMIC_ACQUIRE);
        if (request == done) { sched_yield(); continue; }
        rk_cp_serve(&g_queue[++done % RK_CP_SLOTS], &g_fusion, g_ring_lo, g_ring_hi);
        __atomic_store_n(&g_job->done, done, __ATOMIC_RELEASE);
    }
    return NULL;
}

static uint32_t rng = 12345u;
static uint32_t rnd(void) { rng = rng * 1664525u + 1013904223u; return rng; }

static void *low_alloc(size_t n)
{
    void *p = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_32BIT, -1, 0);
    return p == MAP_FAILED ? NULL : p;
}

int main(void)
{
    enum { RING_N = 6144, BLOCK = 4092, BLOCKS = 12 };
    int bad = 0;
    g_job = low_alloc(4096);
    g_queue = low_alloc(4096);
    g_out = (uintptr_t)low_alloc(RK_CP_SLOTS * RK_CP_SLOT_BYTES);
    for (unsigned mode = 2; mode <= 5; ++mode) {      /* 5: Full, stride 2 with the weights held */
        const unsigned words = mode == 5 ? 2u : mode, stride = mode == 5 ? words | QUAD_HOLD : words;
        uint32_t *ring = low_alloc(RING_N * words * 4u);
        if (!g_job || !g_queue || !g_out || !ring) { puts("mmap failed"); return 2; }
        g_ring_lo = (uintptr_t)ring;
        g_ring_hi = g_ring_lo + RING_N * words * 4u;
        /* four antennas, one FM tone each with its own phase and level, plus noise */
        for (unsigned k = 0; k < RING_N * words / 2u; ++k) {
            for (unsigned w = 0; w < 2; ++w) {
                uint32_t word = 0;
                for (unsigned a = 0; a < 2; ++a) {
                    unsigned ant = (w & 1u) * 2u + a;
                    int amp = 40 - 9 * (int)ant;
                    int ph = (int)((k * 37u + ant * 50u + (k * k >> 9)) & 255u);
                    int i = amp * ((ph < 128 ? ph : 255 - ph) - 64) / 64 + (int)(rnd() % 7u) - 3;
                    int q = amp * (((ph + 64) & 255) < 128 ? ((ph + 64) & 255) : 255 - ((ph + 64) & 255)) / 64
                            - amp + (int)(rnd() % 7u) - 3;
                    word |= ((uint32_t)(uint8_t)(int8_t)i | (uint32_t)(uint8_t)(int8_t)q << 8) << (16u * a);
                }
                ring[k * 2u + w] = word;
            }
        }
        memset(g_job, 0, sizeof(*g_job));
        memset(&g_fusion, 0, sizeof(g_fusion));
        g_quit = 0;
        pthread_t cp;
        pthread_create(&cp, NULL, cp_main, NULL);
        while (__atomic_load_n(&g_job->ready, __ATOMIC_ACQUIRE) != RK_CP_READY) sched_yield();

        static uint8_t fm[BLOCKS][BLOCK], ref[BLOCKS][BLOCK];
        static uint32_t iq[1024];
        uint64_t pw[BLOCKS] = {0}, ref_pw[BLOCKS] = {0};
        struct quad_state one = {0};
        uint32_t ref_last[2] = {0};
        g_carried = 0;
        unsigned chunks = 0, kept = 0, age = 0;
        unsigned pos = 1000u, ref_pos = 1000u;
        rk_cp_begin();
        for (unsigned b = 0; b < BLOCKS; ++b) {
            for (unsigned done = 0; done < BLOCK;) {
                /* chunks as the hook takes them: <= 1024, never past the ring's end */
                unsigned want = BLOCK - done;
                if (want > 1024u) want = 1024u;
                if (want > RING_N - pos) want = RING_N - pos;
                if (!rk_cp_push((uint32_t)(uintptr_t)ring, RING_N, &pos, want, stride, fm[b] + done, &pw[b])) {
                    printf("push failed b=%u done=%u\n", b, done); return 1;
                }
                const struct quad_state was = one;
                ref_pw[b] += quad8_iq_ring(&one, ring, RING_N, &ref_pos, iq, want, stride) >> 8;
                {   /* one scale and the remainder at Standard, each sample's own elsewhere */
                    unsigned shift = mode == 2 || mode == 4 ? rk_cp_scale(iq, want) : 0u;
                    if (shift) quad_phase_carry_ref(iq, ref[b] + done, want, ref_last, shift);
                    else { quad_iq16_phase(iq, ref[b] + done, want, ref_last); ref_last[1] = 0; }
                }
                {   /* weights never serve more than two blocks, and only Full keeps them at all */
                    const int same = !memcmp(was.weights, one.weights, sizeof was.weights) &&
                                     !memcmp(was.noise, one.noise, sizeof was.noise);
                    age = same ? age + want : want;
                    chunks += want >= 32u;
                    kept += want >= 32u && same;
                    if (age > (mode == 5 ? 2048u : 1024u + 31u)) { printf("mode %u: weights %u samples old\n", mode, age); bad++; }
                }
                done += want;
                if (pos != ref_pos) { printf("position %u != %u\n", pos, ref_pos); bad++; }
            }
            if (!rk_cp_drain(g_cp.pending, &pw[b])) { printf("drain failed b=%u\n", b); return 1; }
            if (memcmp(fm[b], ref[b], BLOCK) || pw[b] != ref_pw[b]) {
                printf("stride %u block %u differs (power %llu vs %llu)\n", stride, b,
                       (unsigned long long)pw[b], (unsigned long long)ref_pw[b]);
                bad++;
            }
        }
        if (mode == 5 ? kept < chunks / 3u : kept) { printf("mode %u: %u of %u chunks kept\n", mode, kept, chunks); bad++; }
        if ((g_carried > 0) != (mode == 2 || mode == 4)) { printf("mode %u: %u chunks carried\n", mode, g_carried); bad++; }
        {   /* the scene must give a real FM signal, not a constant */
            unsigned seen[256] = {0}, kinds = 0;
            for (unsigned k = 0; k < BLOCK; ++k) kinds += !seen[fm[3][k]]++;
            if (kinds < 16) { printf("stride %u: only %u FM values\n", stride, kinds); bad++; }
        }
        /* the queue filled ahead, as at High and Full, gives the same FM as one chunk at a time */
        static uint8_t ahead[RK_CP_SLOTS * 2][1024], one_by_one[RK_CP_SLOTS * 2][1024];
        uint64_t pa = 0, po = 0;
        const unsigned from = pos;
        rk_cp_begin();
        for (unsigned k = 0, taken = 0; taken < RK_CP_SLOTS * 2u; ++taken) {
            for (; k < RK_CP_SLOTS * 2u && g_cp.pending < RK_CP_SLOTS; ++k)
                if (!rk_cp_submit((uint32_t)(uintptr_t)ring, RING_N, &pos, 1024u, stride, ahead[k])) {
                    puts("submit failed"); return 1;
                }
            if (!rk_cp_drain(1u, &pa)) { puts("ahead drain failed"); return 1; }
        }
        pos = from;
        rk_cp_begin();
        for (unsigned k = 0; k < RK_CP_SLOTS * 2u; ++k)
            if (!rk_cp_push((uint32_t)(uintptr_t)ring, RING_N, &pos, 1024u, stride, one_by_one[k], &po) ||
                !rk_cp_drain(g_cp.pending, &po)) { puts("one by one failed"); return 1; }
        if (memcmp(ahead, one_by_one, sizeof ahead) || pa != po) { printf("stride %u: ahead differs\n", stride); bad++; }
        /* a stop with a job still running, then a new stream: the push waits for the CP */
        rk_cp_push((uint32_t)(uintptr_t)ring, RING_N, &pos, 1024u, stride, fm[0], &pw[0]);
        rk_cp_stop();
        rk_cp_begin();
        uint64_t p2 = 0;
        if (!rk_cp_push((uint32_t)(uintptr_t)ring, RING_N, &pos, 1024u, stride, fm[0], &p2) ||
            !rk_cp_drain(1u, &p2) || !p2) { puts("restart failed"); bad++; }
        /* a refused job (ring outside the allowed range) fails the stream */
        rk_cp_begin();
        uint64_t p3 = 0;
        if (!rk_cp_push((uint32_t)g_ring_hi, RING_N, &pos, 1024u, stride, fm[0], &p3) ||
            rk_cp_drain(1u, &p3)) { puts("refusal not reported"); bad++; }
        g_quit = 1;
        pthread_join(cp, NULL);
        printf("stride %u: %u blocks\n", stride, BLOCKS);
    }
    printf("bad=%d\n", bad);
    return bad != 0;
}
