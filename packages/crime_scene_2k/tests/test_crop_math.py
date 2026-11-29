"""Corner clamps, narrow caps, tall spans, and wide spans."""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "crime_scene_2k" / "crop_math.py"
_SPEC = importlib.util.spec_from_file_location("tc_task145_crop_math", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_crop = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _crop
_SPEC.loader.exec_module(_crop)

WIDTH = 2560
HEIGHT = 1440


def test_one_by_one_span_caps_at_3_8():
    window = _crop.crop_window(WIDTH, HEIGHT, "E", 5, 1, 1)
    window.assert_inside(WIDTH, HEIGHT)
    assert window.zoom == _crop.ZOOM_MAX
    assert abs((window.crop_w / window.crop_h) - (16 / 9)) < 1e-4
    assert window.crop_w == pytest.approx(WIDTH / _crop.ZOOM_MAX)


def test_tall_one_by_four_uses_the_smaller_zoom():
    window = _crop.crop_window(WIDTH, HEIGHT, "C", 4, 1, 4)
    window.assert_inside(WIDTH, HEIGHT)
    # Column zoom would be 8.0. The row span plus a 25% margin is 2.0.
    assert window.zoom == pytest.approx(2.0)
    span_h = (4 / 10) * HEIGHT * 1.25
    assert window.crop_h == pytest.approx(span_h)
    assert window.zoom < _crop.ZOOM_MAX


def test_wide_span_floors_at_1_6():
    five_by_three = _crop.crop_window(WIDTH, HEIGHT, "E", 5, 5, 3)
    five_by_three.assert_inside(WIDTH, HEIGHT)
    assert five_by_three.zoom == _crop.ZOOM_MIN
    assert five_by_three.crop_w == pytest.approx((5 / 10) * WIDTH * 1.25)

    six_by_four = _crop.crop_window(WIDTH, HEIGHT, "E", 5, 6, 4)
    six_by_four.assert_inside(WIDTH, HEIGHT)
    assert six_by_four.zoom == _crop.ZOOM_MIN
    assert six_by_four.crop_w == pytest.approx(WIDTH / _crop.ZOOM_MIN)


def test_center_cell_keeps_the_anchor_in_the_middle():
    window = _crop.crop_window(WIDTH, HEIGHT, "E", 5, 2, 2)
    window.assert_inside(WIDTH, HEIGHT)
    assert _crop.ZOOM_MIN <= window.zoom <= _crop.ZOOM_MAX
    assert window.clamped is False
    assert window.x0 + window.crop_w / 2 == pytest.approx((4 + 0.5) / 10 * WIDTH)
    assert window.y0 + window.crop_h / 2 == pytest.approx((5 - 1 + 0.5) / 10 * HEIGHT)


def test_four_corners_stay_inside_without_changing_zoom():
    center = _crop.crop_window(WIDTH, HEIGHT, "E", 5, 1, 1, target_zoom=3.2)
    for col, row in (("A", 1), ("J", 1), ("A", 10), ("J", 10)):
        window = _crop.crop_window(WIDTH, HEIGHT, col, row, 1, 1, target_zoom=3.2)
        window.assert_inside(WIDTH, HEIGHT)
        assert window.clamped is True
        assert window.zoom == pytest.approx(3.2)
        assert window.zoom == pytest.approx(center.zoom)
        assert window.crop_w == pytest.approx(center.crop_w)
        assert window.crop_h == pytest.approx(center.crop_h)
        column = _crop.COLS.index(col)
        anchor_x = (column + 0.5) / 10 * WIDTH
        anchor_y = (row - 1 + 0.5) / 10 * HEIGHT
        assert window.x0 <= anchor_x <= window.x0 + window.crop_w
        assert window.y0 <= anchor_y <= window.y0 + window.crop_h


def test_a1_pixel_center_clamps_to_the_origin():
    window = _crop.crop_window(WIDTH, HEIGHT, "A", 1, 1, 1, x_px=100, y_px=60, target_zoom=3.2)
    window.assert_inside(WIDTH, HEIGHT)
    assert window.x0 == 0.0
    assert window.y0 == 0.0
    assert window.zoom == pytest.approx(3.2)
    assert window.clamped is True
    assert abs((window.x0 + window.crop_w / 2) - 100) > 1
    assert 0.0 <= 100 <= window.crop_w
    assert 0.0 <= 60 <= window.crop_h


def test_smaller_still_keeps_a_540px_crop_and_logs_upscale(caplog):
    caplog.set_level(logging.INFO, logger="crime_scene_2k.crop_math")
    window = _crop.crop_window(2048, 1152, "E", 5, 1, 1)
    window.assert_inside(2048, 1152)
    assert window.crop_w == pytest.approx(540.0)
    assert window.zoom == pytest.approx(2048 / 540)
    assert window.zoom < _crop.ZOOM_MAX
    assert window.upscale_factor == pytest.approx(1920 / 540)
    assert window.upscale_factor > 1.0
    text = " ".join(record.message for record in caplog.records)
    assert "upscale factor" in text
    assert "under 720" in text


def test_target_zoom_outside_the_safe_range_is_not_used():
    overridden = _crop.crop_window(WIDTH, HEIGHT, "E", 5, 1, 4, target_zoom=2.4)
    assert overridden.zoom == pytest.approx(2.4)
    ignored = _crop.crop_window(WIDTH, HEIGHT, "E", 5, 1, 4, target_zoom=9.0)
    assert ignored.zoom == pytest.approx(2.0)
