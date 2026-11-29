"""Report YouTube overlay-margin collisions. The master video is never opened or rewritten."""

from __future__ import annotations

import math
import os
from typing import NamedTuple

import cv2
import numpy as np

SAMPLE_FRACTIONS = (0.25, 0.5, 0.75)
MARGIN_SIDES = ("bottom", "top", "left", "right")

# Bottom 10 percent, top 6 percent, outer 5 percent left, outer 6 percent right.
_BOTTOM_START = 0.90
_TOP_END = 0.06
_LEFT_END = 0.05
_RIGHT_START = 0.94

# Evidence crimson #C92A2A. Tolerance stays well clear of parchment and ink.
CALLOUT_RGB = (0xC9, 0x2A, 0x2A)
_CALLOUT_TOLERANCE = 28
_CALLOUT_MIN_PIXELS = 160

_CONTRAST_MIN = 4.5
_CANNY_LOW = 80
_CANNY_HIGH = 160
_SOBEL_MIN = 40.0
_MIN_STRONG_PIXELS = 80
_MIN_EDGE_ROWS = 6
_MIN_EDGE_COLS = 8
_MORPH = np.ones((5, 5), np.uint8)

FOIA_ENGINE = "FOIA_REAL_FOOTAGE"


class ZoneHit(NamedTuple):
    """One margin collision: (scene_id, margin_side, timestamp_sec)."""

    scene_id: str
    margin_side: str
    timestamp_sec: float


def sample_timestamps(duration_sec: float, start_sec: float = 0.0) -> tuple[float, float, float]:
    """Return the 0.25, 0.5, and 0.75 marks of a scene, in seconds."""
    duration = float(duration_sec)
    start = float(start_sec)
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration_sec must be positive")
    if not math.isfinite(start):
        raise ValueError("start_sec must be finite")
    return tuple(start + duration * fraction for fraction in SAMPLE_FRACTIONS)


def scan_frame(
    rgb: np.ndarray,
    scene_id: str,
    timestamp_sec: float,
    exempt_safe_zone_foia: bool = False,
    visual_engine: str | None = None,
) -> list[ZoneHit]:
    """Scan one RGB frame. FOIA footage, including a burned-in bodycam stamp, is exempt."""
    if _is_foia(visual_engine, exempt_safe_zone_foia):
        return []
    frame = _as_rgb(rgb)
    height, width = frame.shape[:2]
    when = float(timestamp_sec)
    hits: list[ZoneHit] = []
    for side, band in _margin_bands(frame, height, width):
        if _crimson_callout(band) or _glyph_strokes(band):
            hits.append(ZoneHit(str(scene_id), side, when))
    return hits


def scan_scene(scene: dict, frames) -> list[ZoneHit]:
    """Sample one scene at 0.25, 0.5, and 0.75 of its duration.

    `frames` is a timestamp callback, a mapping of those timestamps to RGB
    frames, or three RGB frames in that order. A filesystem path is refused.
    """
    scene_id = str(scene["scene_id"])
    engine = scene.get("visual_engine")
    exempt = _is_foia(engine, bool(scene.get("exempt_safe_zone_foia", False)))
    times = sample_timestamps(scene["duration_sec"], scene.get("start_sec", 0.0))
    if exempt:
        return []
    hits: list[ZoneHit] = []
    for timestamp, frame in _iter_sampled_frames(frames, times):
        hits.extend(
            scan_frame(
                frame,
                scene_id,
                timestamp,
                exempt_safe_zone_foia=False,
                visual_engine=engine,
            )
        )
    return hits


def _is_foia(visual_engine: str | None, exempt_safe_zone_foia: bool) -> bool:
    return bool(exempt_safe_zone_foia) or visual_engine == FOIA_ENGINE


def _as_rgb(frame: np.ndarray) -> np.ndarray:
    rgb = np.asarray(frame)
    if rgb.ndim == 3 and rgb.shape[2] == 4:
        rgb = rgb[..., :3]
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("frame must be HxWx3 RGB")
    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    if rgb.shape[0] < 8 or rgb.shape[1] < 8:
        raise ValueError("frame is too small to score safe-zone margins")
    return np.ascontiguousarray(rgb)


