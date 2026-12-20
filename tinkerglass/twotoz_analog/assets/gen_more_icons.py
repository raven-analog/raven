#!/usr/bin/env python3
"""White line icons for Raven's rows in the DJI More menu (standalone only), drawn like the stock
entries: white strokes on a transparent background, 104x104. Writes the PNG sources to src/ and
the NC01 files next to this script. Needs Pillow."""
from __future__ import annotations

import math
import struct
from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 104
SS = 4                       # supersampling for smooth edges
STROKE = 7
WHITE = (255, 255, 255, 255)


def canvas():
    im = Image.new("RGBA", (SIZE * SS, SIZE * SS), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def s(*v):
    return [round(x * SS) for x in v]


def back_to_stock():
    """A counter-clockwise return arrow: the goggles go back to their stock state."""
    im, d = canvas()
    cx, cy, r = 52, 56, 29
    end = -65                                       # the arc runs clockwise from here to 215 deg
    d.arc(s(cx - r, cy - r, cx + r, cy + r), start=end, end=215, fill=WHITE, width=STROKE * SS)
    # arrowhead on the -65 deg end, continuing the arc counter-clockwise (PIL angles run clockwise)
    a = math.radians(end)
    at = (cx + r * math.cos(a), cy + r * math.sin(a))
    ahead = (math.sin(a), -math.cos(a))
    side = (math.cos(a), math.sin(a))
    head, half = 17, 14
    tip = (at[0] + ahead[0] * head, at[1] + ahead[1] * head)
    p2 = (at[0] + side[0] * half - ahead[0] * 2, at[1] + side[1] * half - ahead[1] * 2)
    p3 = (at[0] - side[0] * half - ahead[0] * 2, at[1] - side[1] * half - ahead[1] * 2)
    d.polygon([tuple(s(*p)) for p in (tip, p2, p3)], fill=WHITE)
    return im


def uninstall():
    """An outlined trash can."""
    im, d = canvas()
    w = STROKE * SS
    d.line(s(22, 30, 82, 30), fill=WHITE, width=w)                       # lid
    d.rounded_rectangle(s(41, 18, 63, 30), radius=3 * SS, outline=WHITE, width=w)  # handle
    d.rounded_rectangle(s(29, 33, 75, 88), radius=6 * SS, outline=WHITE, width=w)  # body
    for x in (44, 60):
        d.line(s(x, 45, x, 76), fill=WHITE, width=round(STROKE * 0.8 * SS))
    return im


def write(name, im, here):
    im = im.resize((SIZE, SIZE), Image.LANCZOS)
    im.save(here / "src" / f"{name}.png")
    (here / f"{name}.rgba").write_bytes(struct.pack("<4sII", b"NC01", SIZE, SIZE) + im.tobytes())


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    write("more_stock", back_to_stock(), here)
    write("more_uninstall", uninstall(), here)
    print("generated more_stock.rgba and more_uninstall.rgba")
