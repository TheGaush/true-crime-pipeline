"""Deterministic map and trajectory plates.

Splines are eased Catmull-Rom. Paths longer than 200 points are simplified
with Ramer-Douglas-Peucker at 1.5 px before sampling. A zero-length path
becomes a stationary pulse instead of a normalized tangent. Frames are drawn
at 2x and Lanczos-downsampled with Pillow. Manim is optional and is never
imported on the default path. No GPU and no network.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

_LOG = logging.getLogger(__name__)

INK = (0x1B, 0x1B, 0x1D)
PARCHMENT = (0xE9, 0xE2, 0xD2)
SLATE = (0x3A, 0x4F, 0x66)
CRIMSON = (0xC9, 0x2A, 0x2A)
FRAME = (1920, 1080)
FPS = 30
SUPERSAMPLE = 2
RDP_EPSILON_PX = 1.5
RDP_POINT_LIMIT = 200
COINCIDENT_NORM = 1e-6


class TrajectoryError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class AzimuthCone:
    """Cell-tower wedge. Bearing is compass degrees, clockwise from north."""

    x: float
    y: float
    azimuth_deg: float
    spread_deg: float = 60.0
    radius_px: float = 140.0


@dataclass(frozen=True)
class TrajectoryRequest:
    waypoints: tuple[tuple[float, float], ...]
    duration_sec: float
    out_path: str | None = None
    for_flow_keyframe: bool = False
    show_target: bool = True
    cones: tuple[AzimuthCone, ...] = ()
    timestamps: tuple[float, ...] | None = None
    tick_step_sec: float = 1.0
    transparent: bool = False
    width: int = FRAME[0]
    height: int = FRAME[1]
    show_compass: bool = True
    show_ticks: bool = True


@dataclass(frozen=True)
class TimestampTick:
    time_sec: float
    position: tuple[float, float]
    normal: tuple[float, float]


def ease_in_out_cubic(progress: float) -> float:
    value = min(1.0, max(0.0, float(progress)))
    if value < 0.5:
        return 4.0 * value * value * value
    tail = -2.0 * value + 2.0
    return 1.0 - (tail * tail * tail) / 2.0


def frame_count(duration_sec: float) -> int:
    """CFR length. ``7.33 s`` is ``round(219.9) == 220`` frames."""
    if isinstance(duration_sec, bool) or not isinstance(duration_sec, (int, float)):
        raise TrajectoryError("DURATION", "duration_sec must be a number")
    if not math.isfinite(duration_sec) or duration_sec <= 0:
        raise TrajectoryError("DURATION", "duration_sec must be positive")
    return max(1, int(round(float(duration_sec) * FPS)))


def progress_at(frame_idx: int, nb_frames: int) -> float:
    """Last frame is t=1. A one-frame clip is that last frame."""
    if frame_idx < 0 or frame_idx >= nb_frames:
        raise TrajectoryError("FRAME", "frame index is outside the clip")
    if nb_frames <= 1:
        return 1.0
    return frame_idx / (nb_frames - 1)


def path_length(points: list[tuple[float, float]]) -> float:
    total = 0.0
    for start, end in zip(points, points[1:], strict=False):
        total += math.hypot(end[0] - start[0], end[1] - start[1])
    return total


def rdp(points: list[tuple[float, float]], epsilon: float = RDP_EPSILON_PX) -> list[tuple[float, float]]:
    """Keep vertices farther than ``epsilon`` from the chord. Endpoints stay."""
    if len(points) < 3:
        return list(points)
    if epsilon < 0:
        raise TrajectoryError("GEOMETRY", "epsilon must be non-negative")
    keep = np.zeros(len(points), dtype=bool)
    keep[0] = True
    keep[-1] = True
    stack = [(0, len(points) - 1)]
    xy = np.asarray(points, dtype=np.float64)
    while stack:
        start, end = stack.pop()
        if end <= start + 1:
            continue
        segment = xy[end] - xy[start]
        span = float(np.hypot(segment[0], segment[1]))
        rel = xy[start + 1 : end] - xy[start]
        if span < 1e-12:
            dists = np.hypot(rel[:, 0], rel[:, 1])
        else:
            dists = np.abs(segment[0] * rel[:, 1] - segment[1] * rel[:, 0]) / span
        index = int(np.argmax(dists))
        if float(dists[index]) > epsilon:
            mid = start + 1 + index
            keep[mid] = True
            stack.append((start, mid))
            stack.append((mid, end))
    return [points[index] for index in range(len(points)) if keep[index]]


def prepare_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Simplify only after the polyline exceeds 200 points."""
    if len(points) > RDP_POINT_LIMIT:
        return rdp(points, RDP_EPSILON_PX)
    return list(points)


