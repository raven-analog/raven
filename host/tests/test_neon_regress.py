"""#23 regression: shared FM_S8 inputs through the decoder's stream API, and the SIMD audit."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from raven_analog import neon_regress as nr


@pytest.mark.parametrize("pal", [False, True])
@pytest.mark.parametrize("disturbance", ["random", "pairs", "ramp"])
def test_porch_errors_do_not_brighten_whole_rows(tmp_path, monkeypatch, pal, disturbance):
    """Disturb only blanking, keeping active picture samples identical."""
    monkeypatch.setattr(nr, "BARS", [(50.0, 0.0, 0.0)] * 7)
    signal = nr.composite(pal, 6, box=False)
    starts = nr.line_starts(pal, 6)
    if disturbance == "ramp":
        # Long enough to pull a rolling median off target and leave a decaying band.
        affected = starts.reshape(6, -1)[:, 80:96].flat
    elif disturbance == "pairs":
        # Repeated pairs defeat a three-line median even on a clean signal.
        affected = starts.reshape(6, -1)[:, [80, 81, 118, 119]].flat
    else:
        affected = starts[np.random.default_rng(42).random(len(starts)) < 0.055]
    for start in affected:
        signal[start + int(5e-6 * nr.FS):start + int(8.8e-6 * nr.FS)] -= 0.01 if disturbance == "random" else 0.02
    src, dump = tmp_path / "grey.fm8", tmp_path / "rows.bin"
    nr.to_fm_s8(signal).tofile(src)
    subprocess.run([nr.build_host(tmp_path), f"in={src}", f"dump={dump}",
                    "color=1", "std=pal" if pal else "std=ntsc"], check=True)
    rows = np.fromfile(dump, dtype="<u4").reshape(-1, 642)
    active = (rows[:, 0] > 1) & (rows[:, 1] > 15) & (rows[:, 1] < 220)
    levels = (rows[active, 32:602] & 255).mean(axis=1)
    assert len(levels) >= 800
    if disturbance != "random":
        assert np.max(abs(levels - np.median(levels))) <= 1
    assert levels.std() < 0.5
    assert np.percentile(abs(levels - np.median(levels)), 99) <= 1


def test_inputs_are_deterministic():
    a = [hashlib.sha256(c.data.tobytes()).hexdigest() for c in nr.make_cases()]
    b = [hashlib.sha256(c.data.tobytes()).hexdigest() for c in nr.make_cases()]
    assert a == b and len(set(a)) == len(a)


def test_decoder_regression_on_this_pc():
    """The golden output, edges against the true line starts, the same output however the stream
    is cut (whole, uneven and small blocks, gaps), queued decoding and repeatability."""
    rep = nr.host()
    for key, observed in rep["golden_mismatches"].items():
        print(f"GOLDEN_OBSERVED {key} {json.dumps(observed, separators=(',', ':'))}")
    assert rep["problems"] == []
    for name in ("bars_ntsc", "bars_pal", "fade_pal", "clip_ntsc"):
        assert rep["cases"][name]["split7/gaps"]["fields"] >= 5


def _case_file(tmp_path, case):
    path = tmp_path / f"{case.name}.fm8"
    case.data.view("uint8").tofile(path)
    return path


def test_golden_output_is_complete_and_matches_the_cases():
    """Phase C4: the recorded output covers every case, whole and with gaps, and says what the
    cases promise (lock, colour, standard)."""
    g = nr.golden()
    for case in nr.make_cases():
        for tag in ("whole", "gaps"):
            r = g[f"{case.name}/{tag}"]
            assert len(r["nv12"]) == len(r["fields"]) and all(r["nv12"]), (case.name, tag)
            if case.locks:
                assert r["summary"]["synced"] == "1" and len(r["fields"]) >= case.fields - 1, (case.name, tag)
                assert r["summary"]["std"] == ("pal" if "pal" in case.name else "ntsc"), (case.name, tag)
            else:
                assert r["summary"]["synced"] == "0", (case.name, tag)
            if case.colored:
                assert all(color for _rows, color, _h in r["fields"]), (case.name, tag)


def test_a_wrong_edge_or_pixel_breaks_the_golden_check(tmp_path):
    """The golden check must catch a changed decoder: one field hash, one NV12 hash, the edges
    and the summary are each compared."""
    case = [c for c in nr.make_cases() if c.name == "bars_ntsc"][0]
    plan = {"split": 0}
    g = nr.golden()["bars_ntsc/whole"]
    r = {"fields": [tuple(f) for f in g["fields"]], "summary": dict(g["summary"])}
    nv = {"nv12": list(g["nv12"])}
    assert nr.golden_problems(case, plan, r, nv, g["edges_sha256"]) == []
    bad = dict(r, fields=[*r["fields"][:-1], (240, 240, "0" * 16)])
    assert nr.golden_problems(case, plan, bad)
    assert nr.golden_problems(case, plan, r, {"nv12": [*nv["nv12"][:-1], "0" * 16]})
    assert nr.golden_problems(case, plan, r, nv, "0" * 64)
    assert nr.golden_problems(case, plan, dict(r, summary=dict(r["summary"], hsync="1")))


@pytest.mark.parametrize("split", [0, 7])
def test_auto_standard_detects_pal_and_keeps_ntsc(tmp_path, split):
    """#21: with set-std auto the stream decoder switches to PAL from the field length (it used to
    stay NTSC: the NTSC line clock wraps at 263, so a PAL V-sync never came above line 285), keeps
    decoding with colour, and NTSC inputs stay NTSC."""
    exe = nr.build_host(tmp_path)
    for case in nr.make_cases():
        if case.name not in ("bars_pal", "fade_pal", "bars_ntsc", "clip_ntsc"):
            continue
        case.std = "auto"
        r = nr.run_local(exe, case, {"split": split}, _case_file(tmp_path, case))
        want = "pal" if "pal" in case.name else "ntsc"
        assert r["summary"]["std"] == want, case.name
        assert len(r["fields"]) >= 4, case.name
        if case.name.startswith("bars"):
            assert any(color for _rows, color, _hash in r["fields"]), case.name


@pytest.mark.parametrize("first_pal", [True, False])
def test_auto_standard_follows_another_camera(tmp_path, first_pal):
    exe = nr.build_host(tmp_path)
    src = tmp_path / "swap.fm8"
    nr.to_fm_s8(np.concatenate([nr.composite(first_pal, 16, color=True, box=False),
                                nr.composite(not first_pal, 24, color=True, box=False)])).view(np.uint8).tofile(src)
    r = subprocess.run([str(exe), f"in={src}", "std=auto"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert nr.parse(r.stdout)["summary"]["std"] == ("ntsc" if first_pal else "pal")


@pytest.mark.parametrize("cn, seed", [(0, 1), (-2, 2)])
def test_weak_pal_stays_pal(tmp_path, monkeypatch, cn, seed):
    """One false V-sync in a weak PAL picture made it NTSC for up to 77 fields."""
    monkeypatch.setattr(nr, "FS", 15360000)
    monkeypatch.setattr(nr, "DEV_CODES", 3.6e6 * 2 / 15360000 * 127)
    prog, exe, src = tmp_path / "std.c", tmp_path / "std.exe", tmp_path / "weak.fm8"
    prog.write_text(r'''
#include <stdio.h>
#include <stdint.h>
#include "fm_cvbs_demod.h"
#include "rk_cvbs_stream.h"
static fm_cvbs_demod_t d;
static uint8_t blk[64][16352];
int main(int argc, char **argv)
{
    FILE *f = fopen(argv[argc - 1], "rb");
    int pal = 0, back = 0;
    fm_cvbs_init(&d, 15360000, 1);
    for (unsigned i = 0; fread(blk[i & 63u], 1, 16352, f) == 16352; i++) {
        rk_cvbs_feed(&d, blk[i & 63u], 16352, !i, 0);
        pal |= d.detected_std == CVBS_STD_PAL;
        back += pal && d.detected_std != CVBS_STD_PAL;
    }
    printf("%d %d\n", pal, back);
    return 0;
}
''', encoding="utf-8")
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-w", f"-I{nr.OPENDJI}", f"-I{nr.DEVICE}",
                    prog, nr.DEVICE / "rk_cvbs_demod.c", "-o", exe, "-lm"], check=True)
    bb = nr.composite(True, 100)
    level = np.where(np.arange(len(bb)) < 4000000, 30.0, cn)
    nr.through_channel(bb, level, seed).tofile(src)
    out = subprocess.run([exe, src], check=True, capture_output=True, text=True, timeout=60).stdout
    assert out.split() == ["1", "0"]


def test_noise_is_shown_as_static_and_does_not_lock(tmp_path):
    """#18: with no carrier the decoder draws the noise (static) on its flywheel instead of
    blanking every line, and never claims a lock."""
    exe = nr.build_host(tmp_path)
    case = [c for c in nr.make_cases() if c.name == "noise"][0]
    r = nr.run_local(exe, case, {"split": 0}, _case_file(tmp_path, case))
    full = r["fields"][:-1]           # the input ends mid-field
    assert len(full) >= 8 and all(rows >= 230 for rows, _c, _h in full)   # free-running flywheel
    assert r["summary"]["synced"] == "0"


@pytest.mark.parametrize("name", ["noise", "bars_ntsc"])
def test_a_long_running_stream_counts_real_fields_only(tmp_path, name):
    """#18 (goggles, 2026-12-11): the sync stage kept the H-sync edge as a float stream index.
    Past 2^24 samples (~1.1 s) a float no longer holds every sample; ~70 s in its round-up could
    put the edge after `now`, the unsigned difference wrapped and the flywheel then ended a line
    on every 4-sample group: 3,000-25,000 "fields"/s on noise and on video. lead= starts the
    stream 1.1e9 samples (~72 s) in; the fields counted after it must be the input's own."""
    exe = nr.build_host(tmp_path)
    case = [c for c in nr.make_cases() if c.name == name][0]
    path = _case_file(tmp_path, case)
    lead = 1_100_000_000
    ref = nr.run_local(exe, case, {"split": 0}, path)
    got = nr.run_local(exe, case, {"split": 0, "lead": lead}, path)
    lead_fields = lead / (15_360_000 / 15734.2657 * 263)    # the flywheel's fields over the gap
    extra = int(got["summary"]["frames"]) - int(ref["summary"]["frames"]) - lead_fields
    assert abs(extra) <= 3, (name, ref["summary"]["frames"], got["summary"]["frames"], lead_fields)
    assert abs(len(got["fields"]) - len(ref["fields"])) <= 2, name


