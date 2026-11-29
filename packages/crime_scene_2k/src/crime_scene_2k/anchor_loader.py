"""Read-only loader for Part 1's pre-locked spatial anchors.

The clean 2K still is never rewritten, and this module does not infer
coordinates or touch the Part 1 ledger. A missing pixel center is the
cell center ``((index + 0.5) / 10) * size``. The delivery frame stays
1920x1080; cell size always comes from the still's own width and height.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
COLS = "ABCDEFGHIJ"
GRID = 10
MIN_WIDTH = 1920
MIN_HEIGHT = 1080
OUTPUT_FRAME = (1920, 1080)
ZOOM_MIN = 1.0
ZOOM_MAX = 3.8
SPAN_MIN = 1.0
SPAN_MAX = 10.0
_CELL = re.compile(r"^([A-J])([1-9]|10)$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_HAIRLINE_DELTA = 18
_HAIRLINE_COVERAGE = 0.8
_GRID_LINE_HITS = 6


class AnchorBoundsError(ValueError):
    """Anchor geometry or still resolution is outside the locked contract."""


class Missing2KAssetError(FileNotFoundError):
    """The clean still is missing, empty, or not a readable PNG."""


class BakedGridError(ValueError):
    """A 10x10 grid is burned into the clean still instead of an inspection copy."""


class AnchorInput(BaseModel):
    """Geometry fields from a pre-locked ``spatial_anchors`` record.

    Part 1 stores ``grid_cell``. Callers may also pass ``col`` and ``row``.
    Extra ledger fields are ignored. Image bounds are checked after the
    still is measured.
    """

    model_config = ConfigDict(extra="ignore")

    anchor_id: str | None = None
    col: str | None = None
    row: int | None = None
    grid_cell: str | None = None
    span_cols: float = SPAN_MIN
    span_rows: float = SPAN_MIN
    x_px: float | None = None
    y_px: float | None = None
    target_zoom: float = 1.6
    lock_status: str | None = None
    still_asset_sha256: str | None = None

    @field_validator("anchor_id", "lock_status", "still_asset_sha256", mode="before")
    @classmethod
    def _blank_string_is_missing(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            text = value.strip()
            return text or None
        return value

    @field_validator("col", mode="before")
    @classmethod
    def _column(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("col must be a letter A-J")
        text = value.strip().upper()
        if not text:
            return None
        if text not in COLS:
            raise ValueError("col must be A-J")
        return text

    @field_validator("row", mode="before")
    @classmethod
    def _row(cls, value: object) -> int | None:
        if value is None:
            return None
        number = _real(value, "row")
        if not number.is_integer():
            raise ValueError("row must be an integer 1-10")
        row = int(number)
        if not 1 <= row <= GRID:
            raise ValueError("row must be 1-10")
        return row

    @field_validator("grid_cell", mode="before")
    @classmethod
    def _grid_cell(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("grid_cell must match [A-J][1-9] or [A-J]10")
        text = value.strip().upper()
        if not text:
            return None
        if _CELL.fullmatch(text) is None:
            raise ValueError("grid_cell must match [A-J][1-9] or [A-J]10")
        return text

    @field_validator("span_cols", "span_rows", mode="before")
    @classmethod
    def _span(cls, value: object) -> float:
        number = float(_real(value, "span"))
        if not SPAN_MIN <= number <= SPAN_MAX:
            raise ValueError("span must be inside 1..10")
        return number

    @field_validator("x_px", "y_px", mode="before")
    @classmethod
    def _pixel(cls, value: object) -> float | None:
        if value is None:
            return None
        return float(_real(value, "pixel"))

    @field_validator("target_zoom", mode="before")
    @classmethod
    def _zoom(cls, value: object) -> float:
        number = float(_real(value, "target_zoom"))
        if not ZOOM_MIN <= number <= ZOOM_MAX:
            raise ValueError("target_zoom must be inside 1.0..3.8")
        return number

    @field_validator("lock_status")
    @classmethod
    def _locked(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value != "LOCKED":
            raise ValueError("spatial anchor must be LOCKED")
        return value

    @field_validator("still_asset_sha256")
    @classmethod
    def _sha(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.lower()
        if _SHA.fullmatch(text) is None:
            raise ValueError("still_asset_sha256 must be 64 hex characters")
        return text


@dataclass(frozen=True)
class SpatialAnchor:
    anchor_id: str
    col: str
    row: int
    span_cols: float
    span_rows: float
    x_px: float
    y_px: float
    target_zoom: float
    grid_cell: str = ""


@dataclass(frozen=True)
class LoadedPlate:
    """A clean still plus the anchors that point into it."""

    width_px: int
    height_px: int
    output_width: int
    output_height: int
    cell_width_px: float
    cell_height_px: float
    source_sha256: str
    anchors: tuple[SpatialAnchor, ...]


def load_anchors(image_path: str, records: list[dict]) -> list[SpatialAnchor]:
    """Validate ``records`` against the clean PNG at ``image_path``."""

    return list(load_plate(image_path, records).anchors)


def load_plate(image_path: str, records: Sequence[Mapping[str, object]] | Sequence[dict]) -> LoadedPlate:
    """Read one clean still and return its locked anchors.

    Missing, empty, and unreadable PNGs fail before OpenCV allocates a
    frame. Width below 1920 or height below 1080 raises ``AnchorBoundsError``.
    """

    path = Path(image_path)
    data = _read_png_bytes(path)
    width, height = _png_size(path, data)
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        raise AnchorBoundsError(f"still {width}x{height} is below {MIN_WIDTH}x{MIN_HEIGHT}")
    frame = _decode_png(path, data)
    decoded_h, decoded_w = frame.shape[:2]
    if decoded_w != width or decoded_h != height:
        raise Missing2KAssetError(f"PNG dimensions do not match the decoded still {path}")
    _reject_baked_grid(frame)
    if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
        raise AnchorBoundsError("records must be a list of spatial anchors")
    anchors: list[SpatialAnchor] = []
    hashes: list[str] = []
    for index, record in enumerate(records):
        anchor, digest = _one(record, width, height, index)
        anchors.append(anchor)
        if digest is not None:
            hashes.append(digest)
    source_sha256 = hashlib.sha256(data).hexdigest()
    if any(item != source_sha256 for item in hashes):
        raise Missing2KAssetError(f"still bytes do not match still_asset_sha256 for {path}")
    output_w, output_h = OUTPUT_FRAME
    return LoadedPlate(
        width_px=width,
        height_px=height,
        output_width=output_w,
        output_height=output_h,
        cell_width_px=width / GRID,
        cell_height_px=height / GRID,
        source_sha256=source_sha256,
        anchors=tuple(anchors),
    )


def _read_png_bytes(path: Path) -> bytes:
    if not path.is_file():
        raise Missing2KAssetError(f"missing 2K still {path}")
    data = path.read_bytes()
    if len(data) == 0:
        raise Missing2KAssetError(f"empty 2K still {path}")
    if not data.startswith(PNG_MAGIC):
        raise Missing2KAssetError(f"not a PNG: {path}")
    return data


def _png_size(path: Path, data: bytes) -> tuple[int, int]:
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise Missing2KAssetError(f"corrupt PNG {path}")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0:
        raise Missing2KAssetError(f"corrupt PNG dimensions in {path}")
    return width, height


def _decode_png(path: Path, data: bytes) -> np.ndarray:
    encoded = np.frombuffer(data, dtype=np.uint8).copy()
    frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if frame is None or frame.size == 0:
        raise Missing2KAssetError(f"unreadable PNG {path}")
    return frame


def _reject_baked_grid(frame: np.ndarray) -> None:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape[:2]
    vertical = 0
    horizontal = 0
    for index in range(1, GRID):
        if _hairline(gray, axis="x", index=index, width=width, height=height):
            vertical += 1
        if _hairline(gray, axis="y", index=index, width=width, height=height):
            horizontal += 1
    if vertical >= _GRID_LINE_HITS and horizontal >= _GRID_LINE_HITS:
        raise BakedGridError("still contains a baked 10 by 10 grid")


def _hairline(gray: np.ndarray, *, axis: str, index: int, width: int, height: int) -> bool:
    if axis == "x":
        pos = min(width - 1, max(0, int(round(index * width / GRID))))
        line = gray[:, pos].astype(np.int16)
        left = gray[:, max(0, pos - 2)].astype(np.int16)
        right = gray[:, min(width - 1, pos + 2)].astype(np.int16)
        darker = (left - line >= _HAIRLINE_DELTA) & (right - line >= _HAIRLINE_DELTA)
    else:
        pos = min(height - 1, max(0, int(round(index * height / GRID))))
        line = gray[pos, :].astype(np.int16)
        above = gray[max(0, pos - 2), :].astype(np.int16)
        below = gray[min(height - 1, pos + 2), :].astype(np.int16)
        darker = (above - line >= _HAIRLINE_DELTA) & (below - line >= _HAIRLINE_DELTA)
    return bool(np.mean(darker) >= _HAIRLINE_COVERAGE)


def _one(
    record: object,
    width: int,
    height: int,
    index: int,
) -> tuple[SpatialAnchor, str | None]:
    if not isinstance(record, Mapping):
        raise AnchorBoundsError(f"anchor {index} must be an object")
    try:
        parsed = AnchorInput.model_validate(dict(record))
    except ValidationError as exc:
        raise AnchorBoundsError(f"anchor {index} failed schema validation: {exc}") from exc

    col, row = _cell(parsed, width, height, index)
    derived_x = (COLS.index(col) + 0.5) / GRID * width
    derived_y = (row - 1 + 0.5) / GRID * height
    x_px = derived_x if parsed.x_px is None else parsed.x_px
    y_px = derived_y if parsed.y_px is None else parsed.y_px
    if x_px < 0 or x_px > width or y_px < 0 or y_px > height:
        raise AnchorBoundsError(f"anchor {index} is outside the still")
    if abs(x_px - derived_x) > (width / GRID) + 1e-6:
        raise AnchorBoundsError(f"anchor {index} x_px disagrees with column {col}")
    if abs(y_px - derived_y) > (height / GRID) + 1e-6:
        raise AnchorBoundsError(f"anchor {index} y_px disagrees with row {row}")
    anchor = SpatialAnchor(
        anchor_id=parsed.anchor_id or f"a{index}",
        col=col,
        row=row,
        span_cols=parsed.span_cols,
        span_rows=parsed.span_rows,
        x_px=float(x_px),
        y_px=float(y_px),
        target_zoom=parsed.target_zoom,
        grid_cell=f"{col}{row}",
    )
    return anchor, parsed.still_asset_sha256


def _cell(parsed: AnchorInput, width: int, height: int, index: int) -> tuple[str, int]:
    col = parsed.col
    row = parsed.row
    if parsed.grid_cell is not None:
        match = _CELL.fullmatch(parsed.grid_cell)
        if match is None:  # pragma: no cover - schema already rejected this
            raise AnchorBoundsError(f"anchor {index} grid_cell is invalid")
        grid_col, grid_row = match.group(1), int(match.group(2))
        if col is not None and col != grid_col:
            raise AnchorBoundsError(f"anchor {index} col {col} disagrees with {parsed.grid_cell}")
        if row is not None and row != grid_row:
            raise AnchorBoundsError(f"anchor {index} row {row} disagrees with {parsed.grid_cell}")
        col = grid_col
        row = grid_row
    if col is None:
        if parsed.x_px is None:
            raise AnchorBoundsError(f"anchor {index} needs a column or x_px")
        _inside(parsed.x_px, width, index)
        col = COLS[_index_from_pixel(parsed.x_px, width)]
    if row is None:
        if parsed.y_px is None:
            raise AnchorBoundsError(f"anchor {index} needs a row or y_px")
        _inside(parsed.y_px, height, index)
        row = _index_from_pixel(parsed.y_px, height) + 1
    return col, row


def _inside(value: float, size: int, index: int) -> None:
    if value < 0 or value > size:
        raise AnchorBoundsError(f"anchor {index} is outside the still")


def _index_from_pixel(px: float, size: int) -> int:
    if px >= size:
        return GRID - 1
    index = int((px * GRID) // size)
    return min(GRID - 1, max(0, index))


def _real(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number
