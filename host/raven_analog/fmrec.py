"""Replay a goggles stream recording through the decoder on a PC.

The daemon's `record <MB>` command (echo "record 32" >> <ipc>/analog.cmd) writes
<ipc>/rec.fmrec: records of [u64 abs sample index][u32 n][u32 info] + n FM_S8 bytes, in the
order the decoder was fed; info bits 8-15 are the block's gain (bit 7: fast gain on, bits 0-6:
dB + 64). This module turns that into the regression harness's input (an .fm8
file plus its known gaps) and renders the harness's row dump (dump=FILE) as PNG fields.

    python -m raven_analog.fmrec convert rec.fmrec out.fm8 --gapsfile out.gaps  # harness gapsfile=
    python -m raven_analog.fmrec render out.dump out_dir [--first N] [--count N]
"""
from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

import numpy as np

HDR = struct.Struct("<QII")
MAX_GAP = 15_360_000          # the daemon restarts the decoder on a jump over 1 s


def read_records(data: bytes) -> list[tuple[int, int, bytes]]:
    out, at = [], 0
    while at + HDR.size <= len(data):
        ab, n, info = HDR.unpack_from(data, at)
        at += HDR.size
        if at + n > len(data):
            break
        out.append((ab, info, data[at:at + n]))
        at += n
    return out


def segments(recs: list[tuple[int, int, bytes]]) -> list[list[tuple[int, int, bytes]]]:
    """Split where the daemon would restart the decoder (index backwards or a jump over 1 s)."""
    segs: list[list] = []
    nxt = None
    for r in recs:
        ab = r[0]
        if nxt is None or ab < nxt or ab - nxt > MAX_GAP:
            segs.append([])
        segs[-1].append(r)
        nxt = ab + len(r[2])
    return segs


def to_fm8(seg: list[tuple[int, int, bytes]]) -> tuple[bytes, list[tuple[int, int]]]:
    """The samples with zero filler where the stream had gaps, and the gaps as (offset, len)."""
    parts, gaps, pos = [], [], 0
    nxt = seg[0][0]
    for ab, _info, b in seg:
        if ab > nxt:
            gaps.append((pos, ab - nxt))
            parts.append(bytes(ab - nxt))
            pos += ab - nxt
        parts.append(b)
        pos += len(b)
        nxt = ab + len(b)
    return b"".join(parts), gaps


def yuv_to_rgb(y: np.ndarray, cb: np.ndarray, cr: np.ndarray) -> np.ndarray:
    """Limited-range BT.601 (the harness rows) to 8-bit RGB."""
    y = (y.astype(np.float32) - 16) * (255 / 219)
    cb = (cb.astype(np.float32) - 128) * (255 / 224)
    cr = (cr.astype(np.float32) - 128) * (255 / 224)
    r = y + 1.402 * cr
    g = y - 0.344136 * cb - 0.714136 * cr
    b = y + 1.772 * cb
    return np.clip(np.stack([r, g, b], -1), 0, 255).astype(np.uint8)


def read_dump(data: bytes, width: int = 640) -> dict[int, dict[int, np.ndarray]]:
    rec = 8 + 4 * width
    fields: dict[int, dict[int, np.ndarray]] = {}
    for at in range(0, len(data) - rec + 1, rec):
        f, row = struct.unpack_from("<II", data, at)
        px = np.frombuffer(data, np.uint32, width, at + 8)
        fields.setdefault(f, {})[row] = px
    return fields


def render(dump: Path, out: Path, first: int = 0, count: int = 30, width: int = 640) -> list[Path]:
    from PIL import Image
    fields = read_dump(dump.read_bytes(), width)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for f in sorted(fields)[first:first + count]:
        rows = fields[f]
        h = max(rows) + 1
        img = np.zeros((h, width, 3), np.uint8)
        for row, px in rows.items():
            img[row] = yuv_to_rgb(px & 255, (px >> 8) & 255, (px >> 16) & 255)
        p = out / f"field_{f:05d}.png"
        Image.fromarray(img).resize((width, h * 2), Image.NEAREST).save(p)
        written.append(p)
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m raven_analog.fmrec")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert")
    c.add_argument("rec", type=Path)
    c.add_argument("fm8", type=Path)
    c.add_argument("--gapsfile", type=Path, help="write the gaps here (harness gapsfile=)")
    r = sub.add_parser("render")
    r.add_argument("dump", type=Path)
    r.add_argument("out", type=Path)
    r.add_argument("--first", type=int, default=0)
    r.add_argument("--count", type=int, default=30)
    a = ap.parse_args(argv)
    if a.cmd == "convert":
        segs = segments(read_records(a.rec.read_bytes()))
        if not segs:
            print("no records", file=sys.stderr)
            return 1
        seg = max(segs, key=lambda s: sum(len(x[2]) for x in s))
        data, gaps = to_fm8(seg)
        a.fm8.write_bytes(data)
        print(f"segments={len(segs)} samples={len(data)} gaps={len(gaps)} "
              f"gap_samples={sum(g[1] for g in gaps)}", file=sys.stderr)
        if a.gapsfile:
            a.gapsfile.write_text("".join(f"{o}:{n}\n" for o, n in gaps))
        else:
            print("gaps=" + ",".join(f"{o}:{n}" for o, n in gaps) if gaps else "")
    else:
        for p in render(a.dump, a.out, a.first, a.count):
            print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