def _as_points(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not points:
        raise TrajectoryError("WAYPOINTS", "at least one waypoint is required")
    cleaned: list[tuple[float, float]] = []
    for point in points:
        x = float(point[0])
        y = float(point[1])
        if not math.isfinite(x) or not math.isfinite(y):
            raise TrajectoryError("WAYPOINTS", "waypoints must be finite")
        cleaned.append((x, y))
    return cleaned


def _catmull(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float], t: float) -> tuple[float, float]:
    controls = np.asarray([p0, p1, p2, p3], dtype=np.float64)
    t2 = t * t
    t3 = t2 * t
    weights = 0.5 * np.array(
        [-t3 + 2.0 * t2 - t, 3.0 * t3 - 5.0 * t2 + 2.0, -3.0 * t3 + 4.0 * t2 + t, t3 - t2],
        dtype=np.float64,
    )
    point = weights @ controls
    return (float(point[0]), float(point[1]))


def _controls(points: list[tuple[float, float]], index: int) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]:
    p1 = points[index]
    p2 = points[index + 1]
    p0 = points[index - 1] if index > 0 else p1
    p3 = points[index + 2] if index + 2 < len(points) else p2
    return p0, p1, p2, p3


def _tangent(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float], t: float) -> tuple[float, float]:
    """Derivative of the spline. A coincident segment returns (0, 0) and is not normalized."""
    controls = np.asarray([p0, p1, p2, p3], dtype=np.float64)
    deriv = 0.5 * (
        (controls[2] - controls[0])
        + 2.0 * (2.0 * controls[0] - 5.0 * controls[1] + 4.0 * controls[2] - controls[3]) * t
        + 3.0 * (-controls[0] + 3.0 * controls[1] - 3.0 * controls[2] + controls[3]) * (t * t)
    )
    norm = float(np.hypot(deriv[0], deriv[1]))
    if norm < COINCIDENT_NORM:
        return (0.0, 0.0)
    unit = deriv / norm
    return (float(unit[0]), float(unit[1]))


def _sample(points: list[tuple[float, float]], parameter: float) -> tuple[tuple[float, float], tuple[float, float]]:
    if len(points) == 1 or parameter <= 0.0:
        return points[0], (0.0, 0.0) if len(points) == 1 else _tangent(*_controls(points, 0), 0.0)
    if parameter >= 1.0:
        return points[-1], _tangent(*_controls(points, len(points) - 2), 1.0)
    span = parameter * (len(points) - 1)
    index = min(len(points) - 2, int(math.floor(span)))
    local = span - index
    p0, p1, p2, p3 = _controls(points, index)
    return _catmull(p0, p1, p2, p3, local), _tangent(p0, p1, p2, p3, local)


def catmull_rom(points: list[tuple[float, float]], progress: float) -> tuple[float, float]:
    """Eased point on the spline. Coincident waypoints stay put and do not divide."""
    cleaned = _as_points(list(points))
    if path_length(cleaned) < COINCIDENT_NORM:
        return cleaned[0]
    simplified = prepare_points(cleaned)
    if len(simplified) == 1:
        return simplified[0]
    point, _unit = _sample(simplified, ease_in_out_cubic(progress))
    return point


def bearing_deg(start: tuple[float, float], end: tuple[float, float]) -> float:
    """Compass bearing. +x is east and +y is south. A zero step is north, not an error."""
    return math.degrees(math.atan2(end[0] - start[0], -(end[1] - start[1]))) % 360.0


def _bearing_vector(azimuth_deg: float) -> tuple[float, float]:
    rad = math.radians(azimuth_deg)
    return math.sin(rad), -math.cos(rad)


def bearing_in_sector(bearing: float, azimuth_deg: float, spread_deg: float) -> bool:
    half = spread_deg / 2.0
    delta = (bearing - azimuth_deg + 180.0) % 360.0 - 180.0
    return abs(delta) <= half + 1e-6


