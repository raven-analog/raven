/* SPDX-License-Identifier: AGPL-3.0-or-later */
#include "rk_cp_fusion.h"

#define CP_REG(a) (*(volatile uint32_t *)(uintptr_t)(a))

/* Keep GE production and SEL together. For -128, 0 - x yields
 * unsigned magnitude 128, so subsequent comparisons must be unsigned. */
static inline uint32_t abs4(uint32_t x)
{
    uint32_t r;
    __asm__("ssub8 %0, %1, %2\n\tsel %0, %0, %2"
            : "=&r"(r) : "r"(0u), "r"(x) : "cc");
    return r;
}

static inline uint32_t max4(uint32_t a, uint32_t b)
{
    uint32_t r;
    __asm__("usub8 %0, %1, %2\n\tsel %0, %1, %2"
            : "=&r"(r) : "r"(a), "r"(b) : "cc");
    return r;
}

static uint32_t cp_dcache_sets, cp_dcache_ways, cp_dcache_lines;

static void cp_dcache_init(void)
{
    CP_REG(0xe000ed84u) = 0u; /* CSSELR = L1 D-cache */
    __asm__ volatile("dsb sy\n isb sy" ::: "memory");
    uint32_t ccsidr = CP_REG(0xe000ed80u); /* CCSIDR */
    cp_dcache_sets = ((ccsidr >> 13) & 0x7fffu) + 1u;
    cp_dcache_ways = ((ccsidr >> 3) & 0x3ffu) + 1u;
    cp_dcache_lines = cp_dcache_sets * cp_dcache_ways;
}

/* The ring as the job reads it: its cached lines dropped first (regions 13/14 below make it
 * cacheable on this core; the DMA writes it behind the cache). For wide 20 MHz spans past
 * 2x the cache line count, clean+invalidate by set/way (DCCISW) preserves dirty region-15
 * stack lines while costing fewer cycles than per-line DCIMVAC. A call: inlined twice it took 240
 * bytes more of the window. */
static __attribute__((noinline)) void cp_dcache_inv(uintptr_t a, uint32_t n)
{
    if (cp_dcache_lines && (n >> 5) >= 2u * cp_dcache_lines) {
        volatile uint32_t *const dccisw = (volatile uint32_t *)(uintptr_t)0xe000ef74u;
        __asm__ volatile("dsb sy" ::: "memory");
        for (uint32_t w = 0u; w < cp_dcache_ways; ++w) {
            uint32_t way = w << 30;
            for (uint32_t s = 0u; s < cp_dcache_sets; ++s)
                *dccisw = way | (s << 5);
        }
        __asm__ volatile("dsb sy\n isb sy" ::: "memory");
        return;
    }
    volatile uint32_t *const dcimvac = (volatile uint32_t *)(uintptr_t)0xe000ef5cu;
    uintptr_t end = a + n;
    a &= ~(uintptr_t)31u;
    __asm__ volatile("dsb sy" ::: "memory");
    /* Eight lines per iteration. Keep the final partial line and
     * each side of a ring wrap inside its own requested span. */
    while (a + 256u <= end) {
        *dcimvac = (uint32_t)a;
        *dcimvac = (uint32_t)(a + 32u);
        *dcimvac = (uint32_t)(a + 64u);
        *dcimvac = (uint32_t)(a + 96u);
        *dcimvac = (uint32_t)(a + 128u);
        *dcimvac = (uint32_t)(a + 160u);
        *dcimvac = (uint32_t)(a + 192u);
        *dcimvac = (uint32_t)(a + 224u);
        a += 256u;
    }
    for (; a < end; a += 32u)
        *dcimvac = (uint32_t)a;
    __asm__ volatile("dsb sy\n isb sy" ::: "memory");
}
#define RK_CP_SERVE_INV(a, n) cp_dcache_inv((a), (n))
#define RK_CP_SERVE_ONLY
#include "rk_cp_pipe.h"
static struct quad_state fusion;

static void rk_cp_main(uint32_t stock_rbar12, uint32_t stock_rasr12)
    __attribute__((used, noreturn, noinline));

