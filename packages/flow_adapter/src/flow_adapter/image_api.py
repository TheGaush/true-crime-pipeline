"""Offline Gemini image adapter for clean 2K stills and room-locked edits.

The transport is injected. ``OfflineMockTransport`` paints plates locally.
This module does not open a socket, read an API key, or spend.
"""

from __future__ import annotations

import copy
import hashlib
import io
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

MIN_WIDTH = 2048
MIN_HEIGHT = 1152
SSIM_MIN = 0.85
IMAGE_SIZE = "2K"
ASPECT_RATIO = "16:9"
DEFAULT_MODEL = "gemini-image"
API_NAME = "gemini_image_api"

PARCHMENT = (233, 226, 210)
INK = (27, 27, 29)
SLATE = (58, 79, 102)
AMBER = (184, 134, 11)
SHADOW = (48, 52, 58)

LAW12_SUFFIX = (
    "Law 12 documentary charcoal and ink on warm parchment. "
    "No crimson blood. No photorealistic human faces. "
    "No baked-in text. No 10x10 grid markings."
)
LOCK_RETRY_TEXT = (
    "Retry: the previous edit moved the room. "
    "Restore walls and furniture outside the clue. "
    "Keep image_size 2K."
)

UNDER_MIN_WIDTH = "UNDER_MIN_WIDTH"
UNDER_MIN_HEIGHT = "UNDER_MIN_HEIGHT"
ASPECT_NOT_16_9 = "ASPECT_NOT_16_9"
CRIMSON_BLOOD = "CRIMSON_BLOOD"
PHOTOREALISTIC_FACE = "PHOTOREALISTIC_FACE"
BAKED_IN_TEXT = "BAKED_IN_TEXT"
BAKED_IN_GRID = "BAKED_IN_GRID"
ROOM_GEOMETRY_RETRY = "ROOM_GEOMETRY_RETRY"

_RESOLUTION_CODES = (UNDER_MIN_WIDTH, UNDER_MIN_HEIGHT, ASPECT_NOT_16_9)
_CRIMSON_CLUSTER = 35
_GLYPH_MIN_RUNS = 6
_GLYPH_MAX_MEDIAN_RUN = 6
_GLYPH_MIN_SPAN = 20
_GLYPH_MIN_ROWS = 5
_GLYPH_MIN_VARIATION = 0.01
_INK_DELTA = 40


class ImageApiError(RuntimeError):
    pass


class ImageResolutionError(ImageApiError):
    def __init__(self, codes: tuple[str, ...], width: int, height: int) -> None:
        super().__init__(f"{width}x{height} refused ({', '.join(codes)})")
        self.codes = codes
        self.width = width
        self.height = height