def arc_intersections(
    polyline: list[tuple[float, float]],
    origin: tuple[float, float],
    azimuth_deg: float,
    spread_deg: float,
    radius_px: float,
) -> list[tuple[float, float]]:
    """Polyline crossings of a cell-tower arc. The wedge interior alone is not a hit."""
    if radius_px <= 0 or spread_deg < 0:
        raise TrajectoryError("GEOMETRY", "cone radius must be positive and spread non-negative")
    if len(polyline) < 2:
        return []
    center = np.asarray(origin, dtype=np.float64)
    found: list[tuple[float, float]] = []
    for start, end in zip(polyline, polyline[1:], strict=False):
        a = np.asarray(start, dtype=np.float64)
        b = np.asarray(end, dtype=np.float64)
        delta = b - a
        offset = a - center
        quad_a = float(np.dot(delta, delta))
        quad_b = 2.0 * float(np.dot(offset, delta))
        quad_c = float(np.dot(offset, offset) - radius_px * radius_px)
        if quad_a < 1e-12:
            continue
        disc = quad_b * quad_b - 4.0 * quad_a * quad_c
        if disc < 0.0:
            continue
        root = math.sqrt(disc)
        for sign in (-1.0, 1.0):
            t = (-quad_b + sign * root) / (2.0 * quad_a)
            if t < -1e-8 or t > 1.0 + 1e-8:
                continue
            hit = a + min(1.0, max(0.0, t)) * delta
            bearing = bearing_deg((float(center[0]), float(center[1])), (float(hit[0]), float(hit[1])))
            if not bearing_in_sector(bearing, azimuth_deg, spread_deg):
                continue
            point = (float(hit[0]), float(hit[1]))
            if any(math.hypot(point[0] - old[0], point[1] - old[1]) < 1e-5 for old in found):
                continue
            found.append(point)
    return found


def project_gps(
    latlon: list[tuple[float, float]],
    width: int = FRAME[0],
    height: int = FRAME[1],
    margin_px: float = 48.0,
) -> list[tuple[float, float]]:
    """Equirectangular fit. North is up. A single pin lands on the frame center."""
    if not latlon:
        raise TrajectoryError("WAYPOINTS", "at least one geographic point is required")
    if margin_px < 0 or margin_px * 2 >= min(width, height):
        raise TrajectoryError("GEOMETRY", "margin leaves no drawable area")
    coords = np.asarray(latlon, dtype=np.float64)
    lat0 = float(coords[:, 0].mean())
    lon0 = float(coords[:, 1].mean())
    east = np.radians(coords[:, 1] - lon0) * math.cos(math.radians(lat0))
    north = np.radians(coords[:, 0] - lat0)
    span_x = float(east.max() - east.min())
    span_y = float(north.max() - north.min())
    avail_w = width - 2.0 * margin_px
    avail_h = height - 2.0 * margin_px
    if span_x < 1e-12 and span_y < 1e-12:
        return [(width / 2.0, height / 2.0) for _ in latlon]
    scale_x = 0.0 if span_x < 1e-12 else avail_w / span_x
    scale_y = 0.0 if span_y < 1e-12 else avail_h / span_y
    scale = scale_y if scale_x == 0.0 else scale_x if scale_y == 0.0 else min(scale_x, scale_y)
    used_w = span_x * scale
    used_h = span_y * scale
    origin_x = margin_px + (avail_w - used_w) / 2.0
    origin_y = margin_px + (avail_h - used_h) / 2.0
    px = origin_x + (east - float(east.min())) * scale
    py = origin_y + (float(north.max()) - north) * scale
    return [(float(x), float(y)) for x, y in zip(px, py, strict=True)]


def _times(points: list[tuple[float, float]], duration: float, timestamps: tuple[float, ...] | None) -> list[float]:
    if timestamps is None:
        if len(points) == 1:
            return [0.0]
        return [duration * index / (len(points) - 1) for index in range(len(points))]
    if len(timestamps) != len(points):
        raise TrajectoryError("TIMESTAMPS", "timestamps must match waypoints")
    values = [float(value) for value in timestamps]
    if any(not math.isfinite(value) for value in values):
        raise TrajectoryError("TIMESTAMPS", "timestamps must be finite")
    if any(right < left - 1e-9 for left, right in zip(values, values[1:], strict=False)):
        raise TrajectoryError("TIMESTAMPS", "timestamps must be non-decreasing")
    return values