def test_output_does_not_depend_on_block_size_ring_or_decode_thread(tmp_path):
    """#21 F11 / C3: the sync stage carries a 4-sample group cut by a block boundary into the next
    block, and a ring slot is reused only once no line needs it (the harness overwrites it at
    once), so 37-, 701- and 4097-sample blocks, random sizes, small rings, the queued decode and
    the decode thread give exactly the fields of whole blocks, also across gaps (one of them 3
    samples). Blocks under ~16 samples are not supported: the decoder's 64-entry block map then
    cannot hold one line (the hook sends 32736-sample blocks)."""
    exe = nr.build_host(tmp_path)
    for case in nr.make_cases():
        if case.name not in ("bars_ntsc", "fade_pal"):
            continue
        path = _case_file(tmp_path, case)
        for extra in ({}, {"gaps": nr.gaps_for(case)}):
            ref = nr.run_local(exe, case, {"split": 0, **extra}, path)["fields"]
            assert len(ref) >= 5
            for plan in ({"blk": 37, "ring": 1024}, {"blk": 701, "ring": 160},
                         {"blk": 4097, "ring": 16}, {"split": 5, "async": 2, "blk": 4000, "ring": 128},
                         {"split": 3, "async": 1, "blk": 700, "ring": 160}):
                got = nr.run_local(exe, case, {"split": 0, **plan, **extra}, path)
                assert got["fields"] == ref, (case.name, plan, extra)