/* Entered by a branch from the stock idle loop (`wfi; b`), which uses no stack.
 *
 * First, before anything touches our RAM (0x611f0000..0x611fffff: output, bss, stack, mailbox),
 * MPU region 12 maps it normal non-cacheable on this core, shared with the AP; no dirty line
 * from a stock cacheable map can be written back over it later. The DMA ring keeps the CP's
 * stock attributes.
 *
 * Then our own stack (rk_cp_fusion.ld, past the bss). The idle task's stack is only big enough
 * for its saved context: a frame pushed there landed in what lies below, and with a VTX on the
 * L1 core stopped opening receive windows (verified on actual Raven hardware, 2026-12-12).
 * The loop never returns, so the old SP is not needed.
 *
 * The quiet DMA ring (RK_CP_RING_BASE..RK_CP_RING_END) sits in stock region 6 (0x73000000,
 * 4 MiB, shareable write-through), which this M7 treats as non-cacheable: every ring word was a
 * single bus read (~200k cycles a 1024-sample job, measured on actual Raven hardware,
 * 2026-12-12). Regions 13 and 14 (free on fw 1600: RASR 0, dumped) map the ring non-shareable
 * write-through, so it is read in cache lines and PLD works; rk_cp_serve drops the job's lines
 * before reading. The windows and RASR come from the profile (rk_cp_gen.h):
 *   G3 1600: 13 = 0x732f0000, 64 KiB; 14 = 0x73300000, 1 MiB with subregions 6-7 off, so above
 *            the ring region 6 still decides.
 *   N3 0900: 13 = 0x73300000, 1 MiB with subregions 0-1 and 6-7 off (SRD 0xc3), which maps
 *            exactly 0x73340000..0x733bffff; 14 is disabled (RASR 0).
 * The higher region wins where they overlap.
 *
 * Region 15 (free) maps our private page, bss + stack (RK_CP_STACK, 4 KiB; the AP never touches
 * it), write-back cacheable: the IQ8X4 kernel reads its lane correction from the stack every
 * sample (quad_fm.S sample8 `ldr r11, [sp]`), which non-cacheable was a bus round trip each
 * (167k cycles a 1024-sample job with the ring cached, measured 2026-12-12). Its lines are
 * dropped first, before the stack is used.
 *
 * Region 12 as stock had it goes to rk_cp_main for the bench dump. */
#define RK_CP_STR_(x) #x
#define RK_CP_STR(x) RK_CP_STR_(x)
__attribute__((section(".text.entry"), used, naked, noreturn))
void rk_cp_idle(void)
{
    __asm__ volatile(
        "ldr r2, =0xe000ed98\n"      /* MPU_RNR; RBAR at +4, RASR at +8 */
        "movs r3, #12\n"
        "str r3, [r2]\n"
        "dsb sy\n"
        "ldr r0, [r2, #4]\n"         /* stock region 12 */
        "ldr r1, [r2, #8]\n"
        "ldr r3, =0x6118001c\n"      /* 0x61180000 | VALID | region 12 */
        "str r3, [r2, #4]\n"
        "ldr r3, =0x13080025\n"      /* XN, full access, TEX 1 C 0 B 0, 512 KiB, enabled */
        "str r3, [r2, #8]\n"
        "ldr r3, =" RK_CP_STR(RK_CP_MPU_R13_RBAR) "\n"   /* ring, region 13 (profile) */
        "str r3, [r2, #4]\n"
        "ldr r3, =" RK_CP_STR(RK_CP_MPU_R13_RASR) "\n"
        "str r3, [r2, #8]\n"
        "ldr r3, =" RK_CP_STR(RK_CP_MPU_R14_RBAR) "\n"   /* region 14 (RASR 0: disabled on N3) */
        "str r3, [r2, #4]\n"
        "ldr r3, =" RK_CP_STR(RK_CP_MPU_R14_RASR) "\n"
        "str r3, [r2, #8]\n"
        "ldr r3, =" RK_CP_STR(RK_CP_MPU_R15_RBAR) "\n"   /* private page, region 15 */
        "str r3, [r2, #4]\n"
        "ldr r3, =" RK_CP_STR(RK_CP_MPU_R15_RASR) "\n"
        "str r3, [r2, #8]\n"
        "dsb sy\n"
        "isb sy\n"
        "ldr r3, =" RK_CP_STR(RK_CP_STACK) "\n"      /* drop any old lines of the page (DCIMVAC) */
        "ldr r12, =0xe000ef5c\n"
        "add r2, r3, #" RK_CP_STR(RK_CP_STACK_LENGTH) "\n"
        "1:\n"
        "str r3, [r12]\n"
        "adds r3, r3, #32\n"
        "cmp r3, r2\n"
        "blo 1b\n"
        "dsb sy\n"
        "isb sy\n"
        "ldr r3, =__cp_stack_top\n"
        "mov sp, r3\n"
        "b rk_cp_main\n"
        ".ltorg\n");
}

/* bench: the CP's memory map as stock left it (MPU type, control, CCR for the caches, 16
 * regions RBAR/RASR; region 12 from before the entry changed it), in the mailbox page
 * (RK_CP_MPU_DUMP, rk_analogd cp-status). Read only. */
static void cp_dump_mpu(uint32_t stock_rbar12, uint32_t stock_rasr12)
{
    volatile uint32_t *d = (volatile uint32_t *)(uintptr_t)RK_CP_MPU_DUMP;
    uint32_t rnr = CP_REG(0xe000ed98u);
    uint32_t type = CP_REG(0xe000ed90u), regions = (type >> 8) & 0xffu;
    d[0] = type;
    d[1] = CP_REG(0xe000ed94u);           /* MPU_CTRL */
    d[2] = CP_REG(0xe000ed14u);           /* CCR: bit 16 D-cache, bit 17 I-cache */
    d[3] = rnr;
    for (uint32_t r = 0; r < 16u; ++r) {
        uint32_t base = 0, attr = 0;
        if (r == 12u) {
            base = stock_rbar12;
            attr = stock_rasr12;
        } else if (r < regions) {
            CP_REG(0xe000ed98u) = r;
            __asm__ volatile("dsb sy" ::: "memory");
            base = CP_REG(0xe000ed9cu);
            attr = CP_REG(0xe000eda0u);
        }
        d[4 + 2 * r] = base;
        d[5 + 2 * r] = attr;
    }
    CP_REG(0xe000ed98u) = rnr;
    __asm__ volatile("dsb sy\n isb sy" ::: "memory");
}

