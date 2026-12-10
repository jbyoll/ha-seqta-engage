"""Draw the integration's brand images (original artwork, no SEQTA marks).

The icon is a blue rounded tile with a white timetable grid and one
highlighted class. Everything is drawn at 4x and downsampled with LANCZOS for
clean anti-aliased edges.

Usage (from the repo root; needs Pillow and the Windows Segoe UI fonts):
    python tools/make_brand.py .

Outputs:
  custom_components/seqta_engage/brand/
    icon.png 256, icon@2x.png 512 (one icon for both themes),
    logo.png (h=128), logo@2x.png (h=256), dark_logo variants
  images/banner.png 1280x640 for the README / GitHub social preview
"""

import os
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = sys.argv[1]
SS = 4  # supersampling factor

# Palette
TILE = (37, 99, 235)         # blue tile
PAGE = (255, 255, 255)       # timetable page
LINE = (203, 213, 225)       # grid lines
HEAD = (30, 64, 175)         # header band (weekdays)
NOW = (245, 158, 11)         # the highlighted class
TEXT_LIGHT = (31, 41, 55)    # wordmark on light backgrounds
TEXT_DARK = (229, 231, 235)  # wordmark on dark backgrounds
WHITE = (255, 255, 255)


def draw_icon(px: int) -> Image.Image:
    """Return the icon at ``px`` pixels square.

    The tile carries its own background, so the same picture works on light
    and dark themes.
    """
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


def font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    """Segoe UI at ``size`` pixels."""
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    return ImageFont.truetype(os.path.join("C:/Windows/Fonts", name), size)


def draw_logo(h: int, text: tuple[int, int, int]) -> Image.Image:
    """Icon + 'School Timetable / for SEQTA Engage' wordmark, transparent, trimmed."""
    height = h * SS
    icon = draw_icon(h).resize((height, height), Image.LANCZOS)
    big = font(int(height * 0.40))
    small = font(int(height * 0.22), bold=False)
    word, sub = "School Timetable", "for SEQTA Engage"
    # Measure the text first, so the canvas is exactly wide enough.
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    text_w = int(max(probe.textlength(word, font=big), probe.textlength(sub, font=small)))
    x0 = height + int(height * 0.16)
    width = x0 + text_w + SS
    im = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    im.alpha_composite(icon, (0, 0))
    d = ImageDraw.Draw(im)
    d.text((x0, int(height * 0.50)), word, font=big, fill=text, anchor="ls")
    d.text(
        (x0 + int(height * 0.01), int(height * 0.60)),
        sub,
        font=small,
        fill=text + (190,),
        anchor="lt",
    )
    im = im.resize((width // SS, h), Image.LANCZOS)
    im = im.crop(im.getbbox())
    # Home Assistant requires the logo's shortest side to be at least 128 px
    # (256 px for @2x); trimming can take it just under, so pad back up.
    if im.height < h:
        padded = Image.new("RGBA", (im.width, h), (0, 0, 0, 0))
        padded.alpha_composite(im, (0, (h - im.height) // 2))
        im = padded
    return im


def banner() -> Image.Image:
    """1280x640 README / social preview card."""
    width, height = 1280, 640
    # Dark vertical gradient background
    bg = Image.new("RGB", (width, height))
    px = bg.load()
    top, bot = (15, 23, 42), (30, 41, 59)
    for y in range(height):
        c = tuple(int(top[i] + (bot[i] - top[i]) * y / height) for i in range(3))
        for x in range(width):
            px[x, y] = c
    im = bg.convert("RGBA")
    # Soft glow behind the icon
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([60, 150, 440, 530], fill=(37, 99, 235, 90))
    im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(60)))
    im.alpha_composite(draw_icon(320), (90, 160))
    d = ImageDraw.Draw(im)
    d.text((480, 180), "FOR HOME ASSISTANT", font=font(26), fill=(96, 165, 250))
    d.text((476, 215), "SEQTA Engage", font=font(84), fill=WHITE)
    d.text((476, 305), "School Timetable", font=font(84), fill=WHITE)
    d.text(
        (480, 430),
        "Classes, uniform and assignments for each child.",
        font=font(28, False),
        fill=(203, 213, 225),
    )
    d.text(
        (480, 470),
        "Calendar · current and next class · school-day sensor",
        font=font(28, False),
        fill=(148, 163, 184),
    )
    d.text(
        (480, 540),
        "Unofficial · not affiliated with SEQTA",
        font=font(22, False),
        fill=(100, 116, 139),
    )
    return im.convert("RGB")


brand = os.path.join(OUT, "custom_components", "seqta_engage", "brand")
images = os.path.join(OUT, "images")
os.makedirs(brand, exist_ok=True)
os.makedirs(images, exist_ok=True)

# The icon carries its own tile, so one version serves both themes. Home
# Assistant rejects a dark_icon identical to icon, so none is written.
draw_icon(256).save(os.path.join(brand, "icon.png"), optimize=True)
draw_icon(512).save(os.path.join(brand, "icon@2x.png"), optimize=True)
# Only the wordmark colour differs between the light and dark logos.
for prefix, text in (("", TEXT_LIGHT), ("dark_", TEXT_DARK)):
    draw_logo(128, text).save(os.path.join(brand, f"{prefix}logo.png"), optimize=True)
    draw_logo(256, text).save(os.path.join(brand, f"{prefix}logo@2x.png"), optimize=True)

banner().save(os.path.join(images, "banner.png"), optimize=True)
print("ok")
