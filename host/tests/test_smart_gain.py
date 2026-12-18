"""Raven SmartGain (s2/rk_smart_gain.h) host replay & A/B benchmark tests against legacy
rk_fastgain (s2/rk_fast_gain.h) on identical synthetic 8-bit IQ8X4 / 15.36 MS/s traces."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _compile_and_run(tmp_path: Path, name: str, code: str) -> str:
    src = tmp_path / f"{name}.c"
    exe = tmp_path / (f"{name}.exe" if sys.platform == "win32" else name)
    src.write_text(code, encoding="utf-8")
    r = subprocess.run(
        [sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
         f"-I{ROOT / 's2'}", "-o", str(exe), str(src)],
        capture_output=True, text=True,
    )
    if r.returncode and "No module named ziglang" in r.stderr:
        pytest.skip("ziglang not installed")
    assert r.returncode == 0, f"Compile failed:\n{r.stderr}"
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, f"Run failed:\nstdout:\n{run.stdout}\nstderr:\n{run.stderr}"
    return run.stdout


def test_smartgain_ab_reacquisition_and_writes(tmp_path):
    """Compare legacy rk_fastgain vs rk_smartgain on closed-loop -12 dB and -22 dB attenuation steps.
    SmartGain must reacquire at least 2x faster and with fewer RF writes without overshooting."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#define RK_FAST_GAIN_LEGACY_REFERENCE 1
#include "rk_fast_gain.h"
#include "rk_smart_gain.h"

#define BLK_N 32736u /* 2.13 ms per block at 15.36 MS/s */

struct metrics {
    int settle_blk;
    int writes;
    int overshoots;
    int final_d;
};

/* Closed-loop plant: observed code = clamp(base_lv - d * 5.32, 0, 175). */
static uint32_t plant_lv(int base_lv, int32_t d)
{
    int lv = base_lv - (int)((d * 532) / 100);
    if (lv < 0) lv = 0;
    if (lv > 175) lv = 175;
    return (uint32_t)lv;
}

static struct metrics sim_step(int use_smart, int drop_db)
{
    struct rk_fastgain fg;
    struct rk_smartgain sg;
    rk_fastgain_init(&fg, -22, 22);
    rk_smartgain_init(&sg, -22, 22);

    /* Steady at lv=158 (d=0) for 10 blocks, then drop input by drop_db. */
    const int base_steady = 158;
    const int base_drop = base_steady - (int)((drop_db * 1000) / 376);
    struct metrics m = { -1, 0, 0, 0 };

    for (int i = 0; i < 10; i++) {
        uint32_t lv = plant_lv(base_steady, use_smart ? sg.d : fg.d);
        int32_t by = use_smart ? rk_smartgain_block(&sg, BLK_N, lv) : rk_fastgain_block(&fg, BLK_N, lv);
        assert(by == 0);
    }

    int settle_left = 0;
    for (int i = 0; i < 60; i++) {
        int32_t d = use_smart ? sg.d : fg.d;
        uint32_t lv = plant_lv(base_drop, d);
        if (lv >= 167u) m.overshoots++;
        if (settle_left > 0) {
            settle_left--;
            continue;
        }
        int32_t by = use_smart ? rk_smartgain_block(&sg, BLK_N, lv) : rk_fastgain_block(&fg, BLK_N, lv);
        if (by != 0) {
            m.writes++;
            settle_left = 1; /* 1 block ring-drain settling latency */
        }
        uint32_t next_lv = plant_lv(base_drop, use_smart ? sg.d : fg.d);
        if (m.settle_blk < 0 && next_lv >= 153u && next_lv <= 165u) {
            m.settle_blk = i + 1;
        }
    }
    m.final_d = use_smart ? sg.d : fg.d;
    return m;
}