class ImageSafetyError(ImageApiError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RoomLockError(ImageApiError):
    def __init__(self, score: float) -> None:
        super().__init__(f"outside-quadrant SSIM {score:.3f} is below {SSIM_MIN:.2f}")
        self.ssim = score


@dataclass(frozen=True)
class StillResult:
    image: Image.Image
    width: int
    height: int
    ssim: float | None
    warning: str | None
    path: str | None
    payloads: tuple[dict, ...]


def generate_clean_2k_still(
    prompt: str,
    case_bible: Mapping[str, object],
    transport=None,
) -> StillResult:
    """Generate one charcoal-parchment plate at ``image_size='2K'``."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt is required")
    if not isinstance(case_bible, Mapping):
        raise TypeError("case_bible must be a mapping")
    transport = transport or OfflineMockTransport()
    payload = build_generate_payload(prompt, case_bible)
    image, payloads = _fetch_2k(lambda body: transport.generate(body), payload)
    _reject(image)
    path = _write_png(image, case_bible.get("output_path"))
    return StillResult(image, image.width, image.height, None, None, path, tuple(payloads))


def edit_still_multiturn(
    base_image_path: str | Path,
    edit_instruction: str,
    seed: int,
    transport=None,
) -> StillResult:
    """Edit one saved plate without re-rolling the room outside the clue."""
    if not isinstance(edit_instruction, str) or not edit_instruction.strip():
        raise ValueError("edit_instruction is required")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise TypeError("seed must be an int")
    path = Path(base_image_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    with Image.open(path) as handle:
        base = handle.convert("RGB")
    _reject(base)
    transport = transport or OfflineMockTransport()
    payload = build_edit_payload(path, edit_instruction, seed, base)
    image, payloads = _fetch_2k(lambda body: transport.edit(body, base), payload)
    _reject(image)
    score = outside_quadrant_ssim(base, image)
    warning = None
    if score < SSIM_MIN:
        retry = _lock_retry_payload(payload)
        image = _as_image(transport.edit(copy.deepcopy(retry), base))
        payloads.append(copy.deepcopy(retry))
        _reject(image)
        score = outside_quadrant_ssim(base, image)
        if score < SSIM_MIN:
            raise RoomLockError(score)
        warning = ROOM_GEOMETRY_RETRY
    return StillResult(image, image.width, image.height, score, warning, None, tuple(payloads))


def build_generate_payload(prompt: str, case_bible: Mapping[str, object]) -> dict:
    model = str(case_bible.get("model_id") or DEFAULT_MODEL)
    config: dict = {
        "response_modalities": ["IMAGE"],
        "image_config": _image_config(),
    }
    if "seed" in case_bible and case_bible["seed"] is not None:
        config["seed"] = _require_seed(case_bible["seed"])
    return {
        "api": API_NAME,
        "model": model,
        "contents": [
            {"role": "user", "parts": [{"text": _plate_prompt(prompt, case_bible)}]},
        ],
        "generation_config": config,
    }


def build_edit_payload(
    base_image_path: str | Path,
    edit_instruction: str,
    seed: int,
    base: Image.Image,
) -> dict:
    return {
        "api": API_NAME,
        "model": DEFAULT_MODEL,
        "contents": [
            {
                "role": "user",
                "parts": [{"text": "Locked charcoal-parchment plate. Do not redraw the room."}],
            },
            {
                "role": "model",
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": "image/png",
                            "path": str(Path(base_image_path)),
                            "sha256": pixel_sha256(base),
                        }
                    }
                ],
            },
            {"role": "user", "parts": [{"text": _edit_prompt(edit_instruction)}]},
        ],
        "generation_config": {
            "response_modalities": ["IMAGE"],
            "seed": int(seed),
            "image_config": _image_config(),
        },
    }


def charcoal_plate(width: int = 2560, height: int = 1440) -> Image.Image:
    """Parchment room with thick masses. No text, grid, blood, or face."""
    image = Image.new("RGB", (width, height), PARCHMENT)
    draw = ImageDraw.Draw(image)
    draw.rectangle(
        [int(width * 0.06), int(height * 0.08), int(width * 0.18), int(height * 0.92)],
        fill=INK,
    )
    draw.rectangle(
        [int(width * 0.78), int(height * 0.10), int(width * 0.90), int(height * 0.46)],
        fill=SLATE,
    )
    draw.rectangle(
        [int(width * 0.30), int(height * 0.62), int(width * 0.58), int(height * 0.88)],
        fill=SHADOW,
    )
    draw.rectangle(
        [int(width * 0.22), int(height * 0.14), int(width * 0.28), int(height * 0.22)],
        fill=AMBER,
    )
    return image


def isolate_clue(image: Image.Image, seed: int) -> Image.Image:
    """Paint a chair inside the upper-right quadrant. The other three stay put."""
    edited = image.copy()
    draw = ImageDraw.Draw(edited)
    width, height = edited.size
    nudge = (int(seed) % 5) * 2
    x0 = int(width * 0.56) + nudge
    y0 = int(height * 0.20) + nudge
    x1 = int(width * 0.66) + nudge
    y1 = int(height * 0.42) + nudge
    back = max(4, (x1 - x0) // 4)
    draw.rectangle([x0, y0, x0 + back, y1], fill=INK)
    seat_top = y1 - max(4, (y1 - y0) // 5)
    draw.rectangle([x0, seat_top, x1, y1], fill=SLATE)
    return edited


def pixel_sha256(image: Image.Image) -> str:
    rgb = image.convert("RGB")
    digest = hashlib.sha256(rgb.tobytes())
    digest.update(str(rgb.size).encode("ascii"))
    return digest.hexdigest()


def audit_still(image: Image.Image) -> tuple[str, ...]:
    """Resolution and Law 12 codes. An empty tuple is a plate that can be saved."""
    rgb = np.asarray(image.convert("RGB"))
    codes = list(_resolution_codes(image.width, image.height))
    if _crimson_cluster(rgb) >= _CRIMSON_CLUSTER:
        codes.append(CRIMSON_BLOOD)
    if _has_face(rgb):
        codes.append(PHOTOREALISTIC_FACE)
    if _text_band(rgb):
        codes.append(BAKED_IN_TEXT)
    if _has_10x10_grid(rgb):
        codes.append(BAKED_IN_GRID)
    return tuple(codes)


def outside_quadrant_ssim(base: Image.Image, edited: Image.Image) -> float:
    """Lowest SSIM among the three quadrants that are not the edit target.

    The target is the quadrant whose pixels moved the most. A clue that stays
    inside one quadrant leaves the other three at 1.
    """
    left = np.asarray(base.convert("L"), dtype=np.float64)
    right = np.asarray(edited.convert("L"), dtype=np.float64)
    if left.shape != right.shape or left.size == 0:
        return 0.0
    height, width = left.shape
    mid_y, mid_x = height // 2, width // 2
    slices = (
        (slice(0, mid_y), slice(0, mid_x)),
        (slice(0, mid_y), slice(mid_x, width)),
        (slice(mid_y, height), slice(0, mid_x)),
        (slice(mid_y, height), slice(mid_x, width)),
    )
    scores = [_ssim(left[ys, xs], right[ys, xs]) for ys, xs in slices]
    target = min(range(4), key=scores.__getitem__)
    outside = [score for index, score in enumerate(scores) if index != target]
    return float(min(outside))


class OfflineMockTransport:
    """Local painter. ``generate`` and ``edit`` never leave the process."""

    def generate(self, payload: Mapping[str, object]) -> Image.Image:
        _require_2k_payload(payload)
        return charcoal_plate()

    def edit(self, payload: Mapping[str, object], base: Image.Image) -> Image.Image:
        _require_2k_payload(payload)
        seed = _payload_seed(payload)
        return isolate_clue(base, seed)


def _plate_prompt(prompt: str, case_bible: Mapping[str, object]) -> str:
    palette = str(case_bible.get("palette") or "charcoal-parchment")
    return (
        f"{prompt.strip()}\n"
        f"Palette: {palette}. Atmospheric charcoal-parchment crime-scene plate, 16:9.\n"
        f"{LAW12_SUFFIX}"
    )


def _edit_prompt(edit_instruction: str) -> str:
    return (
        f"{edit_instruction.strip()}\n"
        "Keep the room geometry locked. Change only the named clue and its light.\n"
        f"{LAW12_SUFFIX}"
    )


def _image_config() -> dict[str, str]:
    return {"aspect_ratio": ASPECT_RATIO, "image_size": IMAGE_SIZE}


def _lock_retry_payload(payload: Mapping[str, object]) -> dict:
    retry = copy.deepcopy(payload)
    retry["contents"] = list(retry["contents"]) + [
        {"role": "user", "parts": [{"text": LOCK_RETRY_TEXT}]},
    ]
    retry["generation_config"]["image_config"]["image_size"] = IMAGE_SIZE
    return retry


def _fetch_2k(fetch: Callable, payload: dict) -> tuple[Image.Image, list[dict]]:
    sent: list[dict] = []

    def deliver(body: dict) -> Image.Image:
        sent.append(copy.deepcopy(body))
        return _as_image(fetch(copy.deepcopy(body)))

    image = deliver(payload)
    if _resolution_codes(image.width, image.height):
        retry = copy.deepcopy(payload)
        retry["generation_config"]["image_config"]["image_size"] = IMAGE_SIZE
        image = deliver(retry)
    return image, sent


def _reject(image: Image.Image) -> None:
    codes = audit_still(image)
    resolution = tuple(code for code in codes if code in _RESOLUTION_CODES)
    if resolution:
        raise ImageResolutionError(resolution, image.width, image.height)
    safety = next((code for code in codes if code not in _RESOLUTION_CODES), None)
    if safety:
        raise ImageSafetyError(safety)


def _resolution_codes(width: int, height: int) -> tuple[str, ...]:
    codes: list[str] = []
    if width < MIN_WIDTH:
        codes.append(UNDER_MIN_WIDTH)
    if height < MIN_HEIGHT:
        codes.append(UNDER_MIN_HEIGHT)
    if abs(width * 9 - height * 16) > max(width, height) // 50:
        codes.append(ASPECT_NOT_16_9)
    return tuple(codes)


def _require_seed(seed: object) -> int:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise TypeError("seed must be an int")
    return seed


def _payload_seed(payload: Mapping[str, object]) -> int:
    config = payload.get("generation_config")
    if not isinstance(config, Mapping) or "seed" not in config:
        raise ImageApiError("edit payload is missing seed")
    return _require_seed(config["seed"])


def _require_2k_payload(payload: Mapping[str, object]) -> None:
    config = payload.get("generation_config")
    if not isinstance(config, Mapping):
        raise ImageApiError("payload is not an explicit 2K 16:9 image request")
    image_config = config.get("image_config")
    if not isinstance(image_config, Mapping):
        raise ImageApiError("payload is not an explicit 2K 16:9 image request")
    if image_config.get("image_size") != IMAGE_SIZE or image_config.get("aspect_ratio") != ASPECT_RATIO:
        raise ImageApiError("payload is not an explicit 2K 16:9 image request")


def _as_image(value: object) -> Image.Image:
    if isinstance(value, Image.Image):
        return value.convert("RGB")
    if isinstance(value, (bytes, bytearray)):
        with Image.open(io.BytesIO(value)) as handle:
            return handle.convert("RGB")
    if isinstance(value, np.ndarray):
        array = np.ascontiguousarray(value[..., :3])
        return Image.fromarray(array, mode="RGB")
    raise ImageApiError("transport returned no image")


def _write_png(image: Image.Image, output_path: object) -> str | None:
    if not output_path:
        return None
    dest = Path(str(output_path))
    dest.parent.mkdir(parents=True, exist_ok=True)
    image.save(dest, format="PNG")
    return str(dest)


def _ssim(left: np.ndarray, right: np.ndarray) -> float:
    if left.size == 0 or right.size == 0 or left.shape != right.shape:
        return 0.0
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    mu_left = float(left.mean())
    mu_right = float(right.mean())
    var_left = float(left.var())
    var_right = float(right.var())
    cov = float(((left - mu_left) * (right - mu_right)).mean())
    numerator = (2 * mu_left * mu_right + c1) * (2 * cov + c2)
    denominator = (mu_left**2 + mu_right**2 + c1) * (var_left + var_right + c2)
    return numerator / denominator


def _luma(rgb: np.ndarray) -> np.ndarray:
    return (
        rgb[..., 0].astype(np.int16) * 54
        + rgb[..., 1].astype(np.int16) * 183
        + rgb[..., 2].astype(np.int16) * 19
    ) >> 8


def _crimson_cluster(rgb: np.ndarray) -> int:
    red = rgb[..., 0].astype(np.int16)
    green = rgb[..., 1].astype(np.int16)
    blue = rgb[..., 2].astype(np.int16)
    mask = (red > 140) & ((red - np.maximum(green, blue)) > 55) & ((red - green) > 55) & (green < 100)
    return _largest_component(mask)


def _has_face(rgb: np.ndarray) -> bool:
    skin = _skin_mask(rgb)
    labels, count = _label(skin)
    if count == 0:
        return False
    luma = _luma(rgb)
    for index in range(1, count + 1):
        ys, xs = np.nonzero(labels == index)
        if ys.size < 160:
            continue
        y0, y1 = int(ys.min()), int(ys.max())
        x0, x1 = int(xs.min()), int(xs.max())
        box_h = y1 - y0 + 1
        box_w = x1 - x0 + 1
        if box_h < 22 or box_w < 18:
            continue
        ratio = box_h / box_w
        if ratio < 0.75 or ratio > 2.4 or ys.size / (box_h * box_w) < 0.5:
            continue
        roi_luma = luma[y0 : y1 + 1, x0 : x1 + 1]
        roi_skin = labels[y0 : y1 + 1, x0 : x1 + 1] == index
        dark = (roi_luma < 55) & ~roi_skin
        if dark.shape[0] < 3 or dark.shape[1] < 3:
            continue
        dark = dark.copy()
        dark[0, :] = False
        dark[-1, :] = False
        dark[:, 0] = False
        dark[:, -1] = False
        upper_h = max(1, int(round(box_h * 0.62)))
        if not _separated_eyes(_blobs(dark[:upper_h]), box_w, box_h):
            continue
        if any(area >= 4 for _y, _x, area in _blobs(dark[box_h // 2 :])):
            return True
    return False


def _skin_mask(rgb: np.ndarray) -> np.ndarray:
    hue, sat, val = _hsv(rgb)
    return (hue >= 2) & (hue <= 22) & (sat >= 45) & (sat <= 175) & (val >= 80) & (val <= 230)


def _hsv(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    red = rgb[..., 0].astype(np.int32)
    green = rgb[..., 1].astype(np.int32)
    blue = rgb[..., 2].astype(np.int32)
    vmax = np.maximum(np.maximum(red, green), blue)
    vmin = np.minimum(np.minimum(red, green), blue)
    diff = vmax - vmin
    sat = np.zeros(red.shape, dtype=np.int32)
    nonzero = vmax > 0
    sat[nonzero] = (diff[nonzero] * 255) // vmax[nonzero]
    hue = np.zeros(red.shape, dtype=np.int32)
    active = diff > 0
    safe = np.maximum(diff, 1)
    red_peak = active & (vmax == red)
    green_peak = active & ~red_peak & (vmax == green)
    blue_peak = active & ~red_peak & ~green_peak
    red_hue = _trunc_div((green - blue) * 60, safe)
    red_hue = np.where(red_hue < 0, red_hue + 360, red_hue)
    hue[red_peak] = red_hue[red_peak] // 2
    hue[green_peak] = (_trunc_div((blue - red) * 60, safe) + 120)[green_peak] // 2
    hue[blue_peak] = (_trunc_div((red - green) * 60, safe) + 240)[blue_peak] // 2
    return hue, sat, vmax


def _trunc_div(numer: np.ndarray, denom: np.ndarray) -> np.ndarray:
    numer_i = numer.astype(np.int32, copy=False)
    denom_i = denom.astype(np.int32, copy=False)
    sign = np.sign(numer_i).astype(np.int32)
    return sign * (np.abs(numer_i) // denom_i)


def _blobs(mask: np.ndarray) -> list[tuple[float, float, int]]:
    labels, count = _label(mask)
    blobs: list[tuple[float, float, int]] = []
    for index in range(1, count + 1):
        ys, xs = np.nonzero(labels == index)
        if ys.size < 4:
            continue
        blobs.append((float(ys.mean()), float(xs.mean()), int(ys.size)))
    return blobs


def _separated_eyes(blobs: list[tuple[float, float, int]], box_w: int, box_h: int) -> bool:
    for index, (y1, x1, _area) in enumerate(blobs):
        for y2, x2, _area2 in blobs[index + 1 :]:
            if abs(x1 - x2) >= 0.15 * box_w and abs(y1 - y2) <= 0.35 * box_h:
                return True
    return False


def _text_band(rgb: np.ndarray) -> bool:
    height, width = rgb.shape[:2]
    if height < _GLYPH_MIN_ROWS or width < _GLYPH_MIN_SPAN:
        return False
    luma = _luma(rgb)
    median = np.median(luma, axis=1)
    ink = np.abs(luma.astype(np.float32) - median[:, None]) >= _INK_DELTA
    glyph = np.fromiter((_glyph_row(ink[y]) for y in range(height)), dtype=bool, count=height)
    y = 0
    while y < height:
        if not glyph[y]:
            y += 1
            continue
        start = y
        while y < height and glyph[y]:
            y += 1
        if y - start >= _GLYPH_MIN_ROWS and _band_varies(ink[start:y]):
            return True
    return False


def _glyph_row(row: np.ndarray) -> bool:
    if not bool(row.any()):
        return False
    padded = np.concatenate((np.array([False]), row, np.array([False])))
    starts = np.flatnonzero(~padded[:-1] & padded[1:])
    ends = np.flatnonzero(padded[:-1] & ~padded[1:])
    lengths = ends - starts
    if lengths.size < _GLYPH_MIN_RUNS or float(np.median(lengths)) > _GLYPH_MAX_MEDIAN_RUN:
        return False
    idx = np.flatnonzero(row)
    span = int(idx[-1] - idx[0] + 1)
    if span < _GLYPH_MIN_SPAN:
        return False
    return int(row.sum()) < row.size * 0.45


def _band_varies(rows: np.ndarray) -> bool:
    """Row-to-row change inside the ink columns.

    A caption on a 2048-wide plate is only a few dozen pixels across. Scoring
    the whole row hides that change in the empty parchment.
    """
    if rows.shape[0] < 2:
        return False
    used = rows.any(axis=0)
    if int(used.sum()) < _GLYPH_MIN_SPAN:
        return False
    band = rows[:, used]
    changes = [(band[i] != band[i + 1]).mean() for i in range(band.shape[0] - 1)]
    return float(np.mean(changes)) > _GLYPH_MIN_VARIATION


def _has_10x10_grid(rgb: np.ndarray) -> bool:
    gray = _luma(rgb)
    height, width = gray.shape
    vertical = _line_centers(gray, axis=1)
    horizontal = _line_centers(gray, axis=0)
    return _regular_tenths(vertical, width) and _regular_tenths(horizontal, height)


def _line_centers(gray: np.ndarray, axis: int) -> list[float]:
    data = gray if axis == 1 else gray.T
    length, span = data.shape
    offset = 3
    if span <= offset * 2 + 1 or length < 8:
        return []
    mid = data[:, offset:-offset].astype(np.int16)
    left = data[:, : span - 2 * offset].astype(np.int16)
    right = data[:, 2 * offset :].astype(np.int16)
    thin = (np.abs(mid - left) >= 20) & (np.abs(mid - right) >= 20)
    hits = np.flatnonzero(thin.mean(axis=0) >= 0.75) + offset
    return _cluster_centers(hits, max_gap=3)


def _cluster_centers(positions: np.ndarray, max_gap: int) -> list[float]:
    if positions.size == 0:
        return []
    groups: list[list[int]] = [[int(positions[0])]]
    for raw in positions[1:]:
        pos = int(raw)
        if pos - groups[-1][-1] <= max_gap:
            groups[-1].append(pos)
        else:
            groups.append([pos])
    return [sum(group) / len(group) for group in groups]


def _regular_tenths(centers: list[float], size: int) -> bool:
    if len(centers) < 8:
        return False
    gaps = np.diff(np.asarray(centers, dtype=np.float64))
    expected = size / 10.0
    if expected < 1:
        return False
    median = float(np.median(gaps))
    if abs(median - expected) / expected > 0.12:
        return False
    return float(np.std(gaps)) / expected <= 0.12


def _label(mask: np.ndarray) -> tuple[np.ndarray, int]:
    height, width = mask.shape
    labels = np.zeros((height, width), dtype=np.int32)
    count = 0
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if labels[y0, x0] != 0:
            continue
        count += 1
        stack = [(int(y0), int(x0))]
        labels[y0, x0] = count
        while stack:
            y, x = stack.pop()
            y_lo = y - 1 if y else 0
            y_hi = y + 2 if y + 1 < height else height
            x_lo = x - 1 if x else 0
            x_hi = x + 2 if x + 1 < width else width
            window = mask[y_lo:y_hi, x_lo:x_hi]
            labeled = labels[y_lo:y_hi, x_lo:x_hi]
            fresh = window & (labeled == 0)
            if not fresh.any():
                continue
            local_y, local_x = np.nonzero(fresh)
            labeled[fresh] = count
            for ny, nx in zip(local_y.tolist(), local_x.tolist()):
                stack.append((y_lo + ny, x_lo + nx))
    return labels, count


def _largest_component(mask: np.ndarray) -> int:
    if mask.size == 0 or not bool(mask.any()):
        return 0
    labels, count = _label(mask)
    if count == 0:
        return 0
    sizes = np.bincount(labels.ravel())
    return int(sizes[1:].max())