@pytest.mark.parametrize("pq", [0, 1, 2])
def test_two_or_more_decode_workers_give_the_same_rows(tmp_path, pq):
    """docs/NEON-AUDIT.md, "Two decode workers": the workers decode the fronts of different lines at
    once and the backs in line order; every row, in every picture mode (Auto's level comes from the
    fields before, finished by the first line of each field), equals the decode on one thread,
    across uneven blocks and gaps, on clean, noisy and colourless inputs; also with the field ends
    queued behind each field's last line (no drain), each after its field's lines."""
    exe = nr.build_host(tmp_path)
    for case in nr.make_cases():
        path = _case_file(tmp_path, case)
        for extra in ({}, {"gaps": nr.gaps_for(case)}):
            base = {"split": 0, "pq": pq, "out": "nv12", **extra}
            ref = nr.run_local(exe, case, base, path)
            assert ref["fields"]
            for plan in ({"async": 2, "workers": 1}, {"async": 2, "workers": 2, "blk": 4000, "split": 5},
                         {"async": 2, "workers": 3, "blk": 701, "ring": 160}, {"async": 1, "blk": 700},
                         {"async": 2, "workers": 2, "fieldend": 1, "blk": 4000, "split": 7},
                         {"async": 2, "workers": 1, "fieldend": 1}):
                got = nr.run_local(exe, case, {**base, **plan}, path)
                assert got["fields"] == ref["fields"], (case.name, pq, plan, extra)
                assert got["nv12"] == ref["nv12"], (case.name, pq, plan, extra)


def test_decoder_writes_the_same_nv12_rows_as_the_packed_path(tmp_path):
    """Phase B: with an NV12 target the decoder writes luma and chroma rows straight into the
    field (no packed fb, no copy in the sink). Per field the rows equal what the daemon's sink
    made from the packed rows before Phase B: the same luma bytes, pixel-pair chroma averaged over
    the field's even/odd row pair. Across uneven blocks, known gaps (rows whose partner is missing
    carry their own chroma), the queued decode and the decode thread."""
    exe = nr.build_host(tmp_path)
    for case in nr.make_cases():
        path = _case_file(tmp_path, case)
        gaps = nr.gaps_for(case)
        for plan in ({"split": 0}, {"split": 7, "gaps": gaps}, {"split": 0, "blk": 700, "async": 1},
                     {"split": 7, "gaps": gaps, "async": 2}):
            ref = nr.run_local(exe, case, plan, path)
            got = nr.run_local(exe, case, {**plan, "out": "nv12"}, path)
            assert [f[:2] for f in got["fields"]] == [f[:2] for f in ref["fields"]], (case.name, plan)
            assert got["nv12"] == ref["nv12"] and all(ref["nv12"]), (case.name, plan)


def test_sync_edges_sit_on_the_true_line_starts(tmp_path):
    """Phase C2 sync stage against the generated line starts: on clean bars and on clipped video
    every edge within SYNC_EDGE_TOLERANCE samples; on the fading channel no more off than
    EDGE_OFF_MAX_PCT; and a deliberately late edge would be caught."""
    exe = nr.build_host(tmp_path)
    for case in nr.make_cases():
        if case.name not in nr.EDGE_OFF_MAX_PCT:
            continue
        e = tmp_path / f"{case.name}.edges"
        nr.run_local(exe, case, {"split": 0, "edges": str(e)}, _case_file(tmp_path, case))
        edges = nr.read_edges(e)
        rep, problems = nr.edge_problems(case, {"split": 0}, edges)
        assert problems == [] and rep["edges"] > 1500, (case.name, rep)
        late = {k: (v + 3 if v is not None else None) for k, v in edges.items()}
        assert nr.edge_problems(case, {"split": 0}, late)[1], case.name