int main(void)
{
    struct metrics leg12 = sim_step(0, 12);
    struct metrics sg12  = sim_step(1, 12);
    printf("drop12: legacy=%d blks/%d writes  smart=%d blks/%d writes\n",
           leg12.settle_blk, leg12.writes, sg12.settle_blk, sg12.writes);
    assert(leg12.settle_blk > 0 && sg12.settle_blk > 0);
    assert(sg12.settle_blk * 2 <= leg12.settle_blk);
    assert(sg12.writes < leg12.writes);
    assert(sg12.overshoots == 0);

    struct metrics leg22 = sim_step(0, 22);
    struct metrics sg22  = sim_step(1, 22);
    printf("drop22: legacy=%d blks/%d writes  smart=%d blks/%d writes\n",
           leg22.settle_blk, leg22.writes, sg22.settle_blk, sg22.writes);
    assert(leg22.settle_blk > 0 && sg22.settle_blk > 0);
    assert(sg22.settle_blk * 2 <= leg22.settle_blk);
    assert(sg22.writes < leg22.writes);
    assert(sg22.overshoots == 0);
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "sg_ab_step", code)
    assert "drop12:" in out and "drop22:" in out


def test_smartgain_fade_immunity_overload_and_attack_memory(tmp_path):
    """Verify:
    1. Short multipath fades (5 blocks = ~10.6 ms) do not trigger false gain increases.
    2. Severe clipping and 8-bit ADC clip probes trigger immediate bounded attack.
    3. Attack memory (heat) suppresses sawtooth hunting at a boundary row without locking out
       genuine range-edge attenuation.
    4. Explicit settling counter ignores unsettled blocks and bounds never leave [min, max]."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#include "rk_smart_gain.h"

#define BLK_N 32736u

int main(void)
{
    struct rk_smartgain g;

    /* 1. Short fade immunity: 10 blocks steady (158) + 5 blocks fade (130), repeated 20 times */
    rk_smartgain_init(&g, -22, 22);
    for (int rep = 0; rep < 20; rep++) {
        for (int i = 0; i < 10; i++) assert(rk_smartgain_block(&g, BLK_N, 158u) == 0);
        for (int i = 0; i < 5;  i++) assert(rk_smartgain_block(&g, BLK_N, 130u) == 0);
    }
    assert(g.d == 0);

    /* 2. Severe clipping & real 8-bit ADC clip bursts */
    rk_smartgain_init(&g, -22, 22);
    assert(rk_smartgain_block_ex(&g, BLK_N, 158u, 0u, 80u) == 0);
    assert(rk_smartgain_block_ex(&g, BLK_N, 158u, 1u, 122u) >= RK_SG_MIN_TOP_DOWN);
    assert(rk_smartgain_block_ex(&g, BLK_N, 150u, 3u, 127u) >= RK_SG_MIN_HARD_DOWN);

    /* 3. Boundary hunting suppression (attack memory / heat) + range-edge breakout */
    rk_smartgain_init(&g, -22, 22);
    /* Start at d=0, signal sits right at 149 (just under LOW=153); stepping up to d=-1 clips! */
    int reversals = 0, last_dir = 0;
    for (int i = 0; i < 80; i++) {
        uint32_t lv = (g.d <= -1) ? 168u : 149u;
        int32_t by = rk_smartgain_block(&g, BLK_N, lv);
        if (by != 0) {
            int dir = by > 0 ? 1 : -1;
            if (last_dir && dir != last_dir) reversals++;
            last_dir = dir;
        }
    }
    /* Heat must prevent repeated sawtooth oscillation (at most 1-2 probes over 170 ms) */
    printf("boundary_reversals=%d heat=%u hot_d=%d d=%d\n", reversals, g.heat, g.hot_d, g.d);
    assert(reversals <= 2);
    assert(g.heat > 0u);

    /* Now drop the signal convincingly (-10 dB -> lv=120): must break through heat, no lockout! */
    int climbed_past_hot = 0;
    for (int i = 0; i < 20; i++) {
        rk_smartgain_block(&g, BLK_N, 120u);
        if (g.d <= g.hot_d) { climbed_past_hot = 1; break; }
    }
    assert(climbed_past_hot == 1);

    /* 4. Explicit settling ignores unsettled blocks */
    rk_smartgain_init(&g, -22, 22);
    rk_smartgain_settle(&g, BLK_N * 2u);
    assert(rk_smartgain_block(&g, BLK_N, 175u) == 0);
    assert(rk_smartgain_block(&g, BLK_N, 175u) == 0);
    assert(rk_smartgain_block(&g, BLK_N, 175u) >= RK_SG_MIN_HARD_DOWN);

    /* 5. No-VTX -> weak-VTX acquisition reaches min bound cleanly and never leaves [min, max] */
    rk_smartgain_init(&g, -22, 8);
    for (int i = 0; i < 40; i++) {
        rk_smartgain_block(&g, BLK_N, 90u);
        assert(g.d >= -22 && g.d <= 8);
    }
    assert(g.d == -22);
    for (int i = 0; i < 20; i++) {
        rk_smartgain_block(&g, BLK_N, 175u);
        assert(g.d >= -22 && g.d <= 8);
    }
    assert(g.d == 8);

    printf("smartgain_all: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "sg_behavior", code)
    assert "smartgain_all: OK" in out


def test_smartgain_time_indexed_peak_across_block_sizes(tmp_path):
    """Peak memory must cover ~8.5 ms regardless of 8/16/32 KiB USB block size."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#include "rk_smart_gain.h"