def _parameter_at_time(times: list[float], time_sec: float) -> float:
    if len(times) < 2 or abs(times[-1] - times[0]) < COINCIDENT_NORM:
        return 0.0
    if time_sec <= times[0]:
        return 0.0
    if time_sec >= times[-1]:
        return 1.0
    last = len(times) - 1
    for index in range(last):
        start = times[index]
        end = times[index + 1]
        if time_sec > end and index < last - 1:
            continue
        span = end - start
        local = 0.0 if span < 1e-9 else (time_sec - start) / span
        return (index + min(1.0, max(0.0, local))) / last
    return 1.0


def timestamp_ticks(
    points: list[tuple[float, float]],
    duration_sec: float,
    step_sec: float = 1.0,
    progress: float = 1.0,
    timestamps: tuple[float, ...] | None = None,
) -> list[TimestampTick]:
    """Ticks at ``step_sec`` whose clock is at or before the eased playhead."""
    if step_sec <= 0:
        raise TrajectoryError("GEOMETRY", "tick_step_sec must be positive")
    cleaned = _as_points(list(points))
    stationary = path_length(cleaned) < COINCIDENT_NORM
    simplified = [cleaned[0]] if stationary else prepare_points(cleaned)
    times = _times(simplified if timestamps is None or len(simplified) != len(cleaned) else cleaned, duration_sec, None if len(simplified) != len(cleaned) else timestamps)
    start = times[0]
    end = times[-1]
    eased = ease_in_out_cubic(progress)
    clock = start if len(times) == 1 else start + eased * (end - start)
    first = math.ceil((start - 1e-9) / step_sec)
    last = math.floor((end + 1e-9) / step_sec)
    ticks: list[TimestampTick] = []
    for step_index in range(first, last + 1):
        time_sec = step_index * step_sec
        if time_sec < start - 1e-6 or time_sec > end + 1e-6 or time_sec > clock + 1e-6:
            continue
        if stationary:
            position, tangent = simplified[0], (0.0, 0.0)
        else:
            position, tangent = _sample(simplified, _parameter_at_time(times, time_sec))
        if math.hypot(tangent[0], tangent[1]) < COINCIDENT_NORM:
            normal = (1.0, 0.0)
        else:
            normal = (-tangent[1], tangent[0])
        ticks.append(TimestampTick(time_sec=time_sec, position=position, normal=normal))
    return ticks


def manim_available() -> bool:
    try:
        return importlib.util.find_spec("manim") is not None
    except (ImportError, ValueError):
        return False


def resolve_backend(backend: str | None = None) -> str:
    """``auto`` and ``pil`` stay on Pillow. A missing Manim install falls back."""
    choice = "auto" if backend is None else str(backend).strip().lower()
    if choice in {"auto", "pil", "pillow"}:
        return "pil"
    if choice == "manim":
        if manim_available():
            return "manim"
        _LOG.warning("manim backend requested but manim is not installed; using pure PIL fallback")
        return "pil"
    raise TrajectoryError("BACKEND", f"unknown trajectory backend: {backend}")


def pulse_amount(progress: float) -> float:
    value = min(1.0, max(0.0, float(progress)))
    return math.sin(math.pi * value)


def supersampled_size(width: int, height: int) -> tuple[int, int]:
    return width * SUPERSAMPLE, height * SUPERSAMPLE


def _marker_color(request: TrajectoryRequest, stationary: bool) -> tuple[int, int, int] | None:
    # Crimson is the overlay target only. Flow plates stay ink, parchment, and slate.
    if request.for_flow_keyframe:
        return INK if stationary or request.show_target else None
    if stationary or request.show_target:
        return CRIMSON
    return None


def _cone_polygon(cone: AzimuthCone) -> list[tuple[float, float]] | None:
    if cone.radius_px <= 0 or cone.spread_deg < 0:
        raise TrajectoryError("GEOMETRY", "cone radius must be positive and spread non-negative")
    if cone.spread_deg >= 359.999:
        return None
    start = cone.azimuth_deg - cone.spread_deg / 2.0
    points = [(cone.x, cone.y)]
    steps = 28
    for index in range(steps + 1):
        dx, dy = _bearing_vector(start + cone.spread_deg * index / steps)
        points.append((cone.x + dx * cone.radius_px, cone.y + dy * cone.radius_px))
    return points


