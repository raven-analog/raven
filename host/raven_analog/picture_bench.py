"""Picture bench (docs/PICTURE-PLAN.md): a photo as NTSC composite, through an FM channel at a
range of carrier-to-noise ratios, decoded by the real decoder (device/rk_cvbs_demod.c via the
#23 harness) in every picture mode, and scored against the noiseless decode.

    python -m raven_analog.picture_bench [--image FILE] [--cnr 30,24,...] [--png DIR]

Per CNR it prints the measured SNR and level of auto mode, and the luma / chroma PSNR (dB, higher
is better) of sharp, auto, rescue and every fixed level. Host-tested only: the channel is the
suite's model (neon_regress.through_channel), not a recording."""
from __future__ import annotations

import argparse
import math
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from . import neon_regress as nr

ROOT = Path(__file__).resolve().parents[2]
IMAGE = ROOT / "docs" / "readme" / "feed.jpg"
FIELDS = 8
SETTLE = 3            # fields left out of the score: lock, levels and the meter settle


def load_image(path: Path, rows: int = 240, cols: int = 720) -> np.ndarray:
    from PIL import Image
    im = Image.open(path).convert("RGB")
    w, h = im.size
    want = 4 / 3
    if w / h > want:                                  # centre crop to 4:3
        nw = int(h * want)
        im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
    else:
        nh = int(w / want)
        im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
    return np.asarray(im.resize((cols, rows), Image.LANCZOS), dtype=np.float64) / 255.0


def _lowpass_rows(p: np.ndarray, mhz: float, cols_per_us: float) -> np.ndarray:
    """Each row through a Gaussian with its -3 dB point at mhz."""
    sigma = cols_per_us / (2 * math.pi * mhz / 1.1774)
    k = np.arange(-int(4 * sigma) - 1, int(4 * sigma) + 2)
    g = np.exp(-0.5 * (k / sigma) ** 2)
    g /= g.sum()
    pad = len(k) // 2
    q = np.pad(p, ((0, 0), (pad, pad)), mode="edge")
    return np.stack([np.convolve(row, g, mode="valid") for row in q])


def ntsc(rgb: np.ndarray, n_fields: int = FIELDS, chroma_mhz: float | None = None) -> np.ndarray:
    """NTSC composite of a still picture, in neon_regress.composite's scale and conventions
    (7.5 IRE setup, 20 IRE burst at 180 degrees, chroma |C| cos(w t + atan2(V, U))).
    chroma_mhz: U and V low-passed to that -3 dB bandwidth first (Gaussian), as an encoder does
    (SMPTE 170M: 1.3 MHz); None leaves them at the picture's full bandwidth."""
    fs = nr.FS
    line_hz, lines = 15734.2657, 262
    nom = fs / line_hz
    fsc = 3579545.45
    us = fs * 1e-6
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u, v = 0.492 * (b - y), 0.877 * (r - y)
    if chroma_mhz:
        u, v = (_lowpass_rows(p, chroma_mhz, rgb.shape[1] / 52.6) for p in (u, v))
    luma = nr.BLANK + (7.5 + 92.5 * y) * nr.IRE
    camp = 92.5 * np.hypot(u, v) * nr.IRE
    cph = np.arctan2(v, u)
    total = int(round(nom * lines * n_fields))
    bb = np.full(total, nr.BLANK)
    n_line = int(round(nom)) + 2
    a0, a1 = 9.4 * us, 62.0 * us
    cols = rgb.shape[1]
    for fi in range(n_fields):
        f0 = int(round(fi * lines * nom))
        for ln in range(lines):
            s = f0 + int(round(ln * nom))
            e = min(total, s + n_line)
            row = np.full(e - s, nr.BLANK)
            k = np.arange(e - s)
            if ln < 3:
                for sub in (0.0, 0.5):
                    p = int(round(sub * nom))
                    row[p:p + int(27.0 * us)] = nr.SYNC
            else:
                row[:int(4.7 * us)] = nr.SYNC
                y_row = ln - 19
                if 0 <= y_row < rgb.shape[0]:
                    b0, b1 = int(5.3 * us), int(7.8 * us)
                    row[b0:b1] += 20.0 * nr.IRE * np.cos(2 * math.pi * fsc * (s + k[b0:b1]) / fs + math.pi)
                    lo, hi = int(a0), min(int(a1), e - s)
                    xs = (np.arange(lo, hi) - a0) / (a1 - a0) * (cols - 1)
                    lu = np.interp(xs, np.arange(cols), luma[y_row])
                    ca = np.interp(xs, np.arange(cols), camp[y_row])
                    # the phase as a unit vector, so it interpolates without wrapping
                    cc = np.interp(xs, np.arange(cols), np.cos(cph[y_row]))
                    cs = np.interp(xs, np.arange(cols), np.sin(cph[y_row]))
                    t = 2 * math.pi * fsc * (s + k[lo:hi]) / fs
                    row[lo:hi] = lu + ca * (np.cos(t) * cc - np.sin(t) * cs)
            bb[s:e] = row
    return bb


