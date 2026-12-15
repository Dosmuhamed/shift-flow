"""Draws the ShiftFlow app icon and writes shiftflow/assets/shiftflow.{png,icns,ico}.

Usage (from the project root, inside the venv):  python scripts/make_icon.py
Needs numpy + Pillow (already in requirements.txt). The .icns step uses macOS `iconutil`.
"""
from __future__ import annotations

import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "shiftflow" / "assets"

K = 2                      # supersampling factor
W = 1024 * K

# ---------------------------------------------------------------- coordinates
yy, xx = np.mgrid[0:W, 0:W].astype(np.float32)
X = (xx + 0.5) / K - 512.0   # icon units, centred on (0, 0), range -512..512
Y = (yy + 0.5) / K - 512.0
R = np.hypot(X, Y)
TH = np.arctan2(Y, X)


def cover(sd):
    """Signed distance in icon units (negative = inside) -> anti-aliased coverage."""
    return np.clip(0.5 - sd * K, 0.0, 1.0).astype(np.float32)


def blur(a, radius):
    im = Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8), "L")
    im = im.filter(ImageFilter.GaussianBlur(radius * K))
    return np.asarray(im, dtype=np.float32) / 255.0


def over(base, color, alpha):
    """base: HxWx3 float 0..255; color: 3-tuple or HxWx3; alpha: HxW 0..1."""
    a = alpha[..., None]
    return base * (1 - a) + np.asarray(color, dtype=np.float32) * a


