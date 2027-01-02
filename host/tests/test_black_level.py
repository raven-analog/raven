"""NTSC: black is the camera's own (rk_black_field), not always 7.5 % above blanking. Host-tested."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import neon_regress as nr
from raven_analog import picture_bench as pb

LINE = nr.FS / 15734.2657


def bars(floor, extra=()):
    """Eight dim bars 1.5 IRE apart from `floor` up, in IRE above blanking; `extra`: (row, height, IRE)."""
    im = np.zeros((240, 720, 3))
    for i in range(8):
        im[:, i * 90:(i + 1) * 90] = (floor + 1.5 * i) / 100
    for row, height, ire in extra:
        im[row:row + height] = ire / 100
    return (100 * im - 7.5) / 92.5           # pb.ntsc adds the setup


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    return pb.build(tmp_path_factory.mktemp("black"))


def levels(exe, tmp, bb, fields):
    """Y of each bar in each of `fields`."""
    (tmp / "in.fm8").write_bytes(nr.through_channel(bb, 26, seed=5).view(np.uint8).tobytes())
    rows, _ = pb.decode(exe, tmp / "in.fm8", tmp / "out.bin", "pq=1", "out=nv12")
    y = np.array([[rows[(f, r)][0] for r in range(130, 210)] for f in fields], float).mean(1)
    return np.array([y[:, int((i + .5) * 80) - 20:int((i + .5) * 80) + 20].mean(1) for i in range(8)]).T


def test_shadows_of_a_camera_without_setup_are_not_cut(exe, tmp_path):
    y = levels(exe, tmp_path, pb.ntsc(bars(4), 40), [36])[0]
    assert y[0] < 22 and np.diff(y).min() > 2, y          # 4 IRE is black, 5.5 IRE is not


def test_a_camera_with_setup_keeps_its_black(exe, tmp_path):
    y = levels(exe, tmp_path, pb.ntsc(bars(7.5), 40), [4, 36])
    assert (y[:, 0] < 19).all() and abs(y[1] - y[0]).max() < 1.5, y


def test_brightness_does_not_follow_the_scene(exe, tmp_path):
    """The same bars with black in view, then under a light sky with nothing near black."""
    dark = pb.ntsc(bars(12, [(20, 60, 3)]), 32)
    light = pb.ntsc(bars(12, [(20, 60, 80)]), 65)[int(round(32 * 262.5 * LINE)):]
    y = levels(exe, tmp_path, np.concatenate([dark, light]), [28, 36, 60])
    assert abs(y - y[0]).max() < 1.5, y


def test_black_keeps_up_in_a_flip(exe, tmp_path):
    """The transmitter's AC coupling moves the black level while the scene swings from ground to sky: it was
    followed by a quarter of the way a field until it was 8 % off, and then jumped."""
    bb = pb.ntsc(bars(30), 24)
    bb = bb + np.interp(np.arange(len(bb)) / (262 * LINE), [8, 18], [0, 20]) * nr.IRE     # 2 IRE a field
    y = levels(exe, tmp_path, bb, range(6, 23))[:, 4]
    assert abs(y - y[0]).max() < 12, y              # 19 before
