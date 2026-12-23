"""#23: shared regression inputs, plain-C vs NEON comparison and the release-binary SIMD audit.

    python -m raven_analog.neon_regress inputs [OUT]       write the shared FM_S8 inputs
    python -m raven_analog.neon_regress host [--json F]    build + run the harness on this PC
    python -m raven_analog.neon_regress device [--serial S] [--json F]
                                                            NEON vs plain C on the goggles
    python -m raven_analog.neon_regress audit ELF...       NEON instructions per function

The harness is device/tests/rk_cvbs_regress.c: the decoder's own stream API, fed one FM_S8 file.

- On a PC only the plain-C paths exist (x86). `host` checks what does not need NEON: the golden
  output (GOLDEN, recorded from the decoder that C1-C3 checked against the float path) bit for
  bit, the sync edges against the true line starts of the generated inputs, identical field
  hashes however the stream is cut into blocks (USB delivery) and with a small ring, the same
  output twice (determinism), queued decoding, lock and colour on the bars, and decoding that
  continues after known gaps. It also ranks the stages by CPU share.
- `device` builds the harness twice for the goggles' A53 from the same source and flags as the
  release daemon (device/build.sh): the NEON build and a plain-C reference (-DRK_NO_NEON
  -fno-vectorize -fno-slp-vectorize). Both run on the same inputs in a RAM folder on the
  goggles (/dev, tmpfs) and must give the same field hashes: the NEON paths are integer or
  exact comparisons, so the intended tolerance is zero. The plain-C and hand-NEON builds must
  also give the golden output. It reports per-stage timings and the per-block feed time.
- `audit` disassembles release binaries (llvm-objdump) and counts vector instructions per
  function, so "NEON in the shipped binary" is checked in the binary, not in the source.

Inputs are generated, not recorded, so they are reproducible and hold no RF capture.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DEVICE = ROOT / "device"
OPENDJI = ROOT / "third_party" / "opendji" / "sdr"
HARNESS = DEVICE / "tests" / "rk_cvbs_regress.c"
FS = 15_360_000
DEV_CODES = 3.6e6 * 2.0 / FS * 127.0          # baseband 1.0 = 3.6 MHz deviation, as the suite uses
REMOTE = "/dev/rk-regress"                     # tmpfs on Goggles 3 fw 1600: RAM only
# Release flags of rk_analogd (device/build.sh) that matter for code generation.
A53 = ["-mcpu=cortex-a53", "-O2", "-fno-math-errno"]
REF = ["-DRK_NO_NEON", "-fno-vectorize", "-fno-slp-vectorize"]
# Hand-written NEON only (no auto-vectorisation): must equal REF bit for bit. The release build may
# differ from REF by rounding only: its auto-vectorised loops fuse multiply-adds differently from
# the scalar code (measured on the goggles 2026-12-10: with -ffp-contract=off both agree exactly).
HAND = ["-fno-vectorize", "-fno-slp-vectorize"]
PIXEL_TOLERANCE = 1    # release vs plain C: same fields and rows, each Y/U/V code within this


# ----------------------------------------------------------------------------- inputs

# 75 % colour bars: luma IRE above blank, chroma amplitude (IRE) and phase (degrees)
BARS = [(75.0, 0.0, 0.0), (67.5, 31.3, 167.0), (53.0, 44.0, 283.0), (44.5, 41.3, 241.0),
        (30.5, 41.3, 61.0), (21.5, 44.0, 103.0), (7.5, 31.3, 347.0)]
SYNC, BLANK, WHITE = 0.0, 0.28, 0.90
IRE = (WHITE - BLANK) / 100.0
# Burst peak in IRE. Nominal is 20 (NTSC 40 p-p, PAL ~21): after the decoder's baseband LPF that
# lands at burst_amp2 ~0.013 (PAL) / ~0.016 (NTSC), at the colour killer's lower edge (0.014),
# so PAL bars at nominal burst get no colour (docs/NEON-AUDIT.md, finding for #6). The inputs
# use a stronger burst so the chroma paths are exercised.
BURST_IRE = 30.0


def composite(pal: bool, n_fields: int, color: bool = True, box: bool = True,
              burst_ire: float = BURST_IRE, cscale: float = 1.0) -> np.ndarray:
    """Baseband 0..1 (sync 0, blank 0.28, white 0.9): colour bars with a white box that moves
    every field, so a field out of order changes its hash. The subcarrier runs continuously over
    the stream, as a camera's does (the colour killer compares burst phases between lines)."""
    line_hz = 15625.0 if pal else 15734.2657
    lines = 312 if pal else 262
    nom = FS / line_hz
    fsc = 4433618.75 if pal else 3579545.45
    total = int(round(nom * lines * n_fields))
    bb = np.full(total, BLANK)
    us = FS * 1e-6
    a0, a1 = (10.5, 62.5) if pal else (9.4, 62.0)
    n_line = int(round(nom)) + 2
    t = np.arange(n_line)
    xs = np.linspace(a0, a1, len(BARS) + 1) * us
    for fi in range(n_fields):
        f0 = int(round(fi * lines * nom))
        bx0 = a0 * us + (fi % 6) * 6 * us
        for ln in range(lines):
            s = f0 + int(round(ln * nom))
            e = min(total, s + n_line)
            row = np.full(e - s, BLANK)
            if ln < 3:                                        # broad V-sync pulses, 0.5H apart
                for sub in (0.0, 0.5):
                    p = int(round(sub * nom))
                    row[p:p + int(27.0 * us)] = SYNC
            else:
                row[:int(4.7 * us)] = SYNC
                if ln < 20:
                    bb[s:e] = row
                    continue
                k = t[:e - s]
                odd = pal and (ln & 1)
                if color:                                     # burst: NTSC 180 deg, PAL 135/225
                    bph = math.radians(225.0 if odd else 135.0) if pal else math.pi
                    b0, b1 = int(5.3 * us), int(7.8 * us)
                    row[b0:b1] += cscale * burst_ire * IRE * np.cos(2 * math.pi * fsc * (s + k[b0:b1]) / FS + bph)
                for i, (y, c, ph) in enumerate(BARS):
                    lo, hi = int(xs[i]), int(xs[i + 1])
                    row[lo:hi] = BLANK + y * IRE
                    if color and c:
                        phi = math.radians(-ph if odd else ph)
                        row[lo:hi] += cscale * c * IRE * np.cos(2 * math.pi * fsc * (s + k[lo:hi]) / FS + phi)
                if box and 60 <= ln - (23 if pal else 20) < 120:
                    row[int(bx0):int(bx0 + 8 * us)] = WHITE
            bb[s:e] = row
    return bb


