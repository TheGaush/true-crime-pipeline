"""Spatial anchor validation against synthetic clean and corrupt stills."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from pydantic import ValidationError

from crime_scene_2k.anchor_loader import (
    OUTPUT_FRAME,
    AnchorBoundsError,
    AnchorInput,
    BakedGridError,
    Missing2KAssetError,
    load_anchors,
    load_plate,
)

PARCHMENT = (0xE9, 0xE2, 0xD2)


def _still(path: Path, size: tuple[int, int] = (2560, 1440), grid: bool = False, dark_row: bool = False) -> None:
    image = Image.new("RGB", size, PARCHMENT)
    if grid or dark_row:
        draw = ImageDraw.Draw(image)
        if grid:
            for index in range(1, 10):
                x = int(round(index * size[0] / 10))
                y = int(round(index * size[1] / 10))
                draw.line([(x, 0), (x, size[1])], fill=(0, 0, 0))
                draw.line([(0, y), (size[0], y)], fill=(0, 0, 0))
        else:
            y = int(round(size[1] / 10))
            draw.line([(0, y), (size[0], y)], fill=(0, 0, 0))
    image.save(path)


def _cell(col: str, row: int, width: int, height: int) -> tuple[float, float]:
    return ((ord(col) - ord("A") + 0.5) / 10) * width, ((row - 1 + 0.5) / 10) * height


def test_derives_cell_center_and_leaves_the_png_untouched(tmp_path: Path):
    path = tmp_path / "clean.png"
    _still(path)
    before = path.read_bytes()
    record = {"col": "E", "row": 5, "span_cols": 2, "span_rows": 1, "target_zoom": 2.2}
    anchors = load_anchors(str(path), [record])
    assert path.read_bytes() == before
    assert len(anchors) == 1
    assert anchors[0].grid_cell == "E5"
    assert anchors[0].span_cols == 2
    assert abs(anchors[0].x_px - (4.5 / 10) * 2560) < 1e-6
    assert abs(anchors[0].y_px - (4.5 / 10) * 1440) < 1e-6
    assert record == {"col": "E", "row": 5, "span_cols": 2, "span_rows": 1, "target_zoom": 2.2}


def test_accepts_locked_part1_record_and_keeps_provided_pixels(tmp_path: Path):
    path = tmp_path / "plate.png"
    _still(path, (2048, 1152))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    raw = {
        "anchor_id": "ep_synth_anchor_000",
        "episode_id": "ep_synth",
        "still_2k_id": "ep_synth_still",
        "clue_name": "entryway",
        "cited_fact_id": "fact_clue",
        "grid_cell": "A1",
        "span_cols": 1.0,
        "span_rows": 4.5,
        "x_px": 102,
        "y_px": 58,
        "target_zoom": 2.5,
        "travel_axis": "STATIC",
        "lock_status": "LOCKED",
        "locked_by": "agent2_grid_lock",
        "locked_at": 1795392000,
        "still_asset_sha256": digest,
    }
    fixture = tmp_path / "spatial_anchors.json"
    fixture.write_text(json.dumps([raw]), encoding="utf8")
    plate = load_plate(str(path), json.loads(fixture.read_text(encoding="utf8")))
    assert (plate.output_width, plate.output_height) == OUTPUT_FRAME
    assert plate.source_sha256 == digest
    anchor = plate.anchors[0]
    assert anchor.col == "A"
    assert anchor.row == 1
    assert anchor.x_px == 102
    assert anchor.y_px == 58
    assert anchor.span_rows == 4.5
    assert anchor.anchor_id == "ep_synth_anchor_000"


def test_non_16_9_uses_the_actual_still_and_a_1080p_frame(tmp_path: Path):
    path = tmp_path / "wide.png"
    _still(path, (2560, 1600))
    plate = load_plate(path.as_posix(), [{"col": "J", "row": 10, "span_cols": 1, "span_rows": 1, "target_zoom": 3.8}])
    assert (plate.output_width, plate.output_height) == (1920, 1080)
    assert plate.width_px == 2560
    assert plate.height_px == 1600
    assert plate.cell_width_px == 256
    assert plate.cell_height_px == 160
    x_px, y_px = _cell("J", 10, 2560, 1600)
    assert abs(plate.anchors[0].x_px - x_px) < 1e-6
    assert abs(plate.anchors[0].y_px - y_px) < 1e-6
    assert plate.anchors[0].target_zoom == 3.8


def test_derives_the_cell_from_pixel_centers(tmp_path: Path):
    path = tmp_path / "pixels.png"
    _still(path)
    x_px, y_px = _cell("E", 5, 2560, 1440)
    anchors = load_anchors(str(path), [{"x_px": x_px, "y_px": y_px, "span_cols": 1, "span_rows": 1}])
    assert anchors[0].col == "E"
    assert anchors[0].row == 5
    assert anchors[0].x_px == x_px
    assert anchors[0].target_zoom == 1.6


def test_accepts_edges_and_one_cell_of_tolerance(tmp_path: Path):
    path = tmp_path / "edges.png"
    _still(path)
    derived_x, derived_y = _cell("A", 1, 2560, 1440)
    cell = 2560 / 10
    inside = load_anchors(
        str(path),
        [
            {"col": "A", "row": 1, "span_cols": 1, "span_rows": 1, "x_px": 0, "y_px": 0, "target_zoom": 1.0},
            {
                "col": "A",
                "row": 1,
                "span_cols": 10,
                "span_rows": 1,
                "x_px": derived_x + cell,
                "y_px": derived_y,
                "target_zoom": 1.6,
            },
            {"col": "J", "row": 10, "span_cols": 1, "span_rows": 10, "x_px": 2560, "y_px": 1440, "target_zoom": 3.8},
        ],
    )
    assert [item.grid_cell for item in inside] == ["A1", "A1", "J10"]
    assert inside[1].x_px == derived_x + cell
    with pytest.raises(AnchorBoundsError):
        load_anchors(
            str(path),
            [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1, "x_px": derived_x + cell + 1, "y_px": derived_y}],
        )


def test_rejects_low_resolution_missing_empty_and_corrupt_before_decode(tmp_path: Path, monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("OpenCV decoded a still that should have failed first")

    monkeypatch.setattr("crime_scene_2k.anchor_loader.cv2.imdecode", _boom)
    small = tmp_path / "small.png"
    _still(small, (1280, 720))
    short = tmp_path / "short.png"
    _still(short, (1919, 1080))
    flat = tmp_path / "flat.png"
    _still(flat, (2560, 1079))
    for path in (small, short, flat):
        with pytest.raises(AnchorBoundsError):
            load_anchors(str(path), [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1}])
    missing = tmp_path / "gone.png"
    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    garbage = tmp_path / "garbage.png"
    garbage.write_bytes(b"not a png")
    truncated = tmp_path / "truncated.png"
    truncated.write_bytes(b"\x89PNG\r\n\x1a\n")
    for path in (missing, empty, garbage, truncated):
        with pytest.raises(Missing2KAssetError):
            load_anchors(str(path), [])


def test_rejects_a_baked_grid_and_keeps_one_dark_line(tmp_path: Path):
    gridded = tmp_path / "grid.png"
    _still(gridded, grid=True)
    before = gridded.read_bytes()
    with pytest.raises(BakedGridError):
        load_anchors(str(gridded), [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1}])
    assert gridded.read_bytes() == before
    odd = tmp_path / "odd.png"
    _still(odd, (2560, 1600), grid=True)
    with pytest.raises(BakedGridError):
        load_anchors(str(odd), [{"grid_cell": "E5", "span_cols": 1, "span_rows": 1}])
    lined = tmp_path / "line.png"
    _still(lined, dark_row=True)
    anchors = load_anchors(str(lined), [{"col": "E", "row": 5, "span_cols": 1, "span_rows": 1}])
    assert anchors[0].col == "E"


def test_rejects_out_of_bounds_inconsistent_and_bad_zoom(tmp_path: Path):
    path = tmp_path / "clean.png"
    _still(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1, "x_px": 2000, "y_px": 100}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1, "x_px": -1, "y_px": 10}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "J", "row": 10, "span_cols": 1, "span_rows": 1, "x_px": 2561, "y_px": 10}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "K", "row": 1, "span_cols": 1, "span_rows": 1}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "A", "row": 0, "span_cols": 1, "span_rows": 1}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "A", "row": 1, "span_cols": 0.5, "span_rows": 1}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 11, "target_zoom": 4}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"col": "E", "row": 5, "grid_cell": "A1", "span_cols": 1, "span_rows": 1}])
    with pytest.raises(AnchorBoundsError):
        load_anchors(str(path), [{"span_cols": 1, "span_rows": 1}])
    with pytest.raises(Missing2KAssetError):
        load_anchors(
            str(path),
            [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1, "still_asset_sha256": "ab" * 32}],
        )
    plate = load_plate(
        str(path),
        [{"grid_cell": "B2", "span_cols": 2, "span_rows": 2, "target_zoom": 1.0, "still_asset_sha256": digest, "lock_status": "LOCKED"}],
    )
    assert plate.anchors[0].grid_cell == "B2"
    native = tmp_path / "hd.png"
    _still(native, (1920, 1080))
    assert load_anchors(str(native), [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1}])[0].col == "A"


def test_pydantic_schema_accepts_the_locked_fields_and_rejects_the_rest():
    good = AnchorInput.model_validate(
        {
            "col": "j",
            "row": 10,
            "span_cols": 10,
            "span_rows": 1,
            "x_px": 10,
            "y_px": 10,
            "target_zoom": 1.0,
            "lock_status": "LOCKED",
        }
    )
    assert good.col == "J"
    assert good.row == 10
    assert good.target_zoom == 1.0
    for payload in (
        {"col": "K", "row": 1},
        {"grid_cell": "A11"},
        {"grid_cell": "A0"},
        {"col": "A", "row": 1, "span_cols": 0},
        {"col": "A", "row": 1, "target_zoom": 3.81},
        {"col": "A", "row": 1, "lock_status": "DRAFT"},
        {"col": "A", "row": 1, "span_cols": True},
    ):
        with pytest.raises(ValidationError):
            AnchorInput.model_validate(payload)


def test_package_exports_the_loader():
    import crime_scene_2k

    assert crime_scene_2k.OUTPUT_FRAME == (1920, 1080)
    assert crime_scene_2k.load_anchors is load_anchors
    assert issubclass(crime_scene_2k.Missing2KAssetError, FileNotFoundError)