def _draw_plate(request: TrajectoryRequest, frame_idx: int) -> Image.Image:
    frames = frame_count(request.duration_sec)
    progress = progress_at(frame_idx, frames)
    cleaned = _as_points(list(request.waypoints))
    stationary = path_length(cleaned) < COINCIDENT_NORM
    simplified = [cleaned[0]] if stationary else prepare_points(cleaned)
    times = _times(
        simplified if request.timestamps is None or len(simplified) != len(cleaned) else cleaned,
        request.duration_sec,
        None if request.timestamps is None or len(simplified) != len(cleaned) else request.timestamps,
    )
    eased = ease_in_out_cubic(progress)
    clock = times[0] if len(times) == 1 else times[0] + eased * (times[-1] - times[0])
    parameter = 0.0 if stationary else _parameter_at_time(times, clock)
    if stationary:
        point, tangent = simplified[0], (0.0, 0.0)
    else:
        point, tangent = _sample(simplified, parameter)
    scale = SUPERSAMPLE
    canvas = Image.new(
        "RGBA",
        supersampled_size(request.width, request.height),
        (0, 0, 0, 0) if request.transparent else (*PARCHMENT, 255),
    )
    for cone in request.cones:
        _draw_cone(canvas, cone, scale)
    draw = ImageDraw.Draw(canvas, "RGBA")
    if not stationary and len(simplified) >= 2:
        samples = [_sample(simplified, index / 32)[0] for index in range(33)]
        draw.line([(x * scale, y * scale) for x, y in samples], fill=(*SLATE, 255), width=max(2, 2 * scale), joint="curve")
        traveled = [sample for index, sample in enumerate(samples) if index / 32 <= parameter + 1e-9]
        traveled.append(point)
        if len(traveled) >= 2:
            draw.line([(x * scale, y * scale) for x, y in traveled], fill=(*INK, 255), width=max(2, 3 * scale), joint="curve")
    if request.show_ticks and request.tick_step_sec > 0:
        for tick in timestamp_ticks(cleaned, request.duration_sec, request.tick_step_sec, progress, request.timestamps):
            length = 7.0 * scale
            nx, ny = tick.normal
            norm = math.hypot(nx, ny)
            if norm < COINCIDENT_NORM:
                nx, ny = 1.0, 0.0
            else:
                nx, ny = nx / norm, ny / norm
            x = tick.position[0] * scale
            y = tick.position[1] * scale
            draw.line([(x - nx * length, y - ny * length), (x + nx * length, y + ny * length)], fill=(*INK, 255), width=max(2, scale))
    color = _marker_color(request, stationary)
    if color is not None:
        radius = (16.0 + (10.0 * pulse_amount(progress) if stationary else 0.0)) * scale
        x = point[0] * scale
        y = point[1] * scale
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], outline=(*color, 255), width=max(4, 8 * scale))
    if request.show_compass:
        needle = None
        if not stationary and tangent != (0.0, 0.0):
            needle = bearing_deg((0.0, 0.0), tangent)
        _draw_compass(draw, needle, request.width * scale, request.height * scale, scale)
    # 2x supersample resolve. Large plates use a box filter so a 1080p30
    # sequence stays cheap; smaller plates use Lanczos.
    pixels = request.width * request.height
    resample = Image.Resampling.BOX if pixels >= 1280 * 720 else Image.Resampling.LANCZOS
    resized = canvas.resize((request.width, request.height), resample)
    if request.transparent:
        return resized
    flat = Image.new("RGB", resized.size, PARCHMENT)
    flat.paste(resized, mask=resized.getchannel("A"))
    return flat


def _draw_cone(base: Image.Image, cone: AzimuthCone, scale: int) -> None:
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")
    polygon = _cone_polygon(cone)
    slate = (*SLATE, 96)
    rim = (*SLATE, 230)
    if polygon is None:
        radius = cone.radius_px * scale
        box = [cone.x * scale - radius, cone.y * scale - radius, cone.x * scale + radius, cone.y * scale + radius]
        draw.ellipse(box, fill=slate, outline=rim, width=max(2, scale))
    else:
        draw.polygon([(x * scale, y * scale) for x, y in polygon], fill=slate)
        draw.line([(x * scale, y * scale) for x, y in polygon[1:]], fill=rim, width=max(2, scale))
    base.alpha_composite(overlay)


