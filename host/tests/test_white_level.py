"""White above 100 IRE, or a bright sky over a dark ground, is not cut off (rk_white_field). Host-tested."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import neon_regress as nr
from raven_analog import picture_bench as pb

FIELD = int(round(262 * nr.FS / 15734.2657))


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    return pb.build(tmp_path_factory.mktemp("white"))


@pytest.fixture(autouse=True)
def nominal_sync(monkeypatch):
    monkeypatch.setattr(nr, "SYNC", nr.BLANK - 40 * nr.IRE)     # the generators' own is 45 IRE


def decode(exe, tmp, bb, cnr=26, std="ntsc"):
    """{field: (rows, 640, Y Cb Cr)} of Auto."""
    (tmp / "in.fm8").write_bytes(nr.through_channel(bb, cnr, seed=5).view(np.uint8).tobytes())
    subprocess.run([str(exe), f"in={tmp / 'in.fm8'}", f"std={std}", "pq=1", "out=nv12", f"dump={tmp / 'out.bin'}"],
                   check=True, capture_output=True, timeout=600)
    raw = np.fromfile(tmp / "out.bin", np.uint32).reshape(-1, 642)
    return {f: np.stack([raw[raw[:, 0] == f][:, 2:] >> s & 255 for s in (0, 8, 16)], -1).astype(float)
            for f in np.unique(raw[:, 0])}


def scene(sky, ground, share=0.4):
    """A sky of `sky` (left, right) IRE above blanking over a ground of bars, as ntsc()'s picture."""
    im = np.tile(np.repeat(np.array(ground, float), 720 // len(ground)), (240, 1))
    im[:int(240 * share)] = np.linspace(*sky, 720)
    return np.repeat((im[..., None] - 7.5) / 92.5, 3, 2)


def bars(y, n):
    w = 640 // n
    return np.array([y[:, i * w + 20:(i + 1) * w - 20].mean() for i in range(n)])


@pytest.mark.parametrize("top", [104, 112, 120])
def test_a_bright_sky_keeps_its_detail(exe, tmp_path, top):
    y = decode(exe, tmp_path, pb.ntsc(scene((top - 12, top), (8, 20, 35, 55)), 34))[32][..., 0]
    assert (y >= 235).mean() < 0.035, (y >= 235).mean()
    sky = bars(y[10:90], 8)
    assert np.diff(sky).min() > 1.5 and sky[-1] > 222, sky


@pytest.mark.parametrize("std", ["ntsc", "pal"])
def test_whites_over_100_ire_stay_apart(exe, tmp_path, monkeypatch, std):
    monkeypatch.setattr(nr, "BARS", [(v, 0.0, 0.0) for v in (50, 8, 30, 100, 110, 120, 8)])
    y = bars(decode(exe, tmp_path, nr.composite(std == "pal", 34, box=False), std=std)[32][40:200, :, 0], 7)
    assert y[4] - y[3] > 10 and y[5] - y[4] > 10 and y[5] > 228, y


def test_a_normal_camera_keeps_its_levels(exe, tmp_path):
    for cnr in (26, 9):
        got = decode(exe, tmp_path, pb.ntsc(scene((90, 90), (8, 30, 60, 90), 0.6), 40), cnr)
        y = [bars(got[f][160:230, :, 0], 4) for f in (4, 38)]
        want = 16 + 219 * (np.array([8, 30, 60, 90]) - 7.5) / 92.5
        assert abs(y[1] - want).max() < 8 and abs(y[1] - y[0]).max() < 2, (cnr, y)


def test_brightness_does_not_follow_the_scene(exe, tmp_path):
    """A camera with whites at 118 IRE: the ground hardly moves when its white leaves the picture."""
    ground = (8, 30, 50, 70)
    bb = np.concatenate([pb.ntsc(scene((118, 118), ground), 32)[:32 * FIELD], pb.ntsc(scene((40, 40), ground), 40)])
    got = decode(exe, tmp_path, bb)
    y = np.array([bars(got[f][130:210, :, 0], 4) for f in (30, 40, 68)])
    assert abs(y - y[0]).max() < 3, y           # 0.6 s


def test_static_does_not_move_the_levels(exe, tmp_path):
    """The held levels of static do not count. A few codes are left from the first field back, for a second."""
    bb = pb.ntsc(scene((95, 95), (8, 30, 50, 70)), 60)
    cnr = np.full(len(bb), 26.0)
    cnr[16 * FIELD:40 * FIELD] = -40
    got = decode(exe, tmp_path, bb, cnr)
    y = np.array([bars(got[f][130:210, :, 0], 4) for f in (14, 55)])
    assert abs(y[1] - y[0]).max() < 5, y


def test_the_colour_stays_as_the_burst_has_it(exe, tmp_path):
    """Widening the span for white takes nothing off the colour."""
    got = []
    for sky in (70, 118):
        im = scene((sky, sky), (50, 50, 50, 50))
        im[96:, :360], im[96:, 360:] = (0.6, 0.3, 0.3), (0.3, 0.3, 0.6)
        c = decode(exe, tmp_path, pb.ntsc(im, 34))[32][130:210, :, 1:] - 128
        got.append([np.hypot(*c[:, x].mean((0, 1))) for x in (slice(60, 260), slice(380, 580))])
    assert abs(np.array(got[1]) / got[0] - 1).max() < 0.05, got