def line_starts(pal: bool, n_fields: int) -> np.ndarray:
    """Sample index of every line's H-sync edge in composite(pal, n_fields)."""
    lines = 312 if pal else 262
    nom = FS / (15625.0 if pal else 15734.2657)
    return np.array(sorted(int(round(fi * lines * nom)) + int(round(ln * nom))
                           for fi in range(n_fields) for ln in range(lines)), dtype=np.int64)


def read_edges(path: Path) -> dict:
    """An edges=FILE dump -> {(field, row): edge sample or None (flywheel line)}."""
    out = {}
    for line in Path(path).read_text().splitlines():
        f, r, valid, e = (int(x) for x in line.split())
        out[(f, r)] = e if valid else None
    return out


def edge_errors(edges: dict, truth: np.ndarray) -> np.ndarray:
    """Distance of every valid edge to the nearest true line start, in samples."""
    e = np.array([v for v in edges.values() if v is not None], dtype=np.int64)
    if not e.size:
        return e
    i = np.clip(np.searchsorted(truth, e), 1, len(truth) - 1)
    return np.minimum(np.abs(truth[i] - e), np.abs(truth[i - 1] - e))


def to_fm_s8(bb: np.ndarray, gain: float = 1.0) -> np.ndarray:
    """The hook's format 5: discriminator output, 127 codes per pi, saturating."""
    return np.clip(np.round((bb - 0.5) * DEV_CODES * gain), -127, 127).astype(np.int8)