def _count_below(size: int, fraction: float) -> int:
    """How many leading indices are strictly below `fraction * size`."""
    return int(math.floor(fraction * size - 1e-9)) + 1


def _first_above(size: int, fraction: float) -> int:
    """First index strictly greater than `fraction * size`."""
    return int(math.floor(fraction * size)) + 1


def _margin_bands(frame: np.ndarray, height: int, width: int):
    slices = {
        "bottom": (slice(_first_above(height, _BOTTOM_START), height), slice(0, width)),
        "top": (slice(0, _count_below(height, _TOP_END)), slice(0, width)),
        "left": (slice(0, height), slice(0, _count_below(width, _LEFT_END))),
        "right": (slice(0, height), slice(_first_above(width, _RIGHT_START), width)),
    }
    for side in MARGIN_SIDES:
        rows, cols = slices[side]
        band = frame[rows, cols]
        if band.size == 0:
            continue
        yield side, band


def _crimson_callout(band: np.ndarray) -> bool:
    delta = np.abs(band.astype(np.int16) - np.array(CALLOUT_RGB, dtype=np.int16))
    mask = (np.max(delta, axis=-1) <= _CALLOUT_TOLERANCE).astype(np.uint8)
    if int(mask.sum()) < _CALLOUT_MIN_PIXELS:
        return False
    count, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    if count <= 1:
        return False
    return int(stats[1:, cv2.CC_STAT_AREA].max()) >= _CALLOUT_MIN_PIXELS


def _relative_luminance(rgb: np.ndarray) -> np.ndarray:
    channel = rgb.astype(np.float32) / 255.0
    linear = np.where(channel <= 0.04045, channel / 12.92, ((channel + 0.055) / 1.055) ** 2.4)
    return 0.2126 * linear[..., 0] + 0.7152 * linear[..., 1] + 0.0722 * linear[..., 2]


def _glyph_strokes(band: np.ndarray) -> bool:
    """Crisp high-contrast strokes. Flat fills, gradients, and hairlines are ignored."""
    gray = cv2.cvtColor(band, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, _CANNY_LOW, _CANNY_HIGH)
    if int(np.count_nonzero(edges)) < _MIN_STRONG_PIXELS:
        return False
    magnitude = cv2.magnitude(
        cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3),
    )
    luminance = _relative_luminance(band)
    local_min = cv2.erode(luminance, _MORPH)
    local_max = cv2.dilate(luminance, _MORPH)
    ratios = (local_max + 0.05) / (local_min + 0.05)
    strong = (edges > 0) & (magnitude >= _SOBEL_MIN) & (ratios >= _CONTRAST_MIN)
    rows, cols = np.nonzero(strong)
    if rows.size < _MIN_STRONG_PIXELS:
        return False
    if np.unique(rows).size < _MIN_EDGE_ROWS or np.unique(cols).size < _MIN_EDGE_COLS:
        return False
    return True


def _iter_sampled_frames(frames, times: tuple[float, float, float]):
    if isinstance(frames, (str, bytes, os.PathLike)):
        raise TypeError("the scanner never opens or rewrites a video file")
    if callable(frames):
        return [(timestamp, frames(timestamp)) for timestamp in times]
    if isinstance(frames, np.ndarray):
        raise TypeError("frames must be a callback or three RGB frames")
    if isinstance(frames, dict):
        return [(timestamp, _dict_frame(frames, timestamp)) for timestamp in times]
    rows = list(frames)
    if len(rows) != len(times):
        raise ValueError("expected three frames sampled at 0.25, 0.5, and 0.75")
    if rows and isinstance(rows[0], tuple):
        return [(timestamp, row[1]) for timestamp, row in zip(times, rows)]
    return list(zip(times, rows))


def _dict_frame(frames: dict, timestamp: float):
    if timestamp in frames:
        return frames[timestamp]
    for key, frame in frames.items():
        if abs(float(key) - timestamp) <= 1e-4:
            return frame
    raise KeyError(timestamp)
