# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hook's stream loop on a simulated Sparrow2 (data/stream_loop_check.c).

run_iq_stream_blk and its CP queue are cut from the sources and built for a 32-bit host; the DMA
pointer, the CP and the USB write share one virtual clock. Every block sent is checked: header,
order, level, the position the gain loop gets, and each byte. The costs are a model: they say the
loop is right when it is ahead, behind or resyncing, not that real goggles keep up.
"""
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from raven_analog import profiles

ROOT = Path(__file__).resolve().parents[2]
S2 = ROOT / "s2"
STANDARD, HIGH, FULL, STANDARD_20 = 0, 1, 2, 3
KIB32, KIB16, KIB8, KIB4 = 0, 1, 2, 3
STARTS = 6     # fresh windows of ~102 ms (the simulated search hold) until 600 ms are over
CP = {STANDARD: 14000, STANDARD_20: 19500, HIGH: 19500, FULL: 12800}   # cycles per 1024 samples


def _cut(text, start, end):
    at = text.index(start)
    return text[at:text.index(end, at)]


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    pytest.importorskip("ziglang")
    if sys.platform not in ("win32", "linux"):
        pytest.skip("needs a 32-bit Windows or Linux target")
    d = tmp_path_factory.mktemp("stream_loop")
    hook = (S2 / "rk_s2_hook.c").read_text(encoding="utf-8")
    cache = (S2 / "rk_m7_cache.h").read_text(encoding="utf-8")
    parts = {
        "stream_loop_hdr.inc": _cut(hook, "#define RK_BLK_MAGIC", "_Static_assert(RK_FM_BLOCK_MAX")
        + _cut(hook, "#define RK_FMT_FM_S8", "_Static_assert(sizeof(struct rk_blk_hdr)")
        + _cut(hook, "static inline uint32_t rk_log2q3", "\n}\n") + "\n}\n",
        "stream_loop_prof.inc": _cut(cache, "#define RK_DEMCR", "static void rk_dcache_all"),
        "stream_loop.inc": _cut(hook, "struct rk_dma_cursor {", "/* IQ8X4 needs no format word")
        + _cut(hook, "/* the block stream between requests", "RK_COLD static void do_scan_ch"),
        "rk_ring_gen.h": profiles.load("g3_1600").ring_header(),
    }
    for name, text in parts.items():
        (d / name).write_text(text, encoding="utf-8")
    exe = d / ("sim.exe" if sys.platform == "win32" else "sim")
    target = "x86-windows-gnu" if sys.platform == "win32" else "x86-linux-musl"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", target, "-O2",
                    "-fno-strict-aliasing", "-Wall", "-Wno-unused-function", "-Wno-unused-variable",
                    f"-I{d}", f"-I{S2}", f"-I{S2 / 'demods' / 'fm_quad'}", "-o", str(exe),
                    str(ROOT / "host" / "tests" / "data" / "stream_loop_check.c")], check=True)

    def run(rate, block, send, blocks=1500, jitter=40000, refuse=0, pause_us=0):
        out = subprocess.run([str(exe), *map(str, (rate, block, CP[rate], 7900, send, blocks, jitter, refuse, pause_us))],
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stdout + out.stderr
        got = dict(kv.split("=") for kv in out.stdout.split())
        assert got["bad"] == "0" and got["blank"] == "0" and got["restarts"] == "0", out.stdout
        assert int(got["blocks"]) >= blocks
        assert got["windows"] == str(min(refuse + 1, STARTS) if refuse else 1), out.stdout
        return float(got["lost"].rstrip("%"))
    return run


def test_every_block_is_right_whatever_the_load(sim):
    cases = [(r, b, s) for r in CP for b in (KIB32, KIB16, KIB8, KIB4) for s in (20000, 160000, 400000)]
    with ThreadPoolExecutor(4) as pool:
        lost = dict(zip(cases, pool.map(lambda c: sim(*c), cases)))
    assert max(lost.values()) > 5      # the resync path ran
    assert min(lost.values()) == 0


def test_the_cp_works_through_the_usb_write(sim):
    """216k cycles outside the CP and phase work per 16 KiB block is the value at which the loop
    without the queue lost ~13 % at High and ~28 % at Full (measured on a G3: ~9 % and ~25 %)."""
    assert sim(STANDARD, KIB16, 216000) == 0
    assert sim(HIGH, KIB16, 216000) == 0
    assert sim(FULL, KIB16, 216000) < 15
    assert sim(FULL, KIB32, 280000) < 1


def test_a_start_without_fast_gain_opens_another_window(sim):
    """And still streams, every block right, when no window will do."""
    for rate in CP:
        assert sim(rate, KIB16, 20000, refuse=1) == 0
    assert sim(STANDARD, KIB16, 20000, refuse=1000) == 0


def test_a_gain_write_between_requests_does_not_start_the_stream_over(sim):
    """The ring laps while rk_analogd's write is on the wire: a marked gap, no new start."""
    for rate in CP:
        for pause in (1000, 4000, 9000, 40000):
            # 128 blocks of 16 KiB are 68 ms (Full), 102 (High) or 136 (Standard)
            assert sim(rate, KIB16, 20000, pause_us=pause) < 100 * (pause + 4000) / (pause + 4000 + 66000)
