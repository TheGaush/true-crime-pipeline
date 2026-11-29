"""External-margin A-J / 1-10 inspection copy.

Pads a clean still with a 64px charcoal frame and paints column letters,
row numbers, crisp ticks, and 12% hairlines in that frame only. The preview
is a new image. The source PNG is never overwritten.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

MARGIN = 64
CHARCOAL = (0x1B, 0x1B, 0x1D)
PARCHMENT = (0xE9, 0xE2, 0xD2)
CRIMSON = (0xC9, 0x2A, 0x2A)
HAIRLINE_OPACITY = 0.12
TICK = 14
COLUMNS = "ABCDEFGHIJ"

_FONT: ImageFont.ImageFont | None = None


def hairline_rgb() -> tuple[int, int, int]:
    """Parchment at 12% over solid charcoal. The margin is flat, so this is exact."""
    keep = 1.0 - HAIRLINE_OPACITY
    return tuple(
        int(round(base * keep + ink * HAIRLINE_OPACITY))
        for base, ink in zip(CHARCOAL, PARCHMENT, strict=True)
    )


HAIRLINE = hairline_rgb()


def grid_stops(length: int) -> list[int]:
    """Source-space boundaries ``round(i * length / 10)`` for ``i`` in 0..10.

    Each stop is rounded on its own, and the last stop is the far edge.
    Repeating a truncated step (``204px`` ten times on a ``2048px`` still)
    would leave an 8px gap before column J.
    """
    if length < 1:
        raise ValueError("image dimension must be positive")
    stops = [int(round(index * length / 10)) for index in range(11)]
    stops[-1] = length
    return stops


def label_font() -> ImageFont.ImageFont:
    """Largest default face that keeps 'W' and '10' inside the 64px margin."""
    global _FONT
    if _FONT is not None:
        return _FONT
    chosen: ImageFont.ImageFont = ImageFont.load_default()
    for size in (26, 22, 18, 16, 14):
        try:
            candidate = ImageFont.load_default(size)
        except TypeError:
            break
        samples = [*COLUMNS, "10"]
        boxes = [candidate.getbbox(text) for text in samples]
        width = max(box[2] - box[0] for box in boxes)
        height = max(box[3] - box[1] for box in boxes)
        if width <= MARGIN - 12 and height <= MARGIN - 12:
            chosen = candidate
            break
    _FONT = chosen
    return chosen


def label_placements(width: int, height: int) -> list[tuple[str, tuple[int, int], str]]:
    """Canvas centers for A-J on the top and bottom, and 1-10 on both sides."""
    columns = grid_stops(width)
    rows = grid_stops(height)
    placed: list[tuple[str, tuple[int, int], str]] = []
    for index, letter in enumerate(COLUMNS):
        x = MARGIN + int(round((columns[index] + columns[index + 1]) / 2))
        placed.append((letter, (x, MARGIN // 2), "top"))
        placed.append((letter, (x, MARGIN + height + MARGIN // 2), "bottom"))
    for index in range(10):
        y = MARGIN + int(round((rows[index] + rows[index + 1]) / 2))
        label = str(index + 1)
        placed.append((label, (MARGIN // 2, y), "left"))
        placed.append((label, (MARGIN + width + MARGIN // 2, y), "right"))
    return placed


def render_margin_grid(
    source: Image.Image,
    footprints: Sequence[Mapping[str, object]] | None = None,
    crop_boxes: Sequence[Mapping[str, object]] | None = None,
) -> Image.Image:
    """Return a new inspection image. ``source`` is not mutated.

    Footprints and crop boxes are optional overlays on the copy. With neither
    argument, every interior pixel matches ``source`` converted to RGB.
    """
    width, height = source.size
    if width < 1 or height < 1:
        raise ValueError("image dimension must be positive")
    plate = source.convert("RGB")
    canvas = Image.new("RGB", (width + MARGIN * 2, height + MARGIN * 2), CHARCOAL)
    canvas.paste(plate, (MARGIN, MARGIN))
    _paint_margin_marks(canvas, width, height)
    if canvas.crop((MARGIN, MARGIN, MARGIN + width, MARGIN + height)).tobytes() != plate.tobytes():
        raise RuntimeError("grid marks entered the clean still")
    if footprints or crop_boxes:
        _paint_overlays(canvas, width, height, footprints or (), crop_boxes or ())
    return canvas


def write_preview(
    source_path: str | Path,
    dest_path: str | Path | None = None,
    *,
    footprints: Sequence[Mapping[str, object]] | None = None,
    crop_boxes: Sequence[Mapping[str, object]] | None = None,
) -> Image.Image:
    """Write ``*_grid_preview.png`` beside the still, or to ``dest_path``.

    Refuses to replace the clean source, and checks its bytes after the write.
    """
    source = Path(source_path).resolve()
    dest = Path(dest_path).resolve() if dest_path is not None else _preview_path(source)
    if _same_file(source, dest):
        raise ValueError("inspection copy must not replace the clean still")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    with Image.open(source) as image:
        image.load()
        preview = render_margin_grid(image, footprints, crop_boxes)
    dest.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=".grid-preview-", suffix=".png", dir=dest.parent)
    os.close(handle)
    temporary = Path(name)
    try:
        preview.save(temporary, format="PNG")
        temporary.replace(dest)
    finally:
        if temporary.exists():
            temporary.unlink()
    after = hashlib.sha256(source.read_bytes()).hexdigest()
    if before != after:
        raise ValueError("clean still changed while writing the inspection copy")
    return preview


def interior_matches(source: Image.Image, preview: Image.Image) -> bool:
    width, height = source.size
    crop = preview.crop((MARGIN, MARGIN, MARGIN + width, MARGIN + height))
    return source.convert("RGB").tobytes() == crop.tobytes()


def _preview_path(source: Path) -> Path:
    return source.with_name(f"{source.stem}_grid_preview.png")


def _same_file(source: Path, dest: Path) -> bool:
    if source == dest:
        return True
    return dest.exists() and source.exists() and dest.samefile(source)


def _paint_margin_marks(canvas: Image.Image, width: int, height: int) -> None:
    pixels = canvas.load()
    assert pixels is not None
    right = MARGIN + width
    bottom = MARGIN + height
    for stop in grid_stops(width):
        x = MARGIN + stop
        if x == right:
            _vline(pixels, x, 0, canvas.size[1] - 1, HAIRLINE)
        else:
            _vline(pixels, x, 0, MARGIN - 1, HAIRLINE)
            _vline(pixels, x, bottom, bottom + MARGIN - 1, HAIRLINE)
        _vline(pixels, x, MARGIN - TICK, MARGIN - 1, PARCHMENT)
        _vline(pixels, x, bottom, bottom + TICK - 1, PARCHMENT)
    for stop in grid_stops(height):
        y = MARGIN + stop
        if y == bottom:
            _hline(pixels, y, 0, canvas.size[0] - 1, HAIRLINE)
        else:
            _hline(pixels, y, 0, MARGIN - 1, HAIRLINE)
            _hline(pixels, y, right, right + MARGIN - 1, HAIRLINE)
        _hline(pixels, y, MARGIN - TICK, MARGIN - 1, PARCHMENT)
        _hline(pixels, y, right, right + TICK - 1, PARCHMENT)
    _paint_labels(canvas, width, height)


def _paint_labels(canvas: Image.Image, width: int, height: int) -> None:
    """Stamp solid parchment glyphs. Antialiased edges would match the hairline gray."""
    mask = Image.new("L", canvas.size, 0)
    draw = ImageDraw.Draw(mask)
    font = label_font()
    for text, xy, _band in label_placements(width, height):
        draw.text(xy, text, fill=255, font=font, anchor="mm")
    crisp = mask.point([255 if value >= 128 else 0 for value in range(256)])
    canvas.paste(Image.new("RGB", canvas.size, PARCHMENT), mask=crisp)


def _paint_overlays(
    canvas: Image.Image,
    width: int,
    height: int,
    footprints: Sequence[Mapping[str, object]],
    crop_boxes: Sequence[Mapping[str, object]],
) -> None:
    pixels = canvas.load()
    assert pixels is not None
    for footprint in footprints:
        x0, y0, x1, y1 = _footprint_box(footprint, width, height)
        _outline(pixels, x0, y0, x1, y1, PARCHMENT)
    for box in crop_boxes:
        x0, y0, x1, y1 = _crop_box(box, width, height)
        _outline(pixels, x0, y0, x1, y1, CRIMSON)


def _footprint_box(item: Mapping[str, object], width: int, height: int) -> tuple[int, int, int, int]:
    try:
        col = str(item["col"]).upper()
        row = int(_number(item["row"]))
        span_cols = int(_number(item["span_cols"]))
        span_rows = int(_number(item["span_rows"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("footprint needs col, row, span_cols, span_rows") from exc
    if col not in COLUMNS or not 1 <= row <= 10:
        raise ValueError("footprint cell is outside A-J / 1-10")
    col_index = COLUMNS.index(col)
    row_index = row - 1
    if span_cols < 1 or span_rows < 1 or col_index + span_cols > 10 or row_index + span_rows > 10:
        raise ValueError("footprint span leaves the 10x10 grid")
    xs = grid_stops(width)
    ys = grid_stops(height)
    return xs[col_index], ys[row_index], xs[col_index + span_cols], ys[row_index + span_rows]


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TypeError(f"expected a number, got {value!r}")
    return float(value)


def _crop_box(item: Mapping[str, object], width: int, height: int) -> tuple[int, int, int, int]:
    try:
        x = int(round(_number(item["x"])))
        y = int(round(_number(item["y"])))
        box_w = int(round(_number(item["width"])))
        box_h = int(round(_number(item["height"])))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("crop box needs x, y, width, height") from exc
    if box_w < 1 or box_h < 1 or x < 0 or y < 0 or x + box_w > width or y + box_h > height:
        raise ValueError("crop box must sit inside the still")
    return x, y, x + box_w, y + box_h


def _outline(pixels, x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int]) -> None:
    """1px rectangle on source coordinates. ``x1`` and ``y1`` are exclusive."""
    left = MARGIN + x0
    right = MARGIN + x1 - 1
    top = MARGIN + y0
    bottom = MARGIN + y1 - 1
    _hline(pixels, top, left, right, color)
    _hline(pixels, bottom, left, right, color)
    _vline(pixels, left, top, bottom, color)
    _vline(pixels, right, top, bottom, color)


def _vline(pixels, x: int, y0: int, y1: int, color: tuple[int, int, int]) -> None:
    for y in range(y0, y1 + 1):
        pixels[x, y] = color


def _hline(pixels, y: int, x0: int, x1: int, color: tuple[int, int, int]) -> None:
    for x in range(x0, x1 + 1):
        pixels[x, y] = color
