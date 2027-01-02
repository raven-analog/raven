"""docs/PICTURE-PLAN.md: the noise-adaptive picture modes on a photo through the FM channel model
(raven_analog.picture_bench). Host-tested: synthetic channel, not a recording."""
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import neon_regress as nr
from raven_analog import picture_bench as pb


@pytest.fixture(scope="module")
def bench(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("pq")
    exe = pb.build(tmp)
    rgb = pb.load_image(pb.IMAGE)
    bb = pb.ntsc(rgb)
    clean = tmp / "clean.fm8"
    nr.to_fm_s8(bb).view(np.uint8).tofile(clean)
    ref, _ = pb.decode(exe, clean, tmp / "ref.bin", "pq=0")
    shift = pb.align(rgb, ref)
    tru = pb.truth(rgb, shift)
    cal = pb.fit(tru, ref)
    inputs = {}
    for cnr in (40, 24, 16, 10):
        f = tmp / f"cnr{cnr}.fm8"
        nr.through_channel(bb, cnr, seed=7).view(np.uint8).tofile(f)
        inputs[cnr] = f
    return {"exe": exe, "tmp": tmp, "truth": tru, "cal": cal, "inputs": inputs, "shift": shift}


def run(bench, cnr, *args):
    rows, stats = pb.decode(bench["exe"], bench["inputs"][cnr], bench["tmp"] / "dec.bin", *args)
    return rows, stats, pb.score_truth(bench["truth"], rows, bench["cal"])


def test_auto_is_never_worse_than_sharp_and_much_better_when_noisy(bench):
    gains = {}
    for cnr in (40, 24, 16, 10):
        _, _, (sy, sc) = run(bench, cnr, "pq=0")
        _, _, (ay, ac) = run(bench, cnr, "pq=1")
        assert ay >= sy - 0.1 and ac >= sc - 0.1, (cnr, sy, sc, ay, ac)
        gains[cnr] = (ay - sy, ac - sc)
    # measured 2026-12-13: +4.3 / +10.2 dB at 16 dB CNR, +5.4 / +7.6 dB at 10 dB
    assert gains[16][0] > 3.0 and gains[16][1] > 6.0, gains
    assert gains[10][0] > 4.0 and gains[10][1] > 5.0, gains


def test_the_meter_follows_the_noise_and_a_clean_signal_gets_nothing_extra(bench):
    snr, level = {}, {}
    for cnr in (40, 24, 16, 10):
        _, stats, _ = run(bench, cnr, "pq=1")
        last = stats[max(stats)]
        level[cnr], snr[cnr] = last[0], last[1]
    assert snr[40] > snr[24] > snr[16] > snr[10], snr
    assert level[40] == 0, level
    assert level[10] >= 250 and level[16] > level[24] > level[40], level


@pytest.mark.parametrize("ms, cnr", [(.3, -12), (3, -12), (3, 6)])
def test_a_burst_of_static_does_not_soften_the_picture(bench, ms, cnr):
    """A few spoiled lines are not a weak signal: Auto went from level 42 to 149 for 0.7 s. A signal
    that really gets weaker is still followed within a few fields."""
    bb, field = pb.ntsc(pb.load_image(pb.IMAGE), 16), int(262 * nr.FS / 15734.2657)
    at, noise = int(8.4 * field), np.full(len(bb), 34.0)
    noise[at:at + int(ms * 1e-3 * nr.FS)] = cnr
    drop = np.where(np.arange(len(bb)) < at, 34.0, 16.0)
    level = []
    for name, n in (("burst", noise), ("drop", drop)):
        f = bench["tmp"] / f"{name}.fm8"
        nr.through_channel(bb, n, seed=3).view(np.uint8).tofile(f)
        _, stats = pb.decode(bench["exe"], f, bench["tmp"] / "dec.bin", "pq=1")
        level.append([stats[i][0] for i in sorted(stats)])
    burst, drop = level
    assert max(burst[8:]) <= burst[7] + 8, burst
    assert drop[12] > 200, drop


def test_auto_reduces_grain_and_clean_colour_error(bench):
    # Same fixture, seed and calibration as v0.1.04 (38.36 C, 32.15 and 28.07 Y).
    assert run(bench, 40, "pq=1")[2][1] > 38.7
    assert run(bench, 16, "pq=1")[2][0] > 32.8
    assert run(bench, 10, "pq=1")[2][0] > 30.0


def test_vertical_filter_edges_and_discontinuities(tmp_path):
    src = tmp_path / "vertical.c"
    src.write_text(r'''
#include <assert.h>
#include <string.h>
#include "rk_cvbs_demod.c"

int main(void)
{
    uint8_t y[CVBS_OUT_W], prev[CVBS_OUT_W];
    for (int x = 0; x < CVBS_OUT_W; x++) prev[x] = (uint8_t)x;
    for (int t = 4; t <= 24; t++) {
        for (int value = 0; value < 256; value++) {
            memset(y, value, sizeof y);
            rk_pq_blend_y(y, prev, t);
            for (int x = 0; x < CVBS_OUT_W; x++) {
                int diff = __builtin_abs(value - prev[x]);
                int delta = diff >= 2*t ? 0 : (diff <= t ? diff : 2*t - diff) / 2;
                assert(y[x] == value + (prev[x] < value ? -delta : delta));
            }
        }
    }
    struct rk_line_rec r = {0};
    for (int step = 0; step < 5; step++) {
        r.v.row = step == 4 ? 6 : (unsigned)step;
        r.v.frames_completed = step >= 2;
        r.valid = step >= 3 ? 100 : 0;
        memset(y, 100 + 8*step, sizeof y);
        rk_pq_vertical_y(y, &r, 256);
        /* Blend adjacent lines only. A new field, a gap and a skipped row reset history. */
        assert(y[0] == (step == 1 ? 104 : 100 + 8*step));
    }
    return 0;
}
''', encoding="utf-8")
    cc = [sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG",
          f"-I{nr.OPENDJI}", f"-I{nr.DEVICE}", str(src)]
    exe = tmp_path / ("vertical.exe" if sys.platform == "win32" else "vertical")
    subprocess.run([*cc, "-o", exe], check=True)
    subprocess.run([exe], check=True)
    if qemu := shutil.which("qemu-aarch64"):
        arm = tmp_path / "vertical-arm"
        subprocess.run([*cc, "-target", "aarch64-linux-musl", "-static", "-o", arm], check=True)
        subprocess.run([qemu, arm], check=True)


def test_rescue_is_grey_and_sharp_is_the_old_decoder(bench):
    rows, _, _ = run(bench, 16, "pq=2")
    assert all((u == 128).all() and (v == 128).all() for f, (y, u, v) in rows.items() if f[0] >= pb.SETTLE)
    # pq=0 is the harness default the goldens were recorded with: no argument, same pixels
    a, _, _ = run(bench, 16, "pq=0")
    b, _, _ = run(bench, 16)
    assert a.keys() == b.keys() and all((a[k][i] == b[k][i]).all() for k in a for i in range(3))


def test_auto_does_not_depend_on_how_the_stream_is_cut(bench):
    out = []
    for args in ([], ["split=5"], ["blk=4000"], ["blk=16352"]):
        r = subprocess.run([str(bench["exe"]), f"in={bench['inputs'][16]}", "std=ntsc", "pq=1", *args],
                           capture_output=True, text=True, timeout=600)
        assert r.returncode == 0, r.stderr
        out.append([line.split(" nv12")[0] for line in r.stdout.splitlines() if line.startswith("field ")])
    assert out[0] and all(fields == out[0] for fields in out[1:])


def _edge_rows(bench, cnr):
    """Interlaced NTSC with a soft horizontal edge -> per field (50 % crossing row, vshift)."""
    r = np.arange(480)
    frame = np.repeat((0.1 + 0.8 / (1 + np.exp(-(r - 240.5) / 2.0)))[:, None], 720, 1)
    bb = pb.ntsc_interlaced(frame, 10)
    f = bench["tmp"] / f"il{cnr}.fm8"
    (nr.through_channel(bb, cnr, seed=5) if cnr else nr.to_fm_s8(bb)).view(np.uint8).tofile(f)
    got, shifts = pb.field_shifts(bench["exe"], f, bench["tmp"] / "il.bin")
    out = []
    for field in range(3, len(shifts)):
        rows = sorted(k for ff, k in got if ff == field)
        y = np.array([got[(field, k)][150:490].mean() for k in rows])
        t = (y - np.median(y[40:90])) / (np.median(y[160:220]) - np.median(y[40:90]))
        i = [i for i in np.nonzero((t[:-1] < 0.5) & (t[1:] >= 0.5))[0] if 100 < i < 140][0]
        out.append((rows[i] + (0.5 - t[i]) / (t[i + 1] - t[i]), shifts[field]))
    return out


@pytest.mark.parametrize("cnr", [0, 12])
def test_interlaced_fields_land_on_the_same_height_after_the_parity_shift(bench, cnr):
    """The two fields of a frame see a horizontal edge half a field line apart; the decoder's
    vshift (quarter lines, alternating -1 / +1) moves each half way, so drawn they agree."""
    res = _edge_rows(bench, cnr)
    raw = [c for c, _ in res]
    drawn = [c + s / 4 for c, s in res]
    assert sorted({s for _, s in res}) == [-1, 1]
    assert 0.35 < max(raw) - min(raw) < 0.65
    assert max(drawn) - min(drawn) < 0.1


def test_a_progressive_source_gets_no_parity_shift(bench):
    _, shifts = pb.field_shifts(bench["exe"], bench["inputs"][40], bench["tmp"] / "p.bin")
    assert set(shifts) == {0}


def _hresponse(bench, k, *args):
    """A grey sine of k cycles per active line, clean: the decoded luma amplitude over the
    source's (truth() at the decoder's own delay)."""
    c = np.arange(720)
    rgb = np.repeat(np.repeat((0.5 + 0.3 * np.sin(2 * np.pi * k * c / 720))[None, :], 240, 0)[..., None], 3, 2)
    f = bench["tmp"] / f"sine{k}.fm8"
    nr.to_fm_s8(pb.ntsc(rgb, 6)).view(np.uint8).tofile(f)
    got, _ = pb.decode(bench["exe"], f, bench["tmp"] / "sine.bin", *args)
    tru = pb.truth(rgb, bench["shift"])
    ty = np.mean([tru[r][0] for r in range(40, 200)], 0)[40:600]
    gy = np.mean([got[key][0].astype(float) for key in got if key[0] >= 3 and 40 <= key[1] < 200], 0)[40:600]
    return np.std(gy) / np.std(ty)


def test_auto_keeps_the_luma_detail_the_notch_took(bench):
    """docs/PICTURE-PLAN.md: Sharp's luma is a notch at the subcarrier (cos^2: 0.31 at 2.5 MHz);
    Auto subtracts the burst-locked colour instead and keeps the luma band on a clean field."""
    sharp, auto = _hresponse(bench, 130, "pq=0"), _hresponse(bench, 130, "pq=1")
    assert sharp < 0.4
    # the bench starts every line on a whole sample, a camera does not: the decoder draws the lines
    # where they are due, so the mean of the rows loses a little here (0.92 with v0.1.13)
    assert auto > 0.85
    # at the subcarrier itself luma is still taken for colour (no dot crawl)
    assert _hresponse(bench, 190, "pq=1") < 0.2
