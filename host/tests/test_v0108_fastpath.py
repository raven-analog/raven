# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host regressions for v0.1.08 fastpath optimizations:
- Fused rk_fx_yuv_nv12 vs reference rk_fx_yuv + rk_nv12_row (bit-exact)
- In-place rk_pq_luma vs stack-copy reference (bit-exact)
- Zero-copy beam watermark slot pinning (rk_canvas_reserve + beam.reader_slot + slot_gen)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _compile_and_run(tmp_path: Path, name: str, code: str, extra_flags: list[str] | None = None) -> str:
    src = tmp_path / f"{name}.c"
    exe = tmp_path / (f"{name}.exe" if os.name == "nt" else name)
    src.write_text(code, encoding="utf-8")
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-UNDEBUG",
        f"-I{ROOT / 's2'}",
        f"-I{ROOT / 'device'}",
        f"-I{ROOT / 'third_party' / 'opendji' / 'sdr'}",
        f"-I{ROOT / 'tinkerglass' / 'twotoz_analog'}",
        str(src),
        *(extra_flags or []),
        "-o", str(exe),
    ]
    if os.name != "nt":
        cmd.append("-lm")
    subprocess.run(cmd, check=True)
    res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
    return res.stdout


def test_fused_yuv_nv12_and_inplace_pq_luma_bit_exact(tmp_path: Path) -> None:
    """rk_fx_yuv_nv12 must match rk_fx_yuv + rk_nv12_row, and in-place rk_pq_luma must match copy ref."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_cvbs_demod.c"

static uint32_t rng = 0x51a7c0deu;
static int32_t next_s32(int32_t lo, int32_t hi)
{
    rng = rng * 1664525u + 1013904223u;
    uint32_t span = (uint32_t)(hi - lo + 1);
    return lo + (int32_t)((rng >> 8) % span);
}

static void rk_pq_luma_ref(int16_t *ycol, int level)
{
    const int k = (level * RK_PQ_STEPS + RK_PQ_ONE / 2) / RK_PQ_ONE;
    if (k <= 0) return;
    rk_pq_tables();
    const int32_t t0 = g_pq_taps[k][0], t1 = g_pq_taps[k][1], t2 = g_pq_taps[k][2], t3 = g_pq_taps[k][3];
    int16_t src[CVBS_OUT_W + 6];
    for (int x = 0; x < CVBS_OUT_W; x++) src[x + 3] = ycol[x];
    src[0] = src[1] = src[2] = ycol[0];
    src[CVBS_OUT_W + 3] = src[CVBS_OUT_W + 4] = src[CVBS_OUT_W + 5] = ycol[CVBS_OUT_W - 1];
    const int16_t *s = src + 3;
    for (int x = 0; x < CVBS_OUT_W; x++) {
        int32_t a = t0 * s[x] + t1 * (s[x - 1] + s[x + 1]) + t2 * (s[x - 2] + s[x + 2]) +
                    t3 * (s[x - 3] + s[x + 3]);
        ycol[x] = (int16_t)((a + 8192) >> 14);
    }
}

/* One NV12 row: luma as is, each horizontal chroma pair as its rounded mean; an odd row with
 * its even partner in hist writes the rounded mean of both rows' pairs. */
static void rk_nv12_row(struct rk_nv12_out *o, const uint8_t *y8, const uint8_t *cb8, const uint8_t *cr8)
{
    memcpy(o->y, y8, g_decode_width);
    for (int k = 0; k < g_decode_width / 2; k++) {
        const uint32_t c[2] = { (cb8[2 * k] + cb8[2 * k + 1] + 1u) >> 1, (cr8[2 * k] + cr8[2 * k + 1] + 1u) >> 1 };
        for (int i = 0; i < 2; i++) {
            o->uv[2 * k + i] = (uint8_t)(o->top ? (o->hist[2 * k + i] + c[i] + 1u) >> 1 : c[i]);
            if (!o->top && o->hist) o->hist[2 * k + i] = (uint8_t)c[i];
        }
    }
}

int main(void)
{
    /* 1. Fused rk_fx_yuv_nv12 vs rk_fx_yuv + rk_nv12_row */
    struct rk_fx_mat m;
    rk_fx_matrix(1.15f, 1.05f, &m);

    int16_t ycol[CVBS_OUT_W];
    int32_t ucol[CVBS_OUT_W], vcol[CVBS_OUT_W];
    uint8_t y8[CVBS_OUT_W], cb8[CVBS_OUT_W], cr8[CVBS_OUT_W];
    uint8_t ry[CVBS_OUT_W], ruv[CVBS_OUT_W], rhist[CVBS_OUT_W];
    uint8_t fy[CVBS_OUT_W], fuv[CVBS_OUT_W], fhist[CVBS_OUT_W];

    for (int trial = 0; trial < 40; trial++) {
        for (int x = 0; x < CVBS_OUT_W; x++) {
            ycol[x] = (int16_t)next_s32(-12000, 12000);
            ucol[x] = next_s32(-40000, 40000);
            vcol[x] = next_s32(-40000, 40000);
            rhist[x] = fhist[x] = (uint8_t)next_s32(16, 240);
        }
        int use_chroma = (trial & 1) != 0;
        int top = (trial & 2) != 0;
        int has_hist = (trial & 4) != 0 || top;

        struct rk_nv12_out o_ref = { .y = ry, .uv = ruv, .hist = has_hist ? rhist : NULL, .top = top };
        struct rk_nv12_out o_fus = { .y = fy, .uv = fuv, .hist = has_hist ? fhist : NULL, .top = top };

        rk_fx_yuv(ycol, use_chroma ? ucol : NULL, use_chroma ? vcol : NULL, &m, y8, cb8, cr8);
        rk_nv12_row(&o_ref, y8, cb8, cr8);
        rk_fx_yuv_nv12(ycol, use_chroma ? ucol : NULL, use_chroma ? vcol : NULL, &m, &o_fus);

        assert(memcmp(ry, fy, sizeof(ry)) == 0);
        assert(memcmp(ruv, fuv, sizeof(ruv)) == 0);
        assert(memcmp(rhist, fhist, sizeof(rhist)) == 0);
    }

    /* 2. In-place rk_pq_luma vs reference */
    for (int level = 0; level <= RK_PQ_ONE; level += 16) {
        int16_t a[CVBS_OUT_W], b[CVBS_OUT_W];
        for (int x = 0; x < CVBS_OUT_W; x++)
            a[x] = b[x] = (int16_t)next_s32(-20000, 20000);
        rk_pq_luma(a, level);
        rk_pq_luma_ref(b, level);
        assert(memcmp(a, b, sizeof(a)) == 0);
    }

    printf("fused_yuv_nv12_and_pq_luma: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "fused_yuv_test", code, extra_flags=["-DRK_NEON=0"])
    assert "OK" in out


def test_zero_copy_beam_slot_ownership(tmp_path: Path) -> None:
    """Zero-copy beam stripes hold no pixel arrays and beam.reader_slot blocks slot reuse."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_canvas.h"

int main(void)
{
    /* Stripe descriptor must be compact metadata only (no Y/UV pixel copy arrays). */
    assert(sizeof(struct rk_beam_stripe) <= 32u);
    assert(RK_CANVAS_SLOTS == RK_BEAM_CANVAS_SLOTS);
    assert(RK_CANVAS_SLOTS == 5u);

    static struct rk_canvas_shared shared;
    memset(&shared, 0, sizeof(shared));
    uint32_t reserved[RK_CANVAS_SLOTS] = {0};

    /* Pin slot 1 as beam.reader_slot, slot 2 as front, slot 3 as whole-field reader. */
    shared.beam.reader_slot = 1u;
    shared.front = 2u;
    shared.reader = 3u;

    /* rk_canvas_reserve must skip slots 1, 2, 3 and return slot 4, then slot 5, then 0. */
    unsigned s1 = rk_canvas_reserve(&shared, reserved);
    unsigned s2 = rk_canvas_reserve(&shared, reserved);
    unsigned s3 = rk_canvas_reserve(&shared, reserved);
    assert(s1 == 4u);
    assert(s2 == 5u);
    assert(s3 == 0u);

    /* Unpin beam.reader_slot: slot 1 becomes reservable again. */
    shared.beam.reader_slot = 0u;
    unsigned s4 = rk_canvas_reserve(&shared, reserved);
    assert(s4 == 1u);

    printf("zero_copy_beam_ownership: OK (stripe=%zu B)\n", sizeof(struct rk_beam_stripe));
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "beam_zc_test", code)
    assert "OK" in out


