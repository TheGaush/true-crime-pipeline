"""Screen-space callouts stay on the anchor, including clamped corners."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src" / "crime_scene_2k"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _SRC / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_call = _load("tc_task146_callout", "callout_projector.py")
_crop = _load("tc_task146_crop_math", "crop_math.py")

_STILL = (2560, 1440)
_EXPECTED = {
    "A1": (307.2, 172.8),
    "J1": (1612.8, 172.8),
    "A10": (307.2, 907.2),
    "J10": (1612.8, 907.2),
    "E5": (960.0, 540.0),
}


def _center(col: str, row: int) -> tuple[float, float]:
    width, height = _STILL
    column = "ABCDEFGHIJ".index(col)
    return (column + 0.5) / 10.0 * width, (row - 0.5) / 10.0 * height


def _window(name: str):
    col, row = name[0], int(name[1:])
    width, height = _STILL
    if name == "E5":
        return _crop.crop_window(width, height, col, row, 2, 2)
    return _crop.crop_window(width, height, col, row, 1, 1, target_zoom=3.2)


def _project_cell(name: str):
    ax, ay = _center(name[0], int(name[1:]))
    window = _window(name)
    point = _call.project(ax, ay, window.x0, window.y0, window.crop_w, window.crop_h)
    return ax, ay, window, point


def _px(found: tuple[float, float], point) -> float:
    return ((found[0] - point.x) ** 2 + (found[1] - point.y) ** 2) ** 0.5


def _inside(label) -> bool:
    return (
        label.x >= _call.SAFE_X
        and label.y >= _call.SAFE_Y
        and label.x + label.width <= 1920 - _call.SAFE_X
        and label.y + label.height <= 1080 - _call.SAFE_Y
    )


def test_five_cells_project_within_one_pixel_and_only_e5_is_centered():
    for name, expected in _EXPECTED.items():
        ax, ay, window, point = _project_cell(name)
        anchor = type("Anchor", (), {"x_px": ax, "y_px": ay})()
        assert _call.project_anchor(anchor, window.x0, window.y0, window.crop_w, window.crop_h) == point
        assert abs(point.x - expected[0]) < 1.0
        assert abs(point.y - expected[1]) < 1.0
        back = _call.unproject(point, window.x0, window.y0, window.crop_w, window.crop_h)
        assert ((back[0] - ax) ** 2 + (back[1] - ay) ** 2) ** 0.5 < 1.0
        centroid = _call.ring_centroid(_call.render_ring(point))
        assert _px(centroid, point) < 1.0
        assert _inside(_call.place_label(point))
        if name == "E5":
            assert window.clamped is False
            assert abs(point.x - 960.0) <= 0.5
            assert abs(point.y - 540.0) <= 0.5
        else:
            assert window.clamped is True
            assert abs(point.x - 960.0) > 1.0
            assert abs(point.y - 540.0) > 1.0
            assert abs(centroid[0] - 960.0) > 1.0 or abs(centroid[1] - 540.0) > 1.0


def test_module_does_not_hardcode_the_plate_center():
    source = (_SRC / "callout_projector.py").read_text(encoding="utf8")
    assert "960" not in source
    assert "540" not in source
    assert _call.CRIMSON_HEX == "#C92A2A"
    assert _call.CRIMSON == (0xC9, 0x2A, 0x2A)


def test_near_corner_label_flips_down_and_right():
    point = _call.ScreenPoint(120.0, 70.0)
    label = _call.place_label(point)
    assert _inside(label)
    assert label.x >= point.x
    assert label.y >= point.y
    top_right = _call.place_label(_call.ScreenPoint(1800.0, 80.0))
    assert _inside(top_right)
    assert top_right.x + top_right.width <= 1800.0


def test_multi_hop_uses_the_crop_at_that_instant():
    cues = [
        _call.CalloutCue(128.0, 72.0, "entry door", lock_on=0.0, release=2.0),
        _call.CalloutCue(1152.0, 648.0, "table", lock_on=2.25, release=6.0),
    ]
    fading = _call.project_cues(cues, 2.10, 100.0, 40.0, 800.0, 450.0)
    assert len(fading) == 1
    assert fading[0].phase == "fade_out"
    assert fading[0].caption == "ENTRY DOOR"
    assert abs(fading[0].alpha - (1.0 - 0.10 / _call.FADE_OUT_SEC)) < 1e-9
    assert fading[0].point == _call.project(128.0, 72.0, 100.0, 40.0, 800.0, 450.0)
    assert fading[0].point != _call.project(128.0, 72.0, 0.0, 0.0, 800.0, 450.0)
    arriving = _call.project_cues(cues, 2.30, 500.0, 200.0, 900.0, 506.25)
    assert len(arriving) == 1
    assert arriving[0].phase == "draw_in"
    assert arriving[0].caption == "TABLE"
    assert abs(arriving[0].alpha - (0.05 / _call.DRAW_IN_SEC)) < 1e-9
    assert arriving[0].point == _call.project(1152.0, 648.0, 500.0, 200.0, 900.0, 506.25)
    assert _inside(arriving[0].label)
    assert _call.tick_arm(0.25) > _call.tick_arm(0.0)


def test_painted_ring_centroid_tracks_the_anchor():
    for name in ("A1", "J10", "E5"):
        _ax, _ay, _window, point = _project_cell(name)
        image = _call.paint_callout(point, caption="entry door", t=0.25, alpha=1.0, leader=False)
        assert _px(_call.ring_centroid(image), point) < 1.0
        assert image.getpixel((int(round(point.x)), int(round(point.y)))) == (0, 0, 0)
        label = _call.place_label(point)
        stamp = image.crop((int(label.x), int(label.y), int(label.x + label.width), int(label.y + label.height)))
        assert np.any(np.asarray(stamp) != 0)
    corner = _project_cell("A1")[3]
    plate = _call.paint_callout(corner, caption="door", leader=False)
    assert plate.getpixel((960, 540)) == (0, 0, 0)
    assert _call.courier_font(18).getname()[0] == "Liberation Mono"
    segment = _call.leader_segment(corner, _call.place_label(corner))
    assert segment is not None
    for end in segment:
        assert 0.0 <= end[0] < 1920.0
        assert 0.0 <= end[1] < 1080.0
