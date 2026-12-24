"""The picture stage's line start (rk_hp_line) and the field's height (rk_field_parity): a straight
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


def camera(pal, ppm=31.0):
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
        shifts = {line.split("vshift=")[1].split()[0] for line in r.stdout.splitlines()[4:] if line.startswith("field ")}
        assert shifts == {"0"}, (cnr, shifts)