def test_zero_copy_beam_concurrent_stress(tmp_path: Path) -> None:
    """Concurrent producer/consumer stress test for Dekker slot_gen + beam.reader_slot pinning."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <pthread.h>
#include <sched.h>
#endif

#include "rk_canvas.h"

static struct rk_canvas_shared g_shared;
static uint32_t g_reserved[RK_CANVAS_SLOTS];
static volatile int g_done;
static uint32_t g_verified_reads;
static uint32_t g_stale_aborts;

/* Deterministic 64-byte canary pattern derived from slot generation. */
static inline uint8_t gen_byte(uint32_t gen, unsigned idx)
{
    return (uint8_t)((gen * 37u + idx * 13u + 7u) & 0xffu);
}

#ifdef _WIN32
static DWORD WINAPI consumer_main(LPVOID arg)
#else
static void *consumer_main(void *arg)
#endif
{
    (void)arg;
    struct rk_beam_ring *ring = &g_shared.beam;
    while (!__atomic_load_n(&g_done, __ATOMIC_ACQUIRE) || rk_beam_peek(ring)) {
        const struct rk_beam_stripe *s = rk_beam_peek(ring);
        if (!s) {
#ifdef _WIN32
            SwitchToThread();
#else
            sched_yield();
#endif
            continue;
        }
        uint16_t slot = s->slot;
        uint32_t sgen = s->slot_gen;
        uint32_t field = s->field;
        rk_beam_consume(ring);
        if (slot < 1u || slot > RK_BEAM_CANVAS_SLOTS) continue;

        /* Exact same Dekker pin-then-verify sequence as video0_beam.h */
        __atomic_store_n(&ring->reader_slot, (uint32_t)slot, __ATOMIC_SEQ_CST);
        if (__atomic_load_n(&ring->slot_gen[slot - 1u], __ATOMIC_SEQ_CST) != sgen ||
            field == __atomic_load_n(&ring->invalid_field, __ATOMIC_ACQUIRE)) {
            __atomic_store_n(&ring->reader_slot, 0u, __ATOMIC_SEQ_CST);
            g_stale_aborts++;
            continue;
        }

        /* Read 4096 bytes of Y and 2048 bytes of UV and assert zero concurrent overwrite. */
        const struct rk_nv12_pixels *px = &g_shared.frames[slot - 1u].pixels;
        for (unsigned i = 0; i < 4096u; i++) {
            assert(px->y[i] == gen_byte(sgen, i));
        }
        for (unsigned i = 0; i < 2048u; i++) {
            assert(px->uv[i] == gen_byte(sgen ^ 0x5au, i));
        }
        __atomic_store_n(&ring->reader_slot, 0u, __ATOMIC_SEQ_CST);
        __atomic_fetch_add(&g_verified_reads, 1u, __ATOMIC_RELAXED);
    }
    return 0;
}

int main(void)
{
    memset(&g_shared, 0, sizeof(g_shared));
    memset(g_reserved, 0, sizeof(g_reserved));
    g_done = 0;
    g_verified_reads = 0;
    g_stale_aborts = 0;

#ifdef _WIN32
    HANDLE th = CreateThread(NULL, 0, consumer_main, NULL, 0, NULL);
    assert(th != NULL);
#else
    pthread_t th;
    assert(pthread_create(&th, NULL, consumer_main, NULL) == 0);
#endif

    /* on a loaded machine the consumer may not run in the first 15000: go on until it has read one */
    for (uint32_t iter = 1u; iter <= 15000u ||
         (!__atomic_load_n(&g_verified_reads, __ATOMIC_RELAXED) && iter <= 20000000u); iter++) {
        unsigned slot = rk_canvas_reserve(&g_shared, g_reserved);
        if (!slot) {
            /* All slots busy: yield briefly and retry */
            iter--;
#ifdef _WIN32
            SwitchToThread();
#else
            sched_yield();
#endif
            continue;
        }
        uint32_t sgen = __atomic_load_n(&g_shared.beam.slot_gen[slot - 1u], __ATOMIC_RELAXED);
        struct rk_nv12_pixels *px = &g_shared.frames[slot - 1u].pixels;
        for (unsigned i = 0; i < 4096u; i++) px->y[i] = gen_byte(sgen, i);
        for (unsigned i = 0; i < 2048u; i++) px->uv[i] = gen_byte(sgen ^ 0x5au, i);

        struct rk_beam_stripe *st = rk_beam_reserve(&g_shared.beam);
        if (st) {
            st->field = iter;
            st->slot = (uint16_t)slot;
            st->slot_gen = sgen;
            st->row = 0u;
            st->end = 8u;
            st->height = 240u;
            st->vshift = 0;
            st->ready_us = iter;
            rk_beam_submit(&g_shared.beam);
        }
        /* Release immediately to maximize slot-reuse contention against the consumer! */
        rk_canvas_release_slot(g_reserved, slot);
    }

    __atomic_store_n(&g_done, 1, __ATOMIC_RELEASE);
#ifdef _WIN32
    WaitForSingleObject(th, INFINITE);
    CloseHandle(th);
#else
    pthread_join(th, NULL);
#endif

    assert(g_verified_reads > 0u);
    printf("concurrent_stress: OK (verified=%u, stale_aborts=%u)\n", g_verified_reads, g_stale_aborts);
    return 0;
}
'''
    flags = [] if os.name == "nt" else ["-lpthread"]
    out = _compile_and_run(tmp_path, "beam_stress_test", code, extra_flags=flags)
    assert "OK" in out


def test_fused_yuv_nv12_aarch64_neon_bit_exact(tmp_path: Path) -> None:
    """Compile rk_fx_yuv_nv12 with RK_NEON=1 for aarch64 and verify bit-exactness under qemu-aarch64."""
    src = tmp_path / "neon_nv12_test.c"
    exe = tmp_path / "neon_nv12_test_aarch64"
    src.write_text(r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#if !defined(__aarch64__) || !RK_NEON
#error "Expected AArch64 with RK_NEON=1"
#endif

#include "rk_cvbs_demod.c"

static uint32_t rng = 0x9e3779b9u;
static int32_t next_s32(int32_t lo, int32_t hi)
{
    rng = rng * 1664525u + 1013904223u;
    uint32_t span = (uint32_t)(hi - lo + 1);
    return lo + (int32_t)((rng >> 8) % span);
}

/* Pure scalar reference for rk_fx_yuv + rk_nv12_row (independent of RK_NEON). */
static void scalar_ref_yuv_nv12(const int16_t *ycol, const int32_t *ucol, const int32_t *vcol,
                                const struct rk_fx_mat *m, struct rk_nv12_out *o)
{
    uint8_t cb8[CVBS_OUT_W], cr8[CVBS_OUT_W];
    for (int x = 0; x < CVBS_OUT_W; x++) {
        int32_t yy = ycol[x], u = ucol ? ucol[x] : 0, v = vcol ? vcol[x] : 0;
        o->y[x] = (uint8_t)rk_fx_level(m->ky * yy + m->ku * u + m->kv * v, m, 16, 16, 235);
        cb8[x] = ucol ? (uint8_t)rk_fx_level(m->bu * u + m->bv * v, m, 128, 16, 240) : 128u;
        cr8[x] = ucol ? (uint8_t)rk_fx_level(m->ru * u + m->rv * v, m, 128, 16, 240) : 128u;
    }
    for (int k = 0; k < CVBS_OUT_W / 2; k++) {
        uint32_t cb = (cb8[2 * k] + cb8[2 * k + 1] + 1u) >> 1;
        uint32_t cr = (cr8[2 * k] + cr8[2 * k + 1] + 1u) >> 1;
        if (o->top) {
            o->uv[2 * k]     = (uint8_t)((o->hist[2 * k]     + cb + 1u) >> 1);
            o->uv[2 * k + 1] = (uint8_t)((o->hist[2 * k + 1] + cr + 1u) >> 1);
        } else {
            o->uv[2 * k]     = (uint8_t)cb;
            o->uv[2 * k + 1] = (uint8_t)cr;
            if (o->hist) {
                o->hist[2 * k]     = (uint8_t)cb;
                o->hist[2 * k + 1] = (uint8_t)cr;
            }
        }
    }
}

int main(void)
{
    struct rk_fx_mat m;
    rk_fx_matrix(1.15f, 1.05f, &m);

    int16_t ycol[CVBS_OUT_W];
    int32_t ucol[CVBS_OUT_W], vcol[CVBS_OUT_W];
    uint8_t ry[CVBS_OUT_W], ruv[CVBS_OUT_W], rhist[CVBS_OUT_W];
    uint8_t ny[CVBS_OUT_W], nuv[CVBS_OUT_W], nhist[CVBS_OUT_W];

    for (int trial = 0; trial < 40; trial++) {
        for (int x = 0; x < CVBS_OUT_W; x++) {
            ycol[x] = (int16_t)next_s32(-12000, 12000);
            ucol[x] = next_s32(-40000, 40000);
            vcol[x] = next_s32(-40000, 40000);
            rhist[x] = nhist[x] = (uint8_t)next_s32(16, 240);
        }
        int use_chroma = (trial & 1) != 0;
        int top = (trial & 2) != 0;
        int has_hist = (trial & 4) != 0 || top;

        struct rk_nv12_out o_ref  = { .y = ry, .uv = ruv, .hist = has_hist ? rhist : NULL, .top = top };
        struct rk_nv12_out o_neon = { .y = ny, .uv = nuv, .hist = has_hist ? nhist : NULL, .top = top };

        scalar_ref_yuv_nv12(ycol, use_chroma ? ucol : NULL, use_chroma ? vcol : NULL, &m, &o_ref);
        rk_fx_yuv_nv12(ycol, use_chroma ? ucol : NULL, use_chroma ? vcol : NULL, &m, &o_neon);

        assert(memcmp(ry, ny, sizeof(ry)) == 0);
        assert(memcmp(ruv, nuv, sizeof(ruv)) == 0);
        assert(memcmp(rhist, nhist, sizeof(rhist)) == 0);
    }
    printf("aarch64_neon_fused_yuv_nv12: OK\n");
    return 0;
}
''', encoding="utf-8")

    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-target", "aarch64-linux-musl", "-static",
        "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-UNDEBUG", "-DRK_NEON=1",
        f"-I{ROOT / 's2'}",
        f"-I{ROOT / 'device'}",
        f"-I{ROOT / 'third_party' / 'opendji' / 'sdr'}",
        str(src), "-lm", "-o", str(exe),
    ]
    subprocess.run(cmd, check=True)
    qemu = shutil.which("qemu-aarch64") or shutil.which("qemu-aarch64-static")
    if not qemu:
        pytest.skip("qemu-aarch64 not installed on host (aarch64 NEON binary compiled cleanly)")
    res = subprocess.run([qemu, str(exe)], check=True, capture_output=True, text=True)
    assert "OK" in res.stdout


def test_beam_bicubic_lookahead_matches_whole_field_bit_exact(tmp_path: Path) -> None:
    """Beam rendering with rk_scale_ready_bottom + v0_vertical_multi must match whole-field bit-exact."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "rk_canvas.h"