def ntsc_interlaced(frame: np.ndarray, n_fields: int = FIELDS) -> np.ndarray:
    """525-line interlaced NTSC (SMPTE 170M timing) of a frame of 2 x 240 rows (grey, or RGB with
    ntsc()'s colour conventions): frame
    row 2k is field 1's k-th active line (line 21 + k), row 2k + 1 field 2's (line 284 + k), half
    a field line lower. The vertical interval is built from half lines: 6 equalizing, 6 serrated
    broad, 6 equalizing, starting on a line boundary in field 1 and mid-line in field 2."""
    fs = nr.FS
    nom = fs / 15734.2657
    us = fs * 1e-6
    half = nom / 2
    fsc = 3579545.45
    colour = frame.ndim == 3
    if colour:
        r, g, b = frame[..., 0], frame[..., 1], frame[..., 2]
        y = 0.299 * r + 0.587 * g + 0.114 * b
        u, v = 0.492 * (b - y), 0.877 * (r - y)
        camp = 92.5 * np.hypot(u, v) * nr.IRE
        cph = np.arctan2(v, u)
    else:
        y = frame
    luma = nr.BLANK + (7.5 + 92.5 * y) * nr.IRE
    cols = frame.shape[1]
    a0, a1 = 9.4 * us, 62.0 * us
    n_half = n_fields * 525
    total = int(round(n_half * half)) + int(nom) + 4
    bb = np.full(total, nr.BLANK)
    for h in range(n_half):
        s = int(round(h * half))
        hf = h % 1050
        # half-line index from the start of either field's vertical interval
        v = hf if hf < 525 else hf - 525
        if v < 18:
            kind = 1 if 6 <= v < 12 else 0
            w = int(27.1 * us) if kind else int(2.3 * us)
            bb[s:s + w] = nr.SYNC
            continue
        if hf % 2:
            continue                                  # the second half of a full line
        line = hf // 2 + 1                            # 1..525
        bb[s:s + int(4.7 * us)] = nr.SYNC
        if 21 <= line <= 260:
            r = 2 * (line - 21)
        elif 284 <= line <= 523:
            r = 2 * (line - 284) + 1
        else:
            continue
        lo, hi = s + int(a0), s + int(a1)
        xs = (np.arange(lo, hi) - s - a0) / (a1 - a0) * (cols - 1)
        bb[lo:hi] = np.interp(xs, np.arange(cols), luma[r])
        if colour:
            b0, b1 = s + int(5.3 * us), s + int(7.8 * us)
            bb[b0:b1] += 20.0 * nr.IRE * np.cos(2 * math.pi * fsc * np.arange(b0, b1) / fs + math.pi)
            ca = np.interp(xs, np.arange(cols), camp[r])
            cc = np.interp(xs, np.arange(cols), np.cos(cph[r]))
            cs = np.interp(xs, np.arange(cols), np.sin(cph[r]))
            t = 2 * math.pi * fsc * np.arange(lo, hi) / fs
            bb[lo:hi] += ca * (np.cos(t) * cc - np.sin(t) * cs)
    return bb