def _a53_object(tmp_path, name, extra):
    """The decoder as a Cortex-A53 object: with the NDK as the release build does, else with zig."""
    obj = tmp_path / f"{name}.o"
    try:
        cmd = [str(nr.ndk_clang()), "--target=aarch64-linux-android28", *nr.A53]
    except SystemExit:
        cmd = [sys.executable, "-m", "ziglang", "cc", "-target", "aarch64-linux-musl", "-mcpu=cortex_a53",
               "-O2", "-fno-math-errno"]
    r = subprocess.run([*cmd, *extra, "-c", f"-I{nr.OPENDJI}", f"-I{nr.DEVICE}",
                        str(nr.DEVICE / "rk_cvbs_demod.c"), "-o", str(obj)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return obj


def test_reference_build_is_really_scalar_and_neon_build_is_not(tmp_path):
    """The plain-C reference must contain no vector instructions (else the comparison compares
    NEON with NEON); the release build must contain the hand-written NEON paths."""
    if not nr.objdump():
        pytest.skip("llvm-objdump not installed")
    neon_obj, ref_obj = _a53_object(tmp_path, "neon", []), _a53_object(tmp_path, "ref", nr.REF)
    simd = {f["name"]: f["simd"] for f in nr.audit(neon_obj)}
    # the FM_S8 -> Q12 conversion with its declick (rk_fx_q12, inlined into the sync stage in
    # rk_cvbs_feed) and the pixel stages: a line's front, and its back (rk_line_back over
    # rk_line_finish, which the compiler may inline into it)
    assert simd["rk_cvbs_feed"] > 0 and simd["rk_line_front"] > 0
    assert simd.get("rk_line_finish", 0) + simd.get("rk_line_back", 0) > 0
    # the fused click check: 16-wide |code|, the largest of the block, compared once in a register
    assert {"abs", "umax", "umaxv"} <= nr.mnemonics(neon_obj, "rk_cvbs_feed")
    assert not {"abs", "umax", "cmhs", "umaxv"} & nr.mnemonics(ref_obj, "rk_cvbs_feed")
    # the reference has no SIMD arithmetic at all, only block copies / zeroing on q registers
    assert {f["name"]: f["simd"] for f in nr.audit(ref_obj) if f["simd"]} == {}


def test_q12_declick_matches_a_reference(tmp_path):
    """rk_fs_group_means (fused FM_S8 -> Q12 radians + declick + 4-sample group mean) against a
    Python model: random codes with clicks and -128, both FM signs, lengths around the 4- and
    16-sample NEON blocks, declick on/off. The click table must also be a threshold (every |code|
    from first_click up is a click, none below), which the NEON fast skip relies on."""
    import ctypes
    import numpy as np
    shim = tmp_path / "declick.c"
    shim.write_text('#include "rk_cvbs_demod.c"\n'
                    'static fm_cvbs_demod_t d;\n'
                    'int setup(void) { fm_cvbs_init(&d, 15360000, 1); rk_fx_tables(&d, 15360000, 0);'
                    ' return TX.first_click; }\n'
                    'int clk(int b) { return TX.clk[b]; }\n'
                    'void run(const uint8_t *p, int16_t *m, uint32_t ng, int sgn, int dc, int32_t *last)\n'
                    '{ rk_fs_group_means(p, m, ng, sgn, dc, last); }\n', encoding="utf-8")
    dll = tmp_path / "declick.dll"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", f"-I{nr.DEVICE}", f"-I{nr.OPENDJI}",
                    str(shim), "-o", str(dll)], check=True)
    lib = ctypes.CDLL(str(dll))
    first = lib.setup()
    assert 0 < first <= 128
    clicks = [bool(lib.clk(b)) for b in range(256)]
    assert clicks == [abs(b - 256 if b > 127 else b) >= first for b in range(256)]
    rng = np.random.default_rng(23)
    for ng in (0, 1, 2, 3, 4, 5, 7, 8, 9, 15, 16, 17, 250):
        n = ng * 4
        for sgn in (25939, -25939):
            for dc in (0, 1):
                codes = rng.integers(-128, 128, n).astype(np.int8)
                codes[rng.random(n) < 0.8] //= 8            # mostly quiet, some clicks
                if n > 5:
                    codes[5] = -128
                conv = ((codes.astype(np.int32) * sgn + 128) >> 8).astype(np.int16)
                q, last = conv.copy(), -7
                if dc:
                    for k in range(n):
                        if clicks[int(codes[k]) & 255]:
                            q[k] = last
                        else:
                            last = int(q[k])
                elif n:
                    last = int(q[-1])
                want = ((q.reshape(ng, 4).astype(np.int32).sum(axis=1) + 2) >> 2).astype(np.int16)
                got, got_last = np.zeros(ng, np.int16), ctypes.c_int32(-7)
                lib.run(codes.view(np.uint8).ctypes.data_as(ctypes.c_void_p),
                        got.ctypes.data_as(ctypes.c_void_p), ng, sgn, dc, ctypes.byref(got_last))
                assert np.array_equal(got, want), (ng, sgn, dc)
                assert got_last.value == last, (ng, sgn, dc)


def test_compare_dumps_sees_rounding_and_missing_rows():
    """The device check's row comparison (release build vs plain C)."""
    import numpy as np
    def dump(rows):
        return np.array([[f, r, *px] for f, r, px in rows], dtype=np.uint32).tobytes()
    px = [0x00808010 + i for i in range(640)]
    off = list(px)
    off[5] += 1 << 8                       # U one code higher
    a = dump([(0, 0, px), (0, 1, px)])
    assert nr.compare_dumps(a, a) == {"rows": 2, "rows_only_one_side": 0, "rows_differ": 0, "max_code_diff": 0}
    assert nr.compare_dumps(a, dump([(0, 0, px), (0, 1, off)]))["max_code_diff"] == 1
    assert nr.compare_dumps(a, dump([(0, 0, px)]))["rows_only_one_side"] == 1