#include "video0_scale.h"

static void verify_mode(unsigned width, unsigned height, int vshift)
{
    struct v0_filter flt = {0};
    v0_filter_init(&flt, width);
    static uint8_t src_y[288 * 640];
    static uint8_t src_uv[144 * 640];
    for (unsigned y = 0; y < height; y++)
        for (unsigned x = 0; x < 640; x++)
            src_y[y * 640 + x] = (uint8_t)((y * 7u + x * 3u + 19u) & 0xffu);
    for (unsigned y = 0; y < height / 2u; y++)
        for (unsigned x = 0; x < 640; x++)
            src_uv[y * 640 + x] = (uint8_t)((y * 5u + x * 11u + 64u) & 0xffu);

    static uint8_t whole_y[1080 * 1920], beam_y[1080 * 1920];
    static uint8_t whole_uv[540 * 1920], beam_uv[540 * 1920];
    memset(whole_y, 0xaa, sizeof(whole_y));
    memset(beam_y, 0x55, sizeof(beam_y));
    memset(whole_uv, 0xaa, sizeof(whole_uv));
    memset(beam_uv, 0x55, sizeof(beam_uv));

    v0_pq_level = 0u;
    v0_vshift = vshift;

    /* Whole-field reference */
    v0_resample(&flt, src_y, height, 0u, height, 0u, 1080u, 0u, whole_y, 1920u, NULL, NULL, NULL);
    v0_resample(&flt, src_uv, height / 2u, 0u, height / 2u, 0u, 540u, 1u, whole_uv, 1920u, NULL, NULL, NULL);

    /* Streaming 8-row beam stripes using rk_scale_ready_bottom (no internal clamping!) */
    struct v0_row_cache rc[2];
    v0_row_cache_reset(&rc[0]);
    v0_row_cache_reset(&rc[1]);
    unsigned rendered_y = 0u, rendered_uv = 0u;
    for (unsigned end = 8u; end <= height; end += 8u) {
        unsigned ready_y = rk_scale_ready_bottom(end, height, 1080u, vshift);
        unsigned ready_uv = rk_scale_ready_bottom(end / 2u, height / 2u, 540u, 0);
        assert(ready_y >= rendered_y && ready_y <= 1080u);
        assert(ready_uv >= rendered_uv && ready_uv <= 540u);
        if (ready_y > rendered_y) {
            v0_resample_cached(&flt, src_y, height, 0u, end, end, rendered_y, ready_y, 0u,
                               beam_y, 1920u, NULL, NULL, NULL, &rc[0], 1u, src_y);
            rendered_y = ready_y;
        }
        if (ready_uv > rendered_uv) {
            v0_resample_cached(&flt, src_uv, height / 2u, 0u, end / 2u, end / 2u, rendered_uv, ready_uv, 1u,
                               beam_uv, 1920u, NULL, NULL, NULL, &rc[1], 1u, src_uv);
            rendered_uv = ready_uv;
        }
    }
    assert(rendered_y == 1080u);
    assert(rendered_uv == 540u);
    assert(memcmp(whole_y, beam_y, sizeof(whole_y)) == 0);
    assert(memcmp(whole_uv, beam_uv, sizeof(whole_uv)) == 0);
}

