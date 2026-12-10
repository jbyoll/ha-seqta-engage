"""Draw the integration's brand images (original artwork, no SEQTA marks).

A blue rounded tile with a white timetable grid and one highlighted class.
Draws at 4x and downsamples with LANCZOS for clean edges.

Usage: python tools/make_brand.py custom_components/seqta_engage/brand
Writes icon.png (256), icon@2x.png (512) and the same pictures as logo.png /
logo@2x.png (Home Assistant accepts square logos of these sizes).
"""

import os
import sys

from PIL import Image, ImageDraw

OUT = sys.argv[1]
SS = 4  # supersampling factor

TILE = (37, 99, 235)       # blue tile
PAGE = (255, 255, 255)     # timetable page
LINE = (203, 213, 225)     # grid lines
HEAD = (30, 64, 175)       # header band (weekdays)
NOW = (245, 158, 11)       # the highlighted class


def draw_icon(px: int) -> Image.Image:
    """Return the icon at ``px`` pixels square."""
    size = px * SS
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    u = size / 100  # work in a 100x100 grid

    # Tile and page
    d.rounded_rectangle([4 * u, 4 * u, 96 * u, 96 * u], radius=20 * u, fill=TILE)
    d.rounded_rectangle([18 * u, 20 * u, 82 * u, 82 * u], radius=6 * u, fill=PAGE)
    # Header band; the second rectangle squares off its bottom corners
    d.rounded_rectangle([18 * u, 20 * u, 82 * u, 34 * u], radius=6 * u, fill=HEAD)
    d.rectangle([18 * u, 28 * u, 82 * u, 34 * u], fill=HEAD)

    # Grid: 4 columns (days) x 3 rows (periods)
    left, top, right, bottom = 18 * u, 34 * u, 82 * u, 82 * u
    col, row = (right - left) / 4, (bottom - top) / 3
    # The highlighted class, drawn first so the grid lines sit on top
    pad = 1.5 * u
    d.rounded_rectangle(
        [left + col + pad, top + row + pad, left + 2 * col - pad, top + 2 * row - pad],
        radius=2 * u,
        fill=NOW,
    )
    for i in range(1, 4):
        x = left + i * col
        d.line([x, top, x, bottom - 2 * u], fill=LINE, width=int(u))
    for i in range(1, 3):
        y = top + i * row
        d.line([left + 2 * u, y, right - 2 * u, y], fill=LINE, width=int(u))

    return im.resize((px, px), Image.LANCZOS)


os.makedirs(OUT, exist_ok=True)
for name, px in (("icon", 256), ("icon@2x", 512), ("logo", 256), ("logo@2x", 512)):
    draw_icon(px).save(os.path.join(OUT, f"{name}.png"))
    print("wrote", name, px)