def through_channel(bb: np.ndarray, cnr_db: np.ndarray | float, seed: int, carrier: bool = True) -> np.ndarray:
    """A real FM receiver at the given carrier-to-noise ratio: phase-modulate, add complex
    noise, discriminate (angle of s[k] * conj(s[k-1])). Low CNR gives the FM clicks."""
    rng = np.random.default_rng(seed)
    dphi = (bb - 0.5) * DEV_CODES * math.pi / 127.0
    s = np.exp(1j * np.cumsum(dphi)) if carrier else np.zeros(len(bb), complex)
    sigma = np.sqrt(0.5 * 10.0 ** (-np.asarray(cnr_db, float) / 10.0))
    s = s + sigma * (rng.standard_normal(len(bb)) + 1j * rng.standard_normal(len(bb)))
    d = np.angle(s[1:] * np.conj(s[:-1]))
    d = np.concatenate(([0.0], d))
    return np.clip(np.round(d * 127.0 / math.pi), -127, 127).astype(np.int8)


@dataclass
class Case:
    name: str
    std: str
    color: int
    fields: int
    locks: bool           # a picture is expected (synced, fields decoded)
    colored: bool         # colour lock expected
    data: np.ndarray = field(repr=False, default=None)


def make_cases() -> list[Case]:
    ntsc, pal = composite(False, 8), composite(True, 8)
    n = len(pal)
    fade = np.concatenate([np.full(n // 3, 30.0), np.linspace(30.0, 6.0, n - 2 * (n // 3)),
                           np.full(n // 3, 6.0)])
    return [
        Case("bars_ntsc", "auto", 1, 8, True, True, to_fm_s8(ntsc)),
        Case("bars_pal", "pal", 1, 8, True, True, to_fm_s8(pal)),
        Case("fade_pal", "pal", 1, 8, True, False, through_channel(pal, fade, seed=23)),
        Case("clip_ntsc", "auto", 1, 8, True, False, to_fm_s8(ntsc, gain=2.5)),
        Case("noise", "auto", 1, 8, False, False, through_channel(np.zeros(n), 0.0, seed=5, carrier=False)),
    ]


def write_inputs(out: Path) -> list[Case]:
    out.mkdir(parents=True, exist_ok=True)
    cases = make_cases()
    for c in cases:
        c.data.view(np.uint8).tofile(out / f"{c.name}.fm8")
    (out / "cases.json").write_text(json.dumps(
        [{k: getattr(c, k) for k in ("name", "std", "color", "fields", "locks", "colored")} for c in cases],
        indent=1), encoding="utf-8")
    return cases


# ----------------------------------------------------------------------------- runs

# Phase C4: the decoder has one path (the fixed-point sync and pixel stages fed the receive blocks
# in place), so there is no float reference to compare with any more. Its output is pinned
# instead: GOLDEN originally pinned what the C3 decoder gave for each case. SmartColor's
# intentional chroma changes update the eight coloured pixel references; noise, field lengths,
# summary and sync-edge hashes remain unchanged. Every build must reproduce the reviewed
# reference bit for bit. Edges are also checked against the generated true line starts.
GOLDEN = ROOT / "host" / "tests" / "data" / "c4_golden.json"
SYNC_EDGE_TOLERANCE = 2          # samples: an edge further off the true line start is "off"
# per case that locks: the most edges off the true line start (%), and the largest error (samples)
# on clean input without gaps (None: not checked). Measured on the C3/C4 decoder 2026-12-11:
# bars 0 % (max 1), clip 0 % (max 2), with gaps <= 0.3 %; fade_pal 6.6-7.1 % (the float sync had
# 7.3-8.7 %).
EDGE_OFF_MAX_PCT = {"bars_ntsc": 0.5, "bars_pal": 0.5, "clip_ntsc": 0.5, "fade_pal": 8.0}
EDGE_MAX_CLEAN = {"bars_ntsc": SYNC_EDGE_TOLERANCE, "bars_pal": SYNC_EDGE_TOLERANCE,
                  "clip_ntsc": SYNC_EDGE_TOLERANCE}


def gaps_for(case: Case) -> str:
    """Three known gaps: one of 2401 samples, a tiny one of 3 (inside a 4-sample sync group) and
    a long one of 150000 (~10 ms)."""
    n = len(case.data)
    return f"{n // 3}:2401,{n // 2 + 1}:3,{2 * n // 3}:150000"


def plans(case: Case) -> list[dict]:
    """The runs per case: whole hook blocks, uneven blocks (seed 7), small blocks in a big ring,
    each without and with known gaps. All of them must give the same fields as split0 (and
    split0/gaps): the output may not depend on how the stream is cut."""
    g = gaps_for(case)
    out = []
    for extra in ({}, {"gaps": g}):
        out.append({"split": 0, **extra})
        out.append({"split": 7, **extra})
        out.append({"split": 0, "blk": 4096, "ring": 160, **extra})
    return out


def plan_key(plan: dict) -> str:
    return (f"split{plan['split']}" + (f"/blk{plan['blk']}" if plan.get("blk") else "") +
            (f"/ring{plan['ring']}" if plan.get("ring") else "") + ("/gaps" if plan.get("gaps") else "") +
            (f"/async{plan['async']}" if plan.get("async") else ""))


def golden_key(case: Case, plan: dict) -> str:
    return f"{case.name}/{'gaps' if plan.get('gaps') else 'whole'}"


def args_for(case: Case, plan: dict, path: str) -> list[str]:
    a = [f"in={path}", f"color={case.color}", f"std={case.std}", f"split={plan['split']}"]
    for k in ("gaps", "repeat", "blk", "ring", "async", "workers", "fieldend", "rt", "hiccup", "slow",
              "shed_us", "shed_lines", "pq", "out", "dump", "edges", "lead"):
        if plan.get(k):
            a.append(f"{k}={plan[k]}")
    # async: #6/#11 1 queued decode, 2 decode threads (workers=N); pq: 1 Auto, 2 Rescue; out=nv12: Phase B, the decoder
    # writes NV12 rows itself; edges: per decoded line "field row edge_valid edge_samp"
    return a


def golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def golden_problems(case: Case, plan: dict, r: dict, nv12: dict | None = None,
                    edges_sha: str | None = None, label: str = "") -> list[str]:
    """A run (and optionally its out=nv12 run and edges dump) against the recorded output."""
    g = golden()[golden_key(case, plan)]
    where = f"{case.name} {plan_key(plan)}{(' ' + label) if label else ''}"
    out = []
    if [list(f) for f in r["fields"]] != g["fields"]:
        out.append(f"{where}: fields differ from the golden output")
    if any(r["summary"].get(k) != v for k, v in g["summary"].items()):
        out.append(f"{where}: summary differs from the golden output")
    if nv12 is not None and nv12["nv12"] != g["nv12"]:
        out.append(f"{where}: NV12 rows differ from the golden output")
    if edges_sha is not None and edges_sha != g["edges_sha256"]:
        out.append(f"{where}: sync edges differ from the golden output")
    return out


def edge_problems(case: Case, plan: dict, edges: dict) -> tuple[dict, list[str]]:
    """Edges against the true line starts of the generated input."""
    if case.name not in EDGE_OFF_MAX_PCT:
        return {}, []
    err = edge_errors(edges, line_starts(case.std == "pal", case.fields))
    off = float((err > SYNC_EDGE_TOLERANCE).mean() * 100) if err.size else 100.0
    out = {"edges": int(err.size), "edges_off_pct": round(off, 2),
           "edge_err_max": int(err.max()) if err.size else None}
    probs = []
    if off > EDGE_OFF_MAX_PCT[case.name]:
        probs.append(f"{case.name} {plan_key(plan)}: {off:.2f} % of edges off the true line start "
                     f"(at most {EDGE_OFF_MAX_PCT[case.name]} %)")
    lim = EDGE_MAX_CLEAN.get(case.name)
    if lim is not None and not plan.get("gaps") and err.size and err.max() > lim:
        probs.append(f"{case.name} {plan_key(plan)}: an edge {int(err.max())} samples off the true line "
                     f"start on clean input (at most {lim})")
    return out, probs


def parse(text: str) -> dict:
    """Harness output -> {'fields': [(rows, color, hash)], 'nv12': [hash of the field's NV12 rows],
    'summary': {...}, 'job_ns': {...}, 'prof': {...}}"""
    res = {"fields": [], "nv12": [], "summary": {}, "job_ns": {}, "prof": {}}
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        kv = dict(p.split("=", 1) for p in rest.split() if "=" in p)
        if kind == "field":
            res["fields"].append((int(kv["rows"]), int(kv["color"]), kv["hash"]))
            res["nv12"].append(kv.get("nv12"))
        elif kind == "summary":
            res["summary"] = kv
        elif kind == "job_ns":
            stage = kv.pop("stage")          # before the values: the right side runs first
            res["job_ns"][stage] = {k: int(v) for k, v in kv.items()}
        elif kind == "prof":
            res["prof"] = {k: int(v) for k, v in kv.items()}
    return res


def build_host(out: Path) -> Path:
    exe = out / ("rk_cvbs_regress.exe" if os.name == "nt" else "rk_cvbs_regress")
    subprocess.run([sys.executable, "-m", "ziglang", "cc", "-O2", "-Wall", "-Wextra", "-Wno-unused-parameter",
                    f"-I{OPENDJI}", f"-I{DEVICE}", "-o", str(exe), str(HARNESS), str(DEVICE / "rk_cvbs_demod.c")],
                   check=True)
    return exe


def run_local(exe: Path, case: Case, plan: dict, path: Path) -> dict:
    r = subprocess.run([str(exe), *args_for(case, plan, str(path))], capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise RuntimeError(f"{case.name} {plan}: exit {r.returncode}: {r.stderr.strip()}")
    return parse(r.stdout)


def shares(prof: dict) -> dict:
    """CPU share of the decoder stages. "scale" is the line sink: in the harness that is its own
    row hashing, not the VIDEO0 scaler, so it is left out."""
    stages = ("fm", "gate", "sync", "decode")   # "wait" (decode thread) is idle time, not work
    total = sum(prof.get(s, 0) for s in stages) or 1
    return {s: round(100.0 * prof.get(s, 0) / total, 1) for s in stages}


def host(json_out: Path | None = None) -> dict:
    """Run every case and plan on this PC: the golden output, edges against the true line starts,
    the same output however the stream is cut, with queued decoding and twice in a row."""
    report, problems = {"cases": {}, "edges": {}, "golden_mismatches": {}}, []
    with tempfile.TemporaryDirectory(prefix="rk_regress_") as td:
        td = Path(td)
        exe = build_host(td)
        for case in write_inputs(td / "in"):
            path = td / "in" / f"{case.name}.fm8"
            runs = {}
            for plan in plans(case):
                runs[plan_key(plan)] = run_local(exe, case, plan, path)
            for plan in plans(case):
                if plan["split"] or plan.get("blk"):
                    continue
                key = plan_key(plan)
                epath = td / f"{case.name}.edges"
                r = run_local(exe, case, {**plan, "edges": str(epath)}, path)
                nv = run_local(exe, case, {**plan, "out": "nv12"}, path)
                sha = hashlib.sha256(epath.read_bytes()).hexdigest()
                mismatch = golden_problems(case, plan, r, nv, sha)
                problems += mismatch
                if mismatch:
                    # Expose reproducible observed hashes, not a way to bypass
                    # the bit-exact assertion. Reviewed revisions can distinguish
                    # intended pixel changes from altered edges/summary/row count.
                    expected = golden()[golden_key(case, plan)]
                    report["golden_mismatches"][golden_key(case, plan)] = {
                        "fields": [list(f) for f in r["fields"]],
                        "nv12": nv["nv12"],
                        "edges_sha256": sha,
                        "summary": {k: r["summary"].get(k) for k in expected["summary"]},
                    }
                if r["fields"] != runs[key]["fields"]:
                    problems.append(f"{case.name} {key}: two identical runs differ")
                rep, probs = edge_problems(case, plan, read_edges(epath))
                if rep:
                    report["edges"][f"{case.name} {key}"] = rep
                problems += probs
            for plan in plans(case):
                key = plan_key(plan)
                base = plan_key({"split": 0, "gaps": plan.get("gaps")})
                if runs[key]["fields"] != runs[base]["fields"]:
                    problems.append(f"{case.name} {key}: how the stream is cut changes the output")
                # #6/#11: queued decoding (the decode thread's record path, here on one thread)
                q = run_local(exe, case, {**plan, "async": 1}, path)
                if q["fields"] != runs[key]["fields"]:
                    problems.append(f"{case.name} {key}: queued decode changes the output")
            for key, r in runs.items():
                s = r["summary"]
                if case.locks:
                    if s.get("synced") != "1" or len(r["fields"]) < case.fields - 3:
                        problems.append(f"{case.name} {key}: no picture (synced={s.get('synced')}, "
                                        f"fields={len(r['fields'])})")
                    if case.colored and sum(1 for f in r["fields"] if f[1]) < len(r["fields"]) // 2:
                        problems.append(f"{case.name} {key}: no colour lock")
            report["cases"][case.name] = {
                key: {"fields": len(r["fields"]), "synced": r["summary"].get("synced"),
                      "msps": float(r["summary"].get("msps", 0)), "share": shares(r["prof"]),
                      "job_ns": r["job_ns"]} for key, r in runs.items()}
    report["problems"] = problems
    if json_out:
        json_out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


# ----------------------------------------------------------------------------- device


def ndk_clang() -> Path:
    sys.path.insert(0, str(ROOT / "host"))
    roots = [os.environ.get(k) for k in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT", "ANDROID_NDK")]
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or \
        str(Path.home() / ("AppData/Local/Android/Sdk" if os.name == "nt" else "Android/Sdk"))
    roots += [str(p) for p in sorted((Path(sdk) / "ndk").glob("*"), reverse=True)]
    for r in filter(None, roots):
        for c in sorted(Path(r).glob("toolchains/llvm/prebuilt/*/bin/clang*")):
            if c.name in ("clang", "clang.exe"):
                return c
    raise SystemExit("Android NDK not found: set ANDROID_NDK_HOME")


def build_device(out: Path) -> dict[str, Path]:
    clang = ndk_clang()
    base = [str(clang), "--target=aarch64-linux-android28", *A53, "-Wall", "-Wextra", "-Wno-unused-parameter",
            f"-I{OPENDJI}", f"-I{DEVICE}"]
    # dynamic (PIE) on purpose: a static NDK r26 executable has an 8-byte TLS segment, which the
    # static Bionic start-up on the goggles refuses ("TLS segment is underaligned ... needs 64")
    exes = {}
    for name, extra in (("neon", []), ("hand", HAND), ("ref", REF)):
        exe = out / f"rk_cvbs_regress_{name}"
        subprocess.run([*base, *extra, "-o", str(exe), str(HARNESS), str(DEVICE / "rk_cvbs_demod.c")], check=True)
        exes[name] = exe
    return exes


def compare_dumps(a: bytes, b: bytes, width: int = 640) -> dict:
    """Two harness row dumps (dump=FILE): rows present in only one, rows that differ, and the
    largest Y/U/V code difference."""
    def rows(raw: bytes) -> dict:
        arr = np.frombuffer(raw, dtype=np.uint32).reshape(-1, 2 + width)
        return {(int(r[0]), int(r[1])): r[2:] for r in arr}
    ra, rb = rows(a), rows(b)
    both = sorted(set(ra) & set(rb))
    out = {"rows": len(set(ra) | set(rb)), "rows_only_one_side": len(set(ra) ^ set(rb)),
           "rows_differ": 0, "max_code_diff": 0}
    if both:
        x, y = np.stack([ra[k] for k in both]), np.stack([rb[k] for k in both])
        d = np.stack([np.abs(((x >> s) & 255).astype(np.int32) - ((y >> s) & 255).astype(np.int32))
                      for s in (0, 8, 16)])
        out["rows_differ"] = int(np.any(d > 0, axis=(0, 2)).sum())
        out["max_code_diff"] = int(d.max())
    return out


def adb(serial: str | None, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
    cmd = ["adb", *(["-s", serial] if serial else []), *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def device(serial: str | None = None, json_out: Path | None = None) -> dict:
    """NEON vs plain C on the goggles, identical inputs, from a RAM folder; removed afterwards."""
    mounts = adb(serial, "shell", "cat /proc/mounts").stdout
    dev = [l.split() for l in mounts.splitlines() if len(l.split()) > 3 and l.split()[1] == "/dev"]
    if not dev or dev[0][2] not in ("tmpfs", "devtmpfs") or "noexec" in dev[0][3].split(","):
        raise SystemExit("/dev on the goggles is not an executable RAM filesystem: refusing")
    report, problems = {"cases": {}}, []
    with tempfile.TemporaryDirectory(prefix="rk_regress_dev_") as td:
        td = Path(td)
        exes = build_device(td)
        cases = write_inputs(td / "in")
        if adb(serial, "shell", f"mkdir -p {REMOTE}").returncode:
            raise SystemExit("cannot create the RAM folder")
        try:
            for name, exe in exes.items():
                adb(serial, "push", str(exe), f"{REMOTE}/{exe.name}")
                adb(serial, "shell", f"chmod 755 {REMOTE}/{exe.name}")
            for case in cases:
                adb(serial, "push", str(td / "in" / f"{case.name}.fm8"), f"{REMOTE}/{case.name}.fm8")
                res = {}
                for plan in plans(case):
                    key = plan_key(plan)
                    for name, exe in exes.items():
                        a = " ".join(args_for(case, plan, f"{REMOTE}/{case.name}.fm8"))
                        r = adb(serial, "shell", f"{REMOTE}/{exe.name} {a}")
                        if r.returncode:
                            raise SystemExit(f"{case.name} {key} {name}: {r.stderr.strip() or r.stdout[-300:]}")
                        res[(key, name)] = parse(r.stdout)
                    if res[(key, "hand")]["fields"] != res[(key, "ref")]["fields"]:
                        problems.append(f"{case.name} {key}: hand-written NEON and plain C differ")
                    # #6/#11: the release build with a real decode thread draws what it draws inline
                    a = " ".join(args_for(case, {**plan, "async": 2}, f"{REMOTE}/{case.name}.fm8"))
                    r = adb(serial, "shell", f"{REMOTE}/{exes['neon'].name} {a}")
                    if r.returncode:
                        raise SystemExit(f"{case.name} {key} thread: {r.stderr.strip() or r.stdout[-300:]}")
                    res[(key, "thread")] = parse(r.stdout)
                    if res[(key, "thread")]["fields"] != res[(key, "neon")]["fields"]:
                        problems.append(f"{case.name} {key}: the decode thread changes the output")
                    if res[(key, "neon")]["fields"] != res[(key, "ref")]["fields"]:
                        a = " ".join(args_for(case, plan, f"{REMOTE}/{case.name}.fm8"))
                        dumps = {}
                        for name in ("neon", "ref"):
                            adb(serial, "shell", f"{REMOTE}/{exes[name].name} {a} dump={REMOTE}/{name}.dump >/dev/null")
                            raw = subprocess.run(["adb", *(["-s", serial] if serial else []), "exec-out",
                                                  f"cat {REMOTE}/{name}.dump"], capture_output=True, timeout=600).stdout
                            dumps[name] = raw
                        cmp = compare_dumps(dumps["neon"], dumps["ref"])
                        report.setdefault("release_vs_ref", {})[f"{case.name} {key}"] = cmp
                        if cmp["rows_only_one_side"] or cmp["max_code_diff"] > PIXEL_TOLERANCE:
                            problems.append(f"{case.name} {key}: release build and plain C differ beyond "
                                            f"rounding: {cmp}")
                    # Phase C4: the plain-C and hand-NEON builds reproduce the golden output (the
                    # release build may differ by rounding only, checked above), however it is cut
                    for name in ("hand", "ref"):
                        problems += golden_problems(case, plan, res[(key, name)], label=name)
                    report.setdefault("feed", {})[f"{case.name} {key}"] = {
                        "feed_p50_ns": res[(key, "neon")]["job_ns"].get("feed", {}).get("p50"),
                        "feed_p99_ns": res[(key, "neon")]["job_ns"].get("feed", {}).get("p99"),
                        "msps": float(res[(key, "neon")]["summary"].get("msps", 0)),
                        "msps_thread": float(res[(key, "thread")]["summary"].get("msps", 0))}
                adb(serial, "shell", f"rm -f {REMOTE}/{case.name}.fm8")
                report["cases"][case.name] = {
                    f"{key}/{name}": {"fields": len(r["fields"]), "msps": float(r["summary"].get("msps", 0)),
                                      "share": shares(r["prof"]), "job_ns": r["job_ns"], "prof": r["prof"]}
                    for (key, name), r in res.items()}
        finally:
            adb(serial, "shell", f"rm -rf {REMOTE}")
    report["problems"] = problems
    if json_out:
        json_out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


# ----------------------------------------------------------------------------- audit

VEC = re.compile(r"\bv\d+\.(?:\d+)?[bhsdq]\b|\bq\d+\b")       # vector register operands
FP = re.compile(r"\b[sd]\d+\b")                               # scalar float registers
# Vector-register instructions that only move data (block copies, zeroing, spills): the compiler
# uses them in any code. Everything else on vector registers is SIMD arithmetic.
MOVES = {"mov", "movi", "ldr", "str", "ldp", "stp", "ldur", "stur", "ld1", "st1", "ins", "umov", "fmov"}


def objdump() -> str:
    for c in (shutil.which("llvm-objdump"), "C:/Program Files/LLVM/bin/llvm-objdump.exe"):
        if c and Path(c).exists():
            return c
    try:                                   # the NDK ships one next to its clang
        for c in ndk_clang().parent.glob("llvm-objdump*"):
            return str(c)
    except SystemExit:
        pass
    raise SystemExit("llvm-objdump not found (install LLVM)")


def audit(elf: Path) -> list[dict]:
    """Per function: instructions, SIMD arithmetic (simd), vector moves and scalar-float ones."""
    text = subprocess.run([objdump(), "-d", "--no-show-raw-insn", "--no-leading-addr", str(elf)],
                          capture_output=True, text=True, check=True).stdout
    funcs, cur = [], None
    for line in text.splitlines():
        m = re.match(r"^<(.+)>:$", line.strip()) or re.match(r"^[0-9a-f]+ <(.+)>:$", line.strip())
        if m:
            cur = {"name": m.group(1), "insns": 0, "simd": 0, "vector": 0, "fp": 0}
            funcs.append(cur)
            continue
        if cur is None or not line.startswith((" ", "\t")) or not line.strip():
            continue
        ins = line.strip()
        cur["insns"] += 1
        if VEC.search(ins):
            cur["vector"] += 1
            if ins.split()[0] not in MOVES:
                cur["simd"] += 1
        elif FP.search(ins):
            cur["fp"] += 1
    return sorted(funcs, key=lambda f: -f["insns"])


def mnemonics(elf: Path, function: str) -> set[str]:
    """The instruction mnemonics of one function (inlined helpers count as their caller)."""
    text = subprocess.run([objdump(), "-d", "--no-show-raw-insn", "--no-leading-addr", str(elf)],
                          capture_output=True, text=True, check=True).stdout
    out, inside = set(), False
    for line in text.splitlines():
        m = re.match(r"^<(.+)>:$", line.strip())
        if m:
            inside = m.group(1) == function
        elif inside and line.strip():
            out.add(line.split()[0])
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m raven_analog.neon_regress", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    p = sub.add_parser("inputs")
    p.add_argument("out", nargs="?", type=Path, default=ROOT / "build" / "regress")
    p = sub.add_parser("host")
    p.add_argument("--json", type=Path)
    p = sub.add_parser("device")
    p.add_argument("--serial")
    p.add_argument("--json", type=Path)
    p = sub.add_parser("audit")
    p.add_argument("elf", nargs="+", type=Path)
    p.add_argument("--top", type=int, default=30)
    a = ap.parse_args(argv)
    if a.what == "inputs":
        for c in write_inputs(a.out):
            print(f"{a.out / (c.name + '.fm8')}: {len(c.data)} samples")
        return 0
    if a.what in ("host", "device"):
        rep = host(a.json) if a.what == "host" else device(a.serial, a.json)
        for name, runs in rep["cases"].items():
            for key, r in runs.items():
                print(f"{name:10} {key:24} fields={r['fields']:3} {r['msps']:7.2f} MS/s  share {r['share']}")
        for k, cmp in rep.get("release_vs_ref", {}).items():
            print(f"rounding  {k}: {cmp}")
        for p in rep["problems"]:
            print("PROBLEM:", p)
        return 1 if rep["problems"] else 0
    for elf in a.elf:
        rows = audit(elf)
        print(f"{elf}: {sum(r['insns'] for r in rows)} instructions, {sum(r['simd'] for r in rows)} SIMD "
              f"arithmetic, {sum(r['vector'] - r['simd'] for r in rows)} vector moves")
        for r in rows[:a.top]:
            print(f"  {r['name'][:48]:48} {r['insns']:6} insns {r['simd']:5} simd "
                  f"{r['vector'] - r['simd']:5} vmove {r['fp']:5} fp")
    return 0


if __name__ == "__main__":
    sys.exit(main())
