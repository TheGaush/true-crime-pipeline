"""Lanczos pans stay sub-pixel, callouts sit on the anchor, and the MP4 is 30 fps."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

_PATH = Path(__file__).resolve().parents[1] / "src" / "crime_scene_2k" / "lanczos_renderer.py"
_SPEC = importlib.util.spec_from_file_location("tc_task147_lanczos", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_lanczos = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _lanczos
_SPEC.loader.exec_module(_lanczos)

_PLATE_W = 2560
_PLATE_H = 1440


def _plate() -> np.ndarray:
    height, width = _PLATE_H, _PLATE_W
    image = np.full((height, width, 3), (226, 222, 214), dtype=np.uint8)
    image[::40, :, :] = (48, 52, 58)
    image[:, ::40, :] = (48, 52, 58)
    image[180:196, :, :] = (32, 36, 40)
    image[:, 420:436, :] = (32, 36, 40)
    image[700:980, 900:940, :] = (70, 84, 96)
    return image


def _screen(camera: object) -> tuple[float, float]:
    zoom = min(3.8, max(1.6, camera.zoom))
    crop_w = _PLATE_W / zoom
    crop_h = crop_w * 9.0 / 16.0
    if crop_h > _PLATE_H:
        crop_h = float(_PLATE_H)
        crop_w = crop_h * 16.0 / 9.0
    x0 = min(max(camera.cx - crop_w / 2.0, 0.0), _PLATE_W - crop_w)
    y0 = min(max(camera.cy - crop_h / 2.0, 0.0), _PLATE_H - crop_h)
    return ((camera.cx - x0) / crop_w) * 1920.0, ((camera.cy - y0) / crop_h) * 1080.0


def _crimson_centroid(frame: np.ndarray) -> tuple[float, float]:
    mask = np.all(frame == np.array(_lanczos.CRIMSON_BGR, dtype=np.uint8), axis=2)
    ys, xs = np.nonzero(mask)
    assert xs.size > 0
    return float(xs.mean()), float(ys.mean())


def test_fractional_pan_changes_the_plate_and_the_clip_is_cfr(tmp_path: Path):
    image = _plate()
    start = _lanczos.CameraWaypoint(1280, 720, 1.8)
    nudged = _lanczos.sample_camera(start, _lanczos.CameraWaypoint(1280.4, 720, 1.8), 1.0)
    first = _lanczos.warp_frame(image, start)
    second = _lanczos.warp_frame(image, nudged)
    assert first.shape == (1080, 1920, 3)
    assert not np.array_equal(first, second)
    flat = np.full_like(image, (210, 226, 233))
    graded = _lanczos.warp_frame(flat, start)
    assert float(graded[:40, :40, 0].std()) < 2.0
    assert graded[10, 10].tolist() == [210, 226, 233]
    assert graded[400, 200].tolist() == [210, 226, 233]
    path = tmp_path / "pan.mp4"
    frames = _lanczos.render_mp4(image, start, _lanczos.CameraWaypoint(1500, 800, 2.2), 0.5, str(path))
    assert frames == 15
    assert list(_lanczos.frame_indices(0.5)) == list(range(15))
    manifest = json.loads(_lanczos.grade_manifest_path(str(path)).read_text(encoding="utf8"))
    assert manifest["apply_grain"] is True
    assert manifest["apply_vignette"] is False
    assert manifest["remotion_grain_applied"] is False
    assert manifest["nb_frames"] == 15
    if manifest["mux"] == "skipped":
        assert manifest["mux_skipped_reason"] == "ffmpeg not found"
        assert not path.is_file()
        return
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate,nb_frames,width,height,pix_fmt",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    assert stream["r_frame_rate"] == "30/1"
    assert stream["nb_frames"] == "15"
    assert stream["width"] == 1920
    assert stream["height"] == 1080
    assert stream["pix_fmt"] == "yuv420p"


def test_velocity_is_zero_at_both_ends():
    assert _lanczos.quintic_velocity(0.0) == 0.0
    assert _lanczos.quintic_velocity(1.0) == 0.0
    start = _lanczos.CameraWaypoint(1000, 700, 1.7)
    end = _lanczos.CameraWaypoint(1500, 900, 2.4)
    assert _lanczos.sample_camera(start, end, 0.0) == start
    assert _lanczos.sample_camera(start, end, 0.05) == start
    assert _lanczos.sample_camera(start, end, 1.0) == end
    assert _lanczos.sample_camera(start, end, 0.97) == end
    mid = _lanczos.sample_camera(start, end, 0.5)
    assert start.cx < mid.cx < end.cx
    assert start.zoom < mid.zoom < end.zoom
    step = 1e-3
    travel = abs(_lanczos.sample_camera(start, end, 0.5 + step).cx - _lanczos.sample_camera(start, end, 0.5 - step).cx)
    ends = abs(_lanczos.sample_camera(start, end, step).cx - start.cx)
    assert ends == 0.0
    assert travel > 0.2


def test_warp_uses_float32_lanczos_and_draws_callouts_after(monkeypatch):
    seen = {}
    real = _lanczos.cv2.warpAffine

    def wrap(image, matrix, size, flags=None, borderMode=None):
        seen["flags"] = flags
        seen["dtype"] = matrix.dtype
        seen["border"] = borderMode
        seen["shape"] = matrix.shape
        return np.full((size[1], size[0], image.shape[2]), 255, dtype=np.uint8)

    monkeypatch.setattr(_lanczos.cv2, "warpAffine", wrap)
    camera = _lanczos.CameraWaypoint(1280.4, 720.25, 1.8)
    frame = _lanczos.warp_frame(_plate(), camera)
    assert seen["flags"] == cv2.INTER_LANCZOS4
    assert seen["dtype"] == np.float32
    assert seen["border"] == cv2.BORDER_REPLICATE
    assert seen["shape"] == (2, 3)
    assert np.any(np.all(frame == np.array(_lanczos.CRIMSON_BGR, dtype=np.uint8), axis=2))
    monkeypatch.setattr(_lanczos.cv2, "warpAffine", real)
    matrix = _lanczos.affine_matrix(_PLATE_W, _PLATE_H, camera)
    assert matrix.dtype == np.float32
    assert abs(float(matrix[0, 2]) - round(float(matrix[0, 2]))) > 1e-3


def test_callout_tracks_the_anchor_including_a_clamped_corner():
    center = _lanczos.CameraWaypoint(1280, 720, 1.8)
    center_frame = _lanczos.warp_frame(_plate(), center)
    center_dot = _crimson_centroid(center_frame)
    expect_x, expect_y = _screen(center)
    assert abs(expect_x - 960.0) <= 0.5
    assert abs(expect_y - 540.0) <= 0.5
    assert abs(center_dot[0] - expect_x) < 1.0
    assert abs(center_dot[1] - expect_y) < 1.0
    corner = _lanczos.CameraWaypoint(128, 72, 3.2)
    corner_frame = _lanczos.warp_frame(np.full((_PLATE_H, _PLATE_W, 3), 180, dtype=np.uint8), corner)
    dot = _crimson_centroid(corner_frame)
    expect_x, expect_y = _screen(corner)
    assert abs(dot[0] - expect_x) < 1.0
    assert abs(dot[1] - expect_y) < 1.0
    assert abs(dot[0] - 960.0) > 100.0
    labeled = _lanczos.CameraWaypoint(20, 20, 3.8, caption="ENTRY")
    labeled_frame = _lanczos.warp_frame(np.full((_PLATE_H, _PLATE_W, 3), 180, dtype=np.uint8), labeled)
    layout = _lanczos.callout_layout(_PLATE_W, _PLATE_H, labeled)
    assert layout["label_x"] >= 96
    assert layout["label_y"] >= 54
    assert layout["label_x"] + layout["label_w"] <= 1920 - 96
    assert layout["label_y"] + layout["label_h"] <= 1080 - 54
    x0 = int(layout["label_x"])
    y0 = int(layout["label_y"])
    x1 = int(layout["label_x"] + layout["label_w"])
    y1 = int(layout["label_y"] + layout["label_h"])
    assert float(labeled_frame[y0:y1, x0:x1].std()) > 2.0


def test_subpixel_pan_optical_flow_is_smooth():
    image = np.full((_PLATE_H, _PLATE_W, 3), 28, dtype=np.uint8)
    image[::40, :, :] = (64, 70, 78)
    image[:, ::40, :] = (64, 70, 78)
    image[180:196, :, :] = (24, 28, 32)
    image[:, 420:436, :] = (24, 28, 32)
    image[700:732, 1100:1132] = (255, 255, 255)
    step = 0.35
    centroids = []
    for index in range(8):
        frame = _lanczos.warp_frame(image, _lanczos.CameraWaypoint(1100 + index * step, 720, 1.8))
        mask = (frame[:, :, 0] > 200) & (frame[:, :, 1] > 200) & (frame[:, :, 2] > 200)
        ys, xs = np.nonzero(mask)
        assert xs.size > 0
        centroids.append(float(xs.mean()))
    flow = np.diff(np.array(centroids))
    assert float(np.max(np.abs(flow))) < 0.9
    assert float(np.min(np.abs(flow))) > 0.3
    assert float(flow.std()) < 0.05


def test_render_memory_stays_flat():
    image = _plate()
    camera = _lanczos.CameraWaypoint(1280, 720, 1.8)
    _lanczos.warp_frame(image, camera)

    def rss_kb() -> int:
        for line in Path("/proc/self/status").read_text(encoding="utf8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
        raise AssertionError("VmRSS missing")

    before = rss_kb()
    for index in range(12):
        _lanczos.warp_frame(image, _lanczos.CameraWaypoint(1200 + index * 0.4, 700, 1.9))
    assert rss_kb() - before < 80_000


def test_missing_ffmpeg_skips_mux_and_keeps_the_frame_count(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(_lanczos.shutil, "which", lambda _name: None)
    image = _plate()
    path = tmp_path / "skipped.mp4"
    frames = _lanczos.render_mp4(image, _lanczos.CameraWaypoint(1280, 720, 1.8), _lanczos.CameraWaypoint(1400, 760, 2.0), 0.5, str(path))
    assert frames == 15
    assert not path.is_file()
    manifest = json.loads(_lanczos.grade_manifest_path(str(path)).read_text(encoding="utf8"))
    assert manifest["mux"] == "skipped"
    assert manifest["mux_skipped_reason"] == "ffmpeg not found"
    assert manifest["apply_grain"] is True
    assert manifest["nb_frames"] == 15


def test_broken_pipe_includes_the_full_ffmpeg_diagnostic(tmp_path: Path, monkeypatch):
    diagnostic = b"ffmpeg diagnostic start " + b"tail-" * 400 + b" UNIQUE-DIAGNOSTIC-END"

    class _Stdin:
        def write(self, _data):
            raise BrokenPipeError("closed")

        def close(self):
            return None

    class _Process:
        stdin = _Stdin()
        stderr = io.BytesIO(diagnostic)
        stdout = None

        def wait(self):
            return 1

    monkeypatch.setattr(_lanczos.subprocess, "Popen", lambda *_args, **_kwargs: _Process())
    try:
        _lanczos.render_mp4(
            _plate(),
            _lanczos.CameraWaypoint(1280, 720, 1.8),
            _lanczos.CameraWaypoint(1320, 740, 1.9),
            0.5,
            str(tmp_path / "broken.mp4"),
        )
    except _lanczos.LanczosRenderError as error:
        message = str(error)
    else:
        raise AssertionError("expected LanczosRenderError")
    assert "UNIQUE-DIAGNOSTIC-END" in message
    assert len(message) > 800


def test_ffmpeg_command_is_ungraded_cfr():
    command = _lanczos.ffmpeg_command("clip.mp4")
    text = " ".join(command)
    assert "-pix_fmt bgr24" in text
    assert "-s 1920x1080" in text
    assert "-c:v libx264" in text
    assert "-pix_fmt yuv420p" in text
    assert "-crf 15" in text
    assert "-preset medium" in text
    assert "-r 30" in text
    assert "-fps_mode cfr" in text
    lowered = text.lower()
    assert "noise" not in lowered
    assert "vignette" not in lowered
    assert "geq" not in lowered
