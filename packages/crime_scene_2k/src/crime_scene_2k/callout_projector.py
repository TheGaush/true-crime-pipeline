"""Project an anchor from still pixels into a 1920x1080 plate.

The ring follows the anchor through the crop window the caller supplies.
Span zoom and edge clamping stay in ``crop_math`` (already on main); this
module does not copy that math. An edge-clamped crop leaves the anchor off
the crop center, so the crimson ring is not pinned to the plate center.
Labels flip to stay inside the title-safe margin.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SCREEN_W = 1920
SCREEN_H = 1080
SAFE_X = 96
SAFE_Y = 54
CRIMSON = (0xC9, 0x2A, 0x2A)
CRIMSON_HEX = "#C92A2A"
PARCHMENT = (0xE9, 0xE2, 0xD2)
DRAW_IN_SEC = 0.35
FADE_OUT_SEC = 0.25
RING_RADIUS = 18.0
TICK_INNER = 26.0
LABEL_CLEARANCE = 52.0
COURIER_PATH = Path("/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf")

_FONTS: dict[int, ImageFont.ImageFont] = {}


class _PixelAnchor(Protocol):
    x_px: float
    y_px: float


@dataclass(frozen=True)
class ScreenPoint:
    x: float
    y: float


@dataclass(frozen=True)
class LabelBox:
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class CalloutCue:
    anchor_x: float
    anchor_y: float
    caption: str
    lock_on: float
    release: float


@dataclass(frozen=True)
class ProjectedCallout:
    point: ScreenPoint
    label: LabelBox
    caption: str
    alpha: float
    phase: str


def project(anchor_x: float, anchor_y: float, x0: float, y0: float, crop_w: float, crop_h: float) -> ScreenPoint:
    if crop_w <= 0.0 or crop_h <= 0.0:
        raise ValueError("crop size must be positive")
    return ScreenPoint(
        ((anchor_x - x0) / crop_w) * SCREEN_W,
        ((anchor_y - y0) / crop_h) * SCREEN_H,
    )


def project_anchor(anchor: _PixelAnchor, x0: float, y0: float, crop_w: float, crop_h: float) -> ScreenPoint:
    return project(anchor.x_px, anchor.y_px, x0, y0, crop_w, crop_h)


def unproject(point: ScreenPoint, x0: float, y0: float, crop_w: float, crop_h: float) -> tuple[float, float]:
    return (
        x0 + (point.x / SCREEN_W) * crop_w,
        y0 + (point.y / SCREEN_H) * crop_h,
    )


def safe_label_x(x: float, width: float) -> float:
    limit = SCREEN_W - SAFE_X - width
    if limit < SAFE_X:
        raise ValueError("label wider than the safe width")
    return min(max(x, SAFE_X), limit)


def safe_label_y(y: float, height: float) -> float:
    limit = SCREEN_H - SAFE_Y - height
    if limit < SAFE_Y:
        raise ValueError("label taller than the safe height")
    return min(max(y, SAFE_Y), limit)


def place_label(point: ScreenPoint, width: float = 220.0, height: float = 36.0) -> LabelBox:
    """Prefer above and to the right. Flip down or left when that side crosses the margin."""
    x = point.x + LABEL_CLEARANCE
    y = point.y - height - LABEL_CLEARANCE
    if y < SAFE_Y:
        y = point.y + LABEL_CLEARANCE
    if x + width > SCREEN_W - SAFE_X:
        x = point.x - LABEL_CLEARANCE - width
    return LabelBox(safe_label_x(x, width), safe_label_y(y, height), width, height)


def tick_arm(t: float) -> float:
    wave = 0.5 + 0.5 * math.sin(math.tau * t)
    return 12.0 + 8.0 * wave


def callout_phase(t: float, lock_on: float, release: float) -> tuple[str, float]:
    if release <= lock_on:
        raise ValueError("release must be after lock-on")
    if t < lock_on or t >= release + FADE_OUT_SEC:
        return "hidden", 0.0
    if t >= release:
        return "fade_out", 1.0 - (t - release) / FADE_OUT_SEC
    if t < lock_on + DRAW_IN_SEC:
        return "draw_in", (t - lock_on) / DRAW_IN_SEC
    return "hold", 1.0


def project_cues(
    cues: list[CalloutCue],
    t: float,
    x0: float,
    y0: float,
    crop_w: float,
    crop_h: float,
) -> list[ProjectedCallout]:
    shown: list[ProjectedCallout] = []
    for cue in cues:
        phase, alpha = callout_phase(t, cue.lock_on, cue.release)
        if phase == "hidden":
            continue
        point = project(cue.anchor_x, cue.anchor_y, x0, y0, crop_w, crop_h)
        caption = cue.caption.upper()
        shown.append(ProjectedCallout(point, place_label(point), caption, alpha, phase))
    return shown


def leader_segment(
    point: ScreenPoint,
    label: LabelBox,
    gap: float = 24.0,
    length: float = 36.0,
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    hit = _ray_enter(point.x, point.y, label)
    if hit is None:
        return None
    enter, ux, uy = hit
    end = min(gap + length, enter - 4.0)
    if end <= gap:
        return None
    return (point.x + ux * gap, point.y + uy * gap), (point.x + ux * end, point.y + uy * end)


def courier_font(size: int = 18) -> ImageFont.ImageFont:
    cached = _FONTS.get(size)
    if cached is not None:
        return cached
    if COURIER_PATH.is_file():
        font = ImageFont.truetype(str(COURIER_PATH), size)
    else:
        font = ImageFont.load_default()
    _FONTS[size] = font
    return font


def render_ring(point: ScreenPoint) -> Image.Image:
    image = Image.new("RGB", (SCREEN_W, SCREEN_H), (0, 0, 0))
    _paste_sprite(image, _mark_sprite(filled=True, arm=0.0, alpha=1.0), point)
    return image


def paint_callout(
    point: ScreenPoint,
    *,
    caption: str = "",
    t: float = 0.0,
    alpha: float = 1.0,
    leader: bool = False,
    base: Image.Image | None = None,
) -> Image.Image:
    image = base.copy() if base is not None else Image.new("RGB", (SCREEN_W, SCREEN_H), (0, 0, 0))
    if alpha <= 0.0:
        return image
    _paste_sprite(image, _mark_sprite(filled=False, arm=tick_arm(t), alpha=alpha), point)
    label = place_label(point)
    if leader:
        segment = leader_segment(point, label)
        if segment is not None:
            ImageDraw.Draw(image).line([segment[0], segment[1]], fill=_scale(CRIMSON, alpha), width=2)
    text = caption.upper()
    if text:
        _stamp_caption(image, label, text, alpha)
    return image


def ring_centroid(image: Image.Image) -> tuple[float, float]:
    rgb = np.asarray(image)
    mask = (rgb[..., 0] > 160) & (rgb[..., 1] < 80) & (rgb[..., 2] < 80)
    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        raise ValueError("no crimson ring")
    return float(xs.mean()), float(ys.mean())


def _mark_sprite(*, filled: bool, arm: float, alpha: float) -> Image.Image:
    size = 101
    center = size // 2
    yy, xx = np.ogrid[0:size, 0:size]
    dist = np.hypot(xx - center, yy - center)
    if filled:
        mask = dist <= RING_RADIUS
    else:
        mask = (dist <= RING_RADIUS) & (dist >= RING_RADIUS - 3.0)
        reach = int(TICK_INNER)
        steps = int(round(arm))
        for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            x0 = center + sx * reach
            y0 = center + sy * reach
            for step in range(steps + 1):
                mask[y0, x0 + sx * step] = True
                mask[y0 + sy * step, x0] = True
    ink = _scale(CRIMSON, alpha)
    rgba = np.zeros((size, size, 4), dtype=np.uint8)
    rgba[mask, 0] = ink[0]
    rgba[mask, 1] = ink[1]
    rgba[mask, 2] = ink[2]
    rgba[mask, 3] = 255
    return Image.fromarray(rgba, "RGBA")


def _paste_sprite(image: Image.Image, sprite: Image.Image, point: ScreenPoint) -> None:
    center = sprite.width // 2
    left = int(round(point.x)) - center
    top = int(round(point.y)) - center
    image.paste(sprite, (left, top), sprite)


def _stamp_caption(image: Image.Image, label: LabelBox, text: str, alpha: float) -> None:
    width = max(1, int(label.width))
    height = max(1, int(label.height))
    plate = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ink = _scale(PARCHMENT, alpha)
    ImageDraw.Draw(plate).text((4, 8), text, fill=(*ink, 255), font=courier_font(18))
    image.paste(plate, (int(label.x), int(label.y)), plate)


def _ray_enter(px: float, py: float, box: LabelBox) -> tuple[float, float, float] | None:
    cx = box.x + box.width / 2.0
    cy = box.y + box.height / 2.0
    dx = cx - px
    dy = cy - py
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return None
    ux, uy = dx / dist, dy / dist
    hits: list[float] = []
    if abs(ux) > 1e-9:
        for edge in (box.x, box.x + box.width):
            travel = (edge - px) / ux
            if travel > 0.0:
                cross = py + uy * travel
                if box.y - 1e-6 <= cross <= box.y + box.height + 1e-6:
                    hits.append(travel)
    if abs(uy) > 1e-9:
        for edge in (box.y, box.y + box.height):
            travel = (edge - py) / uy
            if travel > 0.0:
                cross = px + ux * travel
                if box.x - 1e-6 <= cross <= box.x + box.width + 1e-6:
                    hits.append(travel)
    if not hits:
        return None
    return min(hits), ux, uy


def _scale(color: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
    return (
        int(round(color[0] * alpha)),
        int(round(color[1] * alpha)),
        int(round(color[2] * alpha)),
    )
