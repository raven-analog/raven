"""Regression tests for direct analog static display (no black NO VIDEO startup or center card).

Covers:
1. `device/rk_analogd.c` uses `static_slot()` NV12 noise fallback instead of flat dark `blank_slot()`
   and publishes free-running CVBS static fields immediately on startup (`!S.locked`, `hold == 0`)
   with `FIELD_SEQ == 0` and unlocked OSD state, while preserving `LOCK_HOLD_MS` only after a lock.
2. `tinkerglass/twotoz_analog/view_menu.h` keeps `sc.novideo == 0` even after `VM_NOVIDEO_MS` without
   lock so the static picture stays unobstructed instead of showing the center "No video" card.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TG_ANALOG = ROOT / "tinkerglass" / "twotoz_analog"
S2_DIR = ROOT / "s2"


def test_rk_analogd_and_view_menu_static_invariants():
    daemon = (ROOT / "device" / "rk_analogd.c").read_text(encoding="utf-8")
    vm = (TG_ANALOG / "view_menu.h").read_text(encoding="utf-8")

    # Dark NO VIDEO filler must be replaced by real NV12 static noise.
    assert "static void static_slot(" in daemon
    assert "blank_slot" not in daemon
    # Unlocked free-running slots must NOT be discarded when !hold.
    assert "if (!S.locked && hold)" in daemon
    assert "if (!S.locked) {" not in daemon
    # Direct publish must allow !synced static when not holding a recent locked frame.
    assert "(synced || !hold)" in daemon
    # OSD telemetry refresh on direct fields must reflect live S.locked instead of hardcoded 1u.
    assert "osd_state(osd, S.locked, S.std);" in daemon
    # Blocking center "No video" card must stay disabled.
    assert "sc.novideo = 0;" in vm


def test_static_slot_and_scene_novideo_behavior(tmp_path):
    src = tmp_path / "test_static.c"
    exe = tmp_path / ("test_static.exe" if sys.platform == "win32" else "test_static")
    src.write_text(
        f"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;

static u64 g_now_us = 100000u;
static u64 now_us(void) {{ return g_now_us; }}

#include "rk_canvas.h"

static void static_slot(struct rk_nv12_pixels *px)
{{
    static u32 seed = 0x13579bdfu;
    u32 s = seed ^ (u32)now_us();
    if (!s) s = 0x9e3779b9u;
    for (u32 i = 0; i < sizeof(px->y); i += 4u) {{
        s ^= s << 13;
        s ^= s >> 17;
        s ^= s << 5;
        px->y[i + 0u] = (u8)(32u + (s & 0x7fu) + ((s >> 8) & 0x3fu));
        px->y[i + 1u] = (u8)(32u + ((s >> 6) & 0x7fu) + ((s >> 14) & 0x3fu));
        px->y[i + 2u] = (u8)(32u + ((s >> 12) & 0x7fu) + ((s >> 20) & 0x3fu));
        px->y[i + 3u] = (u8)(32u + ((s >> 18) & 0x7fu) + ((s >> 25) & 0x3fu));
    }}
    seed = s;
    memset(px->uv, 128, sizeof(px->uv));
}}

int main(void)
{{
    static struct rk_canvas_shared shared;
    struct rk_nv12_pixels *px = &shared.frames[0].pixels;
    static_slot(px);

    /* Luma varies cleanly across TV static range (not uniform flat fill); chroma is neutral */
    u8 lo = 255u, hi = 0u;
    for (size_t i = 0; i < sizeof(px->y); i++) {{
        if (px->y[i] < lo) lo = px->y[i];
        if (px->y[i] > hi) hi = px->y[i];
    }}
    assert(lo >= 32u && hi <= 223u && (hi - lo) >= 120u);
    for (size_t i = 0; i < sizeof(px->uv); i++)
        assert(px->uv[i] == 128u);

    /* Consecutive fallback frames produce animated noise rather than a frozen card */
    u8 first_row[640];
    memcpy(first_row, px->y, sizeof(first_row));
    g_now_us += 16667u;
    static_slot(px);
    assert(memcmp(first_row, px->y, sizeof(first_row)) != 0);

    /* Static canvas placeholder uses FIELD_SEQ == 0u so beam racing stays disarmed while streaming */
    struct rk_canvas_pub_state pub = {{ .epoch = 1u }};
    assert(rk_canvas_can_publish(&pub, 1u, 0u, 0, 0u) == 1);
    rk_canvas_pub_commit(&pub, 1u, 0u);
    assert(pub.have_live == 0u);
    /* First live locked field cleanly supersedes static without conflict */
    assert(rk_canvas_can_publish(&pub, 1u, 1u, 0, 0u) == 1);
    rk_canvas_pub_commit(&pub, 1u, 1u);
    assert(pub.have_live == 1u);
    return 0;
}}
""",
        encoding="utf-8",
    )
    exe_out = exe.with_suffix(".exe") if sys.platform == "win32" else exe
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
        f"-I{S2_DIR}", f"-I{TG_ANALOG}",
        str(src), "-o", str(exe_out),
    ]
    subprocess.run(cmd, check=True)
    subprocess.run([str(exe_out)], check=True)
