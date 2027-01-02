"""Every row at the height the camera gave it (rk_line_end, rk_vsync): static, another transmitter's level or
lost blocks in the picture, over the V-sync or through both move no row, whatever the kind of field.

In a goggles recording (2027-01) fields stood 1 to 15 lines too high after a disturbance that ran from the last
lines into the V-sync. A line count that static had changed refused or misplaced the V-sync.
"""
import subprocess

import numpy as np
import pytest

from raven_analog import neon_regress as nr

LINE, US = nr.FS / 15734.2657, nr.FS * 1e-6


def camera(halves, fields):
    """halves: half lines per field, in turn -> baseband, and per line its start, field and the lines since
    that field's first broad pulse."""
    total = sum(halves[f % len(halves)] for f in range(fields))
    bb, lines, at = np.full(int(total * LINE / 2) + 2000, nr.BLANK), [], 0
    for f in range(fields):
        for h in range(halves[f % len(halves)]):
            s = int(round((at + h) * LINE / 2))
            if (at + h) % 2 == 0:
                lines.append((s, f, (h - 6) / 2))
            if h < 18:                                # equalizing, broad, equalizing pulses
                bb[s:s + int((27.1 if 6 <= h < 12 else 2.3) * US)] = nr.SYNC
            elif (at + h) % 2 == 0:
                bb[s:s + int(4.7 * US)] = nr.SYNC
                if h > 40:
                    bb[s + int(12 * US):s + int(60 * US)] = nr.BLANK + (0.2 + 0.1 * (h // 2 % 7)) * (nr.WHITE - nr.BLANK)
        at += halves[f % len(halves)]
    return bb, [np.array(c) for c in zip(*lines)]


@pytest.fixture(scope="module")
def decoder(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("height")
    exe = nr.build_host(tmp)

    def heights(bb, lines, spoiled=(), kind="static", cnr=24.0, seed=3):
        """-> {camera field: the decoder's row minus the true one, of every row with an H-sync}"""
        c, gaps = np.full(len(bb), cnr), []
        bb = bb.copy()
        for a, b in spoiled:
            if kind == "static":
                c[a:b] = -12.0
            elif kind == "lost":
                gaps.append(f"{a}:{b - a}")
            else:
                bb[a:b] = {"grey": 0.5, "low": -0.5}[kind]
        f8, edges = tmp / "in.fm8", tmp / "edges"
        nr.through_channel(bb, c, seed).view(np.uint8).tofile(f8)
        subprocess.run([str(exe), f"in={f8}", "std=ntsc", "color=0", f"edges={edges}",
                        *(["gaps=" + ",".join(gaps)] if gaps else [])], check=True, capture_output=True, timeout=300)
        start, field, line = lines
        out = {}
        for (_, row), s in nr.read_edges(edges).items():
            if s is None or any(a <= s < b for a, b in spoiled):
                continue
            i = min(np.searchsorted(start, s - 60), len(start) - 1)
            if abs(start[i] - s) <= 60 and line[i] > 5:
                out.setdefault(int(field[i]), []).append(row + 21 - int(np.floor(line[i] + 0.25)))
        return out
    return heights


def off(heights, first=2):
    return {f: (min(v), max(v)) for f, v in heights.items() if f >= first and any(v)}


INTERLACED = (525, 525)


@pytest.mark.parametrize("kind", ["static", "grey", "low", "lost"])
def test_a_band_over_the_v_sync_moves_no_field(decoder, kind):
    bb, lines = camera(INTERLACED, 33)
    spoiled = []
    for k, (before, length) in enumerate([(0, 0.6), (5, 7), (5, 10), (12, 20), (20, 30)] * 2):
        a = int((((5 + 3 * k - k // 5) * 525 + 6) / 2 - before) * LINE)     # each on both fields of a frame
        spoiled.append((a, a + int(length * LINE)))
    got = decoder(bb, lines, spoiled, kind)
    assert len(got) >= 32 and not off(got)


@pytest.mark.parametrize("halves", [INTERLACED, (524, 524), (526, 526), (524, 526)])
@pytest.mark.parametrize("kind", ["static", "low"])
def test_static_anywhere_moves_no_row(decoder, halves, kind):
    rng = np.random.default_rng(4)
    bb, lines = camera(halves, 24)
    spoiled = []
    for f in range(7, 22, 2):
        a = int((f + rng.uniform(0, 1)) * 262.5 * LINE)
        spoiled.append((a, a + int(rng.uniform(1, 60) * LINE)))
    assert not off(decoder(bb, lines, spoiled, kind), first=6)


@pytest.mark.parametrize("static", [0, 1, 6])
def test_a_camera_that_moved_is_followed_within_three_fields(decoder, static):
    """Another camera or a restart: its V-syncs agree with each other, so they count."""
    old, _ = camera(INTERLACED, 12 + static)
    for seed in range(3):
        new, (start, field, line) = camera(INTERLACED, 11)
        cut = int((9 + 0.23 * seed) * 262.5 * LINE)
        on = cut + int(static * 262.5 * LINE)
        skip = int(1.4 * 262.5 * LINE)
        lines = start + on - skip, field, line
        bb = np.concatenate([old[:on], new[skip:]])
        got = decoder(bb, lines, [(cut, on)] if static else [], seed=seed)
        assert max(got) >= 9 and not off(got, first=5)
