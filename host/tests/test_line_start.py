"""The picture stage's line start (rk_hp_edge, rk_hp_line) and the field's height (rk_field_parity): a straight
upright bar stays straight and still, and no field hops.

The camera here is a real one where it matters: its lines start between two samples, its clock is
31 ppm off ours, and its V-sync is the simple kind without equalizing pulses. v0.1.13 failed all
of these: the bar moved 0.60 px (rms, of a 1440 wide picture) on a clean signal and 1.36 px at 10 dB.
"""
import subprocess

import numpy as np
import pytest

from raven_analog import neon_regress as nr

US, W, FIELDS = nr.FS * 1e-6, 640, 16


def camera(pal, ppm=31.0, sky=False):
    """sky: every other 40 rows are white up to the right edge."""
    line = nr.FS / (15625.0 if pal else 15734.2657) * (1 + ppm * 1e-6)
    half = (625 if pal else 525) / 2
    out = np.full(int(FIELDS * half * line), nr.BLANK, np.float32)

    def pulse(at, a, b, level):
        i0, i1 = int(max(0, at + a * US - 8)), int(min(len(out), at + b * US + 8))
        if i1 > i0:
            t = np.arange(i0, i1) - at
            out[i0:i1] += (level - nr.BLANK) * 0.25 * (1 + np.tanh((t - a * US) / 1.2)) * (1 + np.tanh((b * US - t) / 1.2))

    for k in range(FIELDS):
        top = k * half * line
        for h in range(6):
            pulse(top + h * line / 2, 0, 27.0, nr.SYNC)
        j = int(np.ceil(k * half + 3 - 1e-6))
        while j * line < top + half * line - 1e-3:
            pulse(j * line, 0, 4.7, nr.SYNC)
            if j * line - top > 18 * line:
                pulse(j * line, 25.0, 40.0, nr.WHITE)
                if sky and int(j - k * half - 20) // 40 % 2:
                    pulse(j * line, 48.0, 62.0, nr.WHITE)
            j += 1
    return out


def bar_centres(rows):
    """Per row the bar's middle, in pixels of a 1440 wide picture."""
    out = []
    for y in rows:
        mid = (np.median(y[40:150]) + np.median(y[230:340])) / 2
        ends = []
        for a, b, sign in ((160, 220, 1), (340, 400, -1)):
            q = (y[a:b] - mid) * sign
            z = np.where((q[:-1] < 0) & (q[1:] >= 0))[0]
            k = z[len(z) // 2]
            ends.append(a + k + q[k] / (q[k] - q[k + 1]))
        out.append(sum(ends) / 2 * 1440 / W)
    return np.array(out)


@pytest.mark.parametrize("pal", [False, True])
def test_an_upright_bar_does_not_wave_and_no_field_hops(tmp_path, pal):
    exe, video = nr.build_host(tmp_path), camera(pal)
    for cnr, most in ((None, 0.15), (14.0, 0.35), (10.0, 0.5)):
        src, dump = tmp_path / "in.fm8", tmp_path / "rows.bin"
        fm = nr.to_fm_s8(video) if cnr is None else nr.through_channel(video, cnr, seed=7)
        fm.view(np.uint8).tofile(src)
        r = subprocess.run([str(exe), f"in={src}", "color=0", f"std={'pal' if pal else 'ntsc'}", "pq=1",
                            f"dump={dump}"], capture_output=True, text=True, check=True)
        raw = np.fromfile(dump, np.uint32).reshape(-1, W + 2)
        field, row = raw[:, 0].astype(int), raw[:, 1].astype(int)
        use = (field >= field.min() + 5) & (row > 5) & (row < 230)
        at = bar_centres((raw[use, 2:] & 255).astype(float))
        assert np.std(at) < most, (cnr, np.std(at))
        # every second field begins mid-line: its rows are half a line later, so lower, than the others'
        shifts = [int(line.split("vshift=")[1].split()[0]) for line in r.stdout.splitlines() if line.startswith("field ")]
        assert shifts[4:] == [1 if f % 2 else -1 for f in range(len(shifts))][4:], (cnr, shifts)


def test_what_the_picture_shows_does_not_bend_it(tmp_path):
    """A bright right side, on a link that lets the mean level sag in 2 ms (AC coupling). v0.1.13 bent
    the bar by 5 px between dark and bright rows."""
    video = camera(False, sky=True)
    blocks = video[:len(video) // 64 * 64].reshape(-1, 64)
    level, mean, keep = float(video.mean()), blocks.mean(1), 1 - 64 / (2e-3 * nr.FS)
    sag = np.empty_like(mean)
    for i, m in enumerate(mean):
        level = m + (level - m) * keep
        sag[i] = level
    src, dump = tmp_path / "in.fm8", tmp_path / "rows.bin"
    nr.to_fm_s8((blocks - sag[:, None] + video.mean()).reshape(-1)).view(np.uint8).tofile(src)
    subprocess.run([str(nr.build_host(tmp_path)), f"in={src}", "color=0", "std=ntsc", "pq=1", f"dump={dump}"],
                   capture_output=True, check=True)
    raw = np.fromfile(dump, np.uint32).reshape(-1, W + 2)
    use = (raw[:, 0] >= raw[:, 0].min() + 6) & (raw[:, 1] > 4) & (raw[:, 1] < 230)
    row, at = raw[use, 1], bar_centres((raw[use, 2:] & 255).astype(float))
    rows = np.array([at[row == r].mean() for r in range(5, 230)])
    assert rows.max() - rows.min() < 0.5, rows.max() - rows.min()


def test_noise_pushes_no_line_sideways(tmp_path):
    """At 8 dB an H-sync edge is now and then 8 to 40 samples off: the line stays with its neighbours."""
    from raven_analog import picture_bench as pb
    bars = np.repeat(np.random.default_rng(4).uniform(0.15, 0.85, 36), 20)
    bb = pb.ntsc(np.repeat(np.tile(bars, (240, 1))[:, :, None], 3, 2), 20)
    (tmp_path / "in.fm8").write_bytes(nr.through_channel(bb, 8, seed=5).view(np.uint8).tobytes())
    rows, _ = pb.decode(pb.build(tmp_path), tmp_path / "in.fm8", tmp_path / "out.bin", "pq=1")
    y = np.array([v[0] for (field, _), v in rows.items() if 6 <= field < 18], float)
    y -= y.mean(1, keepdims=True)
    still = np.median(y, 0)
    match = [(y[:, 40:600] * still[40 + d:600 + d]).sum(1) / np.linalg.norm(still[40 + d:600 + d]) for d in range(-30, 31)]
    off = abs(np.argmax(match, 0) - 30)
    assert len(y) > 2800 and (off >= 3).sum() == 0, np.bincount(off)
