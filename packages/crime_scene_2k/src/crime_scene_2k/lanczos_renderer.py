"""Sub-pixel pan and zoom through OpenCV Lanczos warps.

Camera motion eases hold, then travel, then hold, so velocity is zero at
both ends. Callout rings are drawn after the warp, on the 1920x1080 plate.
The clip is ungraded: no grain and no vignette.

The clamped 16:9 window and the screen projection come from the Task 145
and Task 146 modules on main (``crop_math`` and ``callout_projector``).
This file does not copy those modules.
"""

from __future__ import annotations

import importlib.util
import json
import math
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

SCREEN_W = 1920
SCREEN_H = 1080
FPS = 30
HOLD_FRACTION = 0.18
CRIMSON_BGR = (0x2A, 0x2A, 0xC9)
_COURIER = Path("/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf")
_SIBLING = Path(__file__).resolve().parent


class LanczosRenderError(RuntimeError):
    pass


@dataclass(frozen=True)
class CameraWaypoint:
    cx: float
    cy: float
    zoom: float
    caption: str = ""


def _load_sibling(stem: str):
    path = _SIBLING / f"{stem}.py"
    if not path.is_file():
        raise LanczosRenderError(f"missing {path.name}; crop and callout math are not on this tree")
    spec = importlib.util.spec_from_file_location(f"tc147_{stem}", path)
    if spec is None or spec.loader is None:
        raise LanczosRenderError(f"could not load {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_CROP = _load_sibling("crop_math")
_CALLOUT = _load_sibling("callout_projector")


def quintic(progress: float) -> float:
    value = min(1.0, max(0.0, progress))
    return value * value * value * (value * (value * 6.0 - 15.0) + 10.0)


def quintic_velocity(progress: float) -> float:
    """Derivative of the quintic ease. Zero at both endpoints."""
    value = min(1.0, max(0.0, progress))
    return 30.0 * value * value * (value - 1.0) ** 2


def smoothstep(progress: float) -> float:
    return quintic(progress)


def timeline_ease(progress: float) -> float:
    """Map clip time onto hold, quintic travel, hold."""
    value = min(1.0, max(0.0, progress))
    if value <= HOLD_FRACTION:
        return 0.0
    if value >= 1.0 - HOLD_FRACTION:
        return 1.0
    local = (value - HOLD_FRACTION) / (1.0 - 2.0 * HOLD_FRACTION)
    return quintic(local)


def sample_camera(start: CameraWaypoint, end: CameraWaypoint, progress: float) -> CameraWaypoint:
    eased = timeline_ease(progress)
    if eased <= 0.0:
        return start
    if eased >= 1.0:
        return end
    return CameraWaypoint(
        start.cx + (end.cx - start.cx) * eased,
        start.cy + (end.cy - start.cy) * eased,
        start.zoom + (end.zoom - start.zoom) * eased,
        start.caption,
    )


def frame_count(duration_sec: float) -> int:
    if not math.isfinite(duration_sec) or duration_sec <= 0:
        raise LanczosRenderError("duration_sec must be positive")
    count = int(round(duration_sec * FPS))
    if count < 1:
        raise LanczosRenderError("duration rounds to zero frames")
    return count


def frame_indices(duration_sec: float) -> range:
    return range(frame_count(duration_sec))


def _window(width: int, height: int, camera: CameraWaypoint):
    zoom = min(_CROP.ZOOM_MAX, max(_CROP.ZOOM_MIN, float(camera.zoom)))
    return _CROP.crop_window(
        width,
        height,
        "E",
        5,
        2,
        2,
        x_px=float(camera.cx),
        y_px=float(camera.cy),
        target_zoom=zoom,
    )


def affine_matrix(width: int, height: int, camera: CameraWaypoint) -> np.ndarray:
    window = _window(width, height, camera)
    scale_x = SCREEN_W / window.crop_w
    scale_y = SCREEN_H / window.crop_h
    return np.array(
        [
            [scale_x, 0.0, -window.x0 * scale_x],
            [0.0, scale_y, -window.y0 * scale_y],
        ],
        dtype=np.float32,
    )


def callout_layout(width: int, height: int, camera: CameraWaypoint) -> dict[str, float | None]:
    window = _window(width, height, camera)
    point = _CALLOUT.project(camera.cx, camera.cy, window.x0, window.y0, window.crop_w, window.crop_h)
    layout: dict[str, float | None] = {"x": point.x, "y": point.y, "label_x": None, "label_y": None, "label_w": None, "label_h": None}
    if camera.caption:
        box = _CALLOUT.place_label(point)
        layout.update(label_x=box.x, label_y=box.y, label_w=box.width, label_h=box.height)
    return layout


def warp_frame(image: np.ndarray, camera: CameraWaypoint, frame_index: int = 0) -> np.ndarray:
    height, width = image.shape[:2]
    matrix = affine_matrix(width, height, camera)
    warped = cv2.warpAffine(
        image,
        matrix,
        (SCREEN_W, SCREEN_H),
        flags=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_REPLICATE,
    )
    plate = np.ascontiguousarray(warped)
    _draw_callout(plate, callout_layout(width, height, camera), frame_index, camera.caption)
    return plate


def render_mp4(image: np.ndarray, start: CameraWaypoint, end: CameraWaypoint, duration_sec: float, out_path: str) -> int:
    count = frame_count(duration_sec)
    destination = Path(out_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if shutil.which("ffmpeg") is None:
        produced = _paint_count(image, start, end, count)
        _write_manifest(destination, produced, mux="skipped", reason="ffmpeg not found")
        return produced
    command = _ffmpeg_command(str(destination))
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if process.stdin is None or process.stderr is None:
        raise LanczosRenderError("ffmpeg pipe was not created")
    stderr_parts: list[bytes] = []
    reader = threading.Thread(target=_drain, args=(process.stderr, stderr_parts), daemon=True)
    reader.start()
    try:
        for index in frame_indices(duration_sec):
            progress = 0.0 if count == 1 else index / (count - 1)
            plate = warp_frame(image, sample_camera(start, end, progress), frame_index=index)
            process.stdin.write(np.ascontiguousarray(plate).tobytes())
        process.stdin.close()
    except BrokenPipeError as error:
        _close_quietly(process.stdin)
        reader.join(timeout=5)
        process.wait()
        raise LanczosRenderError(_diagnostic(stderr_parts, command)) from error
    code = process.wait()
    reader.join(timeout=5)
    if code != 0:
        raise LanczosRenderError(_diagnostic(stderr_parts, command))
    _write_manifest(destination, count, mux="libx264")
    return count


def grade_manifest_path(out_path: str) -> Path:
    return Path(out_path).with_name("scene_grade_manifest.json")


def ffmpeg_command(out_path: str) -> list[str]:
    return _ffmpeg_command(out_path)


def _ffmpeg_command(out_path: str) -> list[str]:
    return [
        "ffmpeg",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{SCREEN_W}x{SCREEN_H}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
        "-an",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        "15",
        "-preset",
        "medium",
        "-r",
        str(FPS),
        "-fps_mode",
        "cfr",
        out_path,
    ]


def _paint_count(image: np.ndarray, start: CameraWaypoint, end: CameraWaypoint, count: int) -> int:
    produced = 0
    for index in range(count):
        progress = 0.0 if count == 1 else index / (count - 1)
        warp_frame(image, sample_camera(start, end, progress), frame_index=index)
        produced += 1
    return produced


def _drain(stream, sink: list[bytes]) -> None:
    while True:
        block = stream.read(65536)
        if not block:
            break
        sink.append(block)


def _close_quietly(stream) -> None:
    try:
        stream.close()
    except BrokenPipeError:
        return


def _diagnostic(parts: list[bytes], command: list[str]) -> str:
    text = b"".join(parts).decode("utf-8", "replace")
    return text if text else "ffmpeg closed without a diagnostic\n" + " ".join(command)


def _write_manifest(destination: Path, frames: int, mux: str, reason: str | None = None) -> None:
    payload: dict[str, object] = {
        "schema": "scene_grade_manifest.v1",
        "apply_grain": True,
        "apply_vignette": False,
        "remotion_grain_applied": False,
        "remotion_vignette_applied": False,
        "grade_owner": "agent6_single_pass",
        "width": SCREEN_W,
        "height": SCREEN_H,
        "fps": FPS,
        "fps_rational": "30/1",
        "pix_fmt": "yuv420p",
        "nb_frames": frames,
        "mp4": destination.name,
        "mux": mux,
    }
    if reason is not None:
        payload["mux_skipped_reason"] = reason
    grade_manifest_path(str(destination)).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf8")


def _draw_callout(plate: np.ndarray, layout: dict[str, float | None], frame_index: int, caption: str) -> None:
    x = int(round(float(layout["x"])))
    y = int(round(float(layout["y"])))
    cv2.circle(plate, (x, y), 16, CRIMSON_BGR, 2, lineType=cv2.LINE_8)
    pulse = 0.5 + 0.5 * math.sin(frame_index * 0.7)
    arm = int(round(7 + 5 * pulse))
    gap = 24
    for sign_x in (-1, 1):
        for sign_y in (-1, 1):
            origin_x = x + sign_x * gap
            origin_y = y + sign_y * gap
            cv2.line(plate, (origin_x, origin_y), (origin_x + sign_x * arm, origin_y), CRIMSON_BGR, 2, cv2.LINE_8)
            cv2.line(plate, (origin_x, origin_y), (origin_x, origin_y + sign_y * arm), CRIMSON_BGR, 2, cv2.LINE_8)
    if not caption or layout["label_x"] is None:
        return
    _draw_caption(plate, layout, caption)


def _draw_caption(plate: np.ndarray, layout: dict[str, float | None], caption: str) -> None:
    rgb = cv2.cvtColor(plate, cv2.COLOR_BGR2RGB)
    image = Image.fromarray(rgb)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(_COURIER), 18) if _COURIER.is_file() else ImageFont.load_default()
    left = float(layout["label_x"])
    top = float(layout["label_y"])
    text = caption.upper()
    draw.text((left, top), text, font=font, fill=(0xC9, 0x2A, 0x2A))
    anchor_x = float(layout["x"])
    anchor_y = float(layout["y"])
    label_w = float(layout["label_w"])
    label_h = float(layout["label_h"])
    edge_x = left if anchor_x < left else left + label_w
    edge_y = top + label_h / 2.0
    delta_x = anchor_x - edge_x
    delta_y = anchor_y - edge_y
    norm = math.hypot(delta_x, delta_y) or 1.0
    draw.line(
        [(edge_x, edge_y), (edge_x + delta_x / norm * 14.0, edge_y + delta_y / norm * 14.0)],
        fill=(0xC9, 0x2A, 0x2A),
        width=2,
    )
    plate[:] = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
