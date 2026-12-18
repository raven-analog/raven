"""Regression tests for Issue #77: Low-overhead 20 MHz QuadFusion with 10 MHz Rescue mode."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
S2_DIR = ROOT / "s2"
MOD_DIR = ROOT / "tinkerglass" / "twotoz_analog"
QUAD_DIR = S2_DIR / "demods" / "fm_quad"


def test_bw20_rescue_controller_hysteresis_and_dwell(tmp_path):
    src = tmp_path / "test_bw.c"
    exe = tmp_path / ("test_bw.exe" if sys.platform == "win32" else "test_bw")
    src.write_text(
        r"""
#include <assert.h>
#include <stdint.h>
#include "rk_bw_ctrl.h"
#include "rk_demod_mode.h"

int main(void) {
    assert(RK_FM_CAP_BW20 == 2048u);

    /* 1. Default starts at 10 MHz Rescue even when 20 MHz is supported. */
    struct rk_bw_ctrl c;
    rk_bw_ctrl_init(&c, RK_BW_MODE_10M, 1, 1000u);
    assert(rk_bw_ctrl_target(&c) == RK_BW_CODE_10M);
    assert(rk_bw_ctrl_tick(&c, 2000u, 1, -50, 0u, 0u, 0u) == RK_BW_CODE_10M);

    /* 2. Unqualified profile (bw20_cap == 0) NEVER enables 20 MHz. */
    assert(rk_bw_ctrl_set_mode(&c, RK_BW_MODE_20M, 0, 3000u) == RK_BW_CODE_10M);
    assert(rk_bw_ctrl_tick(&c, 4000u, 1, -45, 0u, 0u, 0u) == RK_BW_CODE_10M);
    assert(rk_bw_ctrl_set_mode(&c, RK_BW_MODE_AUTO, 0, 5000u) == RK_BW_CODE_10M);

    /* 3. Auto mode: dwell & hysteresis prevent oscillation on brief fades or marginal RF. */
    assert(rk_bw_ctrl_set_mode(&c, RK_BW_MODE_AUTO, 1, 10000u) == RK_BW_CODE_20M);
    /* 1 s unlocked fade (<2000 ms dwell/poor threshold): stays on 20 MHz */
    assert(rk_bw_ctrl_tick(&c, 11000u, 0, -98, 0u, 0u, 0u) == RK_BW_CODE_20M);
    /* Signal recovers at 11.5s -> bad_since resets cleanly */
    assert(rk_bw_ctrl_tick(&c, 11500u, 1, -72, 0u, 0u, 0u) == RK_BW_CODE_20M);
    assert(c.trips == 0u);

    /* Sustained weak/unlocked signal starting at 12s -> falls back to 10 MHz at 14s */
    assert(rk_bw_ctrl_tick(&c, 12000u, 1, -93, 0u, 0u, 0u) == RK_BW_CODE_20M);
    assert(rk_bw_ctrl_tick(&c, 13000u, 1, -95, 0u, 0u, 0u) == RK_BW_CODE_20M);
    assert(rk_bw_ctrl_tick(&c, 14000u, 1, -95, 0u, 0u, 0u) == RK_BW_CODE_10M);
    assert(c.trips == 1u);

    /* In Rescue at 14s: marginal -85 dBm (< RK_BW_RECOVER_DBM=-80) stays safely in 10 MHz! */
    assert(rk_bw_ctrl_tick(&c, 22000u, 1, -85, 0u, 0u, 0u) == RK_BW_CODE_10M);
    /* Even with strong -70 dBm, requires both 8s dwell AND 5s continuous clean link */
    assert(rk_bw_ctrl_tick(&c, 23000u, 1, -70, 0u, 0u, 0u) == RK_BW_CODE_10M);
    assert(rk_bw_ctrl_tick(&c, 27000u, 1, -70, 0u, 0u, 0u) == RK_BW_CODE_10M);
    assert(rk_bw_ctrl_tick(&c, 28000u, 1, -70, 0u, 0u, 0u) == RK_BW_CODE_20M);

    /* 4. Throughput / overrun errors force fallback after 3 consecutive ticks,
     *    and latch in 10 MHz Rescue after RK_BW_OVERRUN_TRIPS_LATCH trips. */
    uint64_t t = 30000u;
    for (unsigned trip = 0u; trip < RK_BW_OVERRUN_TRIPS_LATCH; trip++) {
        if (c.cur_bw != RK_BW_CODE_20M) {
            /* simulate conservative recovery (while unlatched) */
            t += RK_BW_MIN_DWELL_10M_MS + 1000u;
            rk_bw_ctrl_tick(&c, t, 1, -65, 0u, 0u, 0u);
            t += RK_BW_RECOVER_GOOD_MS;
            assert(rk_bw_ctrl_tick(&c, t, 1, -65, 0u, 0u, 0u) == RK_BW_CODE_20M);
        }
        assert(rk_bw_ctrl_tick(&c, t + 1000u, 1, -65, 1u, 0u, 0u) == RK_BW_CODE_20M);
        assert(rk_bw_ctrl_tick(&c, t + 2000u, 1, -65, 0u, 1u, 0u) == RK_BW_CODE_20M);
        assert(rk_bw_ctrl_tick(&c, t + 3000u, 1, -65, 1u, 0u, 0u) == RK_BW_CODE_10M);
        t += 3000u;
    }
    assert(c.latched_rescue == 1);
    uint64_t switched = c.switched_ms;
    uint32_t trips = c.trips;
    assert(rk_bw_ctrl_refresh_cap(&c, 1, t + 50u) == RK_BW_CODE_10M);
    assert(c.latched_rescue && c.switched_ms == switched && c.trips == trips);
    assert(rk_bw_ctrl_refresh_cap(&c, 0, t + 100u) == RK_BW_CODE_10M);
    assert(rk_bw_ctrl_refresh_cap(&c, 1, t + 150u) == RK_BW_CODE_10M);
    assert(c.latched_rescue && c.switched_ms == switched && c.trips == trips);
    /* Remains latched in 10 MHz Rescue despite strong RF until user changes mode. */
    t += RK_BW_MIN_DWELL_10M_MS + 1000u;
    assert(rk_bw_ctrl_tick(&c, t, 1, -55, 0u, 0u, 0u) == RK_BW_CODE_10M);
    t += RK_BW_RECOVER_GOOD_MS + 1000u;
    assert(rk_bw_ctrl_tick(&c, t, 1, -55, 0u, 0u, 0u) == RK_BW_CODE_10M);
    /* A deliberate mode change, unlike a retune, clears the latch. */
    assert(rk_bw_ctrl_set_mode(&c, RK_BW_MODE_10M, 1, t + 100u) == RK_BW_CODE_10M);
    assert(!c.latched_rescue);
    assert(rk_bw_ctrl_set_mode(&c, RK_BW_MODE_AUTO, 1, t + 200u) == RK_BW_CODE_20M);
    return 0;
}
""",
        encoding="utf-8",
    )
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
        f"-I{S2_DIR}", str(src), "-o", str(exe),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"compile failed:\n{res.stdout}\n{res.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, f"run failed:\n{run.stdout}\n{run.stderr}"


def test_stride4_quad8_iq_avg_layout_and_cp_pipe(tmp_path):
    src = tmp_path / "test_s4.c"
    exe = tmp_path / ("test_s4.exe" if sys.platform == "win32" else "test_s4")
    src.write_text(
        r"""
