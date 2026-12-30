"""Painted procedural backgrounds, plus optional FLUX backgrounds on Cloudflare.

Every background is original code-drawn art. FLUX is optional: if it is off,
over budget, or fails, the painterly fallback keeps the pipeline running.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import random
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFilter

from .config import Settings
from .util import atomic_write_json, iso_now, utc_date

PALETTES: dict[str, dict[str, tuple[int, int, int]]] = {
    "storm_grey": {"sky_top": (18, 34, 52), "sky_bottom": (130, 150, 160), "glow": (245, 205, 145), "sea": (14, 40, 55), "sea2": (46, 88, 100), "dark": (12, 22, 32), "mid": (50, 68, 82), "accent": (230, 176, 88), "fog": (190, 200, 205), "wood": (74, 48, 34)},
    "cold_blue": {"sky_top": (12, 40, 74), "sky_bottom": (118, 170, 196), "glow": (225, 240, 250), "sea": (10, 48, 76), "sea2": (45, 108, 138), "dark": (8, 22, 38), "mid": (40, 74, 102), "accent": (130, 205, 230), "fog": (200, 225, 235), "wood": (80, 56, 42)},
    "dusk_violet": {"sky_top": (30, 24, 70), "sky_bottom": (192, 112, 132), "glow": (255, 186, 120), "sea": (32, 34, 76), "sea2": (86, 72, 128), "dark": (18, 16, 40), "mid": (72, 52, 96), "accent": (255, 190, 100), "fog": (215, 190, 215), "wood": (86, 54, 46)},
    "amber_hold": {"sky_top": (24, 18, 22), "sky_bottom": (86, 54, 36), "glow": (255, 172, 72), "sea": (36, 26, 24), "sea2": (104, 68, 40), "dark": (18, 12, 10), "mid": (76, 48, 30), "accent": (250, 178, 80), "fog": (210, 180, 140), "wood": (104, 64, 38)},
    "ember_dusk": {"sky_top": (35, 22, 42), "sky_bottom": (178, 96, 58), "glow": (255, 180, 90), "sea": (50, 30, 30), "sea2": (132, 74, 48), "dark": (22, 14, 18), "mid": (92, 52, 40), "accent": (255, 170, 80), "fog": (235, 200, 160), "wood": (94, 54, 34)},
    "fog_grey": {"sky_top": (92, 108, 118), "sky_bottom": (196, 204, 204), "glow": (245, 240, 220), "sea": (108, 130, 138), "sea2": (154, 172, 176), "dark": (62, 78, 88), "mid": (120, 138, 144), "accent": (240, 210, 150), "fog": (224, 230, 228), "wood": (96, 74, 58)},
    "sand_gold": {"sky_top": (42, 84, 132), "sky_bottom": (242, 190, 118), "glow": (255, 226, 156), "sea": (164, 112, 68), "sea2": (214, 160, 96), "dark": (74, 50, 34), "mid": (176, 124, 78), "accent": (255, 214, 120), "fog": (248, 222, 178), "wood": (112, 78, 48)},
    "jungle_green": {"sky_top": (12, 42, 42), "sky_bottom": (112, 150, 116), "glow": (220, 232, 150), "sea": (20, 56, 48), "sea2": (54, 104, 80), "dark": (10, 28, 24), "mid": (38, 78, 58), "accent": (238, 200, 96), "fog": (190, 214, 192), "wood": (70, 52, 38)},
    "night_indigo": {"sky_top": (6, 10, 34), "sky_bottom": (36, 44, 96), "glow": (180, 196, 255), "sea": (8, 16, 44), "sea2": (28, 40, 88), "dark": (4, 8, 22), "mid": (26, 34, 74), "accent": (250, 212, 120), "fog": (160, 176, 218), "wood": (52, 44, 48)},
    "rose_dawn": {"sky_top": (54, 50, 100), "sky_bottom": (242, 164, 150), "glow": (255, 220, 160), "sea": (58, 64, 100), "sea2": (136, 108, 132), "dark": (32, 28, 50), "mid": (104, 72, 92), "accent": (255, 200, 120), "fog": (246, 214, 208), "wood": (88, 60, 52)},
    "sea_green": {"sky_top": (12, 50, 66), "sky_bottom": (136, 192, 180), "glow": (244, 232, 180), "sea": (12, 66, 74), "sea2": (44, 122, 118), "dark": (8, 30, 38), "mid": (42, 92, 94), "accent": (240, 204, 110), "fog": (196, 226, 220), "wood": (82, 56, 38)},
}

SCENE_TYPES = [
    "ship_deck", "ship_found", "missing_crew", "cargo_hold", "captain_barrels", "rowboat_fog",
    "temple", "desert", "forest", "ice", "study", "street", "palace", "cave", "mountain", "observatory", "rail",
]
PALETTE_NAMES = list(PALETTES)
CAMERAS = ["crash_zoom", "push_in", "pull_out", "zoom_in", "zoom_out", "pan_left", "pan_right", "sweep_right", "sweep_left", "tilt_up", "tilt_down", "handheld"]


class BackgroundBudgetError(RuntimeError):
    pass


class BackgroundError(RuntimeError):
    pass


def _palette(name: str) -> dict[str, tuple[int, int, int]]:
    return PALETTES.get(name, PALETTES["storm_grey"])


def _c(p: dict[str, tuple[int, int, int]], key: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = p[key]
    return (r, g, b, alpha)


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))  # type: ignore[return-value]


def _sky(size: tuple[int, int], p: dict[str, tuple[int, int, int]], sun: tuple[float, float] = (0.5, 0.45), sun_strength: float = 0.65, seed: int = 0, stars: int = 0) -> Image.Image:
    w, h = size
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    top = np.array(p["sky_top"], dtype=np.float32)
    bottom = np.array(p["sky_bottom"], dtype=np.float32)
    arr = top[None, None, :] + (bottom - top)[None, None, :] * (yy[..., None] ** 1.15)
    arr = np.repeat(arr, w, axis=1)
    xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    yg = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    dist = np.sqrt((xx - sun[0]) ** 2 + ((yg - sun[1]) * 0.72) ** 2)
    glow = np.exp(-(dist / 0.27) ** 2) * sun_strength
    arr += glow[..., None] * np.array(p["glow"], dtype=np.float32)[None, None, :] * 0.72
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr, "RGB")
    if stars:
        d = ImageDraw.Draw(img, "RGBA")
        rng = random.Random(seed)
        for _ in range(stars):
            x = rng.randrange(0, w)
            y = rng.randrange(0, int(h * 0.55))
            r = rng.choice([1, 1, 1, 2, 2, 3])
            a = rng.randrange(90, 220)
            d.ellipse((x - r, y - r, x + r, y + r), fill=(245, 240, 220, a))
    return img


def _finish(img: Image.Image, seed: int = 0, grain: float = 3.2, vignette: float = 0.28) -> Image.Image:
    """Add subtle paint grain and a dark vignette. Keeps images looking painted, not flat."""
    w, h = img.size
    arr = np.asarray(img, dtype=np.float32).copy()
    rng = np.random.default_rng(seed % (2**32 - 1))
    noise = rng.normal(0.0, grain, size=(h // 2, w // 2, 1)).astype(np.float32)
    noise = np.repeat(np.repeat(noise, 2, axis=0), 2, axis=1)[:h, :w, :]
    arr += noise
    yy = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    vig = 1.0 - vignette * np.clip((xx**2 + yy**2) - 0.35, 0, 2) / 1.6
    arr *= vig[..., None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")


def _sun(d: ImageDraw.ImageDraw, x: float, y: float, r: float, p: dict, alpha: int = 210) -> None:
    for k, a in ((3.6, 24), (2.4, 34), (1.6, 52)):
        d.ellipse((x - r * k, y - r * k, x + r * k, y + r * k), fill=_c(p, "glow", a))
    d.ellipse((x - r, y - r, x + r, y + r), fill=_c(p, "glow", alpha))
    d.ellipse((x - r * 0.72, y - r * 0.72, x + r * 0.72, y + r * 0.72), fill=(255, 246, 220, min(255, alpha + 25)))


def _ridges(d: ImageDraw.ImageDraw, p: dict, base_y: float, amp: float, color_key: str, rng: random.Random, alpha: int = 255, layer_step: int = 95) -> None:
    pts: list[tuple[float, float]] = [(0.0, 1920.0)]
    x = -40.0
    y = base_y
    while x < 1140:
        pts.append((x, y))
        x += rng.uniform(layer_step * 0.65, layer_step * 1.35)
        y = base_y - rng.uniform(0.15, 1.0) * amp
    pts.extend([(1140.0, 1920.0), (0.0, 1920.0)])
    d.polygon(pts, fill=_c(p, color_key, alpha))


def _waves(d: ImageDraw.ImageDraw, p: dict, y0: int, rng: random.Random, rows: int = 8, alpha: int = 70) -> None:
    for row in range(rows):
        y = y0 + row * 26
        pts = [(0, 1920)]
        x = 0
        phase = rng.random() * 6.28
        amp = rng.uniform(6, 16)
        while x <= 1080:
            pts.append((x, y + math.sin(x / rng.uniform(55, 105) + phase) * amp + 10 * math.sin(row * 0.8)))
            x += 24
        pts.extend([(1080, 1920), (0, 1920)])
        color = p["sea2"] if row % 2 == 0 else p["sea"]
        d.polygon(pts, fill=(*color, alpha))
        # bright crest line
        d.line(pts[1:-2], fill=(*_mix(color, p["glow"], 0.38), min(255, alpha + 35)), width=3)


def _stars_random(d: ImageDraw.ImageDraw, rng: random.Random, count: int, max_y: int = 900) -> None:
    for _ in range(count):
        x, y = rng.randrange(0, 1080), rng.randrange(0, max_y)
        r = rng.choice([1, 1, 2, 2, 3])
        d.ellipse((x - r, y - r, x + r, y + r), fill=(245, 240, 220, rng.randrange(70, 190)))


def _ship(d: ImageDraw.ImageDraw, cx: float, base_y: float, scale: float, p: dict, *, color_key: str = "dark", alpha: int = 255, sails: bool = True, torn: bool = False) -> None:
    hull = p[color_key]
    ink = (hull[0], hull[1], hull[2], alpha)
    # hull
    pts = [(cx - 150 * scale, base_y - 55 * scale), (cx + 150 * scale, base_y - 55 * scale), (cx + 102 * scale, base_y + 8 * scale), (cx - 108 * scale, base_y + 8 * scale)]
    d.polygon(pts, fill=ink)
    d.line([(cx - 150 * scale, base_y - 55 * scale), (cx + 150 * scale, base_y - 55 * scale)], fill=(*_mix(hull, p["accent"], 0.35), alpha), width=max(2, int(5 * scale)))
    # masts
    for mx, mh, fw in ((-62, 320, 98), (34, 390, 118), (118, 270, 70)):
        d.line([(cx + mx * scale, base_y - 55 * scale), (cx + mx * scale, base_y - (55 + mh) * scale)], fill=ink, width=max(2, int(5 * scale)))
        if sails:
            sail_col = (236, 226, 204, int(alpha * 0.80))
            # billowing sail polygon
            top = base_y - (55 + mh - 20) * scale
            bot = base_y - 110 * scale
            left = cx + (mx - fw * 0.55) * scale
            right = cx + (mx + fw * 0.55) * scale
            midx = cx + mx * scale
            if torn:
                d.polygon([(left, top), (right, top), (midx + fw * 0.35 * scale, bot - 30 * scale), (midx + fw * 0.1 * scale, bot - 54 * scale), (midx, bot), (midx - 20 * scale, bot - 24 * scale), (left, bot + 8 * scale)], fill=sail_col)
            else:
                d.polygon([(left, top), (right, top), (midx + fw * 0.45 * scale, bot - 18 * scale), (midx, bot), (midx - fw * 0.45 * scale, bot - 18 * scale)], fill=sail_col)
            d.line([(left, top), (right, top)], fill=(*hull, int(alpha * 0.85)), width=max(2, int(4 * scale)))
            if torn:
                d.line([(midx + fw * 0.1 * scale, bot - 54 * scale), (midx + fw * 0.30 * scale, bot - 10 * scale)], fill=(*hull, int(alpha * 0.45)), width=max(1, int(3 * scale)))
    # rigging
    d.line([(cx - 132 * scale, base_y - 55 * scale), (cx - 62 * scale, base_y - 370 * scale)], fill=(*hull, int(alpha * 0.55)), width=max(1, int(2 * scale)))
    d.line([(cx + 150 * scale, base_y - 55 * scale), (cx + 34 * scale, base_y - 440 * scale)], fill=(*hull, int(alpha * 0.45)), width=max(1, int(2 * scale)))


def _palm(d: ImageDraw.ImageDraw, x: float, base_y: float, h: float, p: dict, rng: random.Random, alpha: int = 255) -> None:
    col = (*p["dark"], alpha)
    d.line([(x, base_y), (x + 10, base_y - h * 0.55), (x - 4, base_y - h)], fill=col, width=max(4, int(h * 0.025)))
    for ang in (-160, -130, -100, -70, -40, -10, 20):
        rad = math.radians(ang)
        ex, ey = x - 4 + math.cos(rad) * h * 0.34, base_y - h + math.sin(rad) * h * 0.22 + 14
        mx, my = x - 4 + math.cos(rad) * h * 0.18, base_y - h - 12 + math.sin(rad) * h * 0.05
        d.line([(x - 4, base_y - h), (mx, my), (ex, ey)], fill=col, width=max(3, int(h * 0.018)), joint="curve")


def _pillar(d: ImageDraw.ImageDraw, x: float, top_y: float, base_y: float, width: float, p: dict, alpha: int = 255, capital: bool = True) -> None:
    light = _mix(p["mid"], p["glow"], 0.22)
    dark = p["dark"]
    d.rectangle((x, top_y, x + width, base_y), fill=(*light, alpha))
    d.rectangle((x, top_y, x + width * 0.22, base_y), fill=(*dark, int(alpha * 0.55)))
    d.rectangle((x + width * 0.78, top_y, x + width, base_y), fill=(*dark, int(alpha * 0.38)))
    for k in range(1, 5):
        d.line([(x + width * k / 5, top_y + 8), (x + width * k / 5, base_y - 8)], fill=(*dark, int(alpha * 0.22)), width=2)
    if capital:
        d.rectangle((x - width * 0.18, top_y - width * 0.28, x + width * 1.18, top_y), fill=(*light, alpha))
        d.rectangle((x - width * 0.12, base_y, x + width * 1.12, base_y + width * 0.20), fill=(*light, alpha))


def _tree(d: ImageDraw.ImageDraw, x: float, base_y: float, h: float, p: dict, rng: random.Random, alpha: int = 255) -> None:
    col = p["dark"]
    d.rectangle((x - h * 0.035, base_y - h * 0.55, x + h * 0.035, base_y), fill=(*col, alpha))
    for _ in range(6):
        cy = base_y - h * rng.uniform(0.45, 1.0)
        cx = x + rng.uniform(-h * 0.20, h * 0.20)
        rx = h * rng.uniform(0.14, 0.28)
        ry = h * rng.uniform(0.10, 0.20)
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(*_mix(col, p["mid"], rng.uniform(0.1, 0.45)), alpha))


def _plank_floor(d: ImageDraw.ImageDraw, p: dict, y0: int, rng: random.Random) -> None:
    d.rectangle((0, y0, 1080, 1920), fill=_c(p, "wood"))
    # perspective planks
    vanish = (540, y0 - 360)
    for k in range(-8, 9):
        xb = 540 + k * 170
        d.line([vanish, (xb, 1920)], fill=(*p["dark"], 90), width=5)
    y = y0 + 20
    step = 30
    while y < 1920:
        d.line([(0, y), (1080, y)], fill=(*p["dark"], 70), width=3)
        y += step
        step *= 1.18
    d.rectangle((0, y0 - 16, 1080, y0 + 10), fill=(*_mix(p["wood"], p["glow"], 0.22), 255))


def _fog_band(d: ImageDraw.ImageDraw, p: dict, y: float, rng: random.Random, count: int = 9, alpha: int = 55) -> None:
    for _ in range(count):
        cx = rng.uniform(-100, 1180)
        cy = y + rng.uniform(-60, 60)
        rx = rng.uniform(180, 420)
        ry = rng.uniform(28, 62)
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=_c(p, "fog", alpha))


def _lantern(d: ImageDraw.ImageDraw, x: float, y: float, p: dict, r: float = 110) -> None:
    for k, a in ((2.2, 18), (1.5, 28), (1.0, 46)):
        d.ellipse((x - r * k, y - r * k, x + r * k, y + r * k), fill=_c(p, "glow", a))
    d.line([(x, y - r * 1.5), (x, y - r * 0.55)], fill=_c(p, "dark", 230), width=5)
    d.rounded_rectangle((x - r * 0.28, y - r * 0.55, x + r * 0.28, y + r * 0.42), radius=max(4, int(r * 0.12)), fill=(255, 222, 150, 245), outline=(30, 22, 18, 255), width=max(2, int(r * 0.05)))
    d.ellipse((x - r * 0.15, y - r * 0.15, x + r * 0.15, y + r * 0.22), fill=(255, 248, 214, 255))


# ---------------------------------------------------------------------------
# Scene painters
# ---------------------------------------------------------------------------

def _bg_ship_deck(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.68, 0.50), sun_strength=0.72, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 735, 930, 64, p, 190)
    # clouds
    for _ in range(9):
        cx, cy = rng.uniform(0, 1080), rng.uniform(250, 880)
        rx, ry = rng.uniform(110, 260), rng.uniform(22, 48)
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(*_mix(p["sky_bottom"], p["glow"], 0.3), rng.randrange(26, 54)))
    d.rectangle((0, 1070, 1080, 1340), fill=_c(p, "sea"))
    _waves(d, p, 1085, rng, rows=8, alpha=60)
    # distant ship
    _ship(d, 215, 1155, 0.20, p, color_key="mid", alpha=160, torn=False)
    # deck
    y0 = 1210
    deck = [(0, y0 + 30), (1080, y0 + 30), (1080, 1920), (0, 1920)]
    d.polygon(deck, fill=_c(p, "wood"))
    vanish = (520, 760)
    for k in range(-10, 12):
        d.line([vanish, (540 + k * 155, 1920)], fill=(*p["dark"], 80), width=5)
    for y in (y0 + 44, y0 + 100, y0 + 180, y0 + 300, y0 + 490):
        d.line([(0, y), (1080, y)], fill=(*p["dark"], 85), width=4)
    # rail
    d.rectangle((0, 1120, 1080, 1142), fill=_c(p, "dark", 245))
    d.rectangle((0, 1198, 1080, 1216), fill=_c(p, "dark", 245))
    for x in range(40, 1081, 92):
        d.rectangle((x, 1120, x + 13, 1220), fill=_c(p, "dark", 245))
    # mast and sail
    d.rectangle((600, 170, 642, 1240), fill=(56, 36, 26, 255))
    d.rectangle((584, 510, 658, 548), fill=(42, 28, 22, 255))
    d.line([(560, 180), (790, 1140)], fill=(20, 18, 18, 140), width=4)
    d.line([(560, 180), (190, 1140)], fill=(20, 18, 18, 140), width=4)
    # furled torn sail
    sail = [(420, 560), (880, 590), (912, 760), (820, 740), (770, 810), (690, 770), (640, 830), (570, 780), (500, 800), (440, 720)]
    d.polygon(sail, fill=(224, 214, 192, 225))
    for x in (470, 560, 650, 740, 830):
        d.arc((x - 34, 700, x + 34, 820), 10, 170, fill=(120, 104, 88, 120), width=4)
    d.polygon([(640, 830), (690, 770), (650, 880), (612, 842)], fill=_c(p, "sky_bottom", 235))
    # coiled rope and barrel
    for r in (22, 16, 10):
        d.ellipse((820 - r, 1260 - r * 0.45, 820 + r, 1260 + r * 0.45), outline=(190, 160, 110, 190), width=4)
    d.rounded_rectangle((860, 1120, 970, 1250), radius=22, fill=(84, 54, 34, 255), outline=(34, 24, 18, 255), width=5)
    for yy in (1160, 1205):
        d.line([(864, yy), (966, yy)], fill=(36, 26, 20, 220), width=5)
    # foreground wave
    _waves(d, _mix_palette(p, "sea", "sea2", 0.35), 1820, rng, rows=3, alpha=190)
    return _finish(img, seed)


def _mix_palette(p: dict, a: str, b: str, t: float) -> dict:
    q = dict(p)
    q["sea"] = _mix(p[a], p[b], t)
    q["sea2"] = _mix(p[b], p["glow"], 0.15)
    return q


def _bg_ship_found(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.24, 0.38), sun_strength=0.6, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 250, 740, 52, p, 190)
    for _ in range(8):
        cx, cy = rng.uniform(0, 1080), rng.uniform(260, 760)
        rx, ry = rng.uniform(120, 280), rng.uniform(20, 46)
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(*p["fog"], rng.randrange(20, 42)))
    d.rectangle((0, 1080, 1080, 1340), fill=_c(p, "sea"))
    _waves(d, p, 1090, rng, rows=10, alpha=68)
    # ghost ship left, further away
    _ship(d, 250, 1128, 0.44, p, color_key="mid", alpha=225, torn=True)
    # rescue ship right foreground
    _ship(d, 790, 1270, 1.0, p, color_key="dark", alpha=255, torn=False)
    # bow wave
    for k in range(3):
        d.arc((520 - k * 30, 1276 + k * 10, 1030 + k * 30, 1360 + k * 20), 20, 160, fill=(225, 238, 242, 130 - k * 25), width=6)
    _waves(d, p, 1300, rng, rows=8, alpha=52)
    _fog_band(d, p, 1090, rng, count=7, alpha=34)
    return _finish(img, seed)


def _bg_missing_crew(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.5, 0.52), sun_strength=0.62, seed=seed, stars=30)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 540, 1010, 82, p, 200)
    _ridges(d, p, 1080, 130, "mid", rng, alpha=160, layer_step=130)
    # harbor buildings silhouette
    x = 0
    while x < 1080:
        bw = rng.randrange(60, 130)
        bh = rng.randrange(70, 200)
        d.rectangle((x, 1160 - bh, x + bw, 1200), fill=(*p["dark"], 235))
        if rng.random() < 0.5:
            d.polygon([(x - 6, 1160 - bh), (x + bw / 2, 1160 - bh - 46), (x + bw + 6, 1160 - bh)], fill=(*p["dark"], 235))
        for wx in range(x + 14, x + bw - 10, 26):
            if rng.random() < 0.35:
                d.rectangle((wx, 1160 - bh + 26, wx + 9, 1160 - bh + 40), fill=(255, 205, 120, 170))
        x += bw
    d.rectangle((0, 1196, 1080, 1230), fill=(*p["dark"], 255))
    _plank_floor(d, p, 1216, rng)
    # harbor water glints
    for x in range(30, 1080, 54):
        d.line([(x, 1120 + (x * 7) % 44), (x + 26, 1120 + (x * 7) % 44)], fill=(*p["glow"], 50), width=3)
    _lantern(d, 118, 390, p, r=100)
    _lantern(d, 962, 420, p, r=88)
    _fog_band(d, p, 1120, rng, count=10, alpha=42)
    return _finish(img, seed)


def _bg_hold(p: dict, seed: int, open_barrels_only: bool = False) -> Image.Image:
    rng = random.Random(seed)
    # interior gradient
    img = _sky((1080, 1920), p, sun=(0.35, 0.45), sun_strength=0.35, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    # walls / hull ribs
    for x in range(-40, 1121, 135):
        d.polygon([(x, 0), (x + 54, 0), (x + 28, 1920), (x - 24, 1920)], fill=(*p["dark"], 120))
    d.rectangle((0, 0, 1080, 150), fill=(14, 10, 10, 210))
    d.rectangle((0, 474, 1080, 520), fill=(26, 18, 14, 235))
    for x in range(80, 1080, 240):
        d.rectangle((x, 452, x + 28, 530), fill=(34, 24, 18, 255))
    # floor
    _plank_floor(d, p, 1220, rng)
    # porthole with night sea
    d.ellipse((96, 250, 316, 470), fill=(14, 30, 54, 255), outline=(126, 86, 42, 255), width=18)
    d.arc((112, 266, 300, 454), 0, 180, fill=(62, 104, 132, 190), width=6)
    d.ellipse((252, 300, 282, 330), fill=(250, 238, 200, 190))
    # hanging lantern
    _lantern(d, 760, 300, p, r=120)
    d.line([(760, 80), (760, 180)], fill=(20, 14, 12, 235), width=6)
    if open_barrels_only:
        for bx, by, s in ((720, 1110, 1.0), (900, 1175, 1.18), (620, 1210, 0.82)):
            _barrel(d, bx, by, s, p, open_top=True)
        _lantern(d, 300, 860, p, r=78)
        return _finish(img, seed)
    # crates (food)
    _crate(d, 150, 1090, 310, 250, p, rng, label_dots=4)
    _crate(d, 310, 1160, 230, 190, p, rng, label_dots=3)
    _crate(d, 110, 930, 190, 160, p, rng, label_dots=2)
    # barrels
    for bx, by, s in ((790, 1140, 1.0), (930, 1210, 1.15), (690, 1230, 0.82)):
        _barrel(d, bx, by, s, p, open_top=False)
    # empty lifeboat rack outline on right wall
    rack_x, rack_y = 860, 650
    d.line([(rack_x - 70, rack_y - 30), (rack_x - 70, rack_y + 90)], fill=(205, 160, 100, 150), width=8)
    d.line([(rack_x + 150, rack_y - 30), (rack_x + 150, rack_y + 90)], fill=(205, 160, 100, 150), width=8)
    d.arc((rack_x - 60, rack_y - 50, rack_x + 140, rack_y + 80), 0, 180, fill=(205, 160, 100, 80), width=6)
    d.line([(rack_x - 70, rack_y - 30), (rack_x - 115, rack_y + 80)], fill=(205, 160, 100, 110), width=5)
    d.line([(rack_x + 150, rack_y - 30), (rack_x + 194, rack_y + 80)], fill=(205, 160, 100, 110), width=5)
    # dust in lamp light
    for _ in range(40):
        x, y = rng.uniform(540, 980), rng.uniform(280, 800)
        d.ellipse((x, y, x + 4, y + 4), fill=(255, 224, 170, rng.randrange(35, 90)))
    return _finish(img, seed)


def _barrel(d: ImageDraw.ImageDraw, cx: float, base_y: float, s: float, p: dict, open_top: bool = False) -> None:
    wood = _mix(p["wood"], p["glow"], 0.10)
    dark = p["dark"]
    w = 112 * s
    top = base_y - 190 * s
    d.rounded_rectangle((cx - w / 2, top, cx + w / 2, base_y), radius=int(28 * s), fill=(*wood, 255), outline=(*dark, 255), width=max(3, int(6 * s)))
    # staves
    for k in (-0.28, 0.0, 0.28):
        d.line([(cx + k * w, top + 8 * s), (cx + k * w * 1.1, base_y - 8 * s)], fill=(*dark, 110), width=max(2, int(4 * s)))
    for yy in (top + 46 * s, base_y - 48 * s):
        d.arc((cx - w / 2 - 3 * s, yy - 18 * s, cx + w / 2 + 3 * s, yy + 18 * s), 0, 185, fill=(36, 25, 20, 235), width=max(4, int(10 * s)))
    if open_top:
        d.ellipse((cx - w * 0.43, top - 24 * s, cx + w * 0.43, top + 28 * s), fill=(*_mix(wood, p["glow"], 0.25), 255), outline=(*dark, 255), width=max(3, int(6 * s)))
        d.ellipse((cx - w * 0.31, top - 13 * s, cx + w * 0.31, top + 19 * s), fill=(24, 14, 12, 255))
    else:
        d.ellipse((cx - w * 0.41, top - 12 * s, cx + w * 0.41, top + 22 * s), fill=(*_mix(wood, p["glow"], 0.16), 255), outline=(*dark, 255), width=max(3, int(6 * s)))


def _crate(d: ImageDraw.ImageDraw, x: float, y: float, w: float, h: float, p: dict, rng: random.Random, label_dots: int = 0) -> None:
    wood = _mix(p["wood"], p["glow"], 0.16)
    dark = p["dark"]
    d.rectangle((x, y, x + w, y + h), fill=(*wood, 255), outline=(*dark, 255), width=7)
    d.line([(x + 8, y + 8), (x + w - 8, y + h - 8)], fill=(*dark, 210), width=9)
    d.line([(x + w - 8, y + 8), (x + 8, y + h - 8)], fill=(*dark, 210), width=9)
    d.rectangle((x - 6, y - 6, x + w + 6, y + 14), fill=(*_mix(wood, p["glow"], 0.24), 255), outline=(*dark, 255), width=4)
    d.rectangle((x - 6, y + h - 14, x + w + 6, y + h + 6), fill=(*_mix(wood, p["glow"], 0.18), 255), outline=(*dark, 255), width=4)
    for i in range(label_dots):
        cx = x + w * (0.28 + 0.22 * i)
        cy = y + h * 0.30
        d.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), fill=(*dark, 170))


def _bg_temple(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.5, 0.46), sun_strength=0.78, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 540, 880, 102, p, 215)
    _ridges(d, p, 1020, 150, "mid", rng, alpha=150, layer_step=150)
    # steps
    for k in range(7):
        y = 1210 + k * 44
        d.rectangle((0, y, 1080, y + 42), fill=(*_mix(p["mid"], p["dark"], 0.25 + k * 0.06), 255))
        d.line([(0, y), (1080, y)], fill=(*_mix(p["glow"], p["mid"], 0.45), 130), width=5)
    # back wall / cella
    d.rectangle((170, 420, 910, 1160), fill=(*_mix(p["dark"], p["mid"], 0.38), 255))
    d.rectangle((0, 360, 1080, 430), fill=(*_mix(p["mid"], p["glow"], 0.12), 255))
    d.polygon([(0, 360), (540, 250), (1080, 360)], fill=(*_mix(p["mid"], p["dark"], 0.2), 255))
    # doorway
    d.rounded_rectangle((430, 700, 650, 1160), radius=110, fill=(12, 10, 14, 255))
    d.rectangle((430, 940, 650, 1160), fill=(12, 10, 14, 255))
    # pillars
    for x, wdt in ((80, 122), (300, 92), (700, 92), (900, 122)):
        _pillar(d, x, 430, 1200, wdt, p, 255)
    # braziers
    for bx in (250, 830):
        d.line([(bx, 1150), (bx, 1280)], fill=(24, 18, 16, 255), width=10)
        d.polygon([(bx - 58, 1132), (bx + 58, 1132), (bx + 34, 1176), (bx - 34, 1176)], fill=(38, 28, 24, 255))
    # scattered blocks and vines
    for _ in range(12):
        x = rng.choice([rng.uniform(20, 260), rng.uniform(820, 1060)])
        y = rng.uniform(420, 1100)
        d.line([(x, y), (x + rng.uniform(-40, 40), y + rng.uniform(50, 130))], fill=(34, 78, 56, 140), width=7)
    _fog_band(d, p, 1260, rng, count=6, alpha=32)
    return _finish(img, seed)


def _bg_desert(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.72, 0.42), sun_strength=0.8, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 790, 790, 86, p, 225)
    _ridges(d, p, 1080, 250, "sea2", rng, alpha=215, layer_step=180)
    _ridges(d, p, 1170, 210, "sea", rng, alpha=245, layer_step=170)
    # pyramids
    for cx, base, h, w in ((245, 1170, 390, 600), (770, 1140, 270, 440)):
        d.polygon([(cx - w / 2, base), (cx + w * 0.08, base - h), (cx + w / 2, base)], fill=(*_mix(p["mid"], p["glow"], 0.34), 240))
        d.polygon([(cx - w / 2, base), (cx + w * 0.08, base - h), (cx - w * 0.08, base)], fill=(*p["dark"], 150))
        for k in range(1, 6):
            yy = base - h * k / 6
            half = w * 0.58 * (1 - k / 6)
            d.line([(cx + w * 0.08 - half, yy), (cx + w * 0.08 + half * 0.8, yy)], fill=(*p["dark"], 45), width=3)
    # foreground dune
    pts = [(0, 1300)]
    for x in range(0, 1081, 60):
        pts.append((x, 1300 + 70 * math.sin(x / 190 + 1.2) + 24 * math.sin(x / 61)))
    pts.extend([(1080, 1920), (0, 1920)])
    d.polygon(pts, fill=(*_mix(p["sea"], p["dark"], 0.18), 255))
    _palm(d, 930, 1315, 360, p, rng, alpha=245)
    _palm(d, 130, 1350, 280, p, rng, alpha=225)
    _fog_band(d, p, 1190, rng, count=6, alpha=26)
    return _finish(img, seed)


def _bg_forest(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.62, 0.36), sun_strength=0.55, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    for _ in range(16):
        cx, cy = rng.uniform(0, 1080), rng.uniform(80, 1000)
        rx, ry = rng.uniform(80, 210), rng.uniform(150, 330)
        d.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(*_mix(p["dark"], p["mid"], 0.4), 95))
    # god rays
    for k in range(6):
        x = 500 + k * 82
        d.polygon([(x, 0), (x + 40, 0), (x - 190, 1280), (x - 270, 1280)], fill=(*p["glow"], 14))
    _ridges(d, p, 1110, 80, "mid", rng, alpha=180, layer_step=160)
    for _ in range(9):
        _tree(d, rng.uniform(-20, 1100), 1220, rng.uniform(320, 620), p, rng, alpha=130)
    # ruins arch
    d.rectangle((640, 680, 930, 1240), fill=(*_mix(p["mid"], p["dark"], 0.25), 245))
    d.rectangle((760, 880, 930, 1080), fill=(*_mix(p["dark"], p["mid"], 0.45), 255))
    d.arc((640, 580, 930, 820), 180, 360, fill=(*_mix(p["mid"], p["dark"], 0.25), 245), width=54)
    for _ in range(18):
        x, y = rng.uniform(610, 960), rng.uniform(600, 1100)
        d.line([(x, y), (x + rng.uniform(-35, 35), y + rng.uniform(40, 130))], fill=(34, 90, 60, 170), width=7)
    # ground
    pts = [(0, 1210)]
    for x in range(0, 1081, 50):
        pts.append((x, 1210 + 34 * math.sin(x / 130 + 0.7)))
    pts.extend([(1080, 1920), (0, 1920)])
    d.polygon(pts, fill=(*_mix(p["sea"], p["dark"], 0.35), 255))
    # path
    d.polygon([(420, 1920), (650, 1920), (610, 1240), (520, 1240)], fill=(*_mix(p["sea2"], p["glow"], 0.28), 150))
    for _ in range(10):
        _tree(d, rng.choice([rng.uniform(-30, 260), rng.uniform(830, 1110)]), 1350, rng.uniform(420, 720), p, rng, alpha=255)
    _fog_band(d, p, 1170, rng, count=10, alpha=38)
    return _finish(img, seed)


def _bg_ice(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.35, 0.34), sun_strength=0.5, seed=seed, stars=26)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 320, 690, 54, p, 180)
    _ridges(d, p, 1030, 360, "mid", rng, alpha=190, layer_step=210)
    # snow caps
    _ridges(d, p, 1090, 260, "fog", rng, alpha=70, layer_step=170)
    _ridges(d, p, 1220, 150, "fog", rng, alpha=95, layer_step=150)
    # glacier field
    d.polygon([(0, 1230), (1080, 1190), (1080, 1920), (0, 1920)], fill=(*_mix(p["fog"], p["mid"], 0.42), 255))
    for _ in range(14):
        x, y = rng.uniform(0, 1080), rng.uniform(1260, 1800)
        rr = rng.uniform(60, 180)
        d.arc((x - rr, y - rr * 0.3, x + rr, y + rr * 0.3), 190, 340, fill=(*p["fog"], 110), width=5)
    # broken mast
    d.line([(710, 1240), (760, 840), (742, 760)], fill=(36, 30, 34, 255), width=16)
    d.polygon([(760, 840), (950, 900), (890, 980), (780, 980)], fill=(226, 222, 212, 220))
    # ice blocks
    for _ in range(8):
        x, y = rng.uniform(0, 1080), rng.uniform(1280, 1600)
        s = rng.uniform(20, 60)
        d.polygon([(x, y), (x + s, y - s * 0.9), (x + s * 1.8, y), (x + s * 0.8, y + s * 0.3)], fill=(*_mix(p["fog"], p["glow"], 0.3), 170))
    return _finish(img, seed)


def _bg_study(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.72, 0.42), sun_strength=0.45, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    # back wall
    d.rectangle((0, 0, 1080, 1920), fill=(*_mix(p["dark"], p["wood"], 0.35), 255))
    # window with night sky
    d.rounded_rectangle((610, 250, 960, 760), radius=24, fill=(10, 20, 48, 255), outline=(40, 26, 20, 255), width=20)
    _stars_random(d, rng, 26, 720)
    d.ellipse((840, 320, 912, 392), fill=(244, 236, 200, 230))
    d.ellipse((862, 312, 934, 384), fill=(10, 20, 48, 255))
    d.line([(785, 260), (785, 750)], fill=(40, 26, 20, 255), width=12)
    d.line([(620, 505), (950, 505)], fill=(40, 26, 20, 255), width=12)
    # bookcase left
    d.rectangle((70, 180, 500, 1180), fill=(*p["dark"], 255), outline=(26, 18, 14, 255), width=14)
    for shelf in range(5):
        y0 = 200 + shelf * 196
        d.rectangle((78, y0, 492, y0 + 168), fill=(18, 12, 10, 220))
        x = 92
        while x < 470:
            bw = rng.randrange(22, 50)
            bh = rng.randrange(96, 160)
            col = rng.choice([(128, 46, 42), (46, 78, 96), (150, 110, 54), (60, 92, 66), (96, 62, 104), (180, 150, 110)])
            d.rectangle((x, y0 + 168 - bh, x + bw, y0 + 164), fill=(*col, 235))
            d.line([(x + 4, y0 + 168 - bh + 14), (x + bw - 4, y0 + 168 - bh + 14)], fill=(*p["glow"], 110), width=3)
            x += bw + rng.randrange(3, 9)
        d.rectangle((66, y0 + 168, 502, y0 + 190), fill=(*_mix(p["wood"], p["dark"], 0.25), 255))
    # desk
    d.rectangle((0, 1190, 1080, 1250), fill=(*_mix(p["wood"], p["glow"], 0.16), 255))
    d.rectangle((0, 1250, 1080, 1920), fill=(*_mix(p["wood"], p["dark"], 0.45), 255))
    d.rectangle((80, 1250, 112, 1810), fill=(*p["dark"], 255))
    d.rectangle((950, 1250, 982, 1810), fill=(*p["dark"], 255))
    # open book and scroll
    d.polygon([(330, 1190), (500, 1152), (540, 1214), (360, 1232)], fill=(238, 226, 200, 245))
    d.polygon([(500, 1152), (700, 1184), (670, 1232), (540, 1214)], fill=(224, 210, 184, 245))
    for k in range(4):
        d.line([(378 + k * 8, 1194 - k * 3), (508 + k * 6, 1172 - k * 3)], fill=(92, 74, 62, 170), width=3)
    d.rounded_rectangle((760, 1130, 900, 1188), radius=28, fill=(196, 164, 110, 245), outline=(74, 52, 32, 255), width=5)
    # candle
    d.rectangle((232, 1090, 260, 1190), fill=(236, 224, 196, 255))
    _lantern(d, 246, 1046, p, r=62)
    # globe
    d.ellipse((840, 930, 960, 1050), fill=(74, 108, 124, 255), outline=(30, 22, 18, 255), width=8)
    d.arc((850, 940, 950, 1040), 20, 150, fill=(160, 190, 150, 190), width=10)
    d.line([(900, 1050), (900, 1120)], fill=(30, 22, 18, 255), width=10)
    return _finish(img, seed, grain=3.6)


def _bg_street(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.5, 0.38), sun_strength=0.42, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    _stars_random(d, rng, 22, 600)
    # rows of old town houses
    for side in (-1, 1):
        x = -20 if side == -1 else 1080
        for k in range(4):
            bw = rng.randrange(150, 240)
            bh = rng.randrange(520, 900)
            x0 = x if side == -1 else x - bw
            y0 = 1210 - bh
            col = _mix(p["dark"], p["mid"], rng.uniform(0.15, 0.5))
            d.rectangle((x0, y0, x0 + bw, 1220), fill=(*col, 255))
            d.polygon([(x0 - 10, y0), (x0 + bw / 2, y0 - rng.randrange(90, 180)), (x0 + bw + 10, y0)], fill=(*_mix(p["dark"], p["mid"], 0.1), 255))
            for wy in range(y0 + 60, 1170, 130):
                for wx in range(x0 + 28, x0 + bw - 44, 70):
                    lit = rng.random() < 0.38
                    d.rounded_rectangle((wx, wy, wx + 38, wy + 68), radius=6, fill=(*((_mix(p["glow"], p["mid"], 0.15)) if lit else p["dark"]), 220))
                    if lit:
                        d.line([(wx + 19, wy), (wx + 19, wy + 68)], fill=(*p["dark"], 160), width=3)
                        d.line([(wx, wy + 34), (wx + 38, wy + 34)], fill=(*p["dark"], 160), width=3)
            x = (x0) if side == -1 else x0
    # cobblestone street
    d.polygon([(0, 1210), (1080, 1210), (1080, 1920), (0, 1920)], fill=(*_mix(p["dark"], p["fog"], 0.22), 255))
    for row in range(12):
        y = 1230 + row * 58
        for col in range(-1, 12):
            x = col * 110 + (55 if row % 2 else 0) - (row * 8)
            d.rounded_rectangle((x, y, x + 92, y + 42), radius=14, fill=(*_mix(p["mid"], p["dark"], 0.35 + 0.02 * row), 150), outline=(*p["dark"], 90), width=3)
    # street lamps
    for lx, ly in ((210, 720), (850, 690)):
        d.line([(lx, ly - 150), (lx, 1290)], fill=(20, 18, 22, 255), width=13)
        d.line([(lx, ly - 130), (lx + (70 if lx < 540 else -70), ly - 160)], fill=(20, 18, 22, 255), width=10)
        _lantern(d, lx + (70 if lx < 540 else -70), ly - 120, p, r=116)
    # carriage silhouette
    d.rounded_rectangle((390, 1020, 640, 1170), radius=34, fill=(26, 22, 28, 250))
    d.rectangle((430, 960, 600, 1040), fill=(26, 22, 28, 250))
    for wx in (430, 600):
        d.ellipse((wx - 48, 1150, wx + 48, 1246), outline=(16, 14, 18, 255), width=11)
    _fog_band(d, p, 1210, rng, count=9, alpha=40)
    return _finish(img, seed)


def _bg_palace(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.5, 0.42), sun_strength=0.5, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    wall = _mix(p["mid"], p["dark"], 0.35)
    d.rectangle((0, 0, 1080, 1920), fill=(*wall, 255))
    # arches
    for ax in (170, 470, 770):
        d.rounded_rectangle((ax, 380, ax + 300, 1160), radius=150, fill=(*p["dark"], 235), outline=(*p["accent"], 160), width=16)
        d.rectangle((ax, 530, ax + 300, 1160), fill=(*p["dark"], 235))
        d.ellipse((ax + 80, 520, ax + 220, 660), fill=(*_mix(p["sky_top"], p["glow"], 0.35), 210))
    # columns
    for x in (60, 340, 640, 920):
        _pillar(d, x, 300, 1190, 92, p, 255)
    # banner cloths
    for bx, col in ((110, (140, 46, 50)), (862, (50, 74, 132))):
        d.polygon([(bx, 330), (bx + 100, 330), (bx + 100, 760), (bx + 50, 700), (bx, 760)], fill=(*col, 235))
        d.ellipse((bx + 34, 410, bx + 66, 442), fill=(*p["accent"], 220))
    # dais
    for k in range(4):
        d.rectangle((0, 1150 + k * 28, 1080, 1920), fill=(*_mix(p["mid"], p["glow"], 0.12 + k * 0.03), 255))
        d.line([(0, 1150 + k * 28), (1080, 1150 + k * 28)], fill=(*p["accent"], 140), width=5)
    # throne
    d.polygon([(410, 1190), (410, 760), (540, 650), (670, 760), (670, 1190)], fill=(*_mix(p["accent"], p["dark"], 0.5), 255), outline=(*p["accent"], 255), width=12)
    d.rectangle((450, 930, 630, 1190), fill=(*_mix((120, 30, 44), p["dark"], 0.28), 255))
    # floor tiles
    for row in range(9):
        y = 1280 + row * 72
        for col in range(-1, 12):
            x = col * 124 + (62 if row % 2 else 0) - (row * 10)
            colr = (206, 196, 176) if (row + col) % 2 == 0 else (46, 40, 48)
            d.polygon([(x, y), (x + 116, y), (x + 100, y + 66), (x - 16, y + 66)], fill=(*_mix(colr, p["dark"], 0.35), 120))
    return _finish(img, seed)


def _bg_cave(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.5, 0.42), sun_strength=0.35, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    # cave opening with daylight
    d.ellipse((260, 430, 820, 1120), fill=(*_mix(p["sky_bottom"], p["glow"], 0.34), 255))
    _ridges(d, p, 1000, 110, "mid", rng, alpha=190, layer_step=120)
    # rock arches (foreground polygons)
    left = [(0, 0), (450, 0), (360, 190), (300, 420), (270, 700), (210, 980), (260, 1250), (150, 1560), (0, 1920)]
    right = [(1080, 0), (640, 0), (730, 180), (790, 420), (815, 720), (860, 1020), (800, 1300), (920, 1600), (1080, 1920)]
    d.polygon(left, fill=(*p["dark"], 255))
    d.polygon(right, fill=(*p["dark"], 255))
    for side in (left, right):
        for i in range(len(side) - 2):
            x = side[i][0]
            yy = side[i][1]
            d.ellipse((x - 90, yy - 70, x + 90, yy + 70), fill=(*_mix(p["dark"], p["mid"], rng.uniform(0.1, 0.35)), 220))
    # stalactites
    for _ in range(16):
        x = rng.uniform(40, 1040)
        length = rng.uniform(60, 230)
        d.polygon([(x - 34, 0), (x + 34, 0), (x + rng.uniform(-10, 10), length)], fill=(*p["dark"], 255))
    # floor
    d.polygon([(0, 1320), (1080, 1320), (1080, 1920), (0, 1920)], fill=(*_mix(p["dark"], p["mid"], 0.28), 255))
    for _ in range(24):
        x, y = rng.uniform(0, 1080), rng.uniform(1360, 1860)
        s = rng.uniform(6, 22)
        d.ellipse((x, y, x + s * 2.2, y + s), fill=(*p["mid"], 160))
    # crystals
    for cx, cy, col in ((160, 1180, (90, 200, 210)), (900, 1240, (190, 120, 230)), (780, 1440, (90, 200, 210))):
        for dx, hh in ((-28, 70), (0, 112), (30, 82)):
            d.polygon([(cx + dx - 18, cy), (cx + dx, cy - hh), (cx + dx + 18, cy)], fill=(*col, 170))
    _lantern(d, 540, 760, p, r=84)
    return _finish(img, seed)


def _bg_mountain(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.28, 0.36), sun_strength=0.58, seed=seed, stars=64)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 300, 720, 64, p, 210)
    _ridges(d, p, 980, 360, "mid", rng, alpha=150, layer_step=210)
    _ridges(d, p, 1140, 300, "dark", rng, alpha=235, layer_step=170)
    # ledge
    d.polygon([(0, 1260), (350, 1230), (820, 1245), (1080, 1280), (1080, 1920), (0, 1920)], fill=(*_mix(p["dark"], p["mid"], 0.22), 255))
    for _ in range(12):
        x, y = rng.uniform(0, 1080), rng.uniform(1310, 1800)
        w = rng.uniform(40, 160)
        d.ellipse((x - w, y - 16, x + w, y + 16), fill=(*p["dark"], 120))
    # little cairn / flag
    d.line([(900, 1260), (900, 920)], fill=(232, 220, 196, 230), width=9)
    d.polygon([(905, 930), (1030, 980), (905, 1036)], fill=(*p["accent"], 240))
    for _ in range(8):
        cx, cy = rng.uniform(0, 1000), rng.uniform(1270, 1500)
        d.ellipse((cx, cy, cx + 90, cy + 26), fill=(*p["fog"], 40))
    return _finish(img, seed)


def _bg_observatory(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.66, 0.32), sun_strength=0.32, seed=seed, stars=100)
    d = ImageDraw.Draw(img, "RGBA")
    # milky way band
    for k in range(20):
        x = 200 + k * 34
        y = 500 + k * 20
        d.ellipse((x - 130, y - 60, x + 130, y + 60), fill=(*p["glow"], 8))
    # dome floor / room
    d.rectangle((0, 1230, 1080, 1920), fill=(*_mix(p["dark"], p["wood"], 0.28), 255))
    d.rectangle((0, 1200, 1080, 1244), fill=(*_mix(p["wood"], p["mid"], 0.32), 255))
    # dome silhouette arc
    d.pieslice((130, 260, 950, 1240), 180, 360, fill=(*p["dark"], 210))
    d.arc((160, 290, 920, 1400), 200, 340, fill=(*p["mid"], 160), width=14)
    d.rectangle((492, 360, 588, 1110), fill=(*p["mid"], 80))
    # telescope
    hx, hy = 540, 1080
    d.polygon([(hx - 36, hy), (hx + 36, hy), (hx + 110, hy - 430), (hx + 160, hy - 420), (hx + 80, hy - 10)], fill=(*_mix(p["accent"], p["dark"], 0.45), 255), outline=(*p["dark"], 255), width=8)
    d.ellipse((hx + 92, hy - 466, hx + 190, hy - 380), fill=(*p["fog"], 235), outline=(*p["dark"], 255), width=8)
    for dx in (-120, 0, 120):
        d.line([(hx, hy - 90), (hx + dx, hy + 110)], fill=(28, 22, 22, 255), width=12)
    # desk and star charts
    d.rectangle((740, 1120, 1080, 1170), fill=(*_mix(p["wood"], p["glow"], 0.16), 255))
    d.rectangle((780, 1170, 804, 1660), fill=(*p["dark"], 255))
    d.rectangle((1010, 1170, 1034, 1660), fill=(*p["dark"], 255))
    d.polygon([(800, 1120), (970, 1100), (1020, 1230), (840, 1260)], fill=(210, 202, 180, 235))
    for _ in range(10):
        cx, cy = rng.uniform(830, 990), rng.uniform(1120, 1230)
        d.ellipse((cx, cy, cx + 6, cy + 6), fill=(40, 44, 80, 180))
    # candle lamp
    _lantern(d, 900, 1180, p, r=64)
    return _finish(img, seed)


def _bg_rail(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.30, 0.40), sun_strength=0.55, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 260, 770, 58, p, 200)
    _ridges(d, p, 1080, 140, "mid", rng, alpha=150, layer_step=160)
    # station canopy
    d.rectangle((0, 260, 1080, 320), fill=(*p["dark"], 245))
    for x in range(30, 1081, 150):
        d.line([(x, 320), (x + 40, 760)], fill=(*_mix(p["dark"], p["mid"], 0.3), 255), width=12)
    d.polygon([(0, 320), (1080, 320), (1080, 280), (0, 280)], fill=(*p["dark"], 255))
    # train silhouette
    d.rounded_rectangle((80, 700, 980, 1180), radius=36, fill=(*_mix(p["dark"], p["mid"], 0.24), 255))
    d.rounded_rectangle((620, 590, 930, 780), radius=28, fill=(*_mix(p["dark"], p["mid"], 0.2), 255))
    d.rectangle((160, 760, 560, 940), fill=(*_mix(p["accent"], p["fog"], 0.35), 190))
    d.rectangle((160, 760, 560, 940), outline=(*p["dark"], 240), width=14)
    for wx in (260, 820):
        d.ellipse((wx - 110, 1080, wx + 110, 1300), fill=(*p["dark"], 255))
        d.ellipse((wx - 60, 1130, wx + 60, 1250), fill=(*p["mid"], 170))
    d.rectangle((80, 1040, 980, 1070), fill=(*p["accent"], 150))
    # platform
    d.rectangle((0, 1210, 1080, 1920), fill=(*_mix(p["dark"], p["fog"], 0.2), 255))
    d.rectangle((0, 1210, 1080, 1232), fill=(*_mix(p["accent"], p["fog"], 0.4), 230))
    for x in range(20, 1081, 86):
        d.line([(x, 1232), (x - 70, 1920)], fill=(*p["dark"], 80), width=5)
    # lamps
    _lantern(d, 870, 480, p, r=108)
    d.line([(870, 300), (870, 400)], fill=(*p["dark"], 255), width=10)
    _fog_band(d, p, 1240, rng, count=8, alpha=36)
    return _finish(img, seed)


def paint_background(scene_type: str, palette: str, seed: int, size: tuple[int, int] = (1080, 1920)) -> Image.Image:
    """Original procedural background for the given scene type."""
    p = _palette(palette)
    if scene_type == "ship_deck":
        img = _bg_ship_deck(p, seed)
    elif scene_type == "ship_found":
        img = _bg_ship_found(p, seed)
    elif scene_type == "missing_crew":
        img = _bg_missing_crew(p, seed)
    elif scene_type == "cargo_hold":
        img = _bg_hold(p, seed, open_barrels_only=False)
    elif scene_type == "captain_barrels":
        img = _bg_hold(p, seed, open_barrels_only=True)
    elif scene_type == "rowboat_fog":
        img = _bg_rowboat_fog(p, seed)
    elif scene_type == "temple":
        img = _bg_temple(p, seed)
    elif scene_type == "desert":
        img = _bg_desert(p, seed)
    elif scene_type == "forest":
        img = _bg_forest(p, seed)
    elif scene_type == "ice":
        img = _bg_ice(p, seed)
    elif scene_type == "study":
        img = _bg_study(p, seed)
    elif scene_type == "street":
        img = _bg_street(p, seed)
    elif scene_type == "palace":
        img = _bg_palace(p, seed)
    elif scene_type == "cave":
        img = _bg_cave(p, seed)
    elif scene_type == "mountain":
        img = _bg_mountain(p, seed)
    elif scene_type == "observatory":
        img = _bg_observatory(p, seed)
    elif scene_type == "rail":
        img = _bg_rail(p, seed)
    else:
        raise BackgroundError(f"Unknown scene type: {scene_type}")
    if img.size != size:
        img = img.resize(size, Image.Resampling.LANCZOS)
    return img


def _bg_rowboat_fog(p: dict, seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = _sky((1080, 1920), p, sun=(0.72, 0.46), sun_strength=0.5, seed=seed)
    d = ImageDraw.Draw(img, "RGBA")
    _sun(d, 770, 880, 68, p, 150)
    # faint far ship silhouette
    _ship(d, 210, 1040, 0.68, p, color_key="mid", alpha=150, torn=False)
    # sea
    d.rectangle((0, 1130, 1080, 1920), fill=(*_mix(p["sea"], p["fog"], 0.22), 255))
    _waves(d, p, 1150, rng, rows=8, alpha=46)
    # fog bands at the horizon
    for k in range(7):
        _fog_band(d, p, 1040 + k * 38, rng, count=9, alpha=48)
    # pale reflections
    for _ in range(28):
        x = rng.uniform(0, 1080)
        y = rng.uniform(1180, 1840)
        d.line([(x, y), (x + rng.uniform(30, 130), y)], fill=(245, 240, 225, rng.randrange(25, 70)), width=rng.choice([3, 4, 6]))
    return _finish(img, seed, grain=2.8, vignette=0.2)


# ---------------------------------------------------------------------------
# Optional FLUX on Cloudflare Workers AI
# ---------------------------------------------------------------------------

def estimate_cloudflare_neurons(cfg: Settings) -> int:
    return int(cfg.get("cloudflare.neurons_per_image_estimate", 64))


def cloudflare_budget_left(cfg: Settings, usage: dict[str, Any], today: str | None = None) -> int:
    today = today or utc_date()
    limit = int(cfg.get("cloudflare.daily_neuron_limit", 10000))
    reserve = int(cfg.get("cloudflare.reserve_neurons", 500))
    used = int((usage.get("cloudflare", {}) or {}).get(today, 0))
    return max(0, limit - reserve - used)


def generate_flux_background(prompt: str, cfg: Settings, *, timeout: int = 90) -> Image.Image:
    """Call Cloudflare Workers AI FLUX.1 schnell and crop its square image to vertical."""
    env = cfg.env
    account = env.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = env.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not account or not token:
        raise BackgroundError("Cloudflare credentials are not set.")
    model = str(cfg.get("cloudflare.model", "@cf/black-forest-labs/flux-1-schnell"))
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
    safe_prompt = (
        prompt.strip()
        + ". Painted cinematic background only. No text, no letters, no logos, no captions, no watermark. "
          "Leave the lower third calm and dark for captions. Vertical composition, rich colour, depth, atmospheric light."
    )
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"prompt": safe_prompt[:2000], "steps": 4},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise BackgroundError(f"Cloudflare request failed: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        # Do not put authorization or response bodies with secrets into logs.
        raise BackgroundError(f"Cloudflare returned HTTP {resp.status_code}.")
    try:
        payload = resp.json()
        if not payload.get("success", True):
            raise BackgroundError("Cloudflare reported success=false.")
        result = payload.get("result") or {}
        raw = base64.b64decode(result["image"])
        img = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception as exc:  # noqa: BLE001
        raise BackgroundError(f"Could not read Cloudflare image response: {type(exc).__name__}") from exc
    # crop square to 9:16, then resize
    w, h = img.size
    target_ratio = 9 / 16
    new_w = int(h * target_ratio)
    if new_w <= w:
        left = (w - new_w) // 2
        img = img.crop((left, 0, left + new_w, h))
    else:
        new_h = int(w / target_ratio)
        top = max(0, (h - new_h) // 4)
        img = img.crop((0, top, w, top + new_h))
    return img.resize((1080, 1920), Image.Resampling.LANCZOS)


def background_for_beat(
    beat: dict[str, Any],
    cfg: Settings,
    *,
    slug: str = "video",
    use_ai: bool = False,
    state: Any | None = None,
    cache_dir: Path | None = None,
    log=print,
) -> tuple[Image.Image, dict[str, Any]]:
    """Return (image, info). Uses FLUX only when allowed and within budget."""
    scene_type = beat.get("scene_type", "ship_deck")
    palette = beat.get("palette", "storm_grey")
    index = int(beat.get("index", 0))
    seed = int(hashlib.sha256(f"{scene_type}:{palette}:{index}".encode()).hexdigest()[:8], 16)
    cache = (cache_dir or cfg.path("render.background_cache", ".cache/backgrounds")) / f"{scene_type}_{palette}_{seed % 100000}.jpg"
    cache.parent.mkdir(parents=True, exist_ok=True)
    info: dict[str, Any] = {"scene_type": scene_type, "palette": palette, "seed": seed, "source": "procedural", "cache": str(cache)}
    if use_ai and cfg.get("cloudflare.enabled", True) and not cache.exists():
        prompt = beat.get("prompt") or f"{scene_type.replace('_', ' ')} in {palette.replace('_', ' ')} light"
        if state is not None:
            budget_ok = cloudflare_budget_left(cfg, state.data) >= estimate_cloudflare_neurons(cfg)
        else:
            budget_ok = True
        if not budget_ok:
            info["fallback_reason"] = "cloudflare_daily_guard"
            log("Cloudflare daily neuron guard reached; using painted fallback.")
        else:
            try:
                img = generate_flux_background(prompt, cfg)
                img.save(cache, "JPEG", quality=93)
                info["source"] = "cloudflare_flux"
                if state is not None:
                    state.add_usage("cloudflare", estimate_cloudflare_neurons(cfg))
                log(f"FLUX background {index + 1} ready ({scene_type}).")
            except BackgroundError as exc:
                info["fallback_reason"] = str(exc)
                log(f"FLUX background failed ({exc}); using painted fallback.")
    if Path(info["cache"]).exists():
        img = Image.open(info["cache"]).convert("RGB")
        if info["source"] == "procedural":
            info["cache_hit"] = True
        return img, info
    img = paint_background(scene_type, palette, seed)
    img.save(cache, "JPEG", quality=93)
    return img, info
