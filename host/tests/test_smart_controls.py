"""Host regression of shared SmartAGC, SmartColor and renderer selection.
No radio access or target-hardware dependencies."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_smart_controls(tmp_path):
    src = tmp_path / "smart_controls.c"
    exe = tmp_path / "smart_controls"
    src.write_text(r'''
#include <assert.h>
#include "rk_fast_gain.h"
#include "rk_smart_gain.h"
#include "rk_smart_color.h"
#include "analog_conf.h"

int main(void)
{
    /* The former FastGain API is now exactly the same runtime policy. */
    struct rk_fastgain a;
    struct rk_smartgain b;
    rk_fastgain_init(&a, -20, 20);
    rk_smartgain_init(&b, -20, 20);
    for (unsigned i = 0; i < 300; ++i) {
        uint32_t lv = i < 20 ? 158u : i < 22 ? 175u : i < 150 ? 90u : 158u;
        uint32_t clips = i == 20 ? 4u : 0u;
        int32_t x = rk_fastgain_block_ex(&a, 8160u, lv, clips, 0u);
        int32_t y = rk_smartgain_block_ex(&b, 8160u, lv, clips, 0u);
        assert(x == y && a.d == b.d);
    }

    /* Slow-window transport observes confirmed gain, waits out settle, and
     * never commits a failed/unconfirmed proposal to future decisions. */
    struct rk_smartagc_window w;
    const unsigned rate = 15360000u, step = rate / 100u;
    rk_smartagc_window_init(&w);
    int target = rk_smartagc_window_update(&w, step, 175u, 3u, 0, -40, 30, rate);
    assert(target == -12 && w.expected_db == -12);
    /* Confirmed but unsettled: no second write or clip decision for 40 ms. */
    for (unsigned i = 0; i < 4u; ++i)
        assert(rk_smartagc_window_update(&w, step, 175u, 3u, target, -40, 30, rate) == target);
    int next = rk_smartagc_window_update(&w, step, 175u, 3u, target, -40, 30, rate);
    assert(next >= -40 && next < target);
    /* Failed update: observed actual did not change; rebase without guessing. */
    assert(rk_smartagc_window_update(&w, step, 175u, 3u, target, -40, 30, rate) == target);
    assert(w.expected_db == target && w.confirmed_db == target);

    /* Field blank is not signal loss: preserve the amplitude only when the
     * boundary follows a complete consecutive PAL/NTSC field. */
    assert(rk_smart_color_field_blank(2, 239, 3, 0, 240, 23));
    assert(rk_smart_color_field_blank(2, 287, 3, 0, 288, 25));
    assert(!rk_smart_color_field_blank(2, 120, 3, 0, 240, 23));
    assert(!rk_smart_color_field_blank(2, 239, 4, 0, 240, 23));
    assert(!rk_smart_color_field_blank(2, 239, 3, 0, 240, 41));
    assert(!rk_smart_color_field_blank(2, 239, 3, 8, 240, 23));

    /* Short mid-field / adjacent-field gaps (e.g. 20 MHz DMA overruns) preserve
     * locked ACC amplitude across 1..40 lines, rejecting long or skipped-field gaps. */
    assert(rk_smart_color_short_gap(2, 50, 2, 53, 240, 2));
    assert(rk_smart_color_short_gap(2, 50, 2, 74, 240, 24));
    assert(rk_smart_color_short_gap(2, 220, 3, 12, 240, 32));
    assert(!rk_smart_color_short_gap(2, 50, 2, 53, 240, 0));
    assert(!rk_smart_color_short_gap(2, 50, 2, 95, 240, 41));
    assert(!rk_smart_color_short_gap(2, 50, 2, 50, 240, 3));
    assert(!rk_smart_color_short_gap(2, 50, 4, 10, 240, 10));
    assert(!rk_smart_color_short_gap(2, 50, 2, 240, 240, 3));

    struct rk_smart_color c;
    rk_smart_color_reset(&c);
    const float nominal = 0.016f;
    for (unsigned i = 0; i < 7u; ++i)
        assert(!rk_smart_color_update(&c, 1, nominal, nominal, 60u));
    assert(rk_smart_color_update(&c, 1, nominal, nominal, 60u));
    assert(c.sat_q8 == 256u && c.gain > 0.99f && c.gain < 1.01f);
    assert(rk_smart_color_update(&c, 0, 0.0f, nominal, 60u));
    assert(c.sat_q8 == 256u); /* no one-line grey flicker */
    for (unsigned i = 0; i < 20u; ++i)
        (void)rk_smart_color_update(&c, 0, 0.0f, nominal, 60u);
    assert(c.locked && c.sat_q8 < 256u && c.sat_q8 > 0u);
    for (unsigned i = 0; i < 40u; ++i)
        (void)rk_smart_color_update(&c, 0, 0.0f, nominal, 60u);
    assert(!c.locked && !c.sat_q8 && c.amplitude == 0.0f);
    for (unsigned i = 0; i < 8u; ++i)
        (void)rk_smart_color_update(&c, 1, nominal * 0.25f, nominal, 60u);
    assert(c.locked && c.gain > 1.99f && c.gain < 2.01f);
    float weak = c.gain;
    (void)rk_smart_color_update(&c, 1, nominal, nominal, 60u);
    assert(c.gain < weak && c.gain > 1.0f);
    rk_smart_color_reset(&c);
    for (unsigned i = 0; i < 64u; ++i) {
        (void)rk_smart_color_update(&c, (i & 3u) == 0u, nominal, nominal, 60u);
        assert(!c.locked);
    }

    rk_conf_t conf;
    rk_conf_parse(&conf, "");
    assert(conf.low_latency == RK_LAT_PHASELOCK);
    rk_conf_parse(&conf, "low_latency=0\nrf_bw=20\n");
    assert(conf.low_latency == RK_LAT_JIT && conf.rf_bw == 1);
    rk_conf_parse(&conf, "low_latency=1\n");
    assert(conf.low_latency == RK_LAT_JIT);
    rk_conf_parse(&conf, "low_latency=2\n");
    assert(conf.low_latency == RK_LAT_JIT);
    rk_conf_parse(&conf, "low_latency=99\n");
    assert(conf.low_latency == RK_LAT_JIT);
    assert(rk_latency_next(RK_LAT_JIT, 1) == RK_LAT_PHASELOCK);
    assert(rk_latency_next(RK_LAT_BEAM, 1) == RK_LAT_JIT);
    assert(rk_latency_next(RK_LAT_DOUBLE, 1) == RK_LAT_JIT);
    assert(rk_latency_next(RK_LAT_JIT, -1) == RK_LAT_PHASELOCK);
    assert(rk_latency_next(RK_LAT_PHASELOCK, 1) == RK_LAT_JIT);
    assert(rk_latency_next(RK_LAT_PHASELOCK, -1) == RK_LAT_JIT);
    return 0;
}
''', encoding="utf-8")
    if importlib.util.find_spec("ziglang"):
        cc = [sys.executable, "-m", "ziglang", "cc"]
    else:
        cc = [shutil.which("cc") or "cc"]
    subprocess.run([*cc, "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
                    "-D_GNU_SOURCE", f"-I{ROOT / 's2'}", f"-I{ROOT / 'device'}",
                    f"-I{ROOT / 'tinkerglass' / 'twotoz_analog'}", str(src), "-o", str(exe)], check=True)
    subprocess.run([exe], check=True)


def test_smart_controls_wired_to_pipeline():
    demod = (ROOT / "device" / "rk_cvbs_demod.c").read_text()
    daemon = (ROOT / "device" / "rk_analogd.c").read_text()
    assert "rk_smart_color_update(&g_acc.regulation" in demod
    assert "rk_smart_color_strength(&g_acc.regulation)" in demod
    assert "rk_smart_color_short_gap(" in demod
    assert "if (g_st.render) rk_fs_line(d, fly_end);" in demod
    assert "rk_smartagc_window_update(&G" in daemon
    assert "if (++fg_absent < 32u) return;" in daemon
