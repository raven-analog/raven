# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast gain has to survive a bad start: the hook's window check and RF bus writes, and
rk_analogd's agc_block, cut from the sources and run on the PC against simulated registers."""
import subprocess
import sys
from pathlib import Path

import pytest

from raven_analog import profiles

ROOT = Path(__file__).resolve().parents[2]
HOOK = (ROOT / "s2" / "rk_s2_hook.c").read_text(encoding="utf-8")
DAEMON = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")


def _cut(text, start, end):
    at = text.index(start)
    return text[at:text.index(end, at)]


def _run(d, source):
    pytest.importorskip("ziglang")
    src, exe = d / "check.c", d / ("check.exe" if sys.platform == "win32" else "check")
    src.write_text(source, encoding="utf-8")
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O1", "-UNDEBUG", "-Wall", "-Wno-unused-function",
                    f"-I{d}", f"-I{ROOT / 's2'}", str(src), "-o", str(exe)], check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def test_hook_recovers_fast_gain(tmp_path):
    (tmp_path / "profile_gen.h").write_text(profiles.load("g3_1600").header())
    _run(tmp_path, r'''
#include <assert.h>
#include <stdint.h>
#include "profile_gen.h"
#include "rk_demod_mode.h"
#define RK_COLD
static uint32_t hold = RK_SEARCH_HOLD, word[4], table_ptr = RK_GAIN_TABLE_MIN, bus_word[2], chip[4];
static int dead, writes, amp_after = -1;   /* dead: bus writes left without an answer */
static volatile uint32_t *reg(uint32_t a)
{
    static volatile uint32_t v;
    v = 0;
    if (a == RK_SEARCH_BR) return &hold;
    if (a >= RK_GAIN_WORD && a < RK_GAIN_WORD + 16u) return &word[(a - RK_GAIN_WORD) / 4u];
    if (a == RK_GAIN_TABLE_PTR) return &table_ptr;
    if (a >= table_ptr && a < table_ptr + 44u * 4u) { v = 100u + (a - table_ptr) / 4u; return &v; }
    for (uint32_t b = 0; b < 2u; b++) {
        const uint32_t base = RK_GAIN_BUS + 0x800u * b;
        if (a == base + 0x14u) return &bus_word[b];
        if (a == base + 0x1cu && dead) return &v;
        if (a == base + 0x44u && !dead) {
            const uint32_t w = bus_word[b];
            if ((w & 0xff00u) == 0x2500u) chip[2u * b] = w & 0xffu;
            if ((w & 0xff00u) == 0x2d00u) chip[2u * b + 1u] = w & 0xffu;
            writes++;
            v = 2u;
        }
    }
    return &v;
}
#define REG32(a) (*reg(a))
static void window(uint32_t step, uint32_t amp)
{ for (int i = 0; i < 4; i++) { word[i] = (100u + step) << 17 | step << 7 | amp << 6; chip[i] = 100u + step; } }
static void VTASK_DELAY(uint32_t n) { (void)n; if (amp_after >= 0 && !amp_after--) window(20u, 1u); }
#include "rk_fast_gain.h"
#define RK_SMARTGAIN_ENABLE 1
''' + _cut(HOOK, "#define RF_BUS(i)", "static uint32_t set_dc_cal") + r'''
static uint32_t block(uint32_t lv) { return fg_block(0x50000000u, 0, 1u << 19, 0, 8u, lv, 16352u, 0, 50u, 0); }
static void all(uint32_t step) { for (int i = 0; i < 4; i++) assert(chip[i] == 100u + step); }
int main(void)
{
    /* the words of a window still being set up: waited for */
    window(20u, 0u); amp_after = 5;
    assert(fg_start() && g_fg.on);
    /* a window it cannot use says why, in the header byte too */
    window(20u, 0u);
    assert(!fg_start() && block(160u) == RK_FG_WHY_AMP);
    window(20u, 1u); word[2] ^= 1u << 7;
    assert(!fg_start() && block(160u) == RK_FG_WHY_STEPS);
    window(20u, 1u); hold = RK_SEARCH_STOCK;
    assert(!fg_start() && block(160u) == RK_FG_WHY_HOLD);
    hold = RK_SEARCH_HOLD; table_ptr = 0x100u;
    assert(!fg_start() && block(160u) == RK_FG_WHY_TABLE);
    table_ptr = RK_GAIN_TABLE_MIN;
    /* and a later request finds it usable without a new start */
    fg_look(0); assert(g_fg.on && (block(160u) & 0x80u));
    for (int i = 0; i < 8; i++) block(160u);
    /* a strong signal: 12 dB down on all four */
    block(171u); assert(g_fg.g.d >= 6); all(20u + g_fg.g.d);
    for (int i = 0; i < 40; i++) block(160u);
    const int d = g_fg.g.d;
    /* the bus is silent during a step: off with the reason, at the gain it had, and the next
     * request puts all four there again. It used to stay off for the rest of the window. */
    dead = 1;
    assert(block(171u) == RK_FG_WHY_BUS && !g_fg.on && g_fg.g.d == d);
    fg_look(0); assert(!g_fg.on && g_fg.why == RK_FG_WHY_BUS);
    dead = 0; chip[3] = 0;
    fg_look(0); assert(g_fg.on && g_fg.g.d == d); all(20u + d);
    /* another window: from its own gain */
    window(10u, 1u); fg_look(0); assert(g_fg.on && g_fg.g.d == 0); all(10u);
    /* healthy: a request with the same window writes nothing */
    const int before = writes; fg_look(0); assert(g_fg.on && writes == before);
    return 0;
}
''')


