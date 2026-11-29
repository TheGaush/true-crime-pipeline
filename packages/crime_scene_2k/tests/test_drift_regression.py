"""Pixel-measured 2K callout drift across 20 synthetic layouts.

Each layout renders a high-contrast marker, warps it with the Lanczos
camera, and measures the crimson circle with OpenCV contours. A coarse
directional guess is measured the same way. No preset miss rate is treated
as a result.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import platform
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw

# The package ``__init__`` imports the anchor loader, which needs pydantic.
# These three modules are on main and do not. Load them directly.
_SRC = Path(__file__).resolve().parents[1] / "src" / "crime_scene_2k"


def _load(stem: str) -> ModuleType:
    path = _SRC / f"{stem}.py"
    spec = importlib.util.spec_from_file_location(f"crime_scene_2k.{stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


crop_math = _load("crop_math")
callout_projector = _load("callout_projector")
lanczos_renderer = _load("lanczos_renderer")

SEED = 149
PLATE_W = 2560
PLATE_H = 1440
MARKER_RADIUS = 40
DISCLAIMER = "ILLUSTRATIVE RECONSTRUCTION — NOT CRIME SCENE PHOTO"
REPO = Path(__file__).resolve().parents[3]
BENCHMARK_NAME = "2k_spatial_localization.json"

# name, column, row, span_cols, span_rows, coarse phrase a directional prompt would carry
LAYOUTS: tuple[tuple[str, str, int, int, int, str], ...] = (
    ("A1", "A", 1, 1, 1, "upper corner"),
    ("J10", "J", 10, 1, 1, "lower corner"),
    ("J1", "J", 1, 1, 1, "upper corner"),
    ("A10", "A", 10, 1, 1, "lower corner"),
    ("E5", "E", 5, 2, 2, "center"),
    ("F4", "F", 4, 2, 2, "center"),
    ("J6", "J", 6, 1, 2, "right side"),
    ("B9", "B", 9, 2, 1, "left side"),
    ("C3", "C", 3, 2, 2, "left side"),
    ("H2", "H", 2, 1, 1, "upper corner"),
    ("D7", "D", 7, 3, 2, "left side"),
    ("G8", "G", 8, 2, 3, "right side"),
    ("I4", "I", 4, 1, 1, "right side"),
    ("B2", "B", 2, 2, 1, "upper corner"),
    ("C10", "C", 10, 1, 1, "lower corner"),
    ("H7", "H", 7, 2, 2, "right side"),
    ("A6", "A", 6, 1, 2, "left side"),
    ("J8", "J", 8, 1, 1, "right side"),
    ("counter_4x1", "E", 5, 4, 1, "center"),
    ("bookcase_1x4", "F", 6, 1, 4, "center"),
)

NONSQUARE = {"counter_4x1", "bookcase_1x4"}


def _anchor(col: str, row: int) -> tuple[float, float]:
    column = crop_math.COLS.index(col)
    return (column + 0.5) / 10.0 * PLATE_W, (row - 0.5) / 10.0 * PLATE_H


def _prop_box(anchor_x: float, anchor_y: float, span_cols: int, span_rows: int) -> tuple[float, float, float, float]:
    half_w = (span_cols / 10.0) * PLATE_W / 2.0
    half_h = (span_rows / 10.0) * PLATE_H / 2.0
    return anchor_x - half_w, anchor_y - half_h, anchor_x + half_w, anchor_y + half_h


def _naive_point(phrase: str) -> tuple[float, float]:
    """Collapse a directional phrase to one plate point. The phrase does not name a cell."""
    guesses = {
        "left side": (0.25 * PLATE_W, 0.50 * PLATE_H),
        "right side": (0.75 * PLATE_W, 0.50 * PLATE_H),
        "upper corner": (0.08 * PLATE_W, 0.08 * PLATE_H),
        "lower corner": (0.08 * PLATE_W, 0.92 * PLATE_H),
        "center": (0.50 * PLATE_W, 0.50 * PLATE_H),
    }
    if phrase not in guesses:
        raise AssertionError(f"no directional guess for {phrase!r}")
    return guesses[phrase]


def _inside_box(x: float, y: float, box: tuple[float, float, float, float]) -> bool:
    left, top, right, bottom = box
    return left <= x <= right and top <= y <= bottom


def _on_screen(x: float, y: float) -> bool:
    return -1e-3 <= x <= callout_projector.SCREEN_W + 1e-3 and -1e-3 <= y <= callout_projector.SCREEN_H + 1e-3


def _project_box(box: tuple[float, float, float, float], window: crop_math.CropWindow) -> list[callout_projector.ScreenPoint]:
    left, top, right, bottom = box
    return [
        callout_projector.project(x, y, window.x0, window.y0, window.crop_w, window.crop_h)
        for x, y in ((left, top), (right, top), (right, bottom), (left, bottom))
    ]


def _plate(index: int) -> np.ndarray:
    rng = np.random.default_rng(SEED + index)
    image = np.zeros((PLATE_H, PLATE_W, 3), dtype=np.uint8)
    image[:, :] = (22, 24, 20)
    speck = rng.integers(0, 6, size=(PLATE_H, PLATE_W), dtype=np.uint8)
    image[:, :, 0] = image[:, :, 0] + speck
    return image


def _paint_scene(index: int, anchor_x: float, anchor_y: float, box: tuple[float, float, float, float]) -> np.ndarray:
    image = _plate(index)
    left, top, right, bottom = (int(round(value)) for value in box)
    cv2.rectangle(image, (left, top), (right, bottom), (255, 40, 20), thickness=-1)
    cv2.circle(image, (int(round(anchor_x)), int(round(anchor_y))), MARKER_RADIUS, (0, 255, 0), thickness=-1, lineType=cv2.LINE_8)
    return image


def _contours(mask: np.ndarray) -> list[np.ndarray]:
    found = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    contours = found[0] if len(found) == 2 else found[1]
    return list(contours)


def _centroid(mask: np.ndarray, kind: str) -> tuple[float, float, float]:
    contours = _contours(mask)
    if not contours:
        raise AssertionError(f"OpenCV found no {kind} contour")
    contour = max(contours, key=cv2.contourArea)
    area = float(cv2.contourArea(contour))
    if area < 20.0:
        raise AssertionError(f"OpenCV {kind} contour is too small to measure")
    moments = cv2.moments(contour)
    if moments["m00"] == 0.0:
        raise AssertionError(f"OpenCV {kind} contour has no area")
    return float(moments["m10"] / moments["m00"]), float(moments["m01"] / moments["m00"]), area


def _green_mask(bgr: np.ndarray) -> np.ndarray:
    blue, green, red = cv2.split(bgr)
    mask = (green > 180) & (green.astype(np.int16) > red.astype(np.int16) + 40) & (green.astype(np.int16) > blue.astype(np.int16) + 40)
    return mask.astype(np.uint8) * 255


def _crimson_mask(bgr: np.ndarray) -> np.ndarray:
    blue, green, red = cv2.split(bgr)
    mask = (red > 150) & (green < 100) & (blue < 100)
    return mask.astype(np.uint8) * 255


def _blue_mask(bgr: np.ndarray) -> np.ndarray:
    blue, green, red = cv2.split(bgr)
    mask = (blue > 180) & (blue.astype(np.int16) > green.astype(np.int16) + 40) & (blue.astype(np.int16) > red.astype(np.int16) + 40)
    return mask.astype(np.uint8) * 255


def _stamp_disclaimer(plate: np.ndarray) -> dict[str, float | bool]:
    rgb = cv2.cvtColor(plate, cv2.COLOR_BGR2RGB)
    image = Image.fromarray(rgb)
    font = callout_projector.courier_font(18)
    draw = ImageDraw.Draw(image)
    x, y = 110, 68
    box = draw.textbbox((x, y), DISCLAIMER, font=font)
    if box[1] < callout_projector.SAFE_Y:
        y += callout_projector.SAFE_Y - box[1]
        box = draw.textbbox((x, y), DISCLAIMER, font=font)
    if box[0] < callout_projector.SAFE_X or box[1] < callout_projector.SAFE_Y:
        raise AssertionError("disclaimer origin leaves the safe margin")
    if box[2] > callout_projector.SCREEN_W - callout_projector.SAFE_X:
        raise AssertionError("disclaimer runs past the right safe margin")
    if box[3] > callout_projector.SCREEN_H - callout_projector.SAFE_Y:
        raise AssertionError("disclaimer runs past the lower safe margin")
    draw.text((x, y), DISCLAIMER, font=font, fill=callout_projector.PARCHMENT)
    stamped = np.asarray(image)
    probe = Image.new("L", (stamped.shape[1], stamped.shape[0]), 0)
    ImageDraw.Draw(probe).text((x, y), DISCLAIMER, font=font, fill=255)
    ink = np.asarray(probe)
    solid = ink == 255
    if int(solid.sum()) < 100:
        raise AssertionError("disclaimer did not render")
    parchment = np.array(callout_projector.PARCHMENT, dtype=np.int16)
    delta = np.abs(stamped.astype(np.int16) - parchment).sum(axis=2)
    if int(delta[solid].max()) != 0:
        raise AssertionError("rendered disclaimer does not match the illustrative label")
    ys, xs = np.nonzero(ink > 0)
    inside = (
        int(xs.min()) >= callout_projector.SAFE_X
        and int(ys.min()) >= callout_projector.SAFE_Y
        and int(xs.max()) <= callout_projector.SCREEN_W - callout_projector.SAFE_X
        and int(ys.max()) <= callout_projector.SCREEN_H - callout_projector.SAFE_Y
    )
    if not inside:
        raise AssertionError("disclaimer ink leaves the safe margin")
    return {
        "label_inside_safe_margin": True,
        "label_x": float(xs.min()),
        "label_y": float(ys.min()),
        "label_right": float(xs.max()),
        "label_bottom": float(ys.max()),
    }


def _tool_version(command: list[str]) -> str | None:
    try:
        completed = subprocess.run(command, check=False, capture_output=True, text=True)
    except OSError:
        return None
    if completed.returncode != 0 and not completed.stdout:
        return None
    line = (completed.stdout or completed.stderr).splitlines()
    return line[0].strip() if line else None


def _cpu_model() -> str:
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf8", errors="replace")
    except OSError:
        return platform.processor() or platform.machine()
    for line in text.splitlines():
        if line.lower().startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.machine()


def _ram_gb() -> float | None:
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            return round(float(line.split()[1]) / (1024.0 * 1024.0), 2)
    return None


def _git_sha() -> str | None:
    try:
        completed = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, check=False, capture_output=True, text=True)
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = (len(ordered) - 1) * fraction
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def _measure_layout(index: int, layout: tuple[str, str, int, int, int, str]) -> dict[str, object]:
    name, col, row, span_cols, span_rows, phrase = layout
    anchor_x, anchor_y = _anchor(col, row)
    box = _prop_box(anchor_x, anchor_y, span_cols, span_rows)
    window = crop_math.crop_window(PLATE_W, PLATE_H, col, row, span_cols, span_rows)
    window.assert_inside(PLATE_W, PLATE_H)
    camera = lanczos_renderer.CameraWaypoint(anchor_x, anchor_y, window.zoom)
    projected = callout_projector.project(anchor_x, anchor_y, window.x0, window.y0, window.crop_w, window.crop_h)
    layout_point = lanczos_renderer.callout_layout(PLATE_W, PLATE_H, camera)
    if abs(float(layout_point["x"]) - projected.x) > 1e-3 or abs(float(layout_point["y"]) - projected.y) > 1e-3:
        raise AssertionError(f"{name} Lanczos callout does not match the crop projection")
    started = time.perf_counter()
    plate = lanczos_renderer.warp_frame(_paint_scene(index, anchor_x, anchor_y, box), camera, frame_index=0)
    marker_x, marker_y, marker_area = _centroid(_green_mask(plate), "marker")
    circle_x, circle_y, circle_area = _centroid(_crimson_mask(plate), "crimson")
    prop_x, prop_y, prop_area = _centroid(_blue_mask(plate), "prop")
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if circle_area < 500.0:
        raise AssertionError(f"{name} crimson circle is clipped")
    error = math.hypot(circle_x - marker_x, circle_y - marker_y)
    prop_error = math.hypot(prop_x - marker_x, prop_y - marker_y)
    corners = _project_box(box, window)
    dot_window = crop_math.crop_window(
        PLATE_W,
        PLATE_H,
        col,
        row,
        1,
        1,
        x_px=anchor_x,
        y_px=anchor_y,
        target_zoom=crop_math.ZOOM_MAX,
    )
    dot_corners = _project_box(box, dot_window)
    guess_x, guess_y = _naive_point(phrase)
    naive_distance = math.hypot(guess_x - anchor_x, guess_y - anchor_y)
    label = _stamp_disclaimer(plate)
    return {
        "layout": name,
        "col": col,
        "row": row,
        "span_cols": span_cols,
        "span_rows": span_rows,
        "phrase": phrase,
        "anchor_x": anchor_x,
        "anchor_y": anchor_y,
        "zoom": window.zoom,
        "clamped": window.clamped,
        "screen_x": projected.x,
        "screen_y": projected.y,
        "marker_x": marker_x,
        "marker_y": marker_y,
        "marker_area": marker_area,
        "crimson_x": circle_x,
        "crimson_y": circle_y,
        "crimson_area": circle_area,
        "prop_centroid_error_px": prop_error,
        "prop_area": prop_area,
        "error_px": error,
        "inside_viewport": _on_screen(projected.x, projected.y) and _on_screen(marker_x, marker_y) and _on_screen(circle_x, circle_y),
        "prop_corners_inside": all(_on_screen(point.x, point.y) for point in corners),
        "dot_zoom_clips_prop": not all(_on_screen(point.x, point.y) for point in dot_corners),
        "naive_distance_px": naive_distance,
        "naive_miss": not _inside_box(guess_x, guess_y, box),
        "elapsed_ms": elapsed_ms,
        **label,
    }


def _fixture_sha256() -> str:
    payload = json.dumps({"seed": SEED, "layouts": LAYOUTS, "plate": [PLATE_W, PLATE_H]}, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf8")).hexdigest()


def run_benchmark(directory: Path) -> dict[str, object]:
    if len(LAYOUTS) != 20:
        raise AssertionError("the harness must cover 20 layouts")
    rows = [_measure_layout(index, layout) for index, layout in enumerate(LAYOUTS)]
    errors = [float(row["error_px"]) for row in rows]
    times = [float(row["elapsed_ms"]) for row in rows]
    naive_misses = sum(1 for row in rows if row["naive_miss"])
    locked_misses = sum(1 for row in rows if float(row["error_px"]) > 1.0 or not row["inside_viewport"])
    report: dict[str, object] = {
        "measured_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit_sha": _git_sha(),
        "os_version": platform.platform(),
        "cpu_model": _cpu_model(),
        "ram_gb": _ram_gb(),
        "node_version": _tool_version(["node", "--version"]),
        "python_version": sys.version.split()[0],
        "sqlite_version": sqlite3.sqlite_version,
        "ffmpeg_version": _tool_version(["ffmpeg", "-version"]),
        "opencv_version": cv2.__version__,
        "model_id": None,
        "offline": True,
        "seed": SEED,
        "input_fixture_sha256": _fixture_sha256(),
        "command_line": " ".join(sys.argv),
        "sample_size": len(rows),
        "p50_ms": _percentile(times, 0.50),
        "p95_ms": _percentile(times, 0.95),
        "max_error_px": max(errors),
        "naive_miss_count": naive_misses,
        "naive_miss_rate": naive_misses / len(rows),
        "locked_miss_count": locked_misses,
        "preset_miss_rate": None,
        "spatial_miss_hypothesis": "measured from directional guesses; no preset rate is an expected value",
        "raw_measurements": rows,
    }
    payload = json.dumps(report, indent=2) + "\n"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / BENCHMARK_NAME).write_text(payload, encoding="utf8")
    canonical = REPO / "artifacts" / "benchmarks" / BENCHMARK_NAME
    canonical.parent.mkdir(parents=True, exist_ok=True)
    canonical.write_text(payload, encoding="utf8")
    return report


@pytest.fixture(scope="module")
def benchmark(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    return run_benchmark(tmp_path_factory.mktemp("drift"))


def test_crimson_centroids_stay_within_one_pixel(benchmark: dict[str, object]) -> None:
    rows = benchmark["raw_measurements"]
    assert isinstance(rows, list)
    assert len(rows) == 20
    assert float(benchmark["max_error_px"]) <= 1.0
    for row in rows:
        assert row["inside_viewport"] is True
        assert 0.0 <= float(row["screen_x"]) <= 1920.0
        assert 0.0 <= float(row["screen_y"]) <= 1080.0
        assert 0.0 <= float(row["marker_x"]) <= 1920.0
        assert 0.0 <= float(row["marker_y"]) <= 1080.0
        assert 0.0 <= float(row["crimson_x"]) <= 1920.0
        assert 0.0 <= float(row["crimson_y"]) <= 1080.0
        assert float(row["error_px"]) <= 1.0
        assert float(row["crimson_area"]) >= 500.0
    for name in ("A1", "J10", "J1", "A10"):
        corner = next(row for row in rows if row["layout"] == name)
        assert abs(float(corner["screen_x"]) - 960.0) > 50.0
        assert abs(float(corner["screen_y"]) - 540.0) > 50.0


def test_nonsquare_props_stay_inside_the_frame(benchmark: dict[str, object]) -> None:
    rows = [row for row in benchmark["raw_measurements"] if row["layout"] in NONSQUARE]
    assert {row["layout"] for row in rows} == NONSQUARE
    for row in rows:
        assert row["prop_corners_inside"] is True
        assert row["dot_zoom_clips_prop"] is True
        assert float(row["prop_centroid_error_px"]) <= 1.0


def test_disclaimer_stays_inside_the_safe_margin(benchmark: dict[str, object]) -> None:
    for row in benchmark["raw_measurements"]:
        assert row["label_inside_safe_margin"] is True
        assert float(row["label_x"]) >= callout_projector.SAFE_X
        assert float(row["label_y"]) >= callout_projector.SAFE_Y
        assert float(row["label_right"]) <= callout_projector.SCREEN_W - callout_projector.SAFE_X
        assert float(row["label_bottom"]) <= callout_projector.SCREEN_H - callout_projector.SAFE_Y


def test_naive_directional_miss_rate_is_measured(benchmark: dict[str, object]) -> None:
    rows = benchmark["raw_measurements"]
    misses = sum(1 for row in rows if row["naive_miss"])
    assert benchmark["preset_miss_rate"] is None
    assert benchmark["naive_miss_count"] == misses
    assert benchmark["naive_miss_rate"] == misses / 20
    assert misses > 0
    assert benchmark["locked_miss_count"] == 0
    for row in rows:
        assert float(row["naive_distance_px"]) >= 0.0


def test_benchmark_records_machine_metadata(benchmark: dict[str, object]) -> None:
    assert benchmark["sample_size"] == 20
    assert benchmark["seed"] == SEED
    assert benchmark["offline"] is True
    assert benchmark["model_id"] is None
    assert benchmark["python_version"]
    assert benchmark["opencv_version"]
    assert isinstance(benchmark["input_fixture_sha256"], str)
    assert len(str(benchmark["input_fixture_sha256"])) == 64
    canonical = REPO / "artifacts" / "benchmarks" / BENCHMARK_NAME
    saved = json.loads(canonical.read_text(encoding="utf8"))
    assert saved["sample_size"] == 20
    assert saved["max_error_px"] <= 1.0
    assert len(saved["raw_measurements"]) == 20