#include <assert.h>
#include <stdint.h>
#include <string.h>

static uint8_t g_ring[8192];
static uint8_t g_out[8192];
static unsigned g_iq_calls, g_avg_calls, g_skip_calls;

#define RK_CP_MAILBOX 0u
#define RK_CP_OUTPUT 0u
#define RK_CP_OUT ((uintptr_t)g_out)
#include "quad.h"
#include "rk_cp_pipe.h"

/* Host scalar equivalent of quad8_iq + quad8_iq_avg (mirrors quad_fm.S rounding shadd8). */
static void host_iq_kernel(const uint32_t *rec, uint32_t *out, unsigned n,
                           const uint32_t lanes[5], uint32_t *prev, int mode) {
    int32_t wI[4], wQ[4];
    for (int a = 0; a < 4; a++) {
        wI[a] = (int16_t)(lanes[a] & 0xffffu);
        wQ[a] = (int16_t)(lanes[a] >> 16);
    }
    int32_t bRe = (int16_t)(lanes[4] & 0xffffu);
    int32_t bIm = (int16_t)(lanes[4] >> 16);
    uint32_t last = 0u;
    for (unsigned k = 0; k < n; k++) {
        const int8_t *r0 = (const int8_t *)(rec + (mode ? 4u : 2u) * k);
        int32_t re = 0, im = 0;
        for (int a = 0; a < 4; a++) {
            int32_t xI = r0[2 * a];
            int32_t xQ = r0[2 * a + 1];
            if (mode == 1) {
                const int8_t *r1 = r0 + 8;
                /* ARM shadd8: (a + b) >> 1 floor arithmetic shift */
                xI = (xI + (int32_t)r1[2 * a]) >> 1;
                xQ = (xQ + (int32_t)r1[2 * a + 1]) >> 1;
            }
            re += xI * wI[a] - xQ * wQ[a];
            im += xI * wQ[a] + xQ * wI[a];
        }
        re = (re >> 6) + bRe;
        im = (im >> 6) + bIm;
        if (re > 32767) re = 32767; else if (re < -32768) re = -32768;
        if (im > 32767) im = 32767; else if (im < -32768) im = -32768;
        last = ((uint32_t)(uint16_t)im << 16) | (uint32_t)(uint16_t)re;
        out[k] = last;
    }
    *prev = last;
}

