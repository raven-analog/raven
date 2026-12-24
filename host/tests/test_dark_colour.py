"""Picture Auto: colour grain in dark areas (rk_dark_chroma). Host-tested: synthetic channel."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import neon_regress as nr
from raven_analog import picture_bench as pb

FIELDS = 8
LINE = nr.FS / 15734.2657


def scene(step=0, light=0.12):
    """A dim photo with dim colour patches, moved `step` columns a field, as composite."""
    rgb = pb.load_image(pb.IMAGE) * light
    if light < 1:
        for i, c in enumerate([(1, .2, .2), (.2, 1, .2), (.2, .3, 1), (1, .9, .2), (.5, .5, .5), (1, .6, .4)]):
            rgb[150:200, 60 + i * 100:140 + i * 100] = np.array(c) * 0.18
    if not step:
        return pb.ntsc(rgb, FIELDS)
    return np.concatenate([pb.ntsc(np.roll(rgb, step * f, axis=1), f + 1)[int(round(f * 262 * LINE)):]
                           for f in range(FIELDS)])


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    return pb.build(tmp_path_factory.mktemp("dark"))


def decode(exe, tmp, fm, *args):
    (tmp / "in.fm8").write_bytes(fm.view(np.uint8).tobytes())
    rows, _ = pb.decode(exe, tmp / "in.fm8", tmp / "out.bin", "pq=1", "out=nv12", *args)
    return np.array([[rows[(f, r)] for r in range(8, 232)] for f in range(4, 7)], float).transpose(2, 0, 1, 3)[..., 16:-16]


def errors(clean, got):
    """Chroma error on dark grey, on dark colour, and how much of that colour is left."""
    c, g = clean[1:] - 128, got[1:] - 128
    size, dark = np.hypot(*c), clean[0] < 48
    grey, colour = dark & (size < 3), dark & (size > 8)
    left = (c * g).sum(0)[colour].sum() / (size[colour] ** 2).sum()
    return (np.sqrt(((g - c) ** 2).sum(0)[grey].mean() / 2),
            np.sqrt(((g - left * c) ** 2).sum(0)[colour].mean() / 2), left)


@pytest.mark.parametrize("step,cnr,grey,kept", [(0, 26, 0.65, 0.97), (0, 18, 0.55, 0.93), (16, 26, 0.75, 0.95), (16, 18, 0.65, 0.78)])
def test_less_grain_in_the_dark_and_the_colour_stays(exe, tmp_path, step, cnr, grey, kept):
    bb = scene(step)
    clean = decode(exe, tmp_path, nr.to_fm_s8(bb), "dark=0")
    noisy = nr.through_channel(bb, cnr, seed=7)
    off, on = (decode(exe, tmp_path, noisy, f"dark={k}") for k in (0, 1))
    assert (off[0] == on[0]).all()                   # luma: not a byte
    a, b = errors(clean, off), errors(clean, on)
    assert b[0] < grey * a[0] and b[1] < a[1] and b[2] > kept * a[2], (a, b)


def test_a_clean_or_a_light_picture_keeps_its_bytes(exe, tmp_path):
    fm = nr.to_fm_s8(scene())
    assert (decode(exe, tmp_path, fm, "dark=0") == decode(exe, tmp_path, fm, "dark=1")).all()
    fm = nr.through_channel(scene(light=1), 18, seed=7)
    off, on = (decode(exe, tmp_path, fm, f"dark={k}") for k in (0, 1))
    light = off[0] >= 112
    assert light.sum() > 10000 and (off[:, light] == on[:, light]).all()
