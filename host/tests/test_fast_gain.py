"""The hook's fast gain (s2/rk_fast_gain.h), run on the PC: the same header the Sparrow2 hook
builds, driven with block levels as the FM_S8 headers carry them (16 log2 amplitude)."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
N = 32736          # input samples in one FM_S8 block (32 KiB minus the header)

DRIVER = r'''
#include <stdio.h>
#define RK_FAST_GAIN_LEGACY_REFERENCE 1
#include "rk_fast_gain.h"
int main(void)
{
    struct rk_fastgain g;
    int min, max;
    unsigned n, lv;
    if (scanf("%d %d %u", &min, &max, &n) != 3) return 1;
    rk_fastgain_init(&g, min, max);
    while (scanf("%u", &lv) == 1) {
        int by = rk_fastgain_block(&g, n, lv);
        printf("%d %d\n", by, g.d);
    }
    return 0;
}
'''


@pytest.fixture(scope="module")
def fastgain(tmp_path_factory):
    d = tmp_path_factory.mktemp("fg")
    (d / "fg.c").write_text(DRIVER)
    exe = d / "fg"
    r = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Werror",
                        f"-I{ROOT / 's2'}", "-o", str(exe), str(d / "fg.c")], capture_output=True, text=True)
    if r.returncode and "No module named ziglang" in r.stderr:
        pytest.skip("ziglang not installed")
    assert r.returncode == 0, r.stderr

    def run(levels, lo=-10, hi=30):
        out = subprocess.run([str(exe)], input=f"{lo} {hi} {N}\n" + " ".join(map(str, levels)),
                             capture_output=True, text=True, check=True).stdout.split("\n")
        return [tuple(map(int, line.split())) for line in out if line]
    return run


def test_clipping_turns_down_at_once(fastgain):
    # at the chip's limit: 12 dB (6 steps) in the first block; near it: 6 dB
    assert fastgain([171])[0] == (6, 6)
    assert fastgain([167])[0] == (3, 3)
    # just under the top for one block (2.1 ms > 2 ms): one step
    assert fastgain([165])[0] == (1, 1)


def test_a_steady_signal_in_the_window_holds(fastgain):
    assert all(by == 0 for by, _ in fastgain([160] * 500))


def test_a_fade_does_not_raise_the_gain(fastgain):
    # 7 blocks (~15 ms) low, then back: under the 16 ms wait, no change
    seq = ([160] * 10 + [130] * 7) * 20
    assert all(by == 0 for by, _ in fastgain(seq))


def test_a_long_low_signal_raises_it_step_by_step_within_the_limits(fastgain):
    out = fastgain([140] * 200, lo=-10)
    first = next(i for i, (by, _) in enumerate(out) if by)
    assert first == 8                      # (16 + 2) ms of low blocks before the first step
    assert all(by in (0, -1) for by, _ in out)
    assert out[-1][1] == -10               # stops at the window's limit
    # far too low: two steps at a time
    assert fastgain([100] * 12)[-4:][0][0] in (-2, 0)
    assert min(by for by, _ in fastgain([100] * 40)) == -2


def test_it_never_leaves_the_table(fastgain):
    out = fastgain([171] * 20, lo=0, hi=8)
    assert out[-1][1] == 8 and all(0 <= d <= 8 for _, d in out)


def test_real_adc_clip_probe_catches_short_burst_under_mean_lv(tmp_path):
    """P1: real ADC peak/clip probes catch short clip bursts even when block-mean lv < RK_FG_TOP."""
    src = tmp_path / "fg_ex.c"
    exe = tmp_path / ("fg_ex.exe" if sys.platform == "win32" else "fg_ex")
    src.write_text(r'''
#include <assert.h>
#define RK_FAST_GAIN_LEGACY_REFERENCE 1
#include "rk_fast_gain.h"
int main(void) {
    struct rk_fastgain g;
    rk_fastgain_init(&g, -10, 30);
    /* Clean mid-level 8-bit IQ8X4 signal (lv=158, peak=80/127, no clip) holds steady */
    assert(rk_fastgain_block_ex(&g, 32736u, 158u, 0u, 80u) == 0);
    /* Short clip burst: block mean lv=158 is below RK_FG_TOP(167), but 1 clipped probe triggers 6 dB down */
    assert(rk_fastgain_block_ex(&g, 32736u, 158u, 1u, 122u) == 3);
    /* Severe clip burst (>= 3 clipped probes or peak >= 126) triggers 12 dB down even at lv=150 */
    assert(rk_fastgain_block_ex(&g, 32736u, 150u, 3u, 127u) == 6);
    assert(g.d == 9);
    /* Low signal without clipping (peak=20/127) still steps up */
    int moved_up = 0;
    for (int i = 0; i < 30; i++) {
        if (rk_fastgain_block_ex(&g, 32736u, 120u, 0u, 20u) < 0) moved_up = 1;
    }
    assert(moved_up == 1);
    return 0;
}
''')
    r = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-Wall", "-Wextra", "-Werror",
                        f"-I{ROOT / 's2'}", "-o", str(exe), str(src)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
