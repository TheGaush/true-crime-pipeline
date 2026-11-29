"""Span-based zoom and an edge-clamped 16:9 crop window.

The zoom is the smaller of the column and row zooms. Each axis sizes the
crop from the span plus a 25% margin, then the result is held inside
[1.6, 3.8] and, when the still is wide enough, at a crop of at least 540px.
The window stays 16:9. Hitting the image edge shifts the window and does
not change that zoom.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

ZOOM_MIN = 1.6
ZOOM_MAX = 3.8
MARGIN = 1.25
GRID = 10.0
OUTPUT_WIDTH = 1920.0
MIN_CROP_W = 540.0
PREFERRED_CROP_W = 720.0
COLS = "ABCDEFGHIJ"

LOGGER = logging.getLogger("crime_scene_2k.crop_math")


class CropMathError(ValueError):
    pass


@dataclass(frozen=True)
class CropWindow:
    x0: float
    y0: float
    crop_w: float
    crop_h: float
    zoom: float
    clamped: bool
    upscale_factor: float

    def assert_inside(self, width: float, height: float) -> None:
        if not (0.0 <= self.x0 <= self.x0 + self.crop_w <= width + 1e-6):
            raise CropMathError("crop leaves the still horizontally")
        if not (0.0 <= self.y0 <= self.y0 + self.crop_h <= height + 1e-6):
            raise CropMathError("crop leaves the still vertically")
        if abs((self.crop_w / self.crop_h) - (16.0 / 9.0)) > 1e-4:
            raise CropMathError("crop is not 16:9")


def crop_window(
    width: int,
    height: int,
    col: str,
    row: int,
    span_cols: int,
    span_rows: int,
    x_px: float | None = None,
    y_px: float | None = None,
    target_zoom: float | None = None,
) -> CropWindow:
    image_w = _positive(width, "width")
    image_h = _positive(height, "height")
    columns = _span(span_cols, "span_cols")
    rows = _span(span_rows, "span_rows")
    center_x, center_y = _center(image_w, image_h, col, row, x_px, y_px)
    zoom_x, zoom_y = _span_zooms(image_w, image_h, columns, rows)
    zoom = _resolve_zoom(min(zoom_x, zoom_y), target_zoom, _zoom_ceiling(image_w))
    zoom, crop_w, crop_h = _sixteen_nine(image_w, image_h, zoom)
    naive_x = center_x - crop_w / 2.0
    naive_y = center_y - crop_h / 2.0
    x0 = _clamp(naive_x, 0.0, image_w - crop_w)
    y0 = _clamp(naive_y, 0.0, image_h - crop_h)
    upscale = _report_sampling(crop_w)
    window = CropWindow(
        x0,
        y0,
        crop_w,
        crop_h,
        zoom,
        abs(x0 - naive_x) > 1e-6 or abs(y0 - naive_y) > 1e-6,
        upscale,
    )
    window.assert_inside(image_w, image_h)
    return window


def _span_zooms(width: float, height: float, span_cols: float, span_rows: float) -> tuple[float, float]:
    """Return (zoom_x, zoom_y) before the [1.6, 3.8] clamp.

    zoom_x matches crop_w = (span_cols / 10) * W * 1.25. zoom_y is the
    tightest 16:9 zoom that still covers the same margin on the row span,
    so a tall doorway is not clipped on a non-16:9 still.
    """
    zoom_x = 1.0 / ((span_cols / GRID) * MARGIN)
    span_h = (span_rows / GRID) * height * MARGIN
    zoom_y = width / (span_h * 16.0 / 9.0)
    return zoom_x, zoom_y


def _zoom_ceiling(width: float) -> float:
    """Tightest legal zoom. 3.8x is allowed only while crop_w stays >= 540."""
    limited = width / MIN_CROP_W
    if limited <= ZOOM_MIN:
        return ZOOM_MIN
    return min(ZOOM_MAX, limited)


def _resolve_zoom(span_zoom: float, target_zoom: float | None, ceiling: float) -> float:
    zoom = min(ceiling, max(ZOOM_MIN, span_zoom))
    if target_zoom is None:
        return zoom
    if isinstance(target_zoom, bool) or not isinstance(target_zoom, (int, float)) or not math.isfinite(target_zoom):
        raise CropMathError("target_zoom must be a finite number")
    # Override only inside [1.6, 3.8], and never tighter than a 540px crop.
    if ZOOM_MIN <= target_zoom <= ZOOM_MAX:
        return min(ceiling, target_zoom)
    return zoom


def _sixteen_nine(width: float, height: float, zoom: float) -> tuple[float, float, float]:
    crop_w = width / zoom
    crop_h = crop_w * 9.0 / 16.0
    if crop_w <= width + 1e-9 and crop_h <= height + 1e-9:
        return zoom, crop_w, crop_h
    # The chosen zoom cannot hold a 16:9 window inside this still. Tighten
    # it. The later edge clamp only slides the window.
    fitted_w = height * 16.0 / 9.0
    if fitted_w > width:
        raise CropMathError("16:9 crop cannot fit inside the still")
    fitted_zoom = width / fitted_w
    if fitted_zoom > ZOOM_MAX + 1e-6:
        raise CropMathError("16:9 crop cannot fit inside the still at or below 3.8x")
    return fitted_zoom, fitted_w, height


def _report_sampling(crop_w: float) -> float:
    upscale = OUTPUT_WIDTH / crop_w
    if upscale > 1.0:
        LOGGER.info("Lanczos upscale factor %.3f", upscale)
    if crop_w < PREFERRED_CROP_W:
        LOGGER.info("prefer a 2K or 4K source; crop_w %.1f is under 720", crop_w)
    return upscale


def _center(
    width: float,
    height: float,
    col: str,
    row: int,
    x_px: float | None,
    y_px: float | None,
) -> tuple[float, float]:
    if not isinstance(col, str):
        raise CropMathError("col must be A-J")
    column = COLS.find(col.upper())
    if column < 0 or len(col) != 1:
        raise CropMathError("col must be A-J")
    if isinstance(row, bool) or not isinstance(row, int) or not 1 <= row <= 10:
        raise CropMathError("row must be inside 1..10")
    center_x = (column + 0.5) / GRID * width if x_px is None else _finite(x_px, "x_px")
    center_y = (row - 1 + 0.5) / GRID * height if y_px is None else _finite(y_px, "y_px")
    return center_x, center_y


def _span(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise CropMathError(f"{name} must be inside 1..10")
    if not 1 <= float(value) <= 10:
        raise CropMathError(f"{name} must be inside 1..10")
    return float(value)


def _positive(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) <= 0:
        raise CropMathError(f"{name} must be positive")
    return float(value)


def _finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise CropMathError(f"{name} must be a finite number")
    return float(value)


def _clamp(value: float, low: float, high: float) -> float:
    if high < low:
        raise CropMathError("crop is larger than the still")
    return min(high, max(low, value))