def field_shifts(exe: Path, fm8: Path, dump: Path, *args: str) -> tuple[dict, list[int]]:
    """Decode -> (luma rows {(field, row): uint8 array}, the vshift of every field)"""
    r = subprocess.run([str(exe), f"in={fm8}", "std=ntsc", f"dump={dump}", *args],
                       capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise RuntimeError(r.stderr)
    raw = np.fromfile(dump, dtype=np.uint32).reshape(-1, 642)
    rows = {(int(rec[0]), int(rec[1])): (rec[2:] & 255).astype(np.uint8) for rec in raw}
    shifts = [int(dict(x.split("=", 1) for x in line.split()[1:])["vshift"])
              for line in r.stdout.splitlines() if line.startswith("field ")]
    return rows, shifts


def build(out: Path) -> Path:
    return nr.build_host(out)


def decode(exe: Path, fm8: Path, dump: Path, *args: str) -> tuple[dict, dict]:
    """Run the harness -> ({(field, row): (y, u, v) uint8 arrays}, {field: (level, snr_db, clicks)})"""
    r = subprocess.run([str(exe), f"in={fm8}", "std=ntsc", f"dump={dump}", *args],
                       capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise RuntimeError(r.stderr)
    raw = np.fromfile(dump, dtype=np.uint32).reshape(-1, 642)
    rows = {}
    for rec in raw:
        p = rec[2:]
        rows[(int(rec[0]), int(rec[1]))] = ((p & 255).astype(np.uint8), (p >> 8 & 255).astype(np.uint8),
                                            (p >> 16 & 255).astype(np.uint8))
    stats = {}
    n = 0
    for line in r.stdout.splitlines():
        if line.startswith("field "):
            kv = dict(x.split("=", 1) for x in line.split()[1:])
            stats[n] = (int(kv["pq_level"]), int(kv["pq_snr_cdb"]) / 100.0, int(kv["pq_clicks"]))
            n += 1
    return rows, stats


def score(ref: dict, got: dict) -> tuple[float, float]:
    """Luma and chroma PSNR (dB) over the rows both have, after the settle fields."""
    ey, ec, ny, nc = 0.0, 0.0, 0, 0
    for key, (y, u, v) in got.items():
        if key[0] < SETTLE or key not in ref:
            continue
        ry, ru, rv = ref[key]
        d = y.astype(np.float64) - ry
        ey += float(np.dot(d, d)); ny += d.size
        du, dv = u.astype(np.float64) - ru, v.astype(np.float64) - rv
        ec += float(np.dot(du, du) + np.dot(dv, dv)); nc += du.size + dv.size
    if not ny:
        return float("nan"), float("nan")
    psnr = lambda e, n: 10 * math.log10(219.0 ** 2 / max(e / n, 1e-9))
    return psnr(ey, ny), psnr(ec, nc)


def truth(rgb: np.ndarray, shift: float = 0.0) -> dict:
    """The source picture at the decoder's 640 pixel positions (9.75 us + x 52.4 / 640 us; the
    composite's active line is 9.4 .. 62.0 us) as BT.709 limited-range Y, Cb, Cr floats per row.
    shift: the decoder's delay in pixels (align())."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    planes = (16 + 219 * y, 128 + 224 * (b - y) / 1.8556, 128 + 224 * (r - y) / 1.5748)
    cols = rgb.shape[1]
    xs = (9.75 + (np.arange(640) - shift) * 52.4 / 640 - 9.4) / 52.6 * (cols - 1)
    return {row: tuple(np.interp(xs, np.arange(cols), p[row]) for p in planes) for row in range(rgb.shape[0])}


def align(rgb: np.ndarray, got: dict) -> float:
    """The decode's horizontal delay against truth(), in pixels: the shift that fits it best (the
    input low-pass and the sync slicer put the picture about a pixel right). Every mode is scored
    with the same shift; unaligned, the score charges a constant offset to every sharp edge."""
    rows = [k for k in got if k[0] >= SETTLE]
    best = None
    for shift in np.arange(-2.0, 2.01, 0.05):
        tru = truth(rgb, float(shift))
        a = np.concatenate([got[k][0].astype(np.float64)[16:-16] for k in rows if k[1] in tru])
        t = np.concatenate([tru[k[1]][0][16:-16] for k in rows if k[1] in tru])
        g, o = np.polyfit(a, t, 1)
        e = float(np.mean((a * g + o - t) ** 2))
        if best is None or e < best[0]:
            best = (e, float(shift))
    return best[1]


def fit(ref: dict, got: dict) -> list[tuple[float, float]]:
    """Per plane gain and offset that map a decode onto the truth (least squares): the decoder's
    levels are calibrated on the sync, not on this picture."""
    out = []
    for i in range(3):
        a = np.concatenate([got[k][i].astype(np.float64) for k in got if k[0] >= SETTLE and k[1] in ref])
        t = np.concatenate([ref[k[1]][i] for k in got if k[0] >= SETTLE and k[1] in ref])
        g, o = np.polyfit(a, t, 1)
        out.append((g, o))
    return out


def score_truth(ref: dict, got: dict, cal: list[tuple[float, float]]) -> tuple[float, float]:
    """Luma and chroma PSNR (dB) against the source picture, through the clean decode's fit."""
    ey, ec, ny, nc = 0.0, 0.0, 0, 0
    for (f, r), planes in got.items():
        if f < SETTLE or r not in ref:
            continue
        d = [planes[i] * cal[i][0] + cal[i][1] - ref[r][i] for i in range(3)]
        d = [x[8:-8] for x in d]                       # the edges of the line
        ey += float(np.dot(d[0], d[0])); ny += d[0].size
        ec += float(np.dot(d[1], d[1]) + np.dot(d[2], d[2])); nc += 2 * d[1].size
    psnr = lambda e, n: 10 * math.log10(219.0 ** 2 / max(e / n, 1e-9))
    return psnr(ey, ny), psnr(ec, nc)


def picture(rows: dict, field: int) -> np.ndarray:
    """One decoded field as an RGB array (BT.709 limited range), for --png."""
    img = np.zeros((240, 640, 3))
    for (f, r), (y, u, v) in rows.items():
        if f != field or r >= 240:
            continue
        yy = (y - 16.0) / 219.0
        cb, cr = (u - 128.0) / 224.0, (v - 128.0) / 224.0
        img[r] = np.stack([yy + 1.5748 * cr, yy - 0.1873 * cb - 0.4681 * cr, yy + 1.8556 * cb], -1)
    return (np.clip(img, 0, 1) * 255).astype(np.uint8)


def run(image: Path, cnrs: list[float], png: Path | None, levels: list[int]) -> list[dict]:
    tmp = Path(tempfile.mkdtemp(prefix="raven-pq-"))
    exe = build(tmp)
    rgb = load_image(image)
    bb = ntsc(rgb)
    clean = tmp / "clean.fm8"
    nr.to_fm_s8(bb).view(np.uint8).tofile(clean)
    ref, _ = decode(exe, clean, tmp / "ref.bin", "pq=0")
    tru = truth(rgb, align(rgb, ref))
    cal = fit(tru, ref)
    results = []
    for cnr in cnrs:
        fm8 = tmp / f"cnr{cnr:g}.fm8"
        nr.through_channel(bb, cnr, seed=7).view(np.uint8).tofile(fm8)
        row = {"cnr": cnr, "modes": {}}
        for name, args in [("sharp", ["pq=0"]), ("auto", ["pq=1"]), ("rescue", ["pq=2"]),
                           *[(f"L{k}", ["pq=1", f"pql={k}"]) for k in levels]]:
            got, st = decode(exe, fm8, tmp / "dec.bin", *args)
            y, c = score_truth(tru, got, cal)
            last = st.get(max(st) if st else 0, (0, 0.0, 0))
            row["modes"][name] = {"y": y, "c": c, "level": last[0], "snr": last[1], "clicks": last[2]}
            if png and name in ("sharp", "auto", "rescue"):
                from PIL import Image
                png.mkdir(parents=True, exist_ok=True)
                Image.fromarray(picture(got, FIELDS - 2)).save(png / f"cnr{cnr:g}_{name}.png")
        results.append(row)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--image", type=Path, default=IMAGE)
    ap.add_argument("--cnr", default="40,30,24,20,17,14,12,10")
    ap.add_argument("--levels", default="32,64,96,128,160,192,224,256")
    ap.add_argument("--png", type=Path)
    a = ap.parse_args(argv)
    levels = [int(x) for x in a.levels.split(",") if x]
    res = run(a.image, [float(x) for x in a.cnr.split(",")], a.png, levels)
    names = ["sharp", "auto", "rescue", *[f"L{k}" for k in levels]]
    print("cnr  snr_meas level clicks | " + " ".join(f"{n:>11}" for n in names) + "   (PSNR Y/C dB)")
    for r in res:
        au = r["modes"]["auto"]
        cells = " ".join(f"{r['modes'][n]['y']:5.1f}/{r['modes'][n]['c']:5.1f}" for n in names)
        print(f"{r['cnr']:4g} {au['snr']:8.1f} {au['level']:5d} {au['clicks']:6d} | {cells}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