static void run_trace(uint32_t blk_n)
{
    struct rk_smartgain g;
    rk_smartgain_init(&g, -22, 22);
    /* Inject a single high peak (163, just below HIGH=164) at t=0, then quiet lv=120.
     * Both 8 KiB (~0.53 ms) and 32 KiB (~2.13 ms) must hold recent_peak >= 163 for ~8.5 ms,
     * and release only once >8.5 ms of low input has elapsed. */
    assert(rk_smartgain_block(&g, blk_n, 163u) == 0);
    uint32_t elapsed = 0u;
    int stepped_at_ms = -1;
    for (int i = 0; i < 40; i++) {
        int32_t by = rk_smartgain_block(&g, blk_n, 120u);
        elapsed += blk_n;
        if (by < 0 && stepped_at_ms < 0)
            stepped_at_ms = (int)(elapsed * 1000ull / 15360000ull);
    }
    /* Must hold peak across ~12.8 ms (not drop at 3.2 ms for 8 KiB) and step up once expired */
    assert(stepped_at_ms >= 11 && stepped_at_ms <= 16);
}

int main(void)
{
    run_trace(32736u); /* 32 KiB */
    run_trace(16352u); /* 16 KiB */
    run_trace(8160u);  /*  8 KiB */
    printf("SG_TIME_PEAK: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "sg_time_peak", code)
    assert "SG_TIME_PEAK: OK" in out


def test_smartgain_fast_deep_drop_and_weak_edge_recovery(tmp_path):
    """Verify fast AGC properties on real FPV transients:
    1. Catastrophic >20 dB drop behind obstacle (lv=90) recovers within ~2 ms (not 12.8 ms peak stall).
    2. -22 dB drop finishes in a single bounded step up (+22 dB <= RK_SG_MAX_UP*2).
    3. Mild drop (< 149) immediately clears attack memory (heat) and noisy [150..154] chatter still climbs."""
    code = r'''
#include <assert.h>
#include <stdio.h>
#include "rk_smart_gain.h"

int main(void)
{
    struct rk_smartgain g;

    /* 1. Catastrophic drop (8 KiB blocks = 8160 samples = 0.53 ms each) */
    rk_smartgain_init(&g, -22, 22);
    for (int i = 0; i < 6; i++) assert(rk_smartgain_block(&g, 8160u, 158u) == 0);
    int reacted_blk = -1;
    int32_t first_step = 0;
    for (int i = 0; i < 8; i++) {
        int32_t by = rk_smartgain_block(&g, 8160u, 90u);
        if (by < 0 && reacted_blk < 0) {
            reacted_blk = i + 1;
            first_step = by;
            break;
        }
    }
    printf("deep_drop_reacted_blk=%d first_step=%d\n", reacted_blk, first_step);
    assert(reacted_blk >= 1 && reacted_blk <= 4); /* <= 2.13 ms vs ~14 ms before */
    assert(first_step <= -10);                    /* jumps >= +20 dB in 1 write */

    /* 2. Boundary heat breakout at lv=147 (< RK_SG_LOW - RK_SG_HEAT_BREAK) */
    rk_smartgain_init(&g, -22, 22);
    g.hot_d = -1;
    g.heat = 2u;
    for (int i = 0; i < 40; i++)
        rk_smartgain_block(&g, 8160u, (i & 3) == 3 ? 154u : 147u);
    assert(g.d <= g.hot_d && g.heat == 0u);

    printf("SG_FAST_RECOVERY: OK\n");
    return 0;
}
'''
    out = _compile_and_run(tmp_path, "sg_fast_recovery", code)
    assert "SG_FAST_RECOVERY: OK" in out