def _through_rf(bb, mhz, offset_hz, cnr=None):
    """FM at 4 x FS, through the channel filter of a 10 or 20 MHz receiver (flat to 90 % of its
    half width) and down to FS as the hook does it: 10 MHz direct, 20 MHz as the mean of sample
    pairs. cnr: dB in 9 MHz. A model of the RF path, not a recording."""
    k = 4
    n = len(bb) // 65536 * 65536                # a fast FFT length
    spec = np.fft.rfft(bb[:n])
    up = np.fft.irfft(np.concatenate((spec, np.zeros(n * k // 2 + 1 - len(spec)))), n * k) * k
    hz = (up - 0.5) * nr.DEV_CODES / 127.0 * nr.FS / 2 + offset_hz
    iq = np.exp(2j * np.pi * np.cumsum(hz) / (nr.FS * k))
    if cnr is not None:
        rng = np.random.default_rng(1)
        iq += np.sqrt(0.5 * 10 ** (-cnr / 10) * nr.FS * k / 9e6) * (rng.standard_normal(n * k) + 1j * rng.standard_normal(n * k))
    iq = np.fft.fft(iq)
    f = np.abs(np.fft.fftfreq(n * k, 1 / (nr.FS * k)))
    edge = mhz * 0.45e6
    iq = np.fft.ifft(iq * np.clip((edge * 1.08 - f) / (edge * 0.08), 0.0, 1.0))
    iq = iq[::4] if mhz == 10 else (iq[::4] + iq[2::4]) / 2
    d = np.angle(iq[1:] * np.conj(iq[:-1])) * 127.0 / np.pi
    return np.clip(np.round(d), -127, 127).astype(np.int8)


def _at_rate(bb, fs):
    """The composite as the FM_S8 stream of that rate: band-limited resampling."""
    if fs == nr.FS:
        return nr.to_fm_s8(bb)
    n = len(bb) // 65536 * 65536
    m = n * (fs // 5120000) // 3
    spec = np.fft.rfft(bb[:n])
    up = np.fft.irfft(np.concatenate((spec, np.zeros(m // 2 + 1 - len(spec)))), m) * m / n
    return nr.to_fm_s8(up, nr.FS / fs)


def _bar_colour(exe, tmp_path, pal, burst_scale, acc=1, pq=0, rf=None, narrow=0, above=None, fs=nr.FS):
    """Colour strength of the 75 % bars as a share of their correct Cb/Cr, and the largest hue
    error (degrees), with the burst and the chroma both at burst_scale x nominal. rf: (MHz,
    carrier offset in Hz) sends them through _through_rf first. above: the level of a field without
    bars above them, 0 blanking to 1 white. fs: the sample rate (20480000 High, 30720000 Full)."""
    import math
    from raven_analog.fmrec import read_dump
    src = tmp_path / "bars.fm8"
    bb = nr.composite(pal, 8, burst_ire=20.0, cscale=burst_scale)
    if above is not None:
        (lines, first), us = (312, 23) if pal else (262, 20), nr.FS * 1e-6
        for i, s in enumerate(nr.line_starts(pal, 8)):
            if first <= i % lines < first + 140:
                bb[s + int(10.5 * us):s + int(62 * us)] = nr.BLANK + above * (nr.WHITE - nr.BLANK)
    src.write_bytes((_through_rf(bb, *rf) if rf else _at_rate(bb, fs)).tobytes())
    dump = tmp_path / "bars.dump"
    subprocess.run([str(exe), f"in={src}", "color=1", "std=" + ("pal" if pal else "ntsc"), f"acc={acc}",
                    f"pq={pq}", f"narrow={narrow}", f"fs={fs}", f"dump={dump}"], check=True, capture_output=True)
    d = read_dump(dump.read_bytes())
    first = 30 if above is None else 160
    px = np.array([d[sorted(d)[5]][r] for r in range(first, first + 30)])
    share, hue = [], []
    for i, c in enumerate([(1, 1, 0), (0, 1, 1), (0, 1, 0), (1, 0, 1), (1, 0, 0), (0, 0, 1)], 1):
        seg = px[:, int((i + .3) * 640 / 7):int((i + .7) * 640 / 7)]
        cb = np.median(((seg >> 8) & 255).astype(int)) - 128
        cr = np.median(((seg >> 16) & 255).astype(int)) - 128
        r, g, b = (0.75 * v for v in c)
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b      # the decoder writes BT.709
        ecb, ecr = 224 * (b - y) / 1.8556, 224 * (r - y) / 1.5748
        share.append(math.hypot(cb, cr) / math.hypot(ecb, ecr))
        hue.append(abs((math.degrees(math.atan2(cr, cb) - math.atan2(ecr, ecb)) + 180) % 360 - 180))
    return float(np.mean(share)), max(hue)


def test_colour_ntsc_bars_have_their_level_and_a_weak_burst_keeps_colour(tmp_path):
    """ACC + phase colour killer (cvbs_acc=1): bars at a nominal burst come out at their level,
    a burst at 0.4x nominal (what an FM link often leaves) still in colour, hue right. The old
    path (acc=0) killed colour below ~0.95x and gave 0.6x of the level."""
    exe = nr.build_host(tmp_path)
    for scale, lo, hi in ((1.0, 0.95, 1.1), (0.7, 0.95, 1.1), (0.4, 0.9, 1.1)):
        share, hue = _bar_colour(exe, tmp_path, False, scale)
        assert lo <= share <= hi, (scale, share)
        assert hue < 10.0, (scale, hue)
    share, _ = _bar_colour(exe, tmp_path, False, 0.7, acc=0)
    assert share == 0.0


def test_colour_pal_bars_have_their_hue_and_level(tmp_path):
    """PAL V-switch: the burst swings +-45 deg about -U line to line and V flips with it. Locked
    to each line's burst without the switch, the bars came out on one axis (hue off by up to
    134 deg: red as green, white as purple) at 0.63 of their level. The level is set to 40 % of
    the bars' (RK_ACC_CAL_PAL, what looked right from a real PAL camera on the goggles)."""
    exe = nr.build_host(tmp_path)
    for scale, lo, hi in ((1.0, 0.35, 0.45), (0.5, 0.3, 0.45)):
        share, hue = _bar_colour(exe, tmp_path, True, scale)
        assert lo <= share <= hi, (scale, share)
        assert hue < 10.0, (scale, hue)


def test_colour_at_10_mhz_stays_near_20_mhz(tmp_path):
    """The 10 MHz channel filter cuts one FM sideband of the burst and ACC took that for a weak
    burst: colour came out up to 1.4x of the level at 20 MHz. narrow=1 limits that correction."""
    exe = nr.build_host(tmp_path)
    for pal, before in ((False, 1.35), (True, 1.10)):
        wide, _ = _bar_colour(exe, tmp_path, pal, 1.0, pq=1, rf=(20, -5e5))
        old, _ = _bar_colour(exe, tmp_path, pal, 1.0, pq=1, rf=(10, -5e5))
        new, _ = _bar_colour(exe, tmp_path, pal, 1.0, pq=1, rf=(10, -5e5), narrow=1)
        assert old > before * wide, (pal, old, wide)
        assert 0.8 * wide < new < 1.25 * wide, (pal, new, wide)
        assert new < 0.95 * old, (pal, new, old)


@pytest.mark.parametrize("pal", [False, True])
def test_colour_strength_follows_neither_the_scene_nor_a_weak_burst(tmp_path, pal):
    """ACC read the burst against the line's own span, which moves with the picture: under a white sky
    colour came out 10 % weaker than under a dark one. A weak burst lost up to 25 % to a square root
    that had not settled. The hue is right within 3 degrees."""
    exe = nr.build_host(tmp_path)
    full, hue = _bar_colour(exe, tmp_path, pal, 1.0, pq=1)
    assert hue < 4.0, hue
    dark, light = (_bar_colour(exe, tmp_path, pal, 1.0, pq=1, above=a)[0] for a in (0.05, 1.0))
    assert abs(light / dark - 1.0) < 0.02, (dark, light)
    weak, hue = _bar_colour(exe, tmp_path, pal, 0.25, pq=1)
    assert 0.88 * full < weak < 1.05 * full and hue < 5.0, (full, weak, hue)


@pytest.mark.parametrize("pal", [False, True])
def test_colour_is_as_strong_at_high_and_full(tmp_path, pal):
    """The comb between two samples keeps more of the colour at a higher rate: it came out 12 to 25 %
    stronger than at Standard."""
    exe = nr.build_host(tmp_path)
    std, high, full = (_bar_colour(exe, tmp_path, pal, 1.0, fs=fs)[0] for fs in (15360000, 20480000, 30720000))
    assert abs(high / std - 1.0) < 0.04 and abs(full / std - 1.0) < 0.04, (std, high, full)


def test_setup_keeps_the_colour_with_the_luma(tmp_path):
    """Setup shrinks a camera's luma and chroma alike, not its burst: a camera with it came out 7.5 %
    pale next to its own luma."""
    exe = nr.build_host(tmp_path)
    src, dump = tmp_path / "setup.fm8", tmp_path / "setup.bin"
    nr.to_fm_s8(nr.composite(False, 8, box=False, burst_ire=20.0)).view(np.uint8).tofile(src)
    got = []
    for setup in (0, 1):
        subprocess.run([str(exe), f"in={src}", "std=ntsc", f"setup={setup}", f"dump={dump}"], check=True, capture_output=True)
        rows = np.fromfile(dump, dtype=np.uint32).reshape(-1, 642)
        rows = rows[(rows[:, 0] == 5) & (rows[:, 1] > 30) & (rows[:, 1] < 200)][:, 2:]
        red = rows[:, int(5.35 * 640 / 7):int(5.65 * 640 / 7)] >> 16 & 255
        got.append(float(red.mean()) - 128.0)
    assert abs(got[1] / got[0] * 0.925 - 1.0) < 0.02, got


def test_colour_at_20_mhz_goes_grey_no_earlier_than_at_10(tmp_path):
    """20 MHz reception lets in noise above the colour, and the fade took the same colour for a 5 dB
    weaker one: grey at a carrier-to-noise ratio where the burst still locks every line. With wide=1
    the picture is nearer the clean one, and noise alone stays grey."""
    exe = nr.build_host(tmp_path)
    src, dump = tmp_path / "in.fm8", tmp_path / "out.bin"

    def run(fm, *args):
        fm.view(np.uint8).tofile(src)
        subprocess.run([str(exe), f"in={src}", "std=ntsc", "pq=1", f"dump={dump}", *args], check=True, capture_output=True)
        d = np.fromfile(dump, dtype=np.uint32).reshape(-1, 642)
        d = d[(d[:, 0] >= d[:, 0].max() - 3) & (d[:, 0] < d[:, 0].max()) & (d[:, 1] < 236)][:, 2:]
        return (d >> 8 & 255).astype(float) - 128 + 1j * ((d >> 16 & 255).astype(float) - 128)

    bb = nr.composite(False, 14, box=False, burst_ire=20.0)
    clean = run(_through_rf(bb, 20, 0))
    noisy = _through_rf(bb, 20, 0, cnr=12)
    error = lambda z: float(np.sqrt(np.mean(np.abs(z - clean) ** 2)))
    old, new = (run(noisy, f"wide={w}") for w in (0, 1))
    assert error(new) < 0.75 * error(old) and error(new) < 0.6 * error(0 * clean), (error(old), error(new))
    noise = run(nr.through_channel(np.zeros(len(bb)), 0.0, seed=5, carrier=False), "wide=1")
    assert np.mean(np.any(noise != 0, axis=1)) < 0.02


def test_colour_noise_stays_grey(tmp_path):
    from raven_analog.fmrec import read_dump
    exe = nr.build_host(tmp_path)
    src = tmp_path / "noise.fm8"
    src.write_bytes(np.random.default_rng(1).integers(-127, 128, 15360000 // 2, dtype=np.int8).tobytes())
    dump = tmp_path / "noise.dump"
    subprocess.run([str(exe), f"in={src}", "color=1", f"dump={dump}"], check=True, capture_output=True)
    d = read_dump(dump.read_bytes())
    px = np.array([d[f][r] for f in d for r in d[f]])
    coloured = np.mean(np.any((((px >> 8) & 255) != 128) | (((px >> 16) & 255) != 128), axis=1))
    assert coloured < 0.02, coloured


def test_colour_bars_keep_their_hue_and_level_in_picture_auto(tmp_path):
    """Picture Auto (docs/PICTURE-PLAN.md) filters the chroma with its own zero-phase and
    vertical filters: on clean bars (level 0) the PAL V-switch and the NTSC level must hold
    there too, within the same bounds as Sharp."""
    exe = nr.build_host(tmp_path)
    for pal, lo, hi in ((False, 0.85, 1.1), (True, 0.33, 0.47)):
        share, hue = _bar_colour(exe, tmp_path, pal, 1.0, pq=1)
        assert lo <= share <= hi, (pal, share)
        assert hue < 10.0, (pal, hue)


def _burst_hits(exe, tmp_path, pal):
    """Colour bars with a 1 us noise burst (sigma 40 codes) on the burst of 10 % of the lines, as a
    fade or a near-click does: (share of grey lines, share with a hue > 20 deg off) in the bars."""
    rng = np.random.default_rng(3)
    bb = nr.composite(pal, 30, color=True, box=False)
    fm = nr.to_fm_s8(bb).astype(np.int16)
    us = nr.FS * 1e-6
    for s in nr.line_starts(pal, 30):
        if rng.random() < 0.10:
            p = s + int(5.3 * us) + rng.integers(0, int(1.5 * us))
            fm[p:p + int(us)] += rng.normal(0, 40, int(us)).astype(np.int16)
    src, dump = tmp_path / "hits.fm8", tmp_path / "hits.bin"
    np.clip(fm, -127, 127).astype(np.int8).view(np.uint8).tofile(src)
    subprocess.run([str(exe), f"in={src}", "std=" + ("pal" if pal else "ntsc"), f"dump={dump}"],
                   check=True, capture_output=True)
    raw = np.fromfile(dump, dtype=np.uint32).reshape(-1, 642)
    rows = [rec[2:] for rec in raw if rec[0] >= 6 and 30 <= rec[1] < 200]
    cb = np.array([(p >> 8 & 255).astype(float) for p in rows]) - 128
    cr = np.array([(p >> 16 & 255).astype(float) for p in rows]) - 128
    a0, a1 = (10.5, 62.5) if pal else (9.4, 62.0)
    cols = np.array([int(((a0 + (i + 0.5) * (a1 - a0) / 8) - 9.75) / 52.4 * 640) + d
                     for i in range(8) for d in (-8, 0, 8)])
    ref = np.median(cb[:, cols], 0) + 1j * np.median(cr[:, cols], 0)
    cols, ref = cols[np.abs(ref) > 20], ref[np.abs(ref) > 20]
    z = cb[:, cols] + 1j * cr[:, cols]
    grey = np.abs(z).mean(1) < 0.25 * np.abs(ref).mean()
    off = np.median(np.abs(np.degrees(np.angle(z * np.conj(ref)))), 1) > 20
    return grey.mean(), (off & ~grey).mean()


@pytest.mark.parametrize("pal", [False, True])
def test_a_bad_burst_neither_greys_a_line_nor_turns_its_hue(tmp_path, pal):
    """docs/PICTURE-PLAN.md, colour killer: v0.1.05 turned 1.8 % (NTSC) / 1.5 % (PAL) of these
    lines grey and gave 4.5 % / 4.1 % a wrong hue; the burst flywheel neither."""
    exe = nr.build_host(tmp_path)
    grey, off = _burst_hits(exe, tmp_path, pal)
    assert grey == 0.0, grey
    assert off < 0.01, off


def _shed_run(exe, src, *args):
    r = subprocess.run([str(exe), f"in={src}", "std=ntsc", "async=2", "workers=2", "fieldend=1", "rt=1",
                        "blk=16368", *args], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    sm = nr.parse(r.stdout)["summary"]
    return int(sm["shed"]), int(sm["lat_p99"]) / 1000.0


@pytest.mark.skipif((os.cpu_count() or 1) < 4, reason="real time with two workers and a feeder")
def test_shedding_on_backlog_time(tmp_path):
    """docs/NEON-AUDIT.md, "Shedding on backlog time": 2 s of bars fed in real time with two decode
    workers at ~30 us a line (slow=25). A 20 ms USB hiccup every 100 ms: shedding on 12 ms of
    backlog drops far fewer fields than on 160 lines (whose samples arrive late anyway). An
    overloaded decoder (90 us a line): both shed, and the 12 ms rule keeps the delay bounded."""
    exe = nr.build_host(tmp_path)
    src = tmp_path / "bars.fm8"
    nr.to_fm_s8(nr.composite(False, 120, color=True, box=False)).view(np.uint8).tofile(src)
    shed, _ = _shed_run(exe, src, "slow=25", "shed_us=12000")
    assert shed == 0                                   # keeps up: never sheds
    by_lines, _ = _shed_run(exe, src, "slow=25", "hiccup=20:100", "shed_lines=160")
    by_time, _ = _shed_run(exe, src, "slow=25", "hiccup=20:100", "shed_us=12000")
    assert by_time * 2 <= by_lines, (by_time, by_lines)
    shed, p99 = _shed_run(exe, src, "slow=90", "shed_us=12000")
    assert shed > 20 and p99 < 25.0, (shed, p99)


def test_patience_needs_time_to_spare(tmp_path):
    src = tmp_path / "p.c"
    src.write_text(r'''
#include <assert.h>
#include "fm_cvbs_demod.h"
#include "rk_cvbs_stream.h"
int main(void)
{
    unsigned mean = 0;
    assert(!rk_cvbs_patience_us(&mean, 0, 51000));             /* the rate is not known yet */
    assert(rk_cvbs_patience_us(&mean, 31000, 51000) == RK_CVBS_PATIENCE_US);
    assert(!rk_cvbs_patience_us(&mean, 31000, 25000));         /* 8 KiB blocks: the ring would fill */
    for (int i = 0; i < 20; i++) assert(rk_cvbs_patience_us(&mean, 70000, 51000));    /* a burst */
    for (int i = 0; i < 1000; i++) rk_cvbs_patience_us(&mean, 50000, 51000);
    assert(!rk_cvbs_patience_us(&mean, 50000, 51000));         /* really slow */
    return 0;
}
''', encoding="utf-8")
    exe = tmp_path / "p.exe"
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-UNDEBUG", f"-I{nr.OPENDJI}",
                    f"-I{nr.DEVICE}", src, "-o", exe], check=True)
    subprocess.run([exe], check=True, timeout=5)


def test_worker_cannot_claim_unpublished_record(tmp_path):
    """Advance the producer and a peer between the worker's two queue loads."""
    src = tmp_path / "claim.c"
    src.write_text(r'''
#include <assert.h>
static void after_load(const void *p);
#define __atomic_load_n(p, order) ({ __auto_type snapshot = __atomic_load_n(p, order); after_load(p); snapshot; })
#include "rk_cvbs_demod.c"
#undef __atomic_load_n

static volatile int quit;
static void after_load(const void *p)
{
    if (!g_lq.w && (p == &g_lq.w || p == &g_lq.claim))
        g_lq.w = g_lq.claim = g_lq.r = 1;
}
static void idle(uint32_t *p, uint32_t seen)
{
    assert(p == &g_lq.w && seen == 1);
    quit = 1;
}
static void stale_marker(const struct rk_cvbs_field_end *f)
{
    quit = 1;
}
int main(void)
{
    g_lq.mode = 2;
    g_lq.wait = idle;
    rk_cvbs_set_field_end(stale_marker);
    g_lq.rec[1].marker = 1; /* stale slot, never published */
    rk_cvbs_decode_worker(&quit);
    return g_lq.claim != 1 || g_lq.r != 1;
}
''', encoding="utf-8")
    exe = tmp_path / ("claim.exe" if os.name == "nt" else "claim")
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-UNDEBUG",
                    f"-I{nr.OPENDJI}", f"-I{nr.DEVICE}", src, "-o", exe], check=True)
    subprocess.run([exe], check=True, timeout=5)


@pytest.mark.parametrize("pal,setup", [(True, 0), (False, 0), (False, 7.5)])
def test_auto_shadow_steps(tmp_path, monkeypatch, pal, setup):
    """Keep the same shadow steps when the brightest patch changes."""
    exe = nr.build_host(tmp_path)
    src, dump = tmp_path / "grey.fm8", tmp_path / "grey.bin"
    levels = []
    fields = 7 if pal or setup else 27      # black sinks to a camera without setup over ~20 fields
    for peak in (30, 95):
        bars = [(setup + y, 0, 0) for y in (0, 3, 6, 9, 12, 16)] + [(peak, 0, 0)]
        monkeypatch.setattr(nr, "BARS", bars)
        bb = nr.composite(pal, fields, box=False)
        nr.through_channel(bb, 24, seed=7).tofile(src)
        subprocess.run([exe, f"in={src}", f"dump={dump}", "pq=1", "color=1",
                        "std=pal" if pal else "std=ntsc"], check=True, capture_output=True)
        a = np.fromfile(dump, dtype="<u4").reshape(-1, 642)
        y = a[(a[:, 0] >= fields - 3) & (a[:, 1] > 15) & (a[:, 1] < 220), 2:] & 255
        assert len(y) >= 600
        steps = np.array([y[:, x-20:x+20].mean() for x in range(45, 540, 91)])
        assert 16 <= steps[0] < 20
        assert np.min(np.diff(steps)) > 3
        levels.append(steps)
    assert np.max(abs(levels[0] - levels[1])) < 8, levels