def test_daemon_gives_the_gain_back_to_the_hook(tmp_path):
    _run(tmp_path, r'''
#include <assert.h>
#include <stdint.h>
typedef uint32_t u32; typedef uint64_t u64; typedef uint8_t u8; typedef int8_t s8;
#include "rk_demod_mode.h"
#include "rk_smart_gain.h"
static u32 ld_acq(const u32 *p) { return *p; }
static void st_rel(u32 *p, u32 v) { *p = v; }
static int ldi(const int *p) { return *p; }
static void sti(int *p, int v) { *p = v; }
#define RK_FG_GRACE_US 250000u
#define RK_FG_REOPENS 3u
#define GAIN_NONE 0x7fff
#define GAIN_MAX 30
#define GAIN_MIN (-40)
static u32 g_fusion_weights, g_lvl, g_gain_level_cdb, g_fg_session, g_fg_handoffs, g_fg_reopens,
           g_fg_blocks, g_fg_watchdog, g_sample_hz = 15360000u, g_gain_state = 1u;
static int g_fg_active, g_fg_why, g_gain_reopen, g_gain_mode = 1, g_gain_now = 10, g_gain_want = 10,
           g_fg_db, g_fg_requested = 1, g_gain_ok = 1, slow;
static int gain_initial(void) { return 0; }
static int gain_frame(u32 lv, u32 n, int now, u32 clip) { (void)lv; (void)n; (void)clip; slow++; return now; }
static struct rk_smartagc_window G;
''' + _cut(DAEMON, "#define GAIN_RARE_LOW ", "/* Main thread, idle (no stream): are these") + _cut(DAEMON, "static void agc_block(const u32 *h)", "static int g_wake_fd[2]") + r'''
static void ms(u32 fg, u32 t)
{ for (u32 n = 0; n < t * 15360u; n += 15360u) { u32 h[8] = {0}; h[5] = fg << 24; h[6] = 15360u; h[7] = 160u << 16; agc_block(h); } }
static void served(void) { assert(g_gain_reopen && g_gain_want == 0); g_gain_reopen = 0; g_gain_now = g_gain_want; }
int main(void)
{
    /* never seen active: 250 ms for the hook itself, then a new window at the starting gain */
    ms(RK_FG_WHY_AMP, 249); assert(!slow && !g_gain_reopen && g_fg_why == RK_FG_WHY_AMP);
    ms(RK_FG_WHY_AMP, 2); served(); assert(!slow);
    /* it worked: the hook has the gain, and a short loss moves nothing */
    ms(0x80u | 64u, 100); assert(g_fg_active && !g_fg_why);
    ms(RK_FG_WHY_BUS, 200); ms(0x80u | 64u, 10); assert(!slow && !g_gain_reopen);
    /* it stays away: two more windows, the slow loop in between and after */
    ms(RK_FG_WHY_AMP, 1990); assert(slow && !g_gain_reopen);
    ms(RK_FG_WHY_AMP, 20); served();
    const int was = slow; ms(RK_FG_WHY_AMP, 200); assert(slow == was);
    ms(RK_FG_WHY_AMP, 5700); assert(slow > was && !g_gain_reopen);
    ms(RK_FG_WHY_AMP, 200); served();
    ms(RK_FG_WHY_AMP, 60000); assert(!g_gain_reopen && g_fg_reopens == 3u);
    /* ten seconds of fast gain, or a new picture session: they count again */
    ms(0x80u | 64u, 10010); ms(RK_FG_WHY_AMP, 260); served();
    ms(RK_FG_WHY_AMP, 60000); if (g_gain_reopen) served(); ms(RK_FG_WHY_AMP, 60000); if (g_gain_reopen) served();
    g_fg_session++; ms(RK_FG_WHY_AMP, 260); served();
    /* not asked for (set-fast-gain 0, the N3): the slow loop at once */
    g_fg_session++; g_fg_requested = 0; slow = 0; ms(0, 1); assert(slow && !g_gain_reopen);
    /* a fixed gain is left alone */
    g_fg_requested = 1; g_gain_mode = 2; slow = 0; ms(0, 20000); assert(!slow && !g_gain_reopen);
    /* another reason than the amplifier: a new window at the gain it has */
    g_fg_session++; g_gain_mode = 1; g_gain_now = g_gain_want = 8;
    ms(RK_FG_WHY_STEPS, 260); assert(g_gain_reopen && g_gain_want == 8);

    /* the N3: a level that wanders, a fade or a short burst changes nothing */
    int now = 10;
    for (int k = 0; k < 60000; k++) now = gain_frame_rare(125u + (u32)(k / 100 % 43), 15360u, now, 0);
    for (int k = 0; k < 900; k++) now = gain_frame_rare(60u, 15360u, now, 0);
    for (int k = 0; k < 15; k++) now = gain_frame_rare(171u, 15360u, now, 3);
    assert(now == 10);
    /* a second of too little: to the aim at once. Clipping for 20 ms: 12 dB down */
    now = gain_frame_rare(160u, 15360u, now, 0);
    for (int k = 0; k < 1000; k++) now = gain_frame_rare(118u, 15360u, now, 0);
    assert(now == 25);
    for (int k = 0; k < 20; k++) now = gain_frame_rare(171u, 15360u, now, 3);
    assert(now == 13);
    return 0;
}
''')


def test_a_gain_write_keeps_the_g3_stream():
    assert "req->a1 == RK_W32_KEEP_STREAM && g_cfg.layout == LAYOUT_G3" in HOOK
    assert "if (g_gain_state) g_gain_msg.q.a1 = RK_W32_KEEP_STREAM;" in DAEMON