void quad8_iq(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous) {
    g_iq_calls++;
    host_iq_kernel(rec, out, n, lanes, previous, 0);
}
void quad8_iq_avg(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous) {
    g_avg_calls++;
    host_iq_kernel(rec, out, n, lanes, previous, 1);
}
void quad8_iq_skip(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous) {
    g_skip_calls++;
    host_iq_kernel(rec, out, n, lanes, previous, 2);
}

int main(void) {
    /* 1. Stride detection for 10 MHz (stride 2) vs 20 MHz (stride 4) over 1 ms tick */
    assert(quad8_stride_from_rate(15360u * 8u, 1u) == 2u);
    assert(quad8_stride_from_rate(15360u * 16u, 1u) == 4u);
    assert(quad8_stride_from_cycles(15360u * 16u, 200000u, 200000u) == 4u);

    /* 2. Populate realistic 30.72 MS/s IQ8X4 records (4 chains active, 16-byte stride=4) */
    int8_t *bytes = (int8_t *)g_ring;
    for (unsigned i = 0; i < sizeof(g_ring); i += 16u) {
        unsigned k = i / 16u;
        unsigned pi = k < 256u ? k : 511u - k;
        unsigned pq = ((k + 128u) & 511u);
        pq = pq < 256u ? pq : 511u - pq;
        for (int a = 0; a < 4; a++) {
            int8_t ii = (int8_t)((int)(pi / 4u) - 32 + 2 * a);
            int8_t qq = (int8_t)((int)(pq / 4u) - 32 - 2 * a);
            bytes[i + 2 * a] = ii;
            bytes[i + 2 * a + 1] = qq;
            bytes[i + 8 + 2 * a] = (int8_t)(ii + 1);
            bytes[i + 8 + 2 * a + 1] = (int8_t)(qq - 1);
        }
    }
    assert(quad8_layout_matches((const uint32_t *)g_ring, 4u) == 1);

    /* 3. SmartDecimator is causal. The first 20 MHz block averages safely, its low-risk
     *    probe selects skip for the next block, and a high-risk next block selects average
     *    only for the block after that. */
    struct quad_state st = {0};
    unsigned pos = 0u;
    uint32_t *out32 = (uint32_t *)g_out;
    uint64_t pwr = quad8_iq_ring(&st, (const uint32_t *)g_ring, sizeof(g_ring) / 16u,
                                 &pos, out32, 256u, 4u);
    assert(pos == 256u);
    assert(pwr > 0u);
    assert(g_avg_calls == 1u && g_skip_calls == 0u && g_iq_calls == 0u);
    assert(st.smart_mode == QUAD8_SMART_SKIP);
    uint32_t any_nz = 0u;
    for (unsigned k = 0; k < 256u; k++) any_nz |= out32[k];
    assert(any_nz != 0u);

    /* Make the following half-ring pair-alternating/high-band. This block still skips because
     * its decision came from the preceding low-risk block. */
    for (unsigned k = 256u; k < 512u; ++k) {
        int8_t *r = bytes + 16u * k;
        for (unsigned b = 0u; b < 8u; ++b) { r[b] = 100; r[8u + b] = -100; }
    }
    pwr = quad8_iq_ring(&st, (const uint32_t *)g_ring, sizeof(g_ring) / 16u,
                        &pos, out32, 256u, 4u);
    assert(pwr > 0u && pos == 0u);
    assert(g_avg_calls == 1u && g_skip_calls == 1u);
    assert(st.smart_mode == QUAD8_SMART_AVERAGE);
    pwr = quad8_iq_ring(&st, (const uint32_t *)g_ring, sizeof(g_ring) / 16u,
                        &pos, out32, 256u, 4u);
    assert(pwr > 0u && g_avg_calls == 2u && g_skip_calls == 1u);

    /* The original 10 MHz stride-2 path still calls only quad8_iq. */
    struct quad_state st10 = {0};
    unsigned pos10 = 0u;
    pwr = quad8_iq_ring(&st10, (const uint32_t *)g_ring, sizeof(g_ring) / 8u,
                        &pos10, out32, 256u, 2u);
    assert(pwr > 0u && pos10 == 256u && g_iq_calls == 1u);
    assert(st10.smart_mode == QUAD8_SMART_FIRST);

    /* 4. rk_cp_serve validates stride bounds cleanly (rejecting invalid stride=3). */

    struct rk_cp_job bad_job = {
        .ring = 0x732f0000u,
        .ring_n = 1024u,
        .position = 0u,
        .count = 256u,
        .stride = 3u,
        .out_slot = 0u,
    };
    rk_cp_serve(&bad_job, &st, 0x732f0000u, 0x733a4000u);
    assert(bad_job.error == 1u);
    return 0;
}
""",
        encoding="utf-8",
    )
    gen_stubs = tmp_path / "gen"
    gen_stubs.mkdir()
    (gen_stubs / "rk_cp_gen.h").write_text("#pragma once\n", encoding="utf-8")
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
        "-DRK_CP_SERVE_ONLY",
        f"-I{gen_stubs}", f"-I{S2_DIR}", f"-I{QUAD_DIR}",
        str(src), str(QUAD_DIR / "quad.c"), "-o", str(exe),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, f"compile failed:\n{res.stdout}\n{res.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, f"run failed:\n{run.stdout}\n{run.stderr}"


def test_bw20_and_rescue_integration_invariants():
    hook = (S2_DIR / "rk_s2_hook.c").read_text(encoding="utf-8")
    daemon = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")
    conf = (MOD_DIR / "analog_conf.h").read_text(encoding="utf-8")
    view = (MOD_DIR / "analog_view.c").read_text(encoding="utf-8")
    menu = (MOD_DIR / "raven_menu.h").read_text(encoding="utf-8")
    ui_h = (MOD_DIR / "ui" / "raven_ui.h").read_text(encoding="utf-8")
    ui_c = (MOD_DIR / "ui" / "raven_ui.c").read_text(encoding="utf-8")

    # 1. Qualified-only 20 MHz enablement + G3 4-chain swap + safe 1-tick stride probe
    assert "if (g_cfg.layout == LAYOUT_G3) info[2] |= RK_FM_CAP_BW20 << 8;" in hook
    assert "bw != 4u && !(bw == 5u && g_cfg.layout == LAYOUT_G3)" in hook
    assert "code_swap(G3_L1C_RX_COUNT, G3_RX_COUNT_STOCK, G3_RX_COUNT_ALL)" in hook
    assert "REG32(g_cfg.slot[2]) == 5u) ? 1u : 2u" in hook

    # 2. Clean switch sequence without stale samples (pause_video -> CMD_SET_BW -> reset_video)
    apply_pos = daemon.index("static int apply_bw(")
    apply_end = daemon.index("static int tune_to(")
    apply_body = daemon[apply_pos:apply_end]
    assert apply_body.index("pause_video()") < apply_body.index("CMD_SET_BW") < apply_body.index("reset_video()")
    assert 'starts_with(line, "set-bw ")' in daemon
    assert "bw_cap_20=" in daemon and "bw_trips=" in daemon

    # 3. 10 MHz stays the default until 20 MHz is HW-qualified; RF BW is separable from Picture
    assert "c->rf_bw = 0;" in conf
    assert "rf_bw=%s" in conf
    assert "set-bw %s" in view
    assert "RAVEN_RX_RF_BW" in ui_h and '"RF Bandwidth"' in ui_c
    assert "case RAVEN_RX_RF_BW:" in menu