def hexc(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def lerp_stops(t, stops):
    """Piecewise-linear colour ramp; t HxW in 0..1, stops [(pos, (r,g,b)), ...]."""
    pos = [p for p, _ in stops]
    out = np.empty(t.shape + (3,), np.float32)
    for c in range(3):
        out[..., c] = np.interp(t, pos, [col[c] for _, col in stops])
    return out


# ---------------------------------------------------------------- shape: macOS-style squircle
A, N = 412.0, 5.0
f = (np.abs(X) / A) ** N + (np.abs(Y) / A) ** N
sq_d = (f ** (1 / N) - 1.0) * A          # ~signed distance to the edge
sq = cover(sq_d)

# ---------------------------------------------------------------- background
t = np.clip(((X + Y) / (2 * A) + 1) / 2, 0, 1)
img = lerp_stops(t, [(0.0, hexc("#4B34C9")), (0.45, hexc("#2A1D84")), (1.0, hexc("#0B1245"))])
img = over(img, hexc("#7C6CFF"), 0.40 * np.exp(-(R / 330.0) ** 2).astype(np.float32))
bl = np.exp(-(np.hypot(X - 300, Y - 330) / 300.0) ** 2).astype(np.float32)
img = over(img, hexc("#FF4FB8"), 0.22 * bl)           # warm bounce light bottom-right
tl = np.exp(-(np.hypot(X + 300, Y + 330) / 260.0) ** 2).astype(np.float32)
img = over(img, hexc("#46D7FF"), 0.18 * tl)           # cool light top-left

# ---------------------------------------------------------------- ring of 8 glass pills
RMID, HALF_W = 282.0, 42.0
HALF_L = RMID * math.radians(17.0)
pill_sd = np.full(X.shape, 1e9, np.float32)
for i in range(8):
    c = math.radians(45 * i)
    d = (TH - c + math.pi) % (2 * math.pi) - math.pi
    u = d * RMID
    v = R - RMID
    dx = np.maximum(np.abs(u) - (HALF_L - HALF_W), 0.0)
    pill_sd = np.minimum(pill_sd, np.hypot(dx, v) - HALF_W)
pills = cover(pill_sd)

tt = (TH + math.pi) / (2 * math.pi)
palette = [hexc(c) for c in ("#52E0FF", "#6C8BFF", "#B57CFF", "#FF79C6", "#FFB27A", "#7DF2C4", "#52E0FF")]
conic = lerp_stops(tt, [(i / (len(palette) - 1), col) for i, col in enumerate(palette)])

# soft coloured glow under the pills
glow = blur(pills, 30)
img = over(img, conic, 0.55 * glow)
# drop shadow of the pills on the background
sh = np.roll(blur(pills, 14), int(10 * K), axis=0)
img = over(img, (6, 8, 40), 0.40 * sh * (1 - pills))

pill_rgb = conic.copy()
shade_up = np.clip(-Y / 330.0, 0, 1).astype(np.float32)
shade_dn = np.clip(Y / 330.0, 0, 1).astype(np.float32)
pill_rgb = over(pill_rgb, (255, 255, 255), 0.14 * shade_up)
pill_rgb = over(pill_rgb, (30, 20, 100), 0.10 * shade_dn)
# glassy inner gradient across each pill (lighter on the outer half)
radial = np.clip((R - (RMID - HALF_W)) / (2 * HALF_W), 0, 1).astype(np.float32)
pill_rgb = over(pill_rgb, (255, 255, 255), 0.07 * radial * pills)
img = over(img, pill_rgb, pills)
# bright rim just inside the pill edge
rim = np.clip(1 - np.abs(pill_sd + 3.0) / 3.0, 0, 1).astype(np.float32)
rim_strength = 0.35 + 0.65 * np.clip(0.5 - Y / 600.0, 0, 1)
img = over(img, (255, 255, 255), 0.60 * rim * rim_strength.astype(np.float32) * pills)

# ---------------------------------------------------------------- centre glass orb
ORB = 168.0
orb = cover(R - ORB)
img = over(img, (8, 6, 44), 0.55 * orb)                                   # dark glass body
grad = np.clip((-Y / ORB + 1) / 2, 0, 1).astype(np.float32)               # 1 at top, 0 at bottom
img = over(img, (190, 200, 255), 0.20 * grad * orb)
orb_rim = np.clip(1 - np.abs(R - ORB + 3.0) / 3.0, 0, 1).astype(np.float32)
img = over(img, (255, 255, 255), 0.55 * orb_rim * (0.3 + 0.7 * grad))
# specular highlight on the upper part of the orb
spec = np.exp(-(((X) / 120.0) ** 2 + ((Y + 105) / 38.0) ** 2)).astype(np.float32)
img = over(img, (255, 255, 255), 0.18 * spec * orb)

# ---------------------------------------------------------------- shift glyph (hollow arrow)
poly = np.array([(0, -104), (102, 2), (46, 2), (46, 100), (-46, 100), (-46, 2), (-102, 2)], np.float32)
poly[:, 1] -= 2


def poly_sd(px, py, pts):
    n = len(pts)
    dmin = np.full(px.shape, 1e9, np.float32)
    inside = np.zeros(px.shape, bool)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        ex, ey = x2 - x1, y2 - y1
        wx, wy = px - x1, py - y1
        h = np.clip((wx * ex + wy * ey) / (ex * ex + ey * ey), 0, 1)
        dmin = np.minimum(dmin, np.hypot(wx - ex * h, wy - ey * h))
        cond = (y1 > py) != (y2 > py)
        xint = (x2 - x1) * (py - y1) / (y2 - y1 + 1e-9) + x1
        inside ^= cond & (px < xint)
    return np.where(inside, -dmin, dmin)


STROKE = 30.0
gsd = poly_sd(X, Y, poly)
glyph = cover(np.abs(gsd) - STROKE / 2)
gcol = lerp_stops(np.clip((Y + 110) / 220, 0, 1), [(0.0, (255, 255, 255)), (1.0, hexc("#C9D6FF"))])
img = over(img, hexc("#9FB2FF"), 0.55 * blur(glyph, 16))
img = over(img, gcol, glyph)

# ---------------------------------------------------------------- finishing: top gloss + edge light
gloss = np.clip(1 - (Y + A) / (A * 1.1), 0, 1) ** 1.6
img = over(img, (255, 255, 255), 0.13 * gloss.astype(np.float32) * sq)
edge = np.clip(1 - np.abs(sq_d + 2.0) / 2.0, 0, 1).astype(np.float32)
edge_s = (0.25 + 0.75 * np.clip(0.5 - Y / 700.0, 0, 1)).astype(np.float32)
img = over(img, (255, 255, 255), 0.38 * edge * edge_s)

# ---------------------------------------------------------------- shadow + final alpha
shadow = np.roll(blur(sq, 22), int(18 * K), axis=0) * 0.55
out_a = sq + shadow * (1 - sq)
shadow_col = np.array((4, 4, 30), np.float32)
rgb = (img * sq[..., None] + shadow_col * (shadow * (1 - sq))[..., None]) / np.maximum(out_a[..., None], 1e-6)
rgba = np.dstack([np.clip(rgb, 0, 255), out_a * 255]).astype(np.uint8)
master = Image.fromarray(rgba, "RGBA").resize((1024, 1024), Image.LANCZOS)

# ---------------------------------------------------------------- write files
ASSETS.mkdir(parents=True, exist_ok=True)
master.save(ASSETS / "shiftflow.png")
master.save(ASSETS / "shiftflow.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])

if sys.platform == "darwin" and shutil.which("iconutil"):
    with tempfile.TemporaryDirectory() as d:
        iconset = Path(d) / "shiftflow.iconset"
        iconset.mkdir()
        for base in (16, 32, 128, 256, 512):
            master.resize((base, base), Image.LANCZOS).save(iconset / f"icon_{base}x{base}.png")
            master.resize((base * 2, base * 2), Image.LANCZOS).save(iconset / f"icon_{base}x{base}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(ASSETS / "shiftflow.icns")], check=True)
print("wrote", ASSETS / "shiftflow.png", "(+ .ico, .icns)")
