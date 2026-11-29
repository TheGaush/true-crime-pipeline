"""Margin ticks stay outside the clean still."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest
from PIL import Image

_PATH = Path(__file__).resolve().parents[1] / "src" / "crime_scene_2k" / "margin_grid.py"
_SPEC = importlib.util.spec_from_file_location("tc_task144_margin_grid", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_grid = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _grid
_SPEC.loader.exec_module(_grid)


def _stops(length: int) -> list[int]:
    stops = [int(round(index * length / 10)) for index in range(11)]
    stops[-1] = length
    return stops


def _contrast(fore: tuple[int, int, int], back: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        scaled = value / 255
        if scaled <= 0.04045:
            return scaled / 12.92
        return ((scaled + 0.055) / 1.055) ** 2.4

    def luminance(rgb: tuple[int, int, int]) -> float:
        red, green, blue = (channel(value) for value in rgb)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    lighter = max(luminance(fore), luminance(back))
    darker = min(luminance(fore), luminance(back))
    return (lighter + 0.05) / (darker + 0.05)


def _colors(image: Image.Image) -> set[tuple[int, int, int]]:
    raw = image.tobytes()
    found: set[tuple[int, int, int]] = set()
    for index in range(0, len(raw), 3):
        found.add((raw[index], raw[index + 1], raw[index + 2]))
    return found


def _tile(preview: Image.Image, xy: tuple[int, int]) -> Image.Image:
    """32px window on the label, inset from ticks and from the still."""
    x, y = xy
    return preview.crop((x - 16, y - 16, x + 16, y + 16))


def test_sixteen_by_nine_margin_keeps_the_still_and_the_contrast():
    source = Image.new("RGB", (2560, 1440), (0xE9, 0xE2, 0xD2))
    source.putpixel((0, 0), (1, 2, 3))
    source.putpixel((2559, 1439), (4, 5, 6))
    source.putpixel((1280, 720), (7, 8, 9))
    before = source.tobytes()
    preview = _grid.render_margin_grid(source)
    assert source.tobytes() == before
    assert preview.size == (2560 + 128, 1440 + 128)
    assert preview.getpixel((0, 0)) == (0x1B, 0x1B, 0x1D)
    assert _grid.interior_matches(source, preview)
    inner = preview.crop((64, 64, 64 + 2560, 64 + 1440))
    assert hashlib.sha256(inner.tobytes()).hexdigest() == hashlib.sha256(source.tobytes()).hexdigest()
    assert _contrast(_grid.PARCHMENT, _grid.CHARCOAL) >= 11


def test_column_j_meets_the_edge_when_width_is_not_divisible_by_ten():
    width, height = 2048, 1152
    source = Image.new("RGB", (width, height), (0xE9, 0xE2, 0xD2))
    for index, stop in enumerate(_stops(width)):
        source.putpixel((min(stop, width - 1), 40), (index, 20, 30))
    for index, stop in enumerate(_stops(height)):
        source.putpixel((40, min(stop, height - 1)), (30, index, 20))
    preview = _grid.render_margin_grid(source)
    assert _grid.grid_stops(width) == _stops(width)
    assert _stops(width)[-1] == width
    assert sum(_stops(width)[index + 1] - _stops(width)[index] for index in range(10)) == width
    assert _grid.interior_matches(source, preview)
    right = _grid.MARGIN + width
    bottom = _grid.MARGIN + height
    assert preview.getpixel((right, 2)) == _grid.HAIRLINE
    assert preview.getpixel((2, bottom)) == _grid.HAIRLINE
    assert preview.getpixel((_grid.MARGIN + _stops(width)[1], _grid.MARGIN - 1)) == _grid.PARCHMENT
    assert preview.getpixel((_grid.MARGIN - 1, _grid.MARGIN + _stops(height)[3])) == _grid.PARCHMENT
    assert preview.getpixel((right - 1, _grid.MARGIN + 40)) == source.getpixel((width - 1, 40))
    assert preview.getpixel((_grid.MARGIN + 40, bottom - 1)) == source.getpixel((40, height - 1))


def test_labels_are_distinct_and_confined_to_the_margin():
    width, height = 1920, 1080
    source = Image.new("RGB", (width, height), (2, 3, 4))
    preview = _grid.render_margin_grid(source)
    assert _grid.interior_matches(source, preview)
    tiles: dict[tuple[str, str], Image.Image] = {}
    for text, xy, band in _grid.label_placements(width, height):
        tile = _tile(preview, xy)
        colors = _colors(tile)
        assert _grid.PARCHMENT in colors
        assert colors <= {_grid.PARCHMENT, _grid.CHARCOAL}
        side = "horizontal" if band in {"top", "bottom"} else "vertical"
        tiles[(text, side)] = tile
    letters = [tiles[(letter, "horizontal")] for letter in "ABCDEFGHIJ"]
    assert len({tile.tobytes() for tile in letters}) == 10
    numbers = [tiles[(str(index), "vertical")] for index in range(1, 11)]
    assert len({tile.tobytes() for tile in numbers}) == 10
    placed = {(text, band): xy for text, xy, band in _grid.label_placements(width, height)}
    assert _tile(preview, placed[("A", "top")]).tobytes() == _tile(preview, placed[("A", "bottom")]).tobytes()
    assert _tile(preview, placed[("1", "left")]).tobytes() == _tile(preview, placed[("1", "right")]).tobytes()


def test_rgba_interior_matches_rgb_channels(tmp_path: Path):
    source = Image.new("RGBA", (1920, 1080), (8, 9, 10, 128))
    source.putpixel((10, 10), (11, 12, 13, 0))
    preview = _grid.render_margin_grid(source)
    assert _grid.interior_matches(source, preview)
    path = tmp_path / "plate.png"
    source.save(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    written = _grid.write_preview(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    assert written.size == (1920 + 128, 1080 + 128)
    saved = tmp_path / "plate_grid_preview.png"
    assert saved.is_file()
    with Image.open(saved) as image:
        assert image.size == written.size
        assert image.tobytes() == written.tobytes()


def test_write_preview_refuses_to_replace_the_source(tmp_path: Path):
    source = Image.new("RGB", (2048, 1152), (0xE9, 0xE2, 0xD2))
    source.putpixel((3, 4), (9, 8, 7))
    path = tmp_path / "clean.png"
    source.save(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    dest = tmp_path / "nested" / "clean_grid_preview.png"
    preview = _grid.write_preview(path, dest)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    assert dest.is_file()
    assert preview.size == (2048 + 128, 1152 + 128)
    assert _grid.interior_matches(source, preview)
    with pytest.raises(ValueError, match="must not replace"):
        _grid.write_preview(path, path)
    alias = tmp_path / "alias.png"
    alias.symlink_to(path)
    with pytest.raises(ValueError, match="must not replace"):
        _grid.write_preview(path, alias)


def test_optional_footprint_and_crop_box_touch_only_the_copy(tmp_path: Path):
    width, height = 2000, 1000
    source = Image.new("RGB", (width, height), (5, 6, 7))
    path = tmp_path / "clean.png"
    source.save(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    bare = _grid.render_margin_grid(source)
    assert _grid.interior_matches(source, bare)
    preview = _grid.render_margin_grid(
        source,
        footprints=[{"col": "B", "row": 2, "span_cols": 2, "span_rows": 1}],
        crop_boxes=[{"x": 100, "y": 80, "width": 40, "height": 20}],
    )
    xs = _stops(width)
    ys = _stops(height)
    assert preview.getpixel((_grid.MARGIN + xs[1], _grid.MARGIN + ys[1])) == _grid.PARCHMENT
    assert preview.getpixel((_grid.MARGIN + xs[1] + 4, _grid.MARGIN + ys[1] + 4)) == (5, 6, 7)
    assert preview.getpixel((_grid.MARGIN + 100, _grid.MARGIN + 80)) == _grid.CRIMSON
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    _grid.write_preview(
        path,
        tmp_path / "clean_grid_preview.png",
        footprints=[{"col": "J", "row": 10, "span_cols": 1, "span_rows": 1}],
    )
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    with pytest.raises(ValueError, match="span leaves"):
        _grid.render_margin_grid(source, footprints=[{"col": "J", "row": 1, "span_cols": 2, "span_rows": 1}])
    with pytest.raises(ValueError, match="inside the still"):
        _grid.render_margin_grid(source, crop_boxes=[{"x": 0, "y": 0, "width": width + 1, "height": 10}])