int main(void)
{
    verify_mode(1440u, 240u, 0);
    verify_mode(1440u, 240u, 1);
    verify_mode(1440u, 240u, -1);
    verify_mode(1920u, 288u, 0);
    verify_mode(1920u, 288u, 1);
    verify_mode(1920u, 288u, -1);
    printf("beam_bicubic_lookahead_exact: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "beam_lookahead_test", code)
    assert "OK" in out


def test_unified_usb_fm_ring_concurrent_80_slots(tmp_path):
    """Real 2-thread concurrent stress test of the 80-slot (32 USB + 48 FM) zero-copy pool:
    reader thread swaps USB URB slots into FM ring (with split-URB fallback, bad-packet return,
    and full-ring drops) while demod/decoder thread holds slots with delayed release + backlog_skip
    and checks payload integrity before and right before release."""
    code = r'''
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define CAP_URBS 32u
#define SB_N     48u
#define SB_POOL  (CAP_URBS + SB_N)
#define SLOT_W   32u
#define N_BLOCKS 20000u

static uint32_t g_pool[SB_POOL][SLOT_W];
static uint8_t  g_urb_slot[CAP_URBS];
static uint8_t  g_free_stack[SB_POOL];
static uint32_t g_free_n;
static uint8_t  g_sring_idx[SB_N];
static uint32_t g_sw, g_sr, g_reclaimed;
static volatile int g_done;
static uint64_t g_verified, g_zc, g_copy, g_drop;

static void reclaim(void)
{
    uint32_t sr = __atomic_load_n(&g_sr, __ATOMIC_ACQUIRE);
    while (g_reclaimed != sr) {
        g_free_stack[g_free_n++] = g_sring_idx[g_reclaimed % SB_N];
        g_reclaimed++;
    }
}

static void fill_slot(uint8_t idx, uint32_t seq)
{
    uint32_t *p = g_pool[idx];
    uint32_t tag = (seq << 8) ^ (uint32_t)idx ^ 0xA55A1234u;
    for (uint32_t i = 0; i < SLOT_W; i++) p[i] = tag + i * 0x9e3779b9u;
}

static void verify_slot(uint8_t idx)
{
    const uint32_t *p = g_pool[idx];
    uint32_t tag = p[0];
    assert(((tag ^ 0xA55A1234u) & 0xffu) == (uint32_t)idx);
    for (uint32_t i = 1; i < SLOT_W; i++) {
        assert(p[i] == tag + i * 0x9e3779b9u);
    }
}

static void *consumer_fn(void *arg)
{
    (void)arg;
    uint32_t rd = 0, held_rd[8], held_n = 0;
    uint32_t rng = 0xCAFEBABEu;
    for (;;) {
        uint32_t w = __atomic_load_n(&g_sw, __ATOMIC_ACQUIRE);
        if (rd == w) {
            if (g_done) break;
            continue;
        }
        rng = rng * 1664525u + 1013904223u;
        /* Simulate occasional backlog_skip */
        if (w - rd > 24u) rd = w - 8u;
        uint32_t cur = rd++;
        uint8_t idx = g_sring_idx[cur % SB_N];
        verify_slot(idx);
        /* Hold up to 6 slots to simulate async decoder workers before advancing g_sr */
        held_rd[held_n++] = cur;
        if (held_n >= 6u || (rng & 3u) == 0u) {
            uint32_t release_to = held_rd[0] + 1u;
            verify_slot(g_sring_idx[held_rd[0] % SB_N]);
            g_verified++;
            memmove(held_rd, held_rd + 1, (held_n - 1u) * sizeof(uint32_t));
            held_n--;
            __atomic_store_n(&g_sr, release_to, __ATOMIC_RELEASE);
        }
    }
    /* Drain held slots and advance g_sr to g_sw */
    for (uint32_t i = 0; i < held_n; i++) {
        verify_slot(g_sring_idx[held_rd[i] % SB_N]);
        g_verified++;
    }
    __atomic_store_n(&g_sr, __atomic_load_n(&g_sw, __ATOMIC_ACQUIRE), __ATOMIC_RELEASE);
    return NULL;
}

int main(void)
{
    for (uint32_t i = 0; i < CAP_URBS; i++) g_urb_slot[i] = (uint8_t)i;
    for (uint32_t i = CAP_URBS; i < SB_POOL; i++) g_free_stack[g_free_n++] = (uint8_t)i;

    pthread_t th;
    assert(pthread_create(&th, NULL, consumer_fn, NULL) == 0);

    uint32_t rng = 0x12345678u;
    for (uint32_t seq = 1; seq <= N_BLOCKS; seq++) {
        rng = rng * 1664525u + 1013904223u;
        reclaim();
        uint32_t w = g_sw;
        int save = (w - __atomic_load_n(&g_sr, __ATOMIC_ACQUIRE) < SB_N) && (g_free_n > 0u);
        uint32_t ui = (rng >> 8) % CAP_URBS;
        int full_urb = ((rng >> 16) & 7u) != 0u;
        int bad_pkt  = ((rng >> 20) & 31u) == 0u;

        if (full_urb) {
            if (save) {
                uint8_t slot_idx = g_urb_slot[ui];
                fill_slot(slot_idx, seq);
                g_urb_slot[ui] = g_free_stack[--g_free_n];
                if (bad_pkt) {
                    g_free_stack[g_free_n++] = slot_idx;
                } else {
                    g_sring_idx[w % SB_N] = slot_idx;
                    __atomic_store_n(&g_sw, w + 1u, __ATOMIC_RELEASE);
                    g_zc++;
                }
            } else {
                g_drop++;
                sched_yield();
            }
        } else if (save) {
            uint8_t slot_idx = g_free_stack[--g_free_n];
            fill_slot(slot_idx, seq);
            if (bad_pkt) {
                g_free_stack[g_free_n++] = slot_idx;
            } else {
                g_sring_idx[w % SB_N] = slot_idx;
                __atomic_store_n(&g_sw, w + 1u, __ATOMIC_RELEASE);
                g_copy++;
            }
        } else {
            g_drop++;
            sched_yield();
        }
    }

    __atomic_store_n(&g_done, 1, __ATOMIC_RELEASE);
    assert(pthread_join(th, NULL) == 0);
    reclaim();

    /* Verify exact 80-slot permutation with zero leaks */
    uint8_t seen[SB_POOL] = {0};
    assert(g_free_n == SB_N);
    for (uint32_t i = 0; i < CAP_URBS; i++) { assert(!seen[g_urb_slot[i]]); seen[g_urb_slot[i]] = 1; }
    for (uint32_t i = 0; i < g_free_n; i++) { assert(!seen[g_free_stack[i]]); seen[g_free_stack[i]] = 1; }
    assert(g_zc > 1000u && g_copy > 100u && g_verified > 1000u);
    printf("unified_usb_fm_ring_concurrent: OK (zc=%llu copy=%llu drop=%llu verified=%llu)\n",
           (unsigned long long)g_zc, (unsigned long long)g_copy,
           (unsigned long long)g_drop, (unsigned long long)g_verified);
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "unified_usb_fm_concurrent_test", code, extra_flags=["-lpthread"])
    assert "OK" in out


def test_fused_rot_yuv_nv12_and_pq_chroma_vertical_bit_exact(tmp_path):
    """Bit-exactness test for:
    1. rk_fx_rot_yuv_nv12() vs rk_fx_rotate() + rk_fx_yuv_nv12() (NTSC + PAL, even/odd rows).
    2. rk_pq_chroma_vertical() fused history store (clean <128 and noisy >=128).
    Compiles and runs on host (scalar) and cross-compiles for AArch64 NEON (runs under qemu-aarch64 on CI)."""
    code = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define RK_NO_LIBC 0
#include "rk_cvbs_demod.c"

static void ref_pq_chroma_vertical(int32_t *ucol, int32_t *vcol, int32_t *pu, int32_t *pv,
                                   int level, float inv)
{
    if (level < RK_PQ_ONE / 2) {
        const int limit = rk_fx_round(0.10f * 4096.0f / inv);
        for (int x = 0; x < CVBS_OUT_W; x++) {
            int du = pu[x] - ucol[x], dv = pv[x] - vcol[x];
            int similar = __builtin_abs(du) + __builtin_abs(dv) < limit;
            ucol[x] += similar ? (du + 2) >> 2 : 0;
            vcol[x] += similar ? (dv + 2) >> 2 : 0;
        }
    } else {
        const int32_t keep = (int32_t)level * 10650 / RK_PQ_ONE;
        for (int x = 0; x < CVBS_OUT_W; x++) {
            ucol[x] += ((pu[x] - ucol[x]) * keep + 8192) >> 14;
            vcol[x] += ((pv[x] - vcol[x]) * keep + 8192) >> 14;
        }
    }
    memcpy(pu, ucol, CVBS_OUT_W * sizeof(int32_t));
    memcpy(pv, vcol, CVBS_OUT_W * sizeof(int32_t));
}

int main(void)
{
    int16_t ycol[CVBS_OUT_W], cp[CVBS_OUT_W], cq[CVBS_OUT_W];
    int32_t ucol[CVBS_OUT_W], vcol[CVBS_OUT_W];
    uint8_t y_ref[CVBS_OUT_W], uv_ref[CVBS_OUT_W], hist_ref[CVBS_OUT_W];
    uint8_t y_new[CVBS_OUT_W], uv_new[CVBS_OUT_W], hist_new[CVBS_OUT_W];

    uint32_t rng = 0x51a7c0deu;
    for (int i = 0; i < CVBS_OUT_W; i++) {
        rng = rng * 1664525u + 1013904223u;
        ycol[i] = (int16_t)((int32_t)(rng >> 17) - 16384);
        rng = rng * 1664525u + 1013904223u;
        cp[i] = (int16_t)((int32_t)(rng >> 18) - 8192);
        rng = rng * 1664525u + 1013904223u;
        cq[i] = (int16_t)((int32_t)(rng >> 18) - 8192);
    }

    struct rk_fx_mat m;
    rk_fx_matrix(1.35f, 1.12f, &m);
    const int32_t bc2 = 8421, bs2 = -5123;

    for (int vneg = 0; vneg <= 1; vneg++) {
        memset(hist_ref, 0x5a, sizeof hist_ref);
        memset(hist_new, 0x5a, sizeof hist_new);
        for (int row = 0; row < 2; row++) {
            rk_fx_rotate(cp, cq, bc2, bs2, vneg, ucol, vcol);
            struct rk_nv12_out o_ref = { .y = y_ref, .uv = uv_ref, .hist = hist_ref, .top = row };
            struct rk_nv12_out o_new = { .y = y_new, .uv = uv_new, .hist = hist_new, .top = row };
            rk_fx_yuv_nv12(ycol, ucol, vcol, &m, &o_ref);
            rk_fx_rot_yuv_nv12(ycol, cp, cq, bc2, bs2, vneg, &m, &o_new);
            assert(memcmp(y_ref, y_new, sizeof y_ref) == 0);
            assert(memcmp(uv_ref, uv_new, sizeof uv_ref) == 0);
            assert(memcmp(hist_ref, hist_new, sizeof hist_ref) == 0);
        }
    }

    /* Test rk_pq_chroma_vertical() bit-exactness on both clean and noisy branches */
    int32_t u_ref[CVBS_OUT_W], v_ref[CVBS_OUT_W], pu_ref[CVBS_OUT_W], pv_ref[CVBS_OUT_W];
    int16_t p_new[CVBS_OUT_W], q_new[CVBS_OUT_W];
    int levels[2] = { 64, 200 };
    for (int li = 0; li < 4; li++) {
        const int vneg = li >> 1;
        for (int i = 0; i < CVBS_OUT_W; i++) {
            rng = rng * 1664525u + 1013904223u;
            pu_ref[i] = g_pq_vc.u[i] = (int32_t)(rng % 90000u) - 45000;
            rng = rng * 1664525u + 1013904223u;
            pv_ref[i] = g_pq_vc.v[i] = (int32_t)(rng % 90000u) - 45000;
            rng = rng * 1664525u + 1013904223u;
            p_new[i] = (int16_t)((int32_t)(rng % 25000u) - 12500);
            rng = rng * 1664525u + 1013904223u;
            q_new[i] = (int16_t)((int32_t)(rng % 25000u) - 12500);
        }
        rk_fx_rotate(p_new, q_new, bc2, bs2, vneg, u_ref, v_ref);
        g_pq_vc.row = 10; g_pq_vc.field = 5; g_pq_vc.valid = 1;
        struct rk_line_rec r;
        memset(&r, 0, sizeof r);
        r.v.row = 11; r.v.frames_completed = 5; r.valid = 1;
        ref_pq_chroma_vertical(u_ref, v_ref, pu_ref, pv_ref, levels[li & 1], 1.25f);
        (void)rk_pq_chroma_vertical(p_new, q_new, bc2, bs2, vneg, &r, levels[li & 1], 1.25f, 0);
        /* the kept row is the output */
        assert(memcmp(pu_ref, g_pq_vc.u, sizeof pu_ref) == 0);
        assert(memcmp(pv_ref, g_pq_vc.v, sizeof pv_ref) == 0);
    }

    /* rk_front_chroma() over a batch == rk_pq_chroma() a line at a time */
    {
        static struct rk_front fr[RK_DECODE_BATCH], ref[RK_DECODE_BATCH];
        static struct rk_front_scratch scratch;
        for (int trial = 0; trial < 64; trial++) {
            struct rk_front *list[RK_DECODE_BATCH];
            const unsigned lines = 1u + (unsigned)trial % RK_DECODE_BATCH;
            for (unsigned l = 0; l < lines; l++) {
                for (int i = 0; i < CVBS_OUT_W; i++) {
                    rng = rng * 1664525u + 1013904223u;
                    const int extreme = trial & 4;
                    fr[l].cp[i] = extreme ? (rng >> 31 ? 32767 : -32768) : (int16_t)(rng >> 16);
                    fr[l].cq[i] = extreme ? (rng >> 30 & 1 ? 32767 : -32768) : (int16_t)(rng >> 8);
                }
                fr[l].level = (trial >> 3) + (int)l & 1 ? 200 : 40;
                fr[l].lpf = !(trial & 32 && l == 1);
                ref[l] = fr[l];
                if (fr[l].lpf) rk_pq_chroma(ref[l].cp, ref[l].cq, ref[l].level);
                list[l] = &fr[l];
            }
            rk_front_chroma(list, lines, &scratch);
            for (unsigned l = 0; l < lines; l++) {
                assert(!fr[l].lpf);
                assert(memcmp(fr[l].cp, ref[l].cp, sizeof ref[l].cp) == 0);
                assert(memcmp(fr[l].cq, ref[l].cq, sizeof ref[l].cq) == 0);
            }
        }
    }

    /* Test rk_pq_luma_detail() bounded prefix/suffix vs full copied stc/sts table on short lines */
    {
        int16_t cc[CVBS_OUT_W], cs[CVBS_OUT_W], ccol_t[CVBS_OUT_W];
        int16_t y_ref_d[CVBS_OUT_W], y_new_d[CVBS_OUT_W];
        int32_t u_d[CVBS_OUT_W], v_d[CVBS_OUT_W];
        for (int i = 0; i < CVBS_OUT_W; i++) {
            rng = rng * 1664525u + 1013904223u; cc[i] = (int16_t)((int32_t)(rng >> 18) - 8192);
            rng = rng * 1664525u + 1013904223u; cs[i] = (int16_t)((int32_t)(rng >> 18) - 8192);
            rng = rng * 1664525u + 1013904223u; ccol_t[i] = (int16_t)((int32_t)(rng >> 18) - 8192);
            rng = rng * 1664525u + 1013904223u; u_d[i] = (int32_t)(rng % 40000u) - 20000;
            rng = rng * 1664525u + 1013904223u; v_d[i] = (int32_t)(rng % 40000u) - 20000;
        }
        const int short_xs[] = { 0, 1, 7, 8, 9, 319, 320, 639, 640 };
        for (size_t si = 0; si < sizeof(short_xs) / sizeof(short_xs[0]); si++) {
            int sx = short_xs[si];
            int16_t sc = 4321, ss = -2345;
            int16_t stc[CVBS_OUT_W], sts[CVBS_OUT_W];
            for (int x = 0; x < CVBS_OUT_W; x++) {
                stc[x] = x < sx ? cc[x] : sc;
                sts[x] = x < sx ? cs[x] : ss;
                y_ref_d[x] = y_new_d[x] = ycol[x];
            }
            rk_pq_luma_detail(y_ref_d, ccol_t, stc, sts, CVBS_OUT_W, 0, 0, (int16_t)bc2, (int16_t)bs2, u_d, v_d, 1, 32);
            rk_pq_luma_detail(y_new_d, ccol_t, cc, cs, sx, sc, ss, (int16_t)bc2, (int16_t)bs2, u_d, v_d, 1, 32);
            assert(memcmp(y_ref_d, y_new_d, sizeof y_ref_d) == 0);
        }
    }

    /* Test fused streaming rk_fs_group_means() + rk_fs_run() equivalence vs full-block Q12 reference
     * across randomized chunk boundaries, inverted FM, extreme bytes (-128..+127) and declick carry. */
    {
        enum { TOTAL_N = 4099 };
        static uint8_t raw[TOTAL_N];
        static int16_t ref_q[TOTAL_N];
        static int16_t ref_means[TOTAL_N / 4];
        for (int i = 0; i < TOTAL_N; i++) {
            rng = rng * 1664525u + 1013904223u;
            uint8_t b = (uint8_t)(rng >> 24);
            if ((i % 97) == 0) b = 0x80u;        /* -128 extreme */
            else if ((i % 97) == 1) b = 0x7fu;   /* +127 extreme */
            else if ((i % 97) == 2) b = 0x81u;   /* -127 extreme */
            else if ((i % 97) == 3) b = 0x00u;
            raw[i] = b;
        }
        fm_cvbs_demod_t dm;
        memset(&dm, 0, sizeof dm);
        dm.sample_rate_hz = 15360000u;
        dm.detected_std = CVBS_STD_PAL;
        dm.nom_line_samples = 15360000.0f / 15625.0f;
        dm.sync_lpf_alpha = 0.05f;
        g_st.click_rad = 1.6f;

        for (int inv_fm = 0; inv_fm <= 1; inv_fm++) {
            for (int declk = 0; declk <= 1; declk++) {
                dm.invert_fm = inv_fm;
                g_st.declick = declk;
                const int32_t sgn = inv_fm ? -25939 : 25939;
                rk_fx_tables_sync(&dm, dm.sample_rate_hz, 1);

                /* Reference: full-block Q12 conversion + declick + 4-sample group means */
                int32_t ref_last = 0;
                for (int i = 0; i < TOTAL_N; i++) {
                    int16_t q = (int16_t)(((int8_t)raw[i] * sgn + 128) >> 8);
                    if (declk && TX.first_click <= 255 && TX.clk[raw[i]]) q = (int16_t)ref_last;
                    else ref_last = q;
                    ref_q[i] = q;
                }
                const uint32_t total_g = TOTAL_N / 4u;
                for (uint32_t g = 0; g < total_g; g++) {
                    ref_means[g] = (int16_t)((ref_q[4*g] + ref_q[4*g+1] + ref_q[4*g+2] + ref_q[4*g+3] + 2) >> 2);
                }

                /* Direct rk_fs_group_means() equivalence on aligned prefix */
                static int16_t got_means[TOTAL_N / 4];
                int32_t got_last = 0;
                rk_fs_group_means(raw, got_means, total_g, sgn, declk, &got_last);
                assert(memcmp(ref_means, got_means, total_g * sizeof(int16_t)) == 0);
                assert(got_last == (int32_t)ref_q[total_g * 4u - 1u]);

                /* Streaming rk_fs_run() across randomized chunk sizes (1,2,3,5,7,13,15,16,17,63,64,255,256,257...) */
                rk_fs_reset();
                g_fs.a4 = 0; g_fs.sl = 0; g_fs.prev_sl = 0; g_fs.slev = 0; g_fs.wlev = 0; g_fs.init = 0;
                g_st.vp_samp = 0; g_st.render = 0;
                dm.line_pos = 0.0f; dm.cur_line = 0; dm.hsync_locked = 0; dm.in_sync = 0;
                const uint32_t splits[] = { 1, 2, 3, 5, 7, 13, 15, 16, 17, 63, 64, 65, 255, 256, 257, 513 };
                uint32_t pos = 0, si = 0;
                while (pos < TOTAL_N) {
                    uint32_t chunk = splits[si++ % (sizeof(splits) / sizeof(splits[0]))];
                    if (chunk > TOTAL_N - pos) chunk = TOTAL_N - pos;
                    rk_fs_run(&dm, raw + pos, chunk);
                    pos += chunk;
                }
                assert(g_fs.groups == total_g);
                assert(g_fs.last == ref_last);
                assert(g_fs.ntail == (TOTAL_N & 3u));
                for (uint32_t t = 0; t < g_fs.ntail; t++)
                    assert(g_fs.tail[t] == ref_q[total_g * 4u + t]);
                for (uint32_t g = 0; g < total_g; g++)
                    assert(g_fs.ring[g & (RK_FS_RING - 1u)] == ref_means[g]);
            }
        }
    }
    printf("fused_rot_yuv_nv12_and_pq_chroma_vertical: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "rot_yuv_pq_test", code, extra_flags=["-DRK_NEON=0", f"-I{ROOT / 'device'}"])
    assert "OK" in out
    # Also cross-compile the AArch64 NEON path (and execute under qemu-aarch64 when installed, e.g. on Linux CI)
    src = tmp_path / "rot_yuv_pq_test.c"
    arm_exe = tmp_path / "rot_yuv_pq_arm64"
    res = subprocess.run(
        [sys.executable, "-m", "ziglang", "cc", "-target", "aarch64-linux-musl", "-O2", "-Wall", "-Wextra",
         "-Werror", "-Wno-unused-function", "-UNDEBUG", "-DRK_NEON=1",
         f"-I{ROOT / 'device'}", f"-I{ROOT / 's2'}",
         f"-I{ROOT / 'third_party' / 'opendji' / 'sdr'}",
         f"-I{ROOT / 'tinkerglass' / 'twotoz_analog'}",
         str(src), "-o", str(arm_exe)],
        capture_output=True, text=True,
    )
    assert res.returncode == 0, f"AArch64 NEON compile failed:\n{res.stderr}"
    if shutil.which("qemu-aarch64"):
        qres = subprocess.run(["qemu-aarch64", str(arm_exe)], capture_output=True, text=True)
        assert qres.returncode == 0 and "OK" in qres.stdout, f"qemu-aarch64 failed:\n{qres.stdout}\n{qres.stderr}"


def test_ultra_low_latency_beam_and_tiny_usb_blocks(tmp_path):
    """Verify 4/8/16 KiB USB block negotiation, backwards-compat fallback, 8-line beam stripes,
    and tighter beam-pacer initial/drift bounds."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#include "rk_demod_mode.h"
#include "rk_beam.h"

int main(void)
{
    /* 1. 4 KiB / 8 KiB / 16 KiB / 32 KiB USB block negotiation & backwards compatibility */
    uint32_t caps_full = RK_FM_CAP_SHORT_BLOCK | RK_FM_CAP_TINY_BLOCK;
    uint32_t caps_old  = RK_FM_CAP_SHORT_BLOCK;
    uint32_t caps_g3 = caps_full | RK_FM_CAP_4K_BLOCK;
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_g3, 3)) == 4096u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_g3, 2)) == 8192u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_full, 3)) == 8192u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_old, 3)) == 16384u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(0u, 3)) == 32768u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_full, 2)) == 8192u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_full, 1)) == 16384u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_full, 0)) == 32768u);
    /* Old hook without RK_FM_CAP_TINY_BLOCK falls back cleanly to 16 KiB */
    assert(rk_fm_block_bytes(rk_fm_block_mode(caps_old, 2)) == 16384u);
    assert(rk_fm_block_bytes(rk_fm_block_mode(0u, 2)) == 32768u);

    /* 2. 8-row beam stripes (512 us PAL) & 0.1.07.1 headroom bounds */
    assert(RK_BEAM_ROWS == 8u);
    assert(RK_BEAM_SLOTS == 32u);
    assert(RK_BEAM_MIN_LEAD_US == 1600u);
    assert(RK_BEAM_ACTIVE_LEAD_US == 600u);
    assert(RK_BEAM_POST_FLUSH_LEAD_US == 250u);
    assert(RK_BEAM_AIM_MIN_US == 1200);
    assert(RK_BEAM_AIM_LEAD_US == 1600);
    assert(RK_BEAM_AIM_MAX_US == 3200);
    assert(RK_BEAM_INIT_OK_MIN_US == 1000);
    assert(RK_BEAM_INIT_OK_MAX_US == 4500);
    assert(RK_BEAM_HEALTHY_MIN_US == 250);
    assert(RK_BEAM_HEALTHY_MAX_US == 6500);

    /* 3. Pacer rejects too-tight 500 us or loose 5000 us initial lock and syncs toward 1600 us */
    struct rk_beam_pacer p;
    rk_beam_pacer_init(&p);
    struct rk_beam_clock clk = { .edge_us = 1000000u, .period_us = 16683u, .total_rows = 1144u, .blank_rows = 16u };
    uint64_t row0_t = rk_beam_row_time(&clk, clk.edge_us, 0u);
    int decided = 0;
    for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&p);
        rk_beam_pacer_observe_row(&p, &clk, 0u, row0_t - 500u);
        if (rk_beam_pacer_finish_field(&p, clk.period_us)) decided = 1;
    }
    assert(decided == 1);
    assert(p.phase_aligned == 0u);
    assert(p.need_phase_sync == 1u);

    /* Healthy 2400 us initial phase locks immediately without phase sync */
    rk_beam_pacer_init(&p);
    decided = 0;
    for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&p);
        rk_beam_pacer_observe_row(&p, &clk, 0u, row0_t - 2400u);
        if (rk_beam_pacer_finish_field(&p, clk.period_us)) decided = 1;
    }
    assert(decided == 1);
    assert(p.phase_aligned == 1u);
    assert(p.need_phase_sync == 0u);

    /* 4. Adaptive elastic aim: widens on late jitter, slowly tightens over clean runs */
    int32_t base_aim = p.aim_lead_us;
    for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&p);
        rk_beam_pacer_observe_row(&p, &clk, 0u, row0_t - 2400u);
        if (f == 0u) rk_beam_pacer_note_late_field(&p, 200);
        rk_beam_pacer_finish_field(&p, clk.period_us);
    }
    assert(p.aim_lead_us == base_aim + RK_BEAM_ADAPT_UP_STEP);
    assert(p.phase_aligned == 1u && p.need_phase_sync == 0u); /* widened without blinking panel */
    for (unsigned w = 0; w < RK_BEAM_ADAPT_DOWN_WINDOWS; w++) {
        for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
            rk_beam_pacer_begin_field(&p);
            rk_beam_pacer_observe_row(&p, &clk, 0u, row0_t - 2400u);
            rk_beam_pacer_finish_field(&p, clk.period_us);
        }
    }
    assert(p.aim_lead_us == base_aim + RK_BEAM_ADAPT_UP_STEP - RK_BEAM_ADAPT_DOWN_STEP);

    /* 5. Hardware PLL genlock: asymmetric VSync tracking, +/-20ppm (h,v) search, and 1ppm slew */
    uint32_t ph = 0, pv = 0;
    assert(rk_beam_choose_timing_mode(240u, 16683333u, 0, 0u, 1, &ph, &pv) == 1);
    assert(pv >= RK_BEAM_V_MIN && pv <= RK_BEAM_V_MAX);
    uint64_t tracked = rk_beam_clock_track(1000000u, 16683u, 1016683u + 200u);
    assert(tracked > 1016683u && tracked < 1016683u + 20u); /* late jitter weighted only 3% */
    tracked = rk_beam_clock_track(1000000u, 16683u, 1016683u - 100u);
    assert(tracked < 1016683u && tracked > 1016683u - 40u); /* early wakes pull 30% */

    struct rk_beam_pacer pllp;
    rk_beam_pacer_init(&pllp);
    rk_beam_pacer_set_pll(&pllp, 1);
    rk_beam_pacer_set_pll_fit(&pllp, ph, pv, 16683333u, 0);
    /* Initial lock at 2900 us > 1600 us aim must speed panel PLL up smoothly without re-sync */
    for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&pllp);
        rk_beam_pacer_observe_row(&pllp, &clk, 0u, row0_t - 2900u);
        rk_beam_pacer_finish_field(&pllp, clk.period_us);
    }
    assert(pllp.phase_aligned == 1u && pllp.need_phase_sync == 0u);
    for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&pllp);
        rk_beam_pacer_observe_row(&pllp, &clk, 0u, row0_t - 2900u);
        rk_beam_pacer_finish_field(&pllp, clk.period_us);
    }
    assert(pllp.pll_trim_ppm > pllp.pll_fit_ppm);

    printf("ultra_low_latency_beam_and_tiny_usb: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "ull_beam_usb_test", code)
    assert "OK" in out


def test_beam_preflight_exact_geometry_and_monotonic_publish(tmp_path):
    """Verify exact Y/UV panel write spans (PAL/NTSC, vshift -3..3, 8/4/2-row stripes)
    and monotonic source publication under concurrent delayed-main vs direct-field stress."""
    code = r'''
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include "rk_canvas.h"
#include "rk_beam.h"

static void check_geometry(unsigned height, unsigned step, int vshift)
{
    unsigned from_y = 0u, from_uv = 0u;
    int saw_uv_lag = 0;
    for (unsigned row = 0u; row < height; row += step) {
        unsigned end = row + step;
        if (end > height) end = height;
        unsigned ready_y = rk_scale_ready_bottom(end, height, RK_BEAM_PANEL_ROWS, vshift);
        unsigned ready_uv = rk_scale_ready_bottom(end / 2u, height / 2u, RK_BEAM_PANEL_ROWS / 2u, 0);
        unsigned wtop = 0u, wbot = 0u;
        int has_write = rk_beam_write_span(from_y, ready_y, from_uv, ready_uv, &wtop, &wbot);
        unsigned nom_top = rk_scale_row_start(row, height, RK_BEAM_PANEL_ROWS);
        if (ready_y <= from_y && ready_uv <= from_uv) {
            assert(!has_write);
        } else {
            assert(has_write && wtop < wbot && wbot <= RK_BEAM_PANEL_ROWS);
            if (ready_y > from_y) assert(wtop <= from_y && wbot >= ready_y);
            if (ready_uv > from_uv) assert(wtop <= 2u * from_uv && wbot >= 2u * ready_uv);
            if (row > 0u && ready_uv > from_uv && 2u * from_uv < nom_top) saw_uv_lag = 1;
        }
        if (ready_y > from_y) from_y = ready_y;
        if (ready_uv > from_uv) from_uv = ready_uv;
    }
    assert(from_y == RK_BEAM_PANEL_ROWS);
    assert(from_uv == RK_BEAM_PANEL_ROWS / 2u);
    assert(saw_uv_lag == 1);
}

/* Verify empty write span helper directly */
static void check_empty_span(void)
{
    unsigned t = 99u, b = 99u;
    assert(!rk_beam_write_span(10u, 10u, 5u, 5u, &t, &b));
    assert(t == 0u && b == 0u);
    /* Chroma-only stripe uses 2*from_uv..2*ready_uv */
    assert(rk_beam_write_span(100u, 100u, 40u, 46u, &t, &b));
    assert(t == 80u && b == 92u);
}

static struct rk_canvas_shared g_shared;
static struct rk_canvas_pub_state g_pub;
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static uint32_t g_epoch = 1u;
static volatile int g_stop = 0;

static int try_pub(uint32_t slot, uint32_t epoch, uint32_t seq, int exp_valid, uint32_t exp_seq)
{
    int ok = 0;
    pthread_mutex_lock(&g_mu);
    if (rk_canvas_can_publish(&g_pub, epoch, seq, exp_valid, exp_seq)) {
        g_shared.frames[slot - 1u].hdr.reserved[RK_CANVAS_FIELD_SEQ] = seq;
        g_shared.frames[slot - 1u].hdr.reserved[RK_CANVAS_FIELD_META] = epoch;
        rk_canvas_pub_commit(&g_pub, epoch, seq);
        rk_canvas_publish(&g_shared, slot);
        ok = 1;
    }
    pthread_mutex_unlock(&g_mu);
    return ok;
}

static void *main_blank_racer(void *arg)
{
    (void)arg;
    for (int i = 0; i < 4000; i++) {
        uint32_t e, s;
        pthread_mutex_lock(&g_mu);
        e = g_pub.epoch;
        s = g_pub.have_live ? g_pub.seq : 0u;
        pthread_mutex_unlock(&g_mu);
        /* Deliberately race an obsolete NO VIDEO placeholder against live field_done */
        (void)try_pub(1u, e, 0u, 1, s);
        /* Also test stale older seq rejection within the same epoch */
        if (s > 1u) {
            pthread_mutex_lock(&g_mu);
            if (g_pub.epoch == e && g_pub.have_live && g_pub.seq >= s) {
                assert(!rk_canvas_can_publish(&g_pub, e, s - 1u, 0, 0u));
            }
            pthread_mutex_unlock(&g_mu);
        }
    }
    __atomic_store_n(&g_stop, 1, __ATOMIC_RELEASE);
    return NULL;
}

int main(void)
{
    check_empty_span();
    const unsigned heights[2] = { 240u, 288u };
    const unsigned steps[3] = { 8u, 4u, 2u };
    for (int hi = 0; hi < 2; hi++) {
        for (int si = 0; si < 3; si++) {
            for (int vs = -3; vs <= 3; vs++) {
                check_geometry(heights[hi], steps[si], vs);
            }
        }
    }

    /* Monotonic publish stress */
    g_pub.epoch = 1u;
    pthread_t th;
    assert(pthread_create(&th, NULL, main_blank_racer, NULL) == 0);
    uint32_t seq = 1u, iter = 0u;
    while (!__atomic_load_n(&g_stop, __ATOMIC_ACQUIRE) || iter < 500u) {
        uint32_t e = __atomic_load_n(&g_epoch, __ATOMIC_SEQ_CST);
        uint32_t slot = 2u + (seq % 3u);
        assert(try_pub(slot, e, seq, 0, 0u));
        /* Older epoch must never overwrite current live field */
        if (e > 1u) assert(!try_pub(2u, e - 1u, seq + 100u, 0, 0u));
        uint32_t f = __atomic_load_n(&g_shared.front, __ATOMIC_SEQ_CST);
        assert(f >= 1u && f <= RK_CANVAS_SLOTS);
        if (f != 1u) {
            uint32_t pseq = g_shared.frames[f - 1u].hdr.reserved[RK_CANVAS_FIELD_SEQ];
            assert(pseq >= 1u && pseq <= seq);
        }
        seq++;
        iter++;
        if ((seq % 250u) == 0u) {
            __atomic_add_fetch(&g_epoch, 1u, __ATOMIC_SEQ_CST);
            seq = 1u;
        }
    }
    pthread_join(th, NULL);

    printf("beam_preflight_and_monotonic_publish: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "beam_geom_pub_test", code, extra_flags=["-lpthread"])
    assert "OK" in out


def test_fastlock_and_canvas_freshness_policy(tmp_path):
    """Verify FastLock 8-pair cadence + 12-field startup window (switching to 30 fields
    once aligned) and live-video vs hold freshness separation."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#include "rk_canvas.h"
#include "rk_beam.h"

int main(void)
{
    /* 1. FastLock cadence publishes after 8 pairs (~0.13-0.16 s) */
    struct rk_beam_rate rt;
    rk_beam_rate_reset(&rt);
    const uint32_t fs = 15360000u;
    const double line_ntsc = (double)fs / 15734.2657;
    double origin = 2000.0;
    uint32_t field_ns = 0u, warm = 0u;
    int first_pub = -1;
    for (int f = 0; f < 16; f++) {
        if (rk_beam_rate_add_field(&rt, origin, 0, fs, &field_ns, &warm) && first_pub < 0)
            first_pub = f;
        origin += ((f & 1) ? 263.0 : 262.0) * line_ntsc;
    }
    assert(first_pub >= 8 && first_pub <= 10);
    assert(field_ns >= 16682000u && field_ns <= 16685000u);

    /* 2. FastLock 12-field initial window decides at field 12 (rejecting 2 outliers),
     *    then transitions to full 30-field window once phase_aligned == 1. */
    struct rk_beam_pacer p;
    rk_beam_pacer_init(&p);
    rk_beam_pacer_set_init_window(&p, RK_BEAM_INIT_WINDOW_FIELDS);
    struct rk_beam_clock clk = { .edge_us = 1000000u, .period_us = 16683u, .total_rows = 1144u, .blank_rows = 16u };
    uint64_t row0_t = rk_beam_row_time(&clk, clk.edge_us, 0u);
    int decided_at = -1;
    for (unsigned f = 0; f < RK_BEAM_INIT_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&p);
        /* Inject 2 jitter spikes on fields 3 and 7; 3rd-worst selection must ignore both */
        uint64_t t = (f == 3u || f == 7u) ? (row0_t - 4500u) : (row0_t - 2400u);
        rk_beam_pacer_observe_row(&p, &clk, 0u, t);
        if (rk_beam_pacer_finish_field(&p, clk.period_us)) decided_at = (int)(f + 1u);
    }
    assert(decided_at == (int)RK_BEAM_INIT_WINDOW_FIELDS);
    assert(p.phase_aligned == 1u && !p.need_phase_sync);

    /* Now aligned: must require full RK_BEAM_WINDOW_FIELDS (30) */
    for (unsigned f = 0; f < RK_BEAM_WINDOW_FIELDS; f++) {
        rk_beam_pacer_begin_field(&p);
        rk_beam_pacer_observe_row(&p, &clk, 0u, row0_t - 1100u);
        int d = rk_beam_pacer_finish_field(&p, clk.period_us);
        assert(d == (f + 1u == RK_BEAM_WINDOW_FIELDS));
    }

    /* 3. Live-video vs hold freshness separation */
    struct rk_canvas_header live_hdr = { .mode = 1u, .published_ms = 1000u };
    live_hdr.reserved[RK_CANVAS_FIELD_META] = RK_CANVAS_FIELD_TAG;
    live_hdr.reserved[RK_CANVAS_FIELD_SEQ] = 42u;
    assert(rk_canvas_hdr_fresh(&live_hdr, 1100u, 150u, 1500u) == 1);
    assert(rk_canvas_hdr_fresh(&live_hdr, 1200u, 150u, 1500u) == 0);

    struct rk_canvas_header hold_hdr = { .mode = 1u, .published_ms = 1000u };
    hold_hdr.reserved[RK_CANVAS_FIELD_META] = RK_CANVAS_FIELD_TAG;
    hold_hdr.reserved[RK_CANVAS_FIELD_SEQ] = 0u; /* NO VIDEO placeholder */
    assert(rk_canvas_hdr_fresh(&hold_hdr, 1800u, 150u, 1500u) == 1);
    assert(rk_canvas_hdr_fresh(&hold_hdr, 2600u, 150u, 1500u) == 0);

    /* 4. Static is a field like any other: number and height, only not a camera's sync */
    struct rk_canvas_header field = { .mode = 1u, .h = 240u, .published_ms = 1000u };
    rk_canvas_mark_field(&field, 7u, 0);
    assert(rk_canvas_field_seq(&field) == 7u && rk_canvas_field_height(&field) == 240u && !rk_canvas_synced(&field));
    assert(!rk_canvas_hdr_fresh(&field, 1200u, 150u, 1500u));
    rk_canvas_mark_field(&field, 8u, 1);
    assert(rk_canvas_field_seq(&field) == 8u && rk_canvas_synced(&field));
    rk_canvas_mark_field(&field, 0u, 1);   /* a preview or a blank canvas */
    assert(!rk_canvas_field_seq(&field) && !rk_canvas_field_height(&field) && !rk_canvas_synced(&field));

    printf("fastlock_and_canvas_freshness: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "fastlock_freshness_test", code)
    assert "OK" in out


BANDS_C = r'''#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "video0_scale.h"
/* PhaseLock's band renders, with the horizontal cache, shared rows and standing side bars, leave the
 * same panel as a plain whole-row render of every band: any band order, layers coming and going. */
static uint8_t src[2][288 * 640], got[2][1080 * 1920], want[2][1080 * 1920], bars[2][1080], layer[1080];
static int act(void *c, unsigned y, unsigned uv) { (void)c; return layer[y << uv]; }
static void blend(void *c, unsigned y, unsigned uv, uint8_t *r)
{ (void)c; for (unsigned x = 0; x < 1920; x += 3) r[x] = (uint8_t)(r[x] / 2 + y + uv); }
static unsigned rnd(void) { static unsigned s = 7; s = s * 1664525u + 1013904223u; return s >> 8; }
static unsigned start(unsigned r, unsigned h, unsigned p) { return (r * p + h - 1) / h; }
int main(void)
{
    static struct v0_bilinear_map map;
    static struct v0_bilinear_rows cache[2];
    unsigned gen = 0;
    for (unsigned cfg = 0; cfg < 6; ++cfg) {
        const unsigned W = cfg & 1 ? 1920 : 1440, H = cfg & 2 ? 288 : 240;
        v0_bilinear_map_init(&map, W);
        assert(map.neon_valid);
        memset(got, 99, sizeof got); memset(want, 99, sizeof want);
        for (unsigned p = 0; p < 2; ++p) { v0_bilinear_rows_reset(&cache[p]); memset(bars[p], 0, 1080); cache[p].bars = bars[p]; }
        for (unsigned field = 0; field < 4; ++field) {
            ++gen;
            v0_vshift = (int)(rnd() % 7u) - 3;
            for (unsigned p = 0; p < 2; ++p)
                for (unsigned i = 0; i < sizeof src[p]; ++i) src[p][i] = field == 1 ? (rnd() & 1 ? 255 : 0) : (uint8_t)rnd();
            if (field) for (unsigned y = 0; y < 1080; y += 40) memset(layer + y, rnd() % 4u == 0, 40);
            else memset(layer, 0, sizeof layer);
            for (unsigned n = 0; n < H; ++n) {
                unsigned r = field & 1 ? n * 2 % H : rnd() % (H / 2) * 2, first = rnd() & 1 ? r : 0;
                for (unsigned uv = 0; uv < 2; ++uv) {
                    unsigned h = H >> uv, t = start(r >> uv, h, 1080 >> uv), b = start((r + 2) >> uv, h, 1080 >> uv);
                    if (first) v0_bilinear_rows_reset(&cache[uv]), cache[uv].bars = bars[uv];
                    v0_resample_bilinear_with_cache(W, src[uv], h, first >> uv, (r + 2) >> uv, t, b, uv, got[uv], 1920, 0, act, blend, &map, &cache[uv], gen);
                    for (unsigned y = t; y < b; ++y)      /* one row at a time: nothing shared */
                        v0_resample_bilinear(W, src[uv], h, (r + 2) >> uv, y, y + 1, uv, want[uv], 1920, 0, act, blend);
                    if (first) for (unsigned y = t; y < b; ++y)
                        v0_resample_bilinear_cached(W, src[uv], h, first >> uv, (r + 2) >> uv, y, y + 1, uv, want[uv], 1920, 0, act, blend, 0);
                }
            }
            assert(!memcmp(got, want, sizeof got));
        }
    }
    puts("bars ok");
    return 0;
}
'''


def test_bilinear_bands_shared_rows_and_side_bars_match_plain_rows(tmp_path):
    assert "bars ok" in _compile_and_run(tmp_path, "bars", BANDS_C)


def test_bilinear_bands_on_arm(tmp_path):
    qemu = shutil.which("qemu-aarch64")
    if not qemu:
        pytest.skip("needs qemu-aarch64")
    src, exe = tmp_path / "bars.c", tmp_path / "bars_arm"
    src.write_text(BANDS_C, encoding="utf-8")
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", "aarch64-linux-musl", "-static", "-O2",
                    "-UNDEBUG", "-Wno-unused-function", f"-I{ROOT / 'tinkerglass' / 'twotoz_analog'}",
                    str(src), "-o", str(exe)], check=True)
    res = subprocess.run([qemu, str(exe)], check=True, capture_output=True, text=True)
    assert "bars ok" in res.stdout
