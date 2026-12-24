"""PhaseLock keeps the picture's age steady: the real worker in a model of camera, USB and panel.

Milliseconds from the camera to the panel's scan of the same row. v0.1.10 failed each of these: a
late stripe, a short fade or an early VSync wakeup cost whole fields, a refresh later than the race.
"""
from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from test_beam_controller import MOD, ROOT, S2_DIR, _write_stubs

SEEDS = range(1, 7)
FIELD_MS = {240: 16.7, 288: 20.0}


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("latency")
    _write_stubs(tmp / "stubs")
    exe = tmp / ("sim.exe" if sys.platform == "win32" else "sim")
    cmd = [sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Wno-unused-function",
           f"-I{tmp / 'stubs'}", f"-I{MOD}", f"-I{S2_DIR}",
           str(ROOT / "host" / "tests" / "beam_latency_sim.c"), "-o", str(exe)]
    if sys.platform != "win32":
        cmd += ["-D_GNU_SOURCE", "-lpthread", "-lm"]
    built = subprocess.run(cmd, capture_output=True, text=True)
    assert built.returncode == 0, built.stderr

    def one(args):
        run = subprocess.run([str(exe), *(f"{k}={v}" for k, v in args.items())], capture_output=True, text=True)
        assert run.returncode == 0, f"{args}: {run.returncode} {run.stderr}"
        return json.loads(run.stdout)

    def runs(**args):
        with ThreadPoolExecutor(4) as pool:
            return list(pool.map(one, [{**args, "seed": s} for s in SEEDS]))
    return runs


@pytest.mark.parametrize("height", [240, 288])
def test_age(sim, height):
    """Smaller blocks reduce collection time with the default margin."""
    for block_kib, limit in ((4, 3.0), (8, 3.2), (16, 3.7)):
        for r in sim(height=height, phase=4000, warm=20, secs=60, block_kib=block_kib):
            assert r["p99"] < limit and not r["late"] and r["aim"] == 1200, (block_kib, r)


@pytest.mark.parametrize("height", [240, 288])
def test_experimental_margin(sim, height):
    """Late rows can raise the aim above the requested floor without losing the front."""
    for r in sim(height=height, phase=4000, trim_ppm=200, warm=20, secs=60, block_kib=4, margin_us=400):
        assert 400 <= r["aim"] < 1200 and r["p50"] < 2.5 and not r["lost"], r


@pytest.mark.parametrize("height", [240, 288])
def test_steady_with_a_noisy_vsync(sim, height):
    for r in sim(height=height, phase=5000, warm=20, secs=120, worker_jitter=60, vsync_jitter=120, vsync_stalls=0.02):
        assert not r["lost"] and not r["jumps"] and not r["whole"], r
        assert r["late"] <= 2 and r["p99"] < 3.5 and r["sd"] < 0.1, r   # of ~200,000 stripes


@pytest.mark.parametrize("height", [240, 288])
def test_short_fades_keep_the_race(sim, height):
    for r in sim(height=height, phase=5000, warm=20, secs=120, fades=0.5):
        assert not r["lost"] and not r["jumps"] and r["max"] < 4.5, r


@pytest.mark.parametrize("height", [240, 288])
@pytest.mark.parametrize("drift", [32, 0, -100])
def test_static_keeps_the_frame_rate(sim, height, drift):
    """No sync for up to 0.45 s, the decoder's own fields a little longer or shorter than the camera's.
    The viewer used to end the race after three of them: 40 to 60 fronts lost a minute, and 2 to 3 %
    of the refreshes showed the field before again."""
    for drop_us in (120000, 300000):
        for r in sim(height=height, phase=5000, trim_ppm=250, margin_us=800, block_kib=16, warm=20, secs=80,
                     drops=1, drop_us=drop_us, drift=drift):
            assert r["repeats"] < 0.002 and r["whole"] < 0.02 and r["lost"] <= 3, (drop_us, r)
            assert r["aim"] == 800 and r["p50"] < 3.6, (drop_us, r)   # static teaches the race nothing


@pytest.mark.parametrize("height", [240, 288])
def test_long_static_is_shown_too(sim, height):
    """The camera's rate has expired: whole fields, and the race again when the signal is back."""
    for r in sim(height=height, phase=5000, trim_ppm=250, margin_us=800, block_kib=16, warm=20, secs=80,
                 drops=0.2, drop_us=2000000, drift=32):
        assert r["repeats"] < 0.03 and 0 < r["whole"] < 0.6 and r["max"] < 3 * FIELD_MS[height], r


