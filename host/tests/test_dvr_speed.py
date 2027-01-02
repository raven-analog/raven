"""A finished recording plays at the speed it was flown (native_ui/record.c retime_step, movtime.c)."""
from pathlib import Path
import struct
import subprocess
import sys

import pytest

from test_dvr_timing import NATIVE_UI, SDK_DIR, _write_stubs

HERE = Path(__file__).resolve().parent
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX files")


def box(kind, *parts):
    data = b"".join(parts)
    return struct.pack(">I4s", 8 + len(data), kind) + data


def u32(*values):
    return struct.pack(f">{len(values)}I", *values)


def mov(frames, scale, field, slow):
    """As DJI's recorder writes one: every frame a whole number of slots after the one before."""
    counts, left, debt = [], frames, 0.0
    while left:
        run = min(left, 20)
        debt += run * slow
        extra = min(int(debt), run)
        debt -= extra
        counts += [(run - extra, field), (extra, 2 * field)] if extra else [(run, field)]
        left -= run
    counts = [c for c in counts if c[0]]
    ticks = sum(n * d for n, d in counts)
    stbl = box(b"stbl", box(b"stts", u32(0, len(counts)), *[u32(*c) for c in counts]), box(b"stsz", u32(0, 1000, frames)))
    mdia = box(b"mdia", box(b"mdhd", u32(0, 0, 0, scale, ticks, 0)), box(b"hdlr", u32(0, 0), b"vide", bytes(13)), box(b"minf", stbl))
    trak = box(b"trak", box(b"tkhd", u32(0, 0, 0, 1, 0, ticks), bytes(60)), box(b"edts", box(b"elst", u32(0, 1, ticks, 0, 0x10000))), mdia)
    return box(b"ftyp", b"qt  ", u32(0)) + box(b"mdat", bytes(4000)) + box(b"moov", box(b"mvhd", u32(0, 0, 0, scale, ticks), bytes(80)), trak)


def seconds(path):
    data = path.read_bytes()
    at = data.index(b"mvhd") + 4
    scale, ticks = struct.unpack(">2I", data[at + 12:at + 20])
    return ticks / scale


@pytest.fixture(scope="module")
def recorder(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("recorder")
    _write_stubs(tmp / "stubs")
    src, exe = HERE / "data" / "dvr_speed_check.c", tmp / "dvr_speed_check"
    built = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG", "-Wall", "-Wextra", f"-I{tmp / 'stubs'}", f"-I{NATIVE_UI}",
                            f"-I{SDK_DIR}", str(src), "-o", str(exe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    return exe


NTSC, PAL = 1001 / 60000, 1 / 50


@pytest.mark.parametrize("name, standard, locked, frames, wall, grid, slow, want", [
    ("PhaseLock NTSC, 4 % slow", 1, 1, 1800, 30.3, (60000, 1001), 0.04, 1800 * NTSC),
    ("PhaseLock PAL", 2, 1, 1500, 30.3, (50000, 1000), 0.04, 30.0),
    ("every second refresh", 1, 1, 900, 30.3, (60000, 2002), 0.04, 1800 * NTSC),
    ("JIT: 50 of the panel's 100 Hz", 1, 0, 1500, 30.3, (60000, 1001), 0.24, 30.0),
    ("ten minutes, 1 % lost", 1, 1, 35604, 600.0, (60000, 1001), 0.04, 600.0),
    ("a minute, 0.24 % left", 1, 1, 3596, 60.0 * 1.0024, (60000, 1001), 0.04, 3596 * NTSC),
    ("ten minutes, 0.24 % short", 1, 1, 35964, 600.024 * 1.0024, (60000, 1001), 0.04, 600.024 * 1.0024),
    ("ten minutes, 0.24 % long", 1, 1, 35964, 600.024 * 0.9976, (60000, 1001), 0.04, 600.024 * 0.9976),
    ("a fifth lost: as DJI left it", 1, 1, 1440, 30.0, (60000, 1001), 0.04, None),
    ("too short to tell", 1, 1, 100, 1.9, (60000, 1001), 0.04, None),
])
def test_the_file_lasts_as_long_as_the_flight(recorder, tmp_path, name, standard, locked, frames, wall, grid, slow, want):
    clips = tmp_path / "DCIM" / "100MEDIA"
    clips.mkdir(parents=True)
    before = mov(1800, 60000, 1001, 0.04)
    (clips / "DJI_0001.MOV").write_bytes(before)          # an older recording
    made = mov(frames, *grid, slow)
    (tmp_path / "new.mov").write_bytes(made)
    run = subprocess.run([str(recorder), str(tmp_path), str(standard), str(locked), str(wall)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (clips / "DJI_0001.MOV").read_bytes() == before
    clip = clips / "DJI_0002.MOV"
    if want is None:
        assert clip.read_bytes() == made
    else:
        assert seconds(tmp_path / "new.mov") > want * 1.02 or not locked
        assert seconds(clip) == pytest.approx(want, abs=0.02), run.stdout
        assert clip.stat().st_size == len(made)


def test_an_older_recording_on_another_card_is_left_alone(recorder, tmp_path):
    """In JIT two recordings of the same length have the frames of one at every refresh."""
    clips = tmp_path / "DCIM" / "100MEDIA"
    clips.mkdir(parents=True)
    before, made = (mov(n, 60000, 1001, 0.24) for n in (1480, 1500))
    (clips / "DJI_0001.MOV").write_bytes(before)
    (tmp_path / "new.mov").write_bytes(made)
    run = subprocess.run([str(recorder), str(tmp_path), "1", "0", "30.3", "changed"], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (clips / "DJI_0001.MOV").read_bytes() == before and (clips / "DJI_0002.MOV").read_bytes() == made, run.stdout


def test_movtime(tmp_path):
    exe = tmp_path / "movtime_check"
    built = subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", f"-I{NATIVE_UI}",
                            str(HERE / "data" / "movtime_check.c"), "-o", str(exe), "-lm"], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout
