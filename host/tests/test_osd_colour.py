"""Picture Auto: no rainbow on the flight controller's OSD (rk_pq_chroma_frame). Host-tested:
an interlaced NTSC composite, whose subcarrier turns half a cycle a frame, as a camera's does."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import neon_regress as nr
from raven_analog import picture_bench as pb

FIELDS = 9
HALF_LINE = nr.FS / 15734.2657 / 2


def picture(osd=True, at=0):
    """Grey with thin coloured objects `at` columns along; over it black-outlined white strokes: upright
    and slanted, one OSD pixel a line (half a subcarrier cycle: the worst case)."""
    a = np.full((480, 720, 3), 0.45)
    for i, c in enumerate([(.8, .1, .1), (.1, .2, .8), (.8, .7, .1), (.1, .5, .1)]):
        x = 60 + 60 * i + at
        a[280:420, x:x + 14] = c
    if osd:
        white = np.zeros((240, 360), bool)
        for y in range(40, 52):
            for k in range(6):
                white[y, 60 + 40 * k] = True
                white[y, 80 + 40 * k + y - 40] = True
        black = np.zeros_like(white)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                black |= np.roll(white, (dy, dx), (0, 1))
        big = lambda m: m.repeat(2, 0).repeat(2, 1)
        a[big(black)] = 0
        a[big(white)] = 1
    return a


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    return pb.build(tmp_path_factory.mktemp("osd"))


def decode(exe, tmp, bb):
    (tmp / "in.fm8").write_bytes(nr.to_fm_s8(bb).view(np.uint8).tobytes())
    rows, _ = pb.decode(exe, tmp / "in.fm8", tmp / "out.bin", "pq=1", "out=nv12")
    return np.array([[rows[(f, r)] for r in range(20, 220)] for f in range(FIELDS - 1)], float).transpose(2, 0, 1, 3)


def test_white_characters_are_white(exe, tmp_path):
    y, u, v = decode(exe, tmp_path, pb.ntsc_interlaced(picture(), FIELDS))
    osd = np.s_[:, 14:34, 90:560]                     # the strokes
    colour = np.sqrt(((u[osd] - 128) ** 2 + (v[osd] - 128) ** 2).mean((1, 2)) / 2)
    white = np.sort(y[osd].reshape(len(y), -1), axis=1)[:, -200:].mean(1)
    # the first frame has nothing to compare with: the picture without this step
    assert colour[0] > 6 and colour[2:].max() < 0.5 * colour[:2].min(), colour
    # the false colour was taken out of the luma too: a thin stroke is whiter without it
    assert white[2:].min() > white[:2].max() + 15, white


def test_moving_colour_keeps_its_colour(exe, tmp_path):
    """Each moving field against the same field of a still picture: no trail, no grey."""
    n = [int(round(f * 525 * HALF_LINE)) for f in range(FIELDS + 1)]
    for step in (3, 14, 60):                          # 60: the next colour takes the place of this one
        still = [pb.ntsc_interlaced(picture(False, step * f), FIELDS) for f in range(FIELDS)]
        moving = np.concatenate([still[f][n[f]:n[f + 1]] for f in range(FIELDS)])
        got = decode(exe, tmp_path, moving)
        want = decode(exe, tmp_path, still[6])
        d = got[1:, 6] - want[1:, 6]
        rms = np.sqrt((d ** 2).mean())
        size = np.sqrt(((want[1:, 6] - 128) ** 2).mean())
        assert rms < 0.05 * size, (step, rms, size)
