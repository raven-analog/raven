"""The picture's height (the V-sync part of rk_fs_event): static, a foreign level or lost samples do not
move a locked picture, and another camera's picture still comes to its place at once. Host-tested.

On goggles the picture jumped up by 1, 2, 3 and once 15 rows for one field, most often after a field
whose last rows were disturbed right into the vertical interval.
"""
import functools
import subprocess

import numpy as np
import pytest

from raven_analog import neon_regress as nr

US = nr.FS * 1e-6
NTSC, PAL = nr.FS / 15734.2657, nr.FS / 15625.0
KINDS = ("static", "low level", "sync level", "bright level", "silence", "lost samples")


def camera(line, lines, n):
    """n samples of a camera from a V-sync on. Its lines of `line` samples come evenly, `lines` a field (262.5: interlaced)."""
    at = np.arange(n) / line
    p, us = (at + 1e-7) % lines, at % 1 * line / US                    # lines since the V-sync, place in the line
    h = p % 0.5 * line / US
    y = np.where((us > 10) & (us < 62) & (p > 20) & (p < lines - 3), 0.4 + 0.4 * (((us // 6) + p // 16) % 2), nr.BLANK)
    y[us < 4.7] = nr.SYNC
    near = (p < 6) | (p >= lines - 3)
    y[near] = np.where(h < np.where(p < 3, 27.1, 2.35), nr.SYNC, nr.BLANK)[near]
    return y


@functools.lru_cache(None)
def two_fields(line, lines):
    n = round(2 * lines * line)
    return nr.through_channel(np.tile(camera(line, lines, n), 2), 22.0, seed=3)[n:]


def signal(line, lines, fields):
    """FM_S8 of `fields` fields, the first V-sync at the start."""
    return np.tile(two_fields(line, lines), fields // 2)


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    return nr.build_host(tmp_path_factory.mktemp("hold"))


def heights(exe, tmp, fm, line, lines, first, gaps=()):
    """Per decoded field (its number, its true field, the row its lines are drawn at minus their place below
    the V-sync). Only measured lines that are really the camera's count. first: where true field 0 begins."""
    fm.view(np.uint8).tofile(tmp / "in.fm8")
    args = [f"in={tmp / 'in.fm8'}", "std=auto", "color=0", f"edges={tmp / 'edges'}"]
    if gaps:
        args.append("gaps=" + ",".join(f"{t}:{n}" for t, n in gaps))
    subprocess.run([str(exe), *args], check=True, capture_output=True, timeout=600)
    field, row, valid, edge = np.loadtxt(tmp / "edges", dtype=np.int64, ndmin=2).T
    at = (edge - first) / line
    true = np.floor((at + 0.1) / lines)
    below = at - true * lines
    use = (valid == 1) & (abs(at - np.round(at)) < 0.03) & (below > 18) & (at > 0)
    return [(f, int(np.median(true[k])), int(np.median((row - np.floor(below + 0.1))[k])))
            for f in np.unique(field) if (k := use & (field == f)).sum() > 60]


def disturb(fm, kind, t, n, rng):
    """n samples from t are not the camera's. What the detector gives: noise of any phase step, a steady carrier's
    level (with a little noise), or 0 when the receiver hears nothing."""
    level = {"low level": -0.25, "sync level": 0.03, "bright level": 1.1}.get(kind)
    if kind == "static":
        fm[t:t + n] = rng.integers(-127, 128, n)
    elif level is not None:
        fm[t:t + n] = nr.to_fm_s8(level + rng.normal(0, 0.05, n))
    else:
        fm[t:t + n] = 0


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("line,lines", [(NTSC, 262.5), (NTSC, 262), (PAL, 312.5)], ids=["ntsc", "ntsc-262", "pal"])
def test_a_short_disturbance_does_not_move_the_picture(exe, tmp_path, kind, line, lines):
    """One every fifth field, so in both fields of a frame. First what the goggles showed: a band of 5 to 20 lines
    that begins in the last 20 rows and ends before, in or after the V-sync. Then 30 us in the first V-sync
    pulse, and up to 4 ms anywhere."""
    rng, hits = np.random.default_rng(11), []
    for length, before in ((5, 5), (6, 3), (9, 8), (9, 16), (13, 12), (14, 20), (17, 9), (19, 17), (20, 20), (20, 12)):
        hits.append((-before, length))
    hits += [(-0.02, 30 * US / line)] * 2
    hits += [(x * lines, ms * 1e3 * US / line) for x, ms in zip((.05, .2, .35, .5, .65, .8, .9, .98), (4, .5, 4, 1.5, .15, 4, 1.5, 4))]
    fm, spans = signal(line, lines, 8 + 5 * len(hits) + len(hits) % 2), []
    for i, (at, length) in enumerate(hits):
        spans.append((int(((7 + 5 * i) * lines + at) * line), int(length * line)))
        disturb(fm, kind, *spans[-1], rng)
    got = heights(exe, tmp_path, fm, line, lines, 0, gaps=spans if kind == "lost samples" else ())
    rest = {p: np.median([h for _, t, h in got if t % 2 == p]) for p in (0, 1)}
    moved = {}
    for _, t, h in got:
        if t > 4 and h != rest[t % 2]:
            at, length = hits[max(0, min(len(hits) - 1, (t - 6) // 5))]
            moved.setdefault(f"{length:.1f} lines at {at:+.1f}", []).append((t, int(h - rest[t % 2])))
    assert not moved, (len(moved), moved)


def takeover(exe, tmp, a, b, later, start=0.1):
    """Fields from the switch to the first one that stands right and stays so. Camera b takes over `start` of a
    field after a's V-sync; its own V-sync comes `later` lines after a's would have."""
    (la, na), (lb, nb) = a, b
    t = int((12 + start) * na * la)
    until = ((1 - start) * na * la / lb + later) % nb                 # lines to b's first V-sync
    second = signal(lb, nb, 16)[int((2 * nb - until) * lb):]
    first = t + int(until * lb) - 2 * nb * lb
    got = [x for x in heights(exe, tmp, np.concatenate([signal(la, na, 14)[:t], second]), lb, nb, first) if (x[1] + 1) * nb * lb + first > t]
    rest = {p: np.median([h for _, k, h in got[-8:] if k % 2 == p]) for p in (0, 1)}
    wrong = [k for _, k, h in got if h != rest[k % 2]]
    return ((max(wrong, default=min(k for _, k, _ in got) - 1) + 1) * nb * lb + first - t) / (nb * lb)


@pytest.mark.parametrize("a,b,most", [((NTSC, 262.5),) * 2 + (3.0,), ((NTSC, 262),) * 2 + (3.0,), ((PAL, 312.5),) * 2 + (3.0,),
                                      ((NTSC, 262.5), (PAL, 312.5), 4.5), ((PAL, 312.5), (NTSC, 262.5), 4.5)],
                         ids=["ntsc", "ntsc-262", "pal", "ntsc to pal", "pal to ntsc"])
def test_another_camera_comes_to_its_place_as_fast_as_before(exe, tmp_path, a, b, most):
    """Its V-sync lies elsewhere in the field. Before this test the decoder took at most 2.8 fields (14 places
    of the V-sync), and 4.4 with a change of standard."""
    for later in (2, 10, 60, 130, 230):
        took = takeover(exe, tmp_path, a, b, later)
        assert took <= most, (later, took)


@pytest.mark.parametrize("line,lines", [(NTSC * 1.0001, 262.5), (NTSC * 0.9999, 262), (NTSC, 263),
                                        (PAL * 1.0001, 312.5), (PAL, 312), (PAL, 313)])
def test_a_good_signal_has_one_field_end_a_field(exe, tmp_path, line, lines):
    fm = nr.through_channel(camera(line, lines, int(18 * lines * line)), 14.0, seed=5)
    got = [x for x in heights(exe, tmp_path, fm, line, lines, 0) if x[1] > 5]
    assert len(got) >= 11 and len({f - t for f, t, _ in got}) == 1, got
    for p in (0, 1):
        assert len({h for _, t, h in got if t % 2 == p}) == 1, got