@pytest.mark.parametrize("height", [240, 288])
def test_a_late_stripe_costs_its_own_rows(sim, height):
    for r in sim(height=height, phase=5000, warm=20, secs=120, stalls=0.001):
        assert r["late"] > 0, r
        assert not r["lost"] and not r["whole"], r
        assert r["jumps"] <= 2, r   # one 3 ms stall covers a quarter of the rows
        assert r["p50"] < 4.5 and r["p99"] < 6.0, r


@pytest.mark.parametrize("height", [240, 288])
def test_lost_samples_cost_their_own_rows(sim, height):
    """A block that never came (17 lines, five times a second) used to end the race for its field:
    half a field stood still for it, 4-5 % of the picture. The missing rows themselves are 0.6 %."""
    for rows, most in ((17, 0.012), (60, 0.035)):
        for r in sim(height=height, phase=5000, trim_ppm=250, margin_us=800, block_kib=16, warm=20, secs=60,
                     gaps=5, gap_rows=rows):
            assert 0.0 < r["stale"] < most, (rows, r)
            assert not r["lost"] and not r["whole"] and r["aim"] == 800, (rows, r)


@pytest.mark.parametrize("height", [240, 288])
def test_missing_vsyncs_do_not_freeze_the_picture(sim, height):
    for r in sim(height=height, phase=5000, warm=20, secs=60, vsync_gap=150):
        assert r["lost"] > 0, r   # whole fields until the clock is back
        assert r["max"] < 4 * FIELD_MS[height], r


@pytest.mark.parametrize("height", [240, 288])
def test_a_large_lead_is_raced_down(sim, height):
    """Whole fields until the phase fits took up to a minute."""
    for lead in (9000, 13000, 15000):
        for r in sim(height=height, phase=lead, secs=60):
            assert r["whole"] < 0.02 and not r["lost"] and r["jumps"] <= 1, (lead, r)
            assert r["p99"] < FIELD_MS[height] - 1.0, (lead, r)


@pytest.mark.parametrize("height", [240, 288])
def test_more_trim_settles_sooner(sim, height):
    """The menu's experimental 100..300 ppm: the same latency once settled, sooner."""
    for lead in (1000, 13000):
        mean = {}
        for ppm in (100, 200, 300):
            runs = sim(height=height, phase=lead, secs=60, trim_ppm=ppm, ppm=30)
            assert not any(r["lost"] for r in runs), (ppm, runs)
            mean[ppm] = sum(r["mean"] for r in runs) / len(runs)
        assert mean[300] < mean[200] < mean[100], (lead, mean)
        settled = sim(height=height, phase=lead, warm=60, secs=90, trim_ppm=300, ppm=30)
        assert all(r["max"] < 3.7 and r["sd"] < 0.1 for r in settled), (lead, settled)


@pytest.mark.parametrize("height", [240, 288])
def test_a_field_pushed_over_the_front_does_not_freeze(sim, height):
    covered = 0
    for phase in (0, 5000, 10000):
        for r in sim(height=height, phase=phase, secs=60, viewer_early=0.3):
            covered += r["covered"]
            assert r["max"] < 3 * FIELD_MS[height], r
    assert covered, "the case was not exercised"


@pytest.mark.parametrize("height, ppm", [(240, 240), (240, -240), (288, 225), (288, -225)])
def test_a_camera_inside_the_trim_is_raced(sim, height, ppm):
    """The rate estimate stopped at 100 ppm whatever the menu's trim: a slower camera then ate the
    margin, and at 240 ppm there was no race at all."""
    for r in sim(height=height, ppm=ppm, trim_ppm=250, margin_us=800, block_kib=16, phase=5000, warm=20,
                 secs=60, retime=0):
        assert not r["lost"] and not r["whole"] and not r["jumps"] and not r["repeats"], r


@pytest.mark.parametrize("height", [240, 288])
@pytest.mark.parametrize("ppm", [600, -600, 1905, -1905])
def test_a_camera_beyond_the_trim_gets_its_own_timing(sim, height, ppm):
    """Another camera on the next channel; 1905 ppm is one without the half line. One new timing."""
    for r in sim(height=height, ppm=ppm, trim_ppm=250, margin_us=800, block_kib=16, phase=5000, warm=45, secs=90):
        assert not r["whole"] and not r["jumps"] and r["repeats"] < 0.002 and not r["retimes"], r   # a late stripe repeats too


@pytest.mark.parametrize("height", [240, 288])
def test_the_timing_stays_for_a_camera_that_fits(sim, height):
    for r in sim(height=height, ppm=100, trim_ppm=250, margin_us=800, block_kib=16, phase=5000, warm=1, secs=60):
        assert not r["retimes"], r
