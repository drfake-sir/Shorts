"""Original code-drawn stickman rig and scene overlays.

A character is built from reusable parts: round white head, face, costume,
arms, hands, thin legs and optional props. All art here is original.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace
from typing import Iterable

from PIL import ImageDraw

from .backgrounds import PALETTES
from .models import Beat, Character

INK = (24, 22, 28, 255)
WHITE = (248, 244, 234, 255)

COSTUMES: dict[str, dict] = {
    "captain": {"coat": (28, 46, 82), "trim": (224, 178, 86), "legs": (24, 32, 50), "skirt": False, "hat": "captain", "beard": True},
    "sailor": {"coat": (36, 66, 112), "trim": (232, 232, 224), "legs": (30, 36, 54), "skirt": False, "hat": "sailor", "beard": False},
    "crew": {"coat": (74, 86, 78), "trim": (200, 178, 130), "legs": (40, 38, 40), "skirt": False, "hat": "knit", "beard": False},
    "victorian_dress": {"coat": (112, 52, 86), "trim": (232, 214, 196), "legs": (54, 40, 48), "skirt": True, "hat": "bonnet", "beard": False},
    "child": {"coat": (206, 156, 92), "trim": (250, 236, 208), "legs": (108, 82, 70), "skirt": True, "hat": "pigtails", "beard": False},
    "explorer": {"coat": (154, 132, 86), "trim": (86, 64, 44), "legs": (84, 66, 48), "skirt": False, "hat": "pith", "beard": False},
    "ancient_robe": {"coat": (218, 204, 174), "trim": (152, 72, 52), "legs": (92, 70, 54), "skirt": True, "hat": "hair", "beard": False},
    "scholar": {"coat": (94, 62, 42), "trim": (214, 184, 128), "legs": (60, 46, 38), "skirt": False, "hat": "scholar", "beard": False},
    "street_coat": {"coat": (78, 88, 102), "trim": (150, 140, 126), "legs": (42, 42, 50), "skirt": False, "hat": "flatcap", "beard": False},
    "royal": {"coat": (104, 44, 112), "trim": (236, 196, 94), "legs": (64, 44, 62), "skirt": True, "hat": "crown", "beard": False},
    "worker": {"coat": (64, 98, 134), "trim": (224, 196, 128), "legs": (50, 54, 64), "skirt": False, "hat": "flatcap", "beard": False},
    "monk": {"coat": (112, 78, 48), "trim": (222, 204, 168), "legs": (78, 58, 44), "skirt": True, "hat": "hood", "beard": False},
    "everyday": {"coat": (74, 102, 88), "trim": (220, 206, 174), "legs": (44, 46, 56), "skirt": False, "hat": "hair", "beard": False},
}

COSTUME_NAMES = list(COSTUMES)
EXPRESSIONS = ["neutral", "worried", "surprised", "scared", "happy", "thinking", "sad"]
POSES = ["down", "point", "wave", "fear", "row", "cross", "hold_lantern", "shrug", "scratch_head", "walk", "think"]


@dataclass
class Camera:
    x0: float
    y0: float
    zoom: float
    width: int
    height: int

    def point(self, wx: float, wy: float) -> tuple[float, float]:
        return ((wx - self.x0) * self.zoom, (wy - self.y0) * self.zoom)

    def box(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x0 + self.width / self.zoom, self.y0 + self.height / self.zoom)


def _smooth(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return p * p * (3 - 2 * p)


def camera_for(camera: str, progress: float, width: int, height: int, *, focus_x: float = 0.5, focus_y: float = 0.52) -> Camera:
    p = _smooth(max(0.0, min(1.0, progress)))
    cx, cy, z = 0.5, 0.5, 1.0
    if camera == "crash_zoom":
        pe = 1 - (1 - max(0.0, min(1.0, progress))) ** 2.4
        z = 1.04 + 0.56 * pe
        cx, cy = 0.50 + 0.06 * pe, 0.48 + 0.04 * pe
    elif camera in {"push_in", "zoom_in"}:
        z = 1.03 + 0.20 * p
        cx, cy = 0.5 + (focus_x - 0.5) * 0.65 * p, 0.5 + (focus_y - 0.5) * 0.55 * p
    elif camera in {"pull_out", "zoom_out"}:
        z = 1.23 - 0.20 * p
        cx, cy = 0.5 + (focus_x - 0.5) * 0.5 * (1 - p), 0.5 + (focus_y - 0.5) * 0.45 * (1 - p)
    elif camera == "pan_left":
        z = 1.16 + 0.05 * math.sin(p * math.pi)
        cx = 0.66 - 0.32 * p
        cy = 0.50 - 0.03 * p
    elif camera == "pan_right":
        z = 1.16 + 0.05 * math.sin(p * math.pi)
        cx = 0.34 + 0.32 * p
        cy = 0.50 - 0.03 * p
    elif camera == "sweep_right":
        z = 1.14
        cx = 0.37 + 0.28 * p
        cy = 0.52 - 0.03 * p
    elif camera == "sweep_left":
        z = 1.14
        cx = 0.65 - 0.28 * p
        cy = 0.52 - 0.03 * p
    elif camera == "tilt_up":
        z = 1.07
        cx = 0.5
        cy = 0.63 - 0.15 * p
    elif camera == "tilt_down":
        z = 1.07
        cx = 0.5
        cy = 0.45 + 0.15 * p
    elif camera == "handheld":
        z = 1.10
        cx = 0.5 + 0.018 * math.sin(progress * 14.0)
        cy = 0.52 + 0.012 * math.sin(progress * 11.0 + 1.0)
    else:
        z = 1.04 + 0.10 * p
        cx, cy = 0.5, 0.5
    z = max(1.0, z)
    cw, ch = width / z, height / z
    x0 = max(0.0, min(width - cw, cx * width - cw / 2))
    y0 = max(0.0, min(height - ch, cy * height - ch / 2))
    return Camera(x0=x0, y0=y0, zoom=z, width=width, height=height)


# ---------------------------------------------------------------------------
# Stickman parts
# ---------------------------------------------------------------------------

def _arm(draw: ImageDraw.ImageDraw, shoulder: tuple[float, float], hand: tuple[float, float], color: tuple[int, int, int, int], width: int, bend: float, sleeve: float = 0.55) -> None:
    sx, sy = shoulder
    hx, hy = hand
    mx, my = (sx + hx) / 2, (sy + hy) / 2
    dx, dy = hx - sx, hy - sy
    norm = math.hypot(dx, dy) or 1.0
    # elbow bends to one side of the shoulder-to-hand line
    ex, ey = mx + (-dy / norm) * bend, my + (dx / norm) * bend
    # sleeve on upper arm, then a thinner forearm
    draw.line([(sx, sy), (ex, ey)], fill=color, width=max(3, int(width * 1.20)))
    draw.line([(ex, ey), (hx, hy)], fill=color, width=max(3, int(width * 0.86)))
    r = max(2, int(width * 0.72))
    draw.ellipse((ex - r, ey - r, ex + r, ey + r), fill=color)
    draw.ellipse((hx - r, hy - r, hx + r, hy + r), fill=(252, 240, 224, 255), outline=INK, width=max(2, int(width * 0.45)))


def _hat(draw: ImageDraw.ImageDraw, kind: str, x: float, head_cy: float, h: float, r: float, facing: int, cs: dict, lw: int) -> None:
    top = head_cy - r
    dirn = facing
    if kind == "captain":
        navy = cs["coat"]
        draw.polygon([(x - r * 1.08, top + h * 0.028), (x - r * 0.92, top - h * 0.060), (x + r * 0.86, top - h * 0.060), (x + r * 1.02, top + h * 0.028)], fill=(*navy, 255), outline=INK, width=lw)
        draw.rectangle((x - r * 1.12, top + h * 0.020, x + r * 1.12, top + h * 0.062), fill=(*navy, 255), outline=INK, width=lw)
        draw.ellipse((x + dirn * r * 0.62 - r * 0.44, top + h * 0.040, x + dirn * r * 0.62 + r * 0.52, top + h * 0.088), fill=(*navy, 255), outline=INK, width=lw)
        draw.ellipse((x + dirn * r * 0.30 - r * 0.12, top - h * 0.030, x + dirn * r * 0.30 + r * 0.12, top - h * 0.006), fill=cs["trim"] + (255,))
    elif kind == "sailor":
        white = (238, 236, 226, 255)
        draw.pieslice((x - r * 1.02, top - h * 0.085, x + r * 1.02, top + h * 0.072), 180, 360, fill=white, outline=INK, width=lw)
        draw.rectangle((x - r * 1.02, top + h * 0.014, x + r * 1.02, top + h * 0.052), fill=white, outline=INK, width=lw)
        draw.ellipse((x + dirn * r * 0.42 - r * 0.10, top - h * 0.045, x + dirn * r * 0.42 + r * 0.10, top - h * 0.015), fill=(*cs["coat"], 255))
    elif kind == "knit":
        draw.pieslice((x - r * 1.04, top - h * 0.080, x + r * 1.04, top + h * 0.060), 180, 360, fill=(112, 84, 62, 255), outline=INK, width=lw)
        draw.rectangle((x - r * 1.04, top + h * 0.022, x + r * 1.04, top + h * 0.065), fill=(92, 68, 52, 255), outline=INK, width=lw)
    elif kind == "bonnet":
        draw.ellipse((x - r * 1.30, top - h * 0.035, x + r * 0.55, top + h * 0.110), fill=(*cs["coat"], 255), outline=INK, width=lw)
        draw.ellipse((x - r * 1.02, top - h * 0.050, x + r * 0.72, top + h * 0.065), fill=(238, 224, 204, 255), outline=INK, width=lw)
    elif kind == "pigtails":
        draw.arc((x - r * 1.06, top - h * 0.03, x + r * 1.06, top + h * 0.13), 190, 350, fill=(118, 76, 48, 255), width=max(4, int(h * 0.026)))
        for side in (-1, 1):
            cx = x + side * r * 1.14
            cy = head_cy + h * 0.025
            draw.ellipse((cx - r * 0.24, cy - h * 0.050, cx + r * 0.24, cy + h * 0.050), fill=(118, 76, 48, 255), outline=INK, width=max(2, lw - 1))
        bow_x = x + dirn * r * 0.72
        draw.polygon([(bow_x, top + h * 0.020), (bow_x + r * 0.32, top - h * 0.006), (bow_x + r * 0.32, top + h * 0.046)], fill=cs["trim"] + (255,), outline=INK)
        draw.polygon([(bow_x, top + h * 0.020), (bow_x - r * 0.32, top - h * 0.006), (bow_x - r * 0.32, top + h * 0.046)], fill=cs["trim"] + (255,), outline=INK)
    elif kind == "pith":
        khaki = cs["coat"]
        draw.pieslice((x - r * 0.92, top - h * 0.095, x + r * 0.92, top + h * 0.092), 180, 360, fill=(*khaki, 255), outline=INK, width=lw)
        draw.rectangle((x - r * 1.30, top + h * 0.038, x + r * 1.30, top + h * 0.072), fill=(*khaki, 255), outline=INK, width=lw)
        draw.line([(x - r * 0.8, top + h * 0.022), (x + r * 0.8, top + h * 0.022)], fill=(*cs["trim"], 255), width=max(2, lw - 1))
    elif kind == "flatcap":
        draw.pieslice((x - r * 1.05, top - h * 0.066, x + r * 1.05, top + h * 0.055), 190, 352, fill=(*cs["coat"], 255), outline=INK, width=lw)
        draw.rectangle((x - r * 1.06, top + h * 0.018, x + r * 1.08, top + h * 0.052), fill=(*cs["coat"], 255), outline=INK, width=lw)
        draw.ellipse((x + dirn * r * 0.60 - r * 0.46, top + h * 0.040, x + dirn * r * 0.60 + r * 0.50, top + h * 0.080), fill=(*cs["coat"], 255), outline=INK, width=lw)
    elif kind == "crown":
        gold = cs["trim"]
        pts = [(x - r * 0.86, top + h * 0.018), (x - r * 0.90, top - h * 0.082), (x - r * 0.45, top - h * 0.035), (x - r * 0.12, top - h * 0.100), (x + r * 0.20, top - h * 0.035), (x + r * 0.62, top - h * 0.082), (x + r * 0.86, top + h * 0.018)]
        draw.polygon(pts, fill=(*gold, 255), outline=INK, width=lw)
        draw.rectangle((x - r * 0.88, top - h * 0.004, x + r * 0.88, top + h * 0.030), fill=(*gold, 255), outline=INK, width=lw)
        for dx in (-0.45, 0.0, 0.45):
            draw.ellipse((x + dx * r - r * 0.08, top + h * 0.008, x + dx * r + r * 0.08, top + h * 0.024), fill=(180, 40, 48, 255))
    elif kind == "hood":
        draw.pieslice((x - r * 1.35, top - h * 0.08, x + r * 1.35, top + h * 0.25), 180, 360, fill=(*cs["coat"], 255), outline=INK, width=lw)
    elif kind == "scholar":
        grey = (180, 176, 168, 255)
        for side in (-1, 1):
            draw.ellipse((x + side * r * 0.92 - r * 0.30, head_cy - r * 0.15, x + side * r * 0.92 + r * 0.30, head_cy + r * 0.32), fill=grey, outline=INK, width=max(2, lw - 1))
        draw.arc((x - r * 0.98, top - h * 0.02, x + r * 0.98, top + h * 0.08), 195, 345, fill=INK, width=max(4, int(h * 0.028)))
    else:  # hair
        draw.arc((x - r * 1.0, top - h * 0.025, x + r * 1.0, top + h * 0.11), 188, 352, fill=(92, 66, 48, 255), width=max(4, int(h * 0.030)))
        draw.arc((x - r * 1.02, top + h * 0.004, x + r * 1.02, top + h * 0.14), 165, 205, fill=(92, 66, 48, 255), width=max(3, int(h * 0.022)))


def _face(draw: ImageDraw.ImageDraw, x: float, head_cy: float, h: float, r: float, expression: str, facing: int, lw: int) -> None:
    ex = r * 0.40
    ey = head_cy - h * 0.012
    eye_r = max(2, int(h * 0.018))
    brow_w = max(2, int(lw * 0.8))
    mouth_x = x + facing * r * 0.10
    mouth_y = head_cy + r * 0.46
    if expression in {"worried", "sad"}:
        for side in (-1, 1):
            draw.ellipse((x + side * ex - eye_r, ey - eye_r, x + side * ex + eye_r, ey + eye_r), fill=INK)
            x1, y1 = x + side * r * 0.64, head_cy - r * 0.30
            x2, y2 = x + side * r * 0.16, head_cy - r * 0.43
            draw.line([(x1, y1), (x2, y2)], fill=INK, width=brow_w)
        if expression == "sad":
            draw.arc((mouth_x - r * 0.30, mouth_y - r * 0.12, mouth_x + r * 0.30, mouth_y + r * 0.24), 200, 340, fill=INK, width=max(3, lw))
        else:
            pts = [(mouth_x - r * 0.28, mouth_y + 1), (mouth_x - r * 0.12, mouth_y - r * 0.06), (mouth_x, mouth_y + r * 0.02), (mouth_x + r * 0.14, mouth_y - r * 0.06), (mouth_x + r * 0.28, mouth_y + 1)]
            draw.line(pts, fill=INK, width=max(3, lw), joint="curve")
    elif expression in {"surprised", "scared"}:
        big = 1.0 if expression == "surprised" else 1.12
        for side in (-1, 1):
            er = eye_r * 1.55 * big
            draw.ellipse((x + side * ex - er * 1.55, ey - er * 1.55, x + side * ex + er * 1.55, ey + er * 1.55), fill=WHITE, outline=INK, width=max(2, lw - 1))
            draw.ellipse((x + side * ex - er * 0.62, ey - er * 0.62, x + side * ex + er * 0.62, ey + er * 0.62), fill=INK)
        for side in (-1, 1):
            y1 = head_cy - r * (0.56 if expression == "scared" else 0.50)
            draw.line([(x + side * r * 0.58, y1), (x + side * r * 0.20, y1 - r * 0.08)], fill=INK, width=brow_w)
        mr = r * (0.27 if expression == "scared" else 0.21)
        draw.ellipse((mouth_x - mr * 0.80, mouth_y - mr * 0.56, mouth_x + mr * 0.80, mouth_y + mr * 0.86), fill=(40, 24, 28, 255), outline=INK, width=max(2, lw - 1))
        if expression == "scared":
            # small sweat drop near the temple
            dx = x + facing * r * 1.05
            dy = head_cy - r * 0.35
            draw.polygon([(dx, dy - r * 0.20), (dx + r * 0.11, dy + r * 0.04), (dx - r * 0.11, dy + r * 0.04)], fill=(132, 202, 240, 235), outline=(50, 100, 140, 220))
            draw.ellipse((dx - r * 0.11, dy - r * 0.03, dx + r * 0.11, dy + r * 0.14), fill=(132, 202, 240, 235), outline=(50, 100, 140, 220))
    elif expression == "happy":
        for side in (-1, 1):
            draw.arc((x + side * ex - r * 0.15, ey - r * 0.12, x + side * ex + r * 0.15, ey + r * 0.10), 190, 350, fill=INK, width=max(3, lw))
        draw.arc((mouth_x - r * 0.34, mouth_y - r * 0.26, mouth_x + r * 0.34, mouth_y + r * 0.20), 20, 160, fill=INK, width=max(3, lw))
    elif expression == "thinking":
        for side in (-1, 1):
            draw.ellipse((x + side * ex - eye_r, ey - eye_r, x + side * ex + eye_r, ey + eye_r), fill=INK)
        draw.line([(mouth_x - r * 0.24, mouth_y), (mouth_x + r * 0.20, mouth_y - r * 0.08)], fill=INK, width=max(3, lw))
        draw.line([(x - r * 0.16, head_cy - r * 0.44), (x + r * 0.55, head_cy - r * 0.56)], fill=INK, width=brow_w)
    else:  # neutral
        for side in (-1, 1):
            draw.ellipse((x + side * ex - eye_r, ey - eye_r, x + side * ex + eye_r, ey + eye_r), fill=INK)
            draw.line([(x + side * r * 0.60, head_cy - r * 0.36), (x + side * r * 0.20, head_cy - r * 0.38)], fill=INK, width=brow_w)
        draw.line([(mouth_x - r * 0.24, mouth_y), (mouth_x + r * 0.24, mouth_y)], fill=INK, width=max(3, lw))


def draw_stickman(
    draw: ImageDraw.ImageDraw,
    cam: Camera,
    char: Character,
    *,
    t: float = 0.0,
    progress: float = 0.0,
    override_pose: str | None = None,
    override_expression: str | None = None,
    offset: int = 0,
) -> None:
    """Draw one character in world coordinates, mapped through the camera."""
    world_x = char.x * cam.width
    world_feet = char.feet_y * cam.height
    world_h = char.height * cam.height
    sx, sy = cam.point(world_x, world_feet)
    h = world_h * cam.zoom
    if h < 20:
        return
    x, feet = sx, sy
    cs = COSTUMES.get(char.costume, COSTUMES["everyday"])
    pose = override_pose or char.pose
    expression = override_expression or char.expression
    facing = 1 if char.facing >= 0 else -1
    child = char.costume == "child"
    lw = max(3, int(h * (0.027 if child else 0.021)))
    bob = math.sin(t * 2.2 + offset) * h * 0.004
    feet += bob
    r = h * (0.195 if child else 0.150)
    head_top = feet - h
    head_cy = head_top + r
    neck_y = head_top + 2 * r + h * 0.016
    hip_y = feet - h * (0.34 if child else 0.37)
    shoulder_w = h * (0.095 if child else 0.115)
    phase = t * 2 * math.pi * 1.35 + offset * 0.9
    walk_swing = math.sin(phase) if pose == "walk" else 0.0

    # soft ground shadow
    draw.ellipse((x - h * 0.16, feet - h * 0.018, x + h * 0.16, feet + h * 0.022), fill=(8, 10, 14, 64))

    coat = cs["coat"] + (255,)
    trim = cs["trim"] + (255,)
    legs_col = cs["legs"] + (255,)
    sleeve = coat

    # ---- legs (back leg first) ----
    def leg(side: int, swing: float) -> None:
        hipx = x + side * shoulder_w * 0.42
        footx = x + side * h * 0.060 + facing * swing * h * 0.105
        lift = max(0.0, math.cos(phase) * side * facing) * h * 0.038 if pose == "walk" else 0.0
        footy = feet - lift
        knee_x = (hipx + footx) / 2 + facing * swing * h * 0.020
        knee_y = (hip_y + footy) / 2
        draw.line([(hipx, hip_y), (knee_x, knee_y), (footx, footy)], fill=legs_col, width=max(3, int(h * 0.020)), joint="curve")
        draw.ellipse((footx - facing * h * 0.02 - h * 0.038, footy - h * 0.015, footx - facing * h * 0.02 + h * 0.045, footy + h * 0.016), fill=(22, 20, 24, 255))

    leg(-1, -walk_swing * facing)
    leg(1, walk_swing * facing)

    # ---- arm hands ----
    sy_sh = neck_y + h * 0.045
    sh_l = (x - shoulder_w, sy_sh)
    sh_r = (x + shoulder_w, sy_sh)
    front_sh = sh_r if facing == 1 else sh_l
    back_sh = sh_l if facing == 1 else sh_r
    down_front = (x + facing * h * 0.16, hip_y + h * 0.07 + math.sin(t * 1.7 + offset) * h * 0.008)
    down_back = (x - facing * h * 0.15, hip_y + h * 0.07 - math.sin(t * 1.7 + offset) * h * 0.008)
    hand_front, hand_back = down_front, down_back
    bend_front, bend_back = -h * 0.035, h * 0.028
    if pose == "point":
        hand_front = (x + facing * h * (0.37 + 0.025 * math.sin(t * 4.2 + offset)), sy_sh - h * 0.015 + h * 0.018 * math.sin(t * 3.0 + offset))
        bend_front = -h * 0.04
    elif pose == "wave":
        hand_front = (x + facing * h * 0.18 + h * 0.055 * math.sin(t * 6.0 + offset), sy_sh - h * 0.27)
        bend_front = -facing * h * 0.07
    elif pose in {"fear", "shrug"}:
        if pose == "fear":
            hand_front = (x + h * 0.22, head_cy + h * 0.04 + h * 0.018 * math.sin(t * 7.0 + offset))
            hand_back = (x - h * 0.22, head_cy + h * 0.04 - h * 0.018 * math.sin(t * 7.0 + offset))
            bend_front, bend_back = facing * h * 0.06, facing * h * 0.06
        else:
            hand_front = (x + h * 0.29, sy_sh + h * 0.025 + h * 0.020 * math.sin(t * 3.5 + offset))
            hand_back = (x - h * 0.29, sy_sh + h * 0.025 - h * 0.020 * math.sin(t * 3.5 + offset))
            bend_front, bend_back = facing * h * 0.055, facing * h * 0.055
    elif pose == "row":
        pull = math.sin(t * 2.8 + offset) * h * 0.055
        hand_front = (x + facing * h * 0.18, hip_y + h * 0.02 + pull)
        hand_back = (x + facing * h * 0.11, hip_y + h * 0.045 + pull * 0.8)
        bend_front, bend_back = facing * h * 0.035, facing * h * 0.04
    elif pose == "cross":
        hand_front = (x - facing * h * 0.085, sy_sh + h * 0.085)
        hand_back = (x + facing * h * 0.085, sy_sh + h * 0.115)
        bend_front, bend_back = facing * h * 0.05, -facing * h * 0.05
    elif pose == "hold_lantern":
        hand_front = (x + facing * h * 0.24 + h * 0.014 * math.sin(t * 2.0), hip_y + h * 0.04 + h * 0.014 * math.sin(t * 2.1 + offset))
        bend_front = facing * h * 0.035
    elif pose == "scratch_head":
        hand_front = (x + facing * h * 0.12 + h * 0.010 * math.sin(t * 8.0), head_cy - r * 0.82)
        bend_front = facing * h * 0.08
    elif pose == "think":
        hand_front = (x + facing * h * 0.075, head_cy + r * 0.62)
        bend_front = facing * h * 0.055
    elif pose == "walk":
        hand_front = (x + facing * h * 0.075 - facing * walk_swing * h * 0.055, hip_y + h * 0.055)
        hand_back = (x - facing * h * 0.075 + facing * walk_swing * h * 0.055, hip_y + h * 0.055)

    # back arm behind torso
    _arm(draw, back_sh, hand_back, coat, lw, bend_back, sleeve=0.55)

    # ---- torso / costume ----
    if cs["skirt"]:
        waist_y = feet - h * 0.54
        hem_y = feet - h * 0.075
        hem_w = shoulder_w * (2.05 if not child else 1.85)
        dress = [(x - shoulder_w, neck_y + h * 0.015), (x + shoulder_w, neck_y + h * 0.015), (x + shoulder_w * 0.92, waist_y), (x + hem_w, hem_y), (x + hem_w * 0.92, hem_y + h * 0.018), (x - hem_w * 0.92, hem_y + h * 0.018), (x - hem_w, hem_y), (x - shoulder_w * 0.92, waist_y)]
        draw.polygon(dress, fill=coat, outline=INK)
        draw.line(dress + [dress[0]], fill=INK, width=lw, joint="curve")
        # belt / trim
        draw.line([(x - shoulder_w * 0.92, waist_y), (x + shoulder_w * 0.92, waist_y)], fill=trim, width=max(3, int(h * 0.022)))
        draw.line([(x, waist_y + h * 0.02), (x, hem_y)], fill=(0, 0, 0, 38), width=max(2, lw - 1))
        draw.line([(x - hem_w * 0.86, hem_y + h * 0.010), (x + hem_w * 0.86, hem_y + h * 0.010)], fill=trim, width=max(2, lw - 1))
        if char.costume == "royal":
            # fur trim and a sash
            draw.line([(x - shoulder_w, neck_y + h * 0.04), (x + shoulder_w, neck_y + h * 0.04)], fill=(242, 236, 224, 255), width=max(4, int(h * 0.030)))
            draw.line([(x - shoulder_w * 0.7, neck_y + h * 0.08), (x + hem_w * 0.52, hem_y - h * 0.05)], fill=trim, width=max(4, int(h * 0.020)))
        elif char.costume == "victorian_dress":
            draw.ellipse((x - shoulder_w * 1.02, neck_y + h * 0.02, x - shoulder_w * 0.25, neck_y + h * 0.09), fill=(242, 232, 214, 255), outline=INK, width=max(2, lw - 2))
            draw.ellipse((x + shoulder_w * 0.25, neck_y + h * 0.02, x + shoulder_w * 1.02, neck_y + h * 0.09), fill=(242, 232, 214, 255), outline=INK, width=max(2, lw - 2))
            for k in range(3):
                yy = waist_y + h * 0.035 + k * h * 0.055
                draw.arc((x - hem_w * 0.72, yy - h * 0.025, x + hem_w * 0.72, yy + h * 0.055), 200, 340, fill=(0, 0, 0, 45), width=max(2, lw - 1))
    else:
        waist_y = hip_y
        torso = [(x - shoulder_w, neck_y + h * 0.015), (x + shoulder_w, neck_y + h * 0.015), (x + shoulder_w * 0.86, waist_y), (x - shoulder_w * 0.86, waist_y)]
        draw.polygon(torso, fill=coat, outline=INK)
        draw.line(torso + [torso[0]], fill=INK, width=lw, joint="curve")
        # buttons
        for k in range(3):
            by = neck_y + h * 0.075 + k * h * 0.070
            draw.ellipse((x - h * 0.012, by - h * 0.012, x + h * 0.012, by + h * 0.012), fill=trim)
        # collar
        draw.line([(x - shoulder_w * 0.42, neck_y + h * 0.020), (x, neck_y + h * 0.075), (x + shoulder_w * 0.42, neck_y + h * 0.020)], fill=trim, width=max(2, lw - 1))
        if char.costume == "captain":
            # epaulettes and gold hem
            for side in (-1, 1):
                cx = x + side * shoulder_w
                draw.rectangle((cx - h * 0.038, sy_sh - h * 0.016, cx + h * 0.030, sy_sh + h * 0.010), fill=trim)
            draw.line([(x - shoulder_w * 0.86, waist_y - h * 0.010), (x + shoulder_w * 0.86, waist_y - h * 0.010)], fill=trim, width=max(3, int(h * 0.020)))
        elif char.costume == "sailor":
            draw.line([(x - shoulder_w * 0.72, neck_y + h * 0.085), (x + shoulder_w * 0.72, neck_y + h * 0.085)], fill=(238, 236, 226, 255), width=max(3, int(h * 0.020)))
            draw.rectangle((x - h * 0.045, neck_y + h * 0.030, x + h * 0.045, neck_y + h * 0.095), fill=(180, 52, 52, 255))
        elif char.costume == "explorer":
            draw.line([(x - shoulder_w * 0.8, waist_y - h * 0.02), (x + shoulder_w * 0.8, waist_y - h * 0.02)], fill=trim, width=max(3, int(h * 0.020)))
            draw.line([(x - shoulder_w * 0.65, neck_y + h * 0.06), (x - shoulder_w, waist_y)], fill=trim, width=max(3, int(h * 0.016)))
            draw.line([(x + shoulder_w * 0.65, neck_y + h * 0.06), (x + shoulder_w, waist_y)], fill=trim, width=max(3, int(h * 0.016)))
        elif char.costume == "scholar":
            for by in (neck_y + h * 0.12, neck_y + h * 0.20):
                draw.ellipse((x - h * 0.011, by - h * 0.011, x + h * 0.011, by + h * 0.011), fill=trim)

    # front arm in front of torso
    _arm(draw, front_sh, hand_front, coat, lw, bend_front, sleeve=0.55)

    # ---- head ----
    draw.ellipse((x - r, head_cy - r, x + r, head_cy + r), fill=WHITE, outline=INK, width=max(4, int(lw * 1.35)))
    _face(draw, x, head_cy, h, r, expression, facing, lw)
    if cs.get("beard"):
        # grey jaw beard, drawn along the lower edge so the mouth stays visible
        draw.arc((x - r * 0.90, head_cy - r * 0.10, x + r * 0.90, head_cy + r * 1.02), 22, 158, fill=(206, 204, 196, 255), width=max(4, int(h * 0.034)))
        draw.line([(x - r * 0.30, head_cy + r * 0.34), (x - r * 0.10, head_cy + r * 0.27)], fill=(206, 204, 196, 255), width=max(3, int(h * 0.018)))
        draw.line([(x + facing * r * 0.14, head_cy + r * 0.32), (x + facing * r * 0.36, head_cy + r * 0.25)], fill=(206, 204, 196, 255), width=max(3, int(h * 0.018)))
    if char.costume == "scholar":
        # spectacles in front of the face
        for side in (-1, 1):
            cx = x + side * r * 0.40
            draw.ellipse((cx - r * 0.24, head_cy - r * 0.32, cx + r * 0.24, head_cy + r * 0.16), outline=(40, 34, 34, 220), width=max(2, int(h * 0.008)))
        draw.line([(x - r * 0.16, head_cy - r * 0.08), (x + r * 0.16, head_cy - r * 0.08)], fill=(40, 34, 34, 220), width=max(2, int(h * 0.008)))
    _hat(draw, cs.get("hat", "hair"), x, head_cy, h, r, facing, cs, lw)


# ---------------------------------------------------------------------------
# Scene overlays
# ---------------------------------------------------------------------------

AUTO_COSTUME = {
    "temple": "ancient_robe", "desert": "explorer", "forest": "explorer", "ice": "explorer", "study": "scholar",
    "street": "street_coat", "palace": "royal", "cave": "explorer", "mountain": "explorer", "observatory": "scholar",
    "rail": "street_coat",
}


def _auto_chars(beat: Beat) -> list[Character]:
    chars = list(beat.characters)
    if chars:
        return chars
    costume = AUTO_COSTUME.get(beat.scene_type)
    if costume:
        return [Character(costume=costume, x=0.44, feet_y=0.665, height=0.27, expression="thinking" if beat.scene_type in {"study", "observatory"} else "neutral", pose="point" if beat.scene_type == "observatory" else "down")]
    return []


def _draw_chars(draw, cam, chars: Iterable[Character], t: float, progress: float, pose_fn=None, expr_fn=None) -> None:
    for i, c in enumerate(chars):
        pose = pose_fn(c, i, progress) if pose_fn else None
        expr = expr_fn(c, i, progress) if expr_fn else None
        draw_stickman(draw, cam, c, t=t, progress=progress, override_pose=pose, override_expression=expr, offset=i + 1)


def _fog_front(draw, W, H, t, p, seed=0, strength=1.0, base_alpha=22):
    rng = random.Random(seed + 17)
    for k in range(8):
        rx = rng.uniform(230, 520)
        ry = rng.uniform(60, 130)
        speed = rng.uniform(45, 110) * (1 if k % 2 else -1)
        x = (rng.uniform(-100, W + 100) + t * speed) % (W + rx * 2) - rx
        y = rng.uniform(H * 0.50, H * 0.70)
        a = int((base_alpha + 22 * p) * strength)
        draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill=(224, 230, 228, max(0, min(150, a))))


def _flame(draw, cam, wx, wy, t, scale=1.0, seed=0):
    sx, sy = cam.point(wx, wy)
    z = cam.zoom * scale
    for k, (col, alpha, sc) in enumerate((((255, 150, 50, 150), 150, 1.15), ((255, 196, 76, 220), 220, 0.82), ((255, 244, 196, 240), 240, 0.48))):
        dx = math.sin(t * 7.0 + seed + k * 1.7) * 8 * z
        dy = math.sin(t * 9.0 + k + seed) * 10 * z
        h = (64 + 10 * math.sin(t * 11 + seed + k)) * z * sc
        w = 30 * z * sc
        cx, cy = sx + dx * sc, sy - h * 0.45 + dy * sc
        draw.ellipse((cx - w, cy - h, cx + w, cy + h), fill=col)


def _particles(draw, W, H, t, kind, seed=0, count=46):
    rng = random.Random(seed + 5)
    for i in range(count):
        bx = rng.uniform(0, W)
        by = rng.uniform(0, H)
        sp = rng.uniform(0.5, 1.5)
        r = rng.uniform(1.8, 5.0)
        if kind == "snow":
            x = (bx + math.sin(t * 0.8 + i) * 40) % W
            y = (by + t * 150 * sp) % H
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(244, 248, 252, int(120 + 70 * math.sin(t + i))))
        elif kind == "dust":
            x = (bx + t * 18 * sp) % W
            y = (by - t * 23 * sp) % H
            draw.ellipse((x - r * 0.55, y - r * 0.55, x + r * 0.55, y + r * 0.55), fill=(255, 224, 160, int(55 + 45 * math.sin(t * 2 + i))))
        elif kind == "firefly":
            x = (bx + math.sin(t * 0.7 + i * 1.3) * 90 * sp) % W
            y = (by + math.cos(t * 0.6 + i) * 70 * sp) % H
            a = int(max(0, 170 * (0.5 + 0.5 * math.sin(t * 2.8 + i * 1.7))))
            draw.ellipse((x - r, y - r, x + r, y + r), fill=(240, 248, 150, a))
        elif kind == "sand":
            x = (bx + t * 240 * sp) % (W + 200) - 100
            y = by * 0.45 + H * 0.42 + math.sin(t * 1.5 + i) * 12
            draw.line([(x, y), (x + 26, y - 4)], fill=(255, 224, 160, int(55 + 45 * math.sin(t * 2 + i))))
        elif kind == "sparkle":
            x = bx
            y = by * 0.6 + H * 0.18
            a = int(max(0, 180 * (0.5 + 0.5 * math.sin(t * 3.2 + i * 2.1))))
            draw.line([(x - r * 1.6, y), (x + r * 1.6, y)], fill=(235, 225, 255, a), width=2)
            draw.line([(x, y - r * 1.6), (x, y + r * 1.6)], fill=(235, 225, 255, a), width=2)


def _draw_rowboat(draw, cam, beat: Beat, chars, t, p, W, H):
    seed = 23 + beat.index
    boat_cx = W * (0.50 + 0.075 * p)
    boat_y = H * 0.620 + H * 0.008 * math.sin(t * 1.7)
    half = W * 0.215
    # characters sit inside the boat: draw first, hull covers their legs
    _draw_chars(draw, cam, chars, t, p, pose_fn=lambda c, i, pr: "row")
    # hull in screen coords (camera zoom remains around 1.05-1.2, so map the center)
    bx, by = cam.point(boat_cx, boat_y)
    z = cam.zoom
    hw, hh = half * z, H * 0.052 * z
    hull = [(bx - hw, by - hh * 0.20), (bx - hw * 0.82, by + hh * 0.62), (bx + hw * 0.80, by + hh * 0.62), (bx + hw * 1.04, by - hh * 0.38), (bx + hw * 0.70, by - hh * 0.14), (bx - hw * 0.70, by - hh * 0.14)]
    draw.polygon(hull, fill=(98, 64, 42, 255))
    draw.line([(bx - hw, by - hh * 0.20), (bx - hw * 0.82, by + hh * 0.62), (bx + hw * 0.80, by + hh * 0.62), (bx + hw * 1.04, by - hh * 0.38)], fill=INK, width=max(4, int(hh * 0.10)), joint="curve")
    draw.line([(bx - hw * 0.70, by - hh * 0.14), (bx + hw * 0.70, by - hh * 0.14)], fill=(176, 128, 84, 255), width=max(3, int(hh * 0.09)))
    for k in (-0.45, -0.15, 0.15, 0.45):
        draw.line([(bx + k * hw, by - hh * 0.06), (bx + k * hw * 0.88, by + hh * 0.58)], fill=(54, 34, 24, 190), width=max(2, int(hh * 0.05)))
    draw.line([(bx - hw * 0.80, by + hh * 0.22), (bx + hw * 0.78, by + hh * 0.22)], fill=(64, 42, 28, 170), width=max(2, int(hh * 0.04)))
    # oars from the gunwale into the water, pulling in time
    for side, off in ((-1, 0.0), (1, 0.16)):
        angle = 0.42 + 0.35 * math.sin(t * 2.8 + off * 10)
        sx = bx + side * hw * 0.55
        sy = by - hh * 0.10
        ex = sx + side * hw * 0.56
        ey = sy + hh * 0.25 + math.sin(angle) * hh * 0.55
        draw.line([(sx, sy), (ex, ey)], fill=(196, 152, 98, 255), width=max(4, int(hh * 0.075)))
        draw.ellipse((ex - hw * 0.07, ey - hh * 0.07, ex + hw * 0.07, ey + hh * 0.09), fill=(196, 152, 98, 255), outline=INK, width=max(2, int(hh * 0.04)))
        draw.arc((ex - hw * 0.16, ey - hh * 0.06, ex + hw * 0.16, ey + hh * 0.16), 190, 350, fill=(235, 242, 240, 110), width=3)
    # boat bow wave
    draw.arc((bx + hw * 0.25, by + hh * 0.15, bx + hw * 0.80, by + hh * 0.80), 20, 130, fill=(238, 244, 242, 120), width=max(3, int(hh * 0.06)))
    # growing fog veil between the boat and the viewer
    rng = random.Random(seed + 11)
    for k in range(10):
        rx = rng.uniform(280, 560) * z
        ry = rng.uniform(70, 150) * z
        x = bx + hw * 0.15 + p * W * 0.16 + rng.uniform(-120, 200) * z + 26 * math.sin(t * 0.5 + k)
        y = by + rng.uniform(-30, 210) * z
        a = int(max(0, min(82, 6 + p * 62 + k * 2)))
        draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill=(228, 234, 232, a))


def _ambient_motes(draw: ImageDraw.ImageDraw, W: int, H: int, t: float, seed: int) -> None:
    """Soft drifting dust/light specks so even a quiet scene breathes."""
    rng = random.Random(seed + 41)
    for i in range(18):
        bx, by = rng.uniform(0, W), rng.uniform(0, H * 0.82)
        r = rng.uniform(2.5, 7.0) * (W / 1080.0)
        sx = rng.uniform(14, 42)
        sy = rng.uniform(10, 34)
        x = (bx + t * sx) % W
        y = (by - t * sy + math.sin(t * 0.9 + i) * 9) % (H * 0.90)
        a = int(42 + 24 * math.sin(t * 1.8 + i * 1.3))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(252, 240, 214, max(18, a)))
    # Broad, soft bands of drifting haze/light, visible even in a quiet beat.
    for k in range(3):
        rx = W * (0.34 + 0.05 * k)
        ry = H * (0.055 + 0.012 * k)
        speed = (95 + 25 * k) * (1 if k % 2 == 0 else -1)
        x = (W * (0.2 + 0.35 * k) + t * speed) % (W + 2 * rx) - rx
        y = H * (0.28 + 0.17 * k) + math.sin(t * 0.7 + k) * 18
        draw.ellipse((x - rx, y - ry, x + rx, y + ry), fill=(246, 240, 226, 26))


def draw_overlay(draw: ImageDraw.ImageDraw, beat: Beat, cam: Camera, local_t: float, duration: float, W: int, H: int) -> None:
    p = max(0.0, min(1.0, local_t / max(duration, 0.1)))
    t = local_t
    scene = beat.scene_type
    chars = _auto_chars(beat)
    seed = 100 + beat.index * 37
    _ambient_motes(draw, W, H, t, seed)

    if scene == "ship_deck":
        # swinging rope and a gull; the deck itself stays empty
        sx, sy = cam.point(W * 0.60, H * 0.27)
        swing = math.sin(t * 1.6) * 0.18
        ex = sx + math.sin(swing) * H * 0.20 * cam.zoom
        ey = sy + math.cos(swing) * H * 0.20 * cam.zoom
        draw.line([(sx, sy), (ex, ey)], fill=(28, 22, 18, 220), width=max(4, int(7 * cam.zoom)))
        draw.ellipse((ex - 10 * cam.zoom, ey - 10 * cam.zoom, ex + 10 * cam.zoom, ey + 10 * cam.zoom), fill=(36, 28, 24, 240))
        gx = ((t * 150 + seed) % (W + 260)) - 130
        gy = H * 0.31 + math.sin(t * 2.0 + seed) * 18
        wing = 18 + 10 * math.sin(t * 9.0)
        draw.line([(gx - 22, gy - wing * 0.25), (gx, gy), (gx + 24, gy - wing * 0.35)], fill=(30, 34, 42, 190), width=max(3, int(6 * cam.zoom)), joint="curve")
        for k in range(3):
            yy = H * (0.584 + 0.012 * k)
            off = (t * 32 * (k + 1)) % W
            draw.arc((off - 220 - cam.x0, yy - cam.y0, off + 220 - cam.x0, yy + 70 - cam.y0), 190, 345, fill=(235, 240, 240, 85), width=max(3, int(6 * cam.zoom)))

    elif scene == "ship_found":
        # arcing spray and a small flock
        rng = random.Random(seed)
        for k in range(12):
            gx = (rng.uniform(0, W) + t * rng.uniform(18, 48)) % W
            gy = H * rng.uniform(0.25, 0.46) + math.sin(t * 2.2 + k) * 12
            wing = 9 + 5 * math.sin(t * 8.4 + k)
            draw.line([(gx - 15, gy - wing * 0.3), (gx, gy), (gx + 16, gy - wing * 0.4)], fill=(28, 36, 46, 170), width=max(2, int(4 * cam.zoom)), joint="curve")
        _draw_chars(draw, cam, chars, t, p, pose_fn=lambda c, i, pr: "point" if pr < 0.72 else "down")
        # white spray near the rescue bow
        bx, by = cam.point(W * 0.83, H * 0.685)
        for k in range(7):
            rr = (18 + k * 13) * cam.zoom
            a = int(max(0, 140 * (0.55 + 0.45 * math.sin(t * 3.5 + k))))
            draw.arc((bx - rr * 1.7, by - rr * 0.5, bx + rr * 1.7, by + rr * 0.45), 200 + k * 3, 330 - k * 4, fill=(232, 242, 246, a), width=max(3, int(5 * cam.zoom)))

    elif scene == "missing_crew":
        _fog_front(draw, W, H, t, p, seed=seed, strength=0.65, base_alpha=12)
        _draw_chars(draw, cam, chars, t, p, pose_fn=lambda c, i, pr: "down")
        # a fog veil grows after the half-way point; the memory fades, not the facts
        if p > 0.55:
            k = (p - 0.55) / 0.45
            for j in range(6):
                cx = W * (0.1 + j * 0.17 + 0.02 * math.sin(t * 0.8 + j))
                draw.ellipse((cx - 230, H * 0.47, cx + 230, H * 0.69), fill=(226, 214, 228, int(28 + 40 * k)))

    elif scene == "cargo_hold":
        # empty lifeboat rack outline and slowly swinging empty ropes
        for k, dx in enumerate((-0.055, 0.135)):
            sx, sy = cam.point(W * (0.80 + dx), H * 0.34)
            ang = math.sin(t * 1.5 + k) * 0.16
            ex = sx + math.sin(ang) * H * 0.11 * cam.zoom
            ey = sy + math.cos(ang) * H * 0.11 * cam.zoom
            draw.line([(sx, sy), (ex, ey)], fill=(196, 150, 94, 200), width=max(3, int(6 * cam.zoom)))
            draw.ellipse((ex - 9 * cam.zoom, ey - 9 * cam.zoom, ex + 9 * cam.zoom, ey + 9 * cam.zoom), fill=(196, 150, 94, 210))
        _particles(draw, W, H, t, "dust", seed, 36)
        # soft pulsing lamp glow on the hold
        lx, ly = cam.point(W * 0.70, H * 0.19)
        gl = 0.55 + 0.45 * math.sin(t * 5.0)
        draw.ellipse((lx - 150 * cam.zoom, ly - 150 * cam.zoom, lx + 150 * cam.zoom, ly + 150 * cam.zoom), fill=(255, 190, 96, int(12 + 10 * gl)))

    elif scene == "captain_barrels":
        # vapour grows from the open barrels, then curls upward
        for b, (bx, by) in enumerate(((0.72, 0.557), (0.90, 0.591), (0.63, 0.610))):
            for j in range(6):
                wob = math.sin(t * 2.1 + j * 1.1 + b)
                wx = W * (bx + 0.012 * (j + 1) * math.sin(t * 1.2 + b)) + wob * 18
                wy = H * by - j * H * (0.027 + 0.012 * p) - 18 * p
                r = (16 + j * 8) * (0.7 + 0.6 * p) * cam.zoom
                px, py = cam.point(wx, wy)
                draw.ellipse((px - r * 1.25, py - r * 0.70, px + r * 1.25, py + r * 0.70), fill=(236, 220, 188, int((16 + 15 * j) * (0.45 + 0.55 * p))))
        if chars:
            def pose_fn(c, i, pr):
                return "fear" if (i == 0 and pr > 0.56) else c.pose
            def expr_fn(c, i, pr):
                return "scared" if (i == 0 and pr > 0.56) else c.expression
            _draw_chars(draw, cam, chars, t, p, pose_fn=pose_fn, expr_fn=expr_fn)
        _particles(draw, W, H, t, "dust", seed, 34)
        lx, ly = cam.point(W * 0.28, H * 0.42)
        draw.ellipse((lx - 170 * cam.zoom, ly - 170 * cam.zoom, lx + 170 * cam.zoom, ly + 170 * cam.zoom), fill=(255, 184, 90, int(16 + 10 * math.sin(t * 5.5))))

    elif scene == "rowboat_fog":
        _fog_front(draw, W, H, t, p * 0.7, seed=seed, strength=0.55, base_alpha=16)
        _draw_rowboat(draw, cam, beat, chars or [Character(costume="captain", x=0.45, feet_y=0.655, height=0.23, expression="worried", pose="row"), Character(costume="sailor", x=0.57, feet_y=0.655, height=0.215, expression="worried", pose="row", facing=-1)], t, p, W, H)
        _fog_front(draw, W, H, t + 20, p, seed=seed + 9, strength=1.1, base_alpha=24)

    elif scene == "temple":
        for fx, sc in ((0.23, 0.86), (0.77, 0.86)):
            _flame(draw, cam, W * fx, H * 0.592, t, scale=sc, seed=int(fx * 100))
        _draw_chars(draw, cam, chars, t, p, expr_fn=lambda c, i, pr: "surprised" if (i == 0 and pr > 0.55) else c.expression)
        _particles(draw, W, H, t, "dust", seed, 34)

    elif scene == "desert":
        _particles(draw, W, H, t, "sand", seed, 44)
        _draw_chars(draw, cam, chars, t, p, pose_fn=lambda c, i, pr: "walk" if c.pose == "down" else c.pose)

    elif scene == "forest":
        _draw_chars(draw, cam, chars, t, p)
        _particles(draw, W, H, t, "firefly", seed, 40)
        _fog_front(draw, W, H, t, p, seed=seed, strength=0.55, base_alpha=12)

    elif scene == "ice":
        _particles(draw, W, H, t, "snow", seed, 64)
        _draw_chars(draw, cam, chars, t, p, expr_fn=lambda c, i, pr: "worried" if pr > 0.65 else c.expression)

    elif scene == "study":
        # candle flicker plus turning page lines
        _particles(draw, W, H, t, "dust", seed, 26)
        _flame(draw, cam, W * 0.228, H * 0.535, t, scale=0.52, seed=3)
        _draw_chars(draw, cam, chars, t, p, expr_fn=lambda c, i, pr: "thinking" if pr > 0.25 else c.expression)

    elif scene == "street":
        _fog_front(draw, W, H, t, p, seed=seed, strength=0.8, base_alpha=18)
        _draw_chars(draw, cam, chars, t, p, pose_fn=lambda c, i, pr: "walk" if c.pose == "down" else c.pose)

    elif scene == "palace":
        _particles(draw, W, H, t, "dust", seed, 34)
        _draw_chars(draw, cam, chars, t, p)
        for bx, col in ((110, (140, 46, 50)), (862, (50, 74, 132))):
            sway = math.sin(t * 2.0 + bx) * 16
            sx, sy = cam.point(W * (bx / 1000 + 0.05), H * 0.18)
            draw.polygon([(sx, sy), (sx + 70 * cam.zoom, sy), (sx + 70 * cam.zoom + sway, sy + 220 * cam.zoom), (sx + (35 * cam.zoom) + sway * 1.2, sy + 190 * cam.zoom), (sx + sway, sy + 220 * cam.zoom)], fill=(*col, 165))

    elif scene == "cave":
        _particles(draw, W, H, t, "sparkle", seed, 28)
        _draw_chars(draw, cam, chars, t, p)
        _flame(draw, cam, W * 0.5, H * 0.38, t, scale=0.72, seed=7)
        # dripping water rings on a small pool
        px, py = cam.point(W * 0.72, H * 0.77)
        for k in range(3):
            ph = (t * 0.55 + k / 3) % 1.0
            rr = ph * 90 * cam.zoom
            draw.ellipse((px - rr * 1.7, py - rr * 0.35, px + rr * 1.7, py + rr * 0.35), outline=(184, 226, 232, int(150 * (1 - ph))), width=max(2, int(4 * cam.zoom)))

    elif scene == "mountain":
        _draw_chars(draw, cam, chars, t, p, expr_fn=lambda c, i, pr: "surprised" if pr > 0.5 else c.expression)
        # birds gliding past the moon
        for k in range(5):
            gx = (W * 0.34 + k * 46 + t * 22) % (W * 0.65)
            gy = H * (0.28 + 0.03 * k) + math.sin(t * 2.0 + k) * 10
            wing = 10 + 6 * math.sin(t * 7.0 + k)
            draw.line([(gx - 17, gy - wing * 0.3), (gx, gy), (gx + 18, gy - wing * 0.4)], fill=(20, 24, 38, 190), width=max(2, int(4 * cam.zoom)), joint="curve")
        _fog_front(draw, W, H, t, p, seed=seed, strength=0.6, base_alpha=12)

    elif scene == "observatory":
        _particles(draw, W, H, t, "sparkle", seed, 40)
        # shooting star
        if p < 0.55:
            q = p / 0.55
            sx = W * (0.75 - 0.26 * q)
            sy = H * (0.13 + 0.14 * q)
            draw.line([(sx, sy), (sx + 85, sy - 46)], fill=(245, 240, 220, int(220 * (1 - q))), width=max(3, int(6 * cam.zoom)))
        _draw_chars(draw, cam, chars, t, p, pose_fn=lambda c, i, pr: "point" if (i == 0 and pr < 0.72) else c.pose)

    elif scene == "rail":
        # steam puffs rolling from the engine
        for k in range(8):
            q = (t * 0.28 + k * 0.125) % 1.0
            wx = W * (0.10 + 0.12 * q)
            wy = H * (0.55 - 0.14 * q)
            r = (34 + 78 * q) * cam.zoom
            px, py = cam.point(wx, wy)
            draw.ellipse((px - r, py - r * 0.7, px + r, py + r * 0.7), fill=(226, 232, 232, int(70 * (1 - q))))
        _draw_chars(draw, cam, chars, t, p)

    else:
        _draw_chars(draw, cam, chars, t, p)