def _draw_compass(draw: ImageDraw.ImageDraw, bearing: float | None, width: int, height: int, scale: int) -> None:
    radius = 18.0 * scale
    inset = 16.0 * scale
    cx = width - inset - radius
    cy = inset + radius
    ink = (*INK, 255)
    stroke = max(2, scale)
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], outline=ink, width=stroke)
    draw.line([(cx, cy), (cx, cy - radius)], fill=ink, width=stroke)
    tip = cy - radius - 4.0 * scale
    draw.polygon([(cx, tip), (cx - 4.0 * scale, cy - radius + 2.0 * scale), (cx + 4.0 * scale, cy - radius + 2.0 * scale)], fill=ink)
    if bearing is None:
        return
    dx, dy = _bearing_vector(bearing)
    reach = radius - 3.0 * scale
    draw.line([(cx, cy), (cx + dx * reach, cy + dy * reach)], fill=(*SLATE, 255), width=max(2, 2 * scale))


def _probe(path: str) -> dict[str, str]:
    tool = shutil.which("ffprobe")
    if tool is None:
        raise TrajectoryError("FFMPEG", "ffprobe is required to verify CFR output")
    proc = subprocess.run(
        [
            tool,
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_read_frames,nb_frames,r_frame_rate,avg_frame_rate,pix_fmt,width,height",
            "-of",
            "json",
            path,
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise TrajectoryError("FFMPEG", proc.stderr.strip() or "ffprobe failed")
    streams = json.loads(proc.stdout).get("streams") or []
    if not streams:
        raise TrajectoryError("FFMPEG", "ffprobe returned no video stream")
    return {key: str(value) for key, value in streams[0].items()}


class TrajectoryRenderer:
    def render_frame(self, request: TrajectoryRequest, frame_idx: int, *, backend: str | None = None) -> Image.Image:
        resolve_backend(backend)
        frames = frame_count(request.duration_sec)
        if frame_idx < 0 or frame_idx >= frames:
            raise TrajectoryError("FRAME", "frame index is outside the clip")
        return _draw_plate(request, frame_idx)

    def render_png_sequence(self, request: TrajectoryRequest, out_dir: str, *, backend: str | None = None) -> list[str]:
        resolve_backend(backend)
        directory = Path(out_dir)
        directory.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for index in range(frame_count(request.duration_sec)):
            frame = self.render_frame(request, index)
            path = directory / f"frame_{index:05d}.png"
            frame.save(path, format="PNG")
            paths.append(str(path))
        return paths

    def render_mp4(self, request: TrajectoryRequest, *, backend: str | None = None) -> dict[str, object]:
        if request.out_path is None:
            raise TrajectoryError("OUTPUT", "out_path is required")
        if request.width % 2 or request.height % 2:
            raise TrajectoryError("GEOMETRY", "yuv420p export requires even width and height")
        resolve_backend(backend)
        frames = frame_count(request.duration_sec)
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            raise TrajectoryError("FFMPEG", "ffmpeg is required to mux a CFR mp4")
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{request.width}x{request.height}",
            "-r",
            str(FPS),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(FPS),
            "-fps_mode",
            "cfr",
            "-video_track_timescale",
            str(FPS),
            "-g",
            str(FPS),
            "-keyint_min",
            str(FPS),
            "-sc_threshold",
            "0",
            "-bf",
            "0",
            "-preset",
            "ultrafast",
            "-crf",
            "18",
            "-movflags",
            "+faststart",
            "-frames:v",
            str(frames),
            request.out_path,
        ]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert process.stdin is not None
        try:
            for index in range(frames):
                image = self.render_frame(request, index)
                if image.mode != "RGB":
                    flat = Image.new("RGB", image.size, PARCHMENT)
                    flat.paste(image, mask=image.getchannel("A"))
                    image = flat
                process.stdin.write(image.tobytes())
            process.stdin.close()
        except BrokenPipeError:
            process.kill()
            _stdout, err = process.communicate()
            raise TrajectoryError("FFMPEG", err.decode("utf-8", "replace")[-500:] or "ffmpeg closed the pipe") from None
        err = process.stderr.read() if process.stderr is not None else b""
        code = process.wait()
        if code != 0:
            raise TrajectoryError("FFMPEG", err.decode("utf-8", "replace")[-500:] or f"ffmpeg exited {code}")
        stream = _probe(request.out_path)
        read_frames = int(stream.get("nb_read_frames") or stream.get("nb_frames") or "0")
        if stream.get("r_frame_rate") != "30/1" or stream.get("pix_fmt") != "yuv420p" or read_frames != frames:
            raise TrajectoryError("FFMPEG", f"CFR check failed: {stream}")
        return {"nb_frames": frames, "path": request.out_path, "pix_fmt": stream["pix_fmt"], "r_frame_rate": stream["r_frame_rate"]}