static void rk_cp_main(uint32_t stock_rbar12, uint32_t stock_rasr12)
{
    extern uint32_t __cp_bss_start, __cp_bss_end;
    for (uint32_t *p = &__cp_bss_start; p < &__cp_bss_end; ++p) *p = 0;
    struct rk_cp_job *box = (void *)(uintptr_t)RK_CP_MAILBOX;
    cp_dcache_init();
    cp_dump_mpu(stock_rbar12, stock_rasr12);
    uint32_t done = 0;
    box->done = 0;
    /* bench: the CP's cycle counter, for the cycles a job takes (RK_CP_DIAG) */
    CP_REG(0xe000edfcu) |= 1u << 24;      /* DEMCR.TRCENA */
    CP_REG(0xe0001fb0u) = 0xc5acce55u;    /* DWT lock access */
    CP_REG(0xe0001000u) |= 1u;            /* DWT_CTRL.CYCCNTENA */
    volatile uint32_t *diag = (volatile uint32_t *)(uintptr_t)RK_CP_DIAG;
    for (unsigned i = RK_CP_D_CP_CYCLES; i < RK_CP_D_N; ++i) diag[i] = 0;
    __atomic_store_n(&box->ready, RK_CP_READY, __ATOMIC_RELEASE);
    for (;;) {
        if (__atomic_load_n(&box->request, __ATOMIC_ACQUIRE) == done) {
            if (!__atomic_load_n(&box->active, __ATOMIC_ACQUIRE))
                __asm__ volatile("wfi" ::: "memory");
            continue;
        }
        struct rk_cp_job *job = &RK_CP_QUEUE[++done % RK_CP_SLOTS];
        uint32_t c0 = CP_REG(0xe0001004u);
        uint32_t pos0 = job->position;
        rk_cp_serve(job, &fusion, RK_CP_RING_BASE, RK_CP_RING_END);
        {
            /* Pack actual QuadFusion antenna weights (L1 magnitude of complex Q13 weight,
             * scaled 0..255; sum(|re|+|im|) <= 8192) into one 32-bit telemetry word. */
            uint32_t packed = 0u;
            for (unsigned a = 0u; a < 4u; ++a) {
                uint32_t w = fusion.weights[a];
                int32_t re = (int16_t)(w & 0xffffu);
                int32_t im = (int16_t)(w >> 16);
                uint32_t mag = (uint32_t)(re < 0 ? -re : re) + (uint32_t)(im < 0 ? -im : im);
                uint32_t q = (mag * 255u + 4096u) >> 13;
                if (q > 255u) q = 255u;
                packed |= q << (a * 8u);
            }
            diag[RK_CP_D_WEIGHTS] = packed;
            /* Strided real 8-bit IQ8X4 peak & clip probe (hot in CP D-cache after rk_cp_serve;
             * each 8-byte record holds 8 signed int8_t I/Q samples in [-128, +127]). */
            uint32_t peak = 0u, clips = 0u;
            if (!job->error && job->ring_n) {
                const uint32_t *ring = (const uint32_t *)(uintptr_t)job->ring;
                uint32_t rn = job->ring_n, st = job->stride & ~(uint32_t)QUAD_HOLD, cnt = job->count, p = pos0;
                for (uint32_t s = 0u; s < cnt; s += 64u) {
                    const uint32_t *row = ring + p * st;
                    uint32_t m = max4(abs4(row[0]), abs4(row[1]));
                    m = max4(m, m >> 16);
                    m = max4(m, m >> 8) & 255u;
                    if (m > peak) peak = m;
                    clips += (m >= 122u);
                    p += 64u;
                    if (p >= rn) p -= rn;
                }
            }
            if (peak > 0xffffu) peak = 0xffffu;
            if (clips > 0xffffu) clips = 0xffffu;
            diag[RK_CP_D_CLIP] = (clips << 16) | peak;
        }
        /* Include telemetry in the service time before publishing completion. */
        uint32_t cycles = CP_REG(0xe0001004u) - c0;
        diag[RK_CP_D_CP_CYCLES] = cycles;
        if (cycles > diag[RK_CP_D_CP_CYCLES_MAX]) diag[RK_CP_D_CP_CYCLES_MAX] = cycles;
        if (job->count == QUAD_BLOCK && !job->error &&
            (!diag[RK_CP_D_CP_CYCLES_MIN] || cycles < diag[RK_CP_D_CP_CYCLES_MIN]))
            diag[RK_CP_D_CP_CYCLES_MIN] = cycles;
        diag[RK_CP_D_CP_COUNT] = diag[RK_CP_D_CP_COUNT] + 1u;
        diag[RK_CP_D_CP_SAMPLES] = job->count;
        __atomic_store_n(&box->done, done, __ATOMIC_RELEASE);
    }
}
