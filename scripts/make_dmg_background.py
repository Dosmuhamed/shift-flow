"""Draws the background of the installer window (.dmg) as a retina-ready TIFF.

Usage: python scripts/make_dmg_background.py [output.tiff]
Window content size: 660 x 400 points. Icons sit at (170, 190) and (490, 190), see dmg_settings.py.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
W, H = 660, 400                      # points
APP_XY, APPS_XY = (170, 190), (490, 190)
SS = 2                               # extra supersampling on top of the pixel scale


def hexc(h):
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], np.float32)


def font(size, weight="Regular"):
    f = ImageFont.truetype("/System/Library/Fonts/SFNS.ttf", size)
    try:
        f.set_variation_by_name(weight)
    except Exception:
        pass
    return f


def render(scale: int) -> Image.Image:
    k = scale * SS
    w, h = W * k, H * k
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    x, y = xx / k, yy / k

    # mid-tone brand gradient: readable with both light and dark Finder label colours
    t = np.clip((x / W + y / H) / 2, 0, 1)[..., None]
    img = hexc("#5A46D8") * (1 - t) + hexc("#8650E4") * t
    for (cx, cy, rad, col, a) in ((40, 30, 300, "#4FD8FF", 0.30), (630, 380, 300, "#FF6FC0", 0.30),
                                  (330, 190, 260, "#9B8BFF", 0.28)):
        g = np.exp(-(np.hypot(x - cx, y - cy) / rad) ** 2)[..., None] * a
        img = img * (1 - g) + hexc(col) * g

    base = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8), "RGB").convert("RGBA")

    over = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(over)

    # soft glass plates behind the two icons
    for cx, cy in (APP_XY, APPS_XY):
        r = 84 * k
        d.ellipse((cx * k - r, cy * k - r, cx * k + r, cy * k + r), fill=(255, 255, 255, 26),
                  outline=(255, 255, 255, 70), width=max(1, k // 2))

    # arrow between the icons (shaft + round-cap head), drawn white with a glow
    ax0, ax1, ay = 282, 378, 190
    lw = 7 * k
    d.line((ax0 * k, ay * k, (ax1 - 4) * k, ay * k), fill=(255, 255, 255, 235), width=lw)
    for ex in (ax0,):
        d.ellipse((ex * k - lw / 2, ay * k - lw / 2, ex * k + lw / 2, ay * k + lw / 2), fill=(255, 255, 255, 235))
    head = 22
    p1 = ((ax1 - head) * k, (ay - head) * k)
    p2 = (ax1 * k, ay * k)
    p3 = ((ax1 - head) * k, (ay + head) * k)
    d.line([p1, p2, p3], fill=(255, 255, 255, 235), width=lw, joint="curve")
    for p in (p1, p2, p3):
        d.ellipse((p[0] - lw / 2, p[1] - lw / 2, p[0] + lw / 2, p[1] + lw / 2), fill=(255, 255, 255, 235))

    halo = Image.new("RGBA", over.size, (255, 255, 255, 0))   # white halo around the arrow
    halo.putalpha(over.getchannel("A").filter(ImageFilter.GaussianBlur(9 * k)).point(lambda v: int(v * 0.55)))
    base = Image.alpha_composite(base, halo)
    base = Image.alpha_composite(base, over)

    # text
    txt = ImageDraw.Draw(base)

    def centered(text, cy, f, fill):
        bb = txt.textbbox((0, 0), text, font=f)
        txt.text((W * k / 2 - (bb[2] - bb[0]) / 2 - bb[0], cy * k - (bb[3] - bb[1]) / 2 - bb[1]), text, font=f, fill=fill)

    centered("Install ShiftFlow", 52, font(27 * k, "Semibold"), (255, 255, 255, 255))
    centered("Drag the app into the Applications folder", 84, font(13 * k, "Regular"), (255, 255, 255, 215))
    centered("First launch blocked?  System Settings › Privacy & Security › Open Anyway",
             H - 26, font(11 * k, "Regular"), (255, 255, 255, 170))

    return base.convert("RGB").resize((W * scale, H * scale), Image.LANCZOS)


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "dmg-background.tiff"
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        p1, p2 = Path(d) / "bg.png", Path(d) / "bg@2x.png"
        render(1).save(p1, dpi=(72, 72))
        render(2).save(p2, dpi=(144, 144))
        subprocess.run(["tiffutil", "-cathidpicheck", str(p1), str(p2), "-out", str(out)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("wrote", out)


if __name__ == "__main__":
    main()
