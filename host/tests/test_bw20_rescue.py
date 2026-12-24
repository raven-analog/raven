"""Regression tests for Issue #77: Low-overhead 20 MHz QuadFusion with 10 MHz Rescue mode."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
S2_DIR = ROOT / "s2"
MOD_DIR = ROOT / "tinkerglass" / "twotoz_analog"
QUAD_DIR = S2_DIR / "demods" / "fm_quad"


def test_bw20_needs_the_choice_and_the_capability(tmp_path):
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
    unsigned cap = RK_FM_CAP_SAMPLING;
    assert(!rk_fm_select_rate(2, 0, 1, 0) && !rk_fm_select_rate(2, cap, 0, 0));
    assert(!rk_fm_select_rate(1, cap, 1, 1) && !rk_fm_select_rate(3, cap, 1, 0));
    const unsigned hz[] = {15360000, 20480000, 30720000};
    for (unsigned i = 0; i < 3; ++i) {
        unsigned mode = rk_fm_select_rate(i, cap, 1, 0);
        unsigned stride = rk_fm_stride(4, mode, 1);
        assert(rk_fm_rate(mode) == hz[i] && stride * hz[i] == 245760000u);
        assert(737280u % (stride * 8u) == 0u);
        if (i) assert(!rk_fm_stride(2, mode, 1) && !rk_fm_stride(4, mode, 0));
    }
    assert(!rk_fm_stride(4, RK_FM_RATE_MASK, 1));
    struct rk_sampling_guard g = {0};
    /* Losses in every tenth of a second: Standard after 0.8 s, by gaps or by blocks. */
    unsigned gaps = 0, lost = 0, t = 100, n;
    for (n = 1; n < 8; ++n) {
        *(n & 1 ? &gaps : &lost) += 1;
        assert(!rk_sampling_overloaded(&g, t += 100, gaps, lost));
        assert(!rk_sampling_overloaded(&g, t + 1, gaps + 9, lost));   /* too soon to count */
    }
    assert(rk_sampling_overloaded(&g, t += 100, gaps, lost + 1));
    /* Half a second of trouble every two seconds is a burst each time, not overload. */
    g = (struct rk_sampling_guard){0};
    for (n = 0; n < 600; ++n) assert(!rk_sampling_overloaded(&g, t += 100, 0, lost += n % 20 < 5));
    /* Every other tenth is: a few seconds. */
    g = (struct rk_sampling_guard){0};
    for (n = 0; !rk_sampling_overloaded(&g, t += 100, 0, lost += n & 1); ++n) assert(n < 40);
    assert(n > 16);

    /* 20 MHz only when the user chose it and the profile qualifies. */
    assert(rk_bw_code(RK_BW_MODE_10M, 0) == RK_BW_CODE_10M);
    assert(rk_bw_code(RK_BW_MODE_10M, 1) == RK_BW_CODE_10M);
    assert(rk_bw_code(RK_BW_MODE_20M, 0) == RK_BW_CODE_10M);
    assert(rk_bw_code(RK_BW_MODE_20M, 1) == RK_BW_CODE_20M);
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

#define RK_CP_MAILBOX 0u
#define RK_CP_OUTPUT 0u
#define RK_CP_MPU_DUMP 0x100u
#define RK_CP_OUT ((uintptr_t)g_out)
#include "quad.h"
#include "rk_cp_pipe.h"

/* Host scalar equivalent of quad8_iq + quad8_iq_avg (mirrors quad_fm.S rounding shadd8). */
static void host_iq_kernel(const uint32_t *rec, uint32_t *out, unsigned n,
                           const uint32_t lanes[5], uint32_t *prev, int avg) {
    int32_t wI[4], wQ[4];
    for (int a = 0; a < 4; a++) {
        wI[a] = (int16_t)(lanes[a] & 0xffffu);
        wQ[a] = (int16_t)(lanes[a] >> 16);
    }
    int32_t bRe = (int16_t)(lanes[4] & 0xffffu);
    int32_t bIm = (int16_t)(lanes[4] >> 16);
    uint32_t last = 0u;
    for (unsigned k = 0; k < n; k++) {
        const int8_t *r0 = (const int8_t *)(rec + (avg ? 4u : 2u) * k);
        int32_t re = 0, im = 0;
        for (int a = 0; a < 4; a++) {
            int32_t xI = r0[2 * a];
            int32_t xQ = r0[2 * a + 1];
            if (avg) {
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
    host_iq_kernel(rec, out, n, lanes, previous, 0);
}
void quad8_iq_avg(const uint32_t *rec, uint32_t *out, unsigned n, const uint32_t lanes[5], uint32_t *previous) {
    host_iq_kernel(rec, out, n, lanes, previous, 1);
}

int main(void) {
    /* 1. Stride detection for 10 MHz (stride 2) vs 20 MHz (stride 4) over 1 ms tick */
    assert(quad8_stride_from_rate(15360u * 8u, 1u) == 2u);
    assert(quad8_stride_from_rate(15360u * 16u, 1u) == 4u);
    assert(quad8_stride_from_cycles(15360u * 16u, 200000u, 200000u) == 4u);

    /* 2. Populate realistic 30.72 MS/s IQ8X4 records (4 chains active, 16-byte stride=4) */
    uint32_t rng = 0x9e3779b9u;
    int8_t *bytes = (int8_t *)g_ring;
    for (unsigned i = 0; i < sizeof(g_ring); i += 16u) {
        for (int a = 0; a < 4; a++) {
            rng ^= rng << 13; rng ^= rng >> 17; rng ^= rng << 5;
            int8_t ii = (int8_t)((rng & 0x3fu) - 32);
            int8_t qq = (int8_t)(((rng >> 8) & 0x3fu) - 32);
            bytes[i + 2 * a] = ii;
            bytes[i + 2 * a + 1] = qq;
            bytes[i + 8 + 2 * a] = (int8_t)(ii + (a & 1 ? 3 : -3));
            bytes[i + 8 + 2 * a + 1] = (int8_t)(qq + (a & 1 ? -2 : 2));
        }
    }
    assert(quad8_layout_matches((const uint32_t *)g_ring, 4u) == 1);

    /* 3. Verify quad8_iq_ring supports 20 MHz stride=4 (quad8_iq_avg path) and rk_cp_serve
     *    validates stride bounds cleanly (rejecting invalid stride=5, accepting 2/3/4 bounds). */
    struct quad_state st = {0};
    unsigned pos = 0u;
    uint32_t *out32 = (uint32_t *)g_out;
    uint64_t pwr = quad8_iq_ring(&st, (const uint32_t *)g_ring, sizeof(g_ring) / 16u,
                                 &pos, out32, 256u, 4u);
    assert(pos == 256u);
    assert(pwr > 0u);
    uint32_t any_nz = 0u;
    for (unsigned k = 0; k < 256u; k++) any_nz |= out32[k];
    assert(any_nz != 0u);

    struct rk_cp_job bad_job = {
        .ring = 0x732f0000u,
        .ring_n = 1024u,
        .position = 0u,
        .count = 256u,
        .stride = 5u,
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
    assert "if (g_cfg.layout == LAYOUT_G3) info[2] |= (RK_FM_CAP_BW20 | RK_FM_CAP_4K_BLOCK) << 8;" in hook
    assert "bw != 4u && !(bw == 5u && g_cfg.layout == LAYOUT_G3)" in hook
    assert "code_swap(G3_L1C_RX_COUNT, G3_RX_COUNT_STOCK, G3_RX_COUNT_ALL)" in hook
    assert "REG32(g_cfg.slot[2]) == 5u) ? 1u : 2u" in hook

    # 2. Clean switch sequence without stale samples (pause_video -> CMD_SET_BW -> reset_video)
    apply_pos = daemon.index("static int apply_bw(")
    apply_end = daemon.index("static int tune_to(")
    apply_body = daemon[apply_pos:apply_end]
    assert apply_body.index("pause_video()") < apply_body.index("CMD_SET_BW") < apply_body.index("reset_video()")
    assert 'starts_with(line, "set-bw ")' in daemon
    assert "bw_cap_20=" in daemon

    # 3. The local receiver only accepts manual bandwidth selection.
    assert "RK_BW_MODE_AUTO" not in daemon
    assert "Auto Rescue" not in ui_c
    # The USB block size: 16 KiB unless the G3's experimental page says 4 or 8, always 8 KiB on the N3.
    assert "static int g_usb_kib = 16;" in daemon and 'starts_with(line, "set-usb-blocks ")' in daemon
    assert "!g_bw20_cap ? 2 : g_usb_kib == 4 ? 3 : g_usb_kib == 8 ? 2 : 1" in daemon
    assert "set-usb-blocks %d" in view and "set-usb-blocks %d" in menu
    assert "RK_FM_4K_BLOCK_FLAG" in hook and "requested == 4u" in daemon
    assert "RAVEN_EXP_MARGIN" in menu and '"Scanout margin"' in ui_c
    # The high-res saver: saved by the menu, turned into the session's width and a daemon argument.
    assert "RAVEN_EXP_HIRES" in menu and '"High-res saver"' in ui_c
    assert '"--chroma-quarter"' in view and '"--chroma-quarter"' in daemon and "rk_hires_width(" in view
    assert "session.margin_us" in view and "rk_margin_next" in menu
    assert "c->rf_bw = 1;" in conf
    assert "rf_bw=%s" in conf
    assert "set-bw %s" in view
    assert "RAVEN_RX_RF_BW" in ui_h and '"RF Bandwidth"' in ui_c
    assert "case RAVEN_RX_RF_BW:" in menu
