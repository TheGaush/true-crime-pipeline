"""Resolution and aspect stress for crops, ingestion, and full-bleed frames.

The stills below are the ones a documentary batch actually sees: 4K, 1440p,
an exact 2048-wide plate, 4:3 archival photos, and a 3440x1440 panorama.
Every delivered frame is 1920x1080 from the still itself. Nothing is padded.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageOps

from crime_scene_2k.anchor_loader import AnchorBoundsError, load_plate
from crime_scene_2k.crop_math import ZOOM_MAX, ZOOM_MIN, crop_window
from crime_scene_2k.lanczos_renderer import SCREEN_H, SCREEN_W, CameraWaypoint, render_mp4, warp_frame

# (width, height). 2048x1536 and 2400x1800 are 4:3. 3440x1440 is ultrawide.
STILLS = (
    (3840, 2160),
    (2560, 1440),
    (2048, 1152),
    (2048, 1536),
    (2400, 1800),
    (3440, 1440),
)
ULTRAWIDE = (3440, 1440)
ANCHOR = [{"col": "E", "row": 5, "span_cols": 2, "span_rows": 2}]
_MB = 1024 * 1024


def _scene(width: int, height: int) -> np.ndarray:
    """BGR gradient. Flat padding would show up as a row or column with no variation."""
    y, x = np.mgrid[0:height, 0:width]
    image = np.empty((height, width, 3), dtype=np.uint8)
    image[..., 0] = np.uint8(40 + (x * 180) // max(width - 1, 1))
    image[..., 1] = np.uint8(30 + (y * 160) // max(height - 1, 1))
    image[..., 2] = np.uint8(70 + ((x + y) * 40) // max(width + height - 2, 1))
    return np.ascontiguousarray(image)


def _write_png(path: Path, image_bgr: np.ndarray) -> None:
    rgb = np.ascontiguousarray(image_bgr[:, :, ::-1])
    Image.fromarray(rgb, "RGB").save(path, format="PNG")


def _upright(path: Path) -> Image.Image:
    """Apply an EXIF orientation tag before anyone measures (W, H)."""
    with Image.open(path) as image:
        upright = ImageOps.exif_transpose(image)
        if upright is None:
            upright = image
        return upright.copy()


def _rss_bytes() -> int:
    for line in Path("/proc/self/status").read_text(encoding="utf8").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError("VmRSS missing")


def _max_crop_w(width: int, height: int) -> float:
    """Widest 16:9 window that fits. This is the zoom = 1.0 ceiling."""
    return min(float(width), height * 16.0 / 9.0)


def _assert_window(width: int, height: int, window) -> None:
    window.assert_inside(width, height)
    assert ZOOM_MIN - 1e-6 <= window.zoom <= ZOOM_MAX + 1e-6
    assert 0.0 <= window.x0
    assert 0.0 <= window.y0
    assert window.crop_h <= height + 1e-6
    assert window.crop_w <= _max_crop_w(width, height) + 1e-3
    assert window.crop_w / window.crop_h == pytest.approx(16 / 9, abs=1e-4)


def _assert_full_bleed(frame: np.ndarray) -> None:
    assert frame.shape == (SCREEN_H, SCREEN_W, 3)
    assert frame.dtype == np.uint8
    # A letterbox or pillarbox is a flat bar. The scene gradient varies on both axes.
    assert float(frame.std(axis=(1, 2)).min()) > 2.0
    assert float(frame.std(axis=(0, 2)).min()) > 2.0
    assert not np.any(np.all(frame < 8, axis=2))
    assert not np.array_equal(frame[0], frame[-1])
    assert not np.array_equal(frame[:, 0], frame[:, -1])


def test_crops_stay_16_9_inside_every_still():
    for width, height in STILLS:
        for zoom in (ZOOM_MIN, 2.4, 3.2):
            window = crop_window(width, height, "E", 5, 2, 2, target_zoom=zoom)
            _assert_window(width, height, window)
        for col, row in (("A", 1), ("J", 1), ("A", 10), ("J", 10)):
            corner = crop_window(width, height, col, row, 1, 1, target_zoom=3.2)
            _assert_window(width, height, corner)


def test_four_by_three_uses_a_16_9_window_and_does_not_pad(tmp_path: Path):
    width, height = 2400, 1800
    assert width * 3 == height * 4
    window = crop_window(width, height, "E", 5, 2, 2, target_zoom=ZOOM_MIN)
    _assert_window(width, height, window)
    # The 16:9 window is shorter than the photo, so the tour crops the still.
    assert window.crop_h < height
    assert window.y0 > 0.0
    assert window.y0 + window.crop_h < height
    path = tmp_path / "four_by_three.png"
    _write_png(path, _scene(width, height))
    plate = load_plate(str(path), ANCHOR)
    assert (plate.width_px, plate.height_px) == (width, height)
    assert (plate.output_width, plate.output_height) == (SCREEN_W, SCREEN_H)
    frame = warp_frame(_scene(width, height), CameraWaypoint(width / 2, height / 2, ZOOM_MIN))
    _assert_full_bleed(frame)


def test_ultrawide_naive_crop_height_exceeds_the_still():
    width, height = ULTRAWIDE
    naive_h = width * 9.0 / 16.0
    assert naive_h == pytest.approx(1935.0)
    assert naive_h > height
    ceiling = _max_crop_w(width, height)
    assert ceiling == pytest.approx(2560.0)
    window = crop_window(width, height, "E", 5, 6, 4, target_zoom=ZOOM_MIN)
    _assert_window(width, height, window)
    assert window.zoom == pytest.approx(ZOOM_MIN)
    assert window.crop_w <= ceiling
    assert window.crop_h < naive_h
    frame = warp_frame(_scene(width, height), CameraWaypoint(width / 2, height / 2, window.zoom))
    _assert_full_bleed(frame)


def test_rendered_frames_never_letterbox():
    for width, height in STILLS:
        window = crop_window(width, height, "C", 4, 2, 2, target_zoom=1.8)
        _assert_window(width, height, window)
        frame = warp_frame(_scene(width, height), CameraWaypoint(width / 2, height / 2, 1.8))
        _assert_full_bleed(frame)


def test_under_1920_wide_is_rejected_and_1920_is_kept(tmp_path: Path):
    for size in ((1919, 1080), (1280, 720), (1919, 1440)):
        path = tmp_path / f"{size[0]}x{size[1]}.png"
        Image.new("RGB", size, (0xE9, 0xE2, 0xD2)).save(path)
        with pytest.raises(AnchorBoundsError, match=rf"{size[0]}x{size[1]}"):
            load_plate(str(path), ANCHOR)
    legal = tmp_path / "hd.png"
    Image.new("RGB", (1920, 1080), (0xE9, 0xE2, 0xD2)).save(legal)
    plate = load_plate(str(legal), [{"col": "A", "row": 1, "span_cols": 1, "span_rows": 1}])
    assert (plate.width_px, plate.height_px) == (1920, 1080)


def test_exif_orientation_is_applied_before_measuring(tmp_path: Path):
    stored = Image.fromarray(_scene(2160, 3840)[:, :, ::-1], "RGB")
    exif = Image.Exif()
    exif[274] = 6
    jpeg = tmp_path / "phone.jpg"
    png_tagged = tmp_path / "phone_tagged.png"
    stored.save(jpeg, format="JPEG", exif=exif, quality=95)
    stored.save(png_tagged, format="PNG", exif=exif.tobytes())
    clean = tmp_path / "phone.png"
    for source in (jpeg, png_tagged):
        with Image.open(source) as raw:
            assert raw.size == (2160, 3840)
            assert raw.getexif().get(274) == 6
        upright = _upright(source)
        assert upright.size == (3840, 2160)
        assert upright.getexif().get(274) is None
        upright.save(clean, format="PNG")
        plate = load_plate(str(clean), ANCHOR)
        assert (plate.width_px, plate.height_px) == (3840, 2160)
        window = crop_window(plate.width_px, plate.height_px, plate.anchors[0].col, plate.anchors[0].row, 2, 2, target_zoom=1.6)
        _assert_window(plate.width_px, plate.height_px, window)
        image = cv2.imread(str(clean), cv2.IMREAD_COLOR)
        assert image is not None
        assert image.shape[:2] == (2160, 3840)
        frame = warp_frame(image, CameraWaypoint(plate.width_px / 2, plate.height_px / 2, window.zoom))
        _assert_full_bleed(frame)
        del image, frame


def test_half_second_micro_clip_fills_the_hd_frame(tmp_path: Path):
    width, height = 2400, 1800
    image = _scene(width, height)
    path = tmp_path / "micro.mp4"
    frames = render_mp4(
        image,
        CameraWaypoint(width / 2, height / 2, ZOOM_MIN),
        CameraWaypoint(width * 0.62, height * 0.45, 2.2),
        0.5,
        str(path),
    )
    assert frames == 15
    manifest = json.loads((tmp_path / "scene_grade_manifest.json").read_text(encoding="utf8"))
    assert manifest["width"] == SCREEN_W
    assert manifest["height"] == SCREEN_H
    assert manifest["nb_frames"] == 15
    assert manifest["fps_rational"] == "30/1"
    if manifest["mux"] == "skipped":
        assert manifest["mux_skipped_reason"] == "ffmpeg not found"
        return
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate,nb_frames,width,height",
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
    assert int(stream["width"]) == SCREEN_W
    assert int(stream["height"]) == SCREEN_H
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
        check=True,
        capture_output=True,
    )
    decoded = np.frombuffer(raw.stdout, dtype=np.uint8).reshape(SCREEN_H, SCREEN_W, 3)
    _assert_full_bleed(decoded)
    del image, decoded


def test_4k_plate_stays_under_300mb(tmp_path: Path):
    path = tmp_path / "four_k.png"
    _write_png(path, _scene(3840, 2160))
    before = _rss_bytes()
    plate = load_plate(str(path), ANCHOR)
    encoded = np.frombuffer(path.read_bytes(), dtype=np.uint8)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    assert image is not None
    frame = warp_frame(image, CameraWaypoint(1920, 1080, ZOOM_MIN))
    _assert_full_bleed(frame)
    growth = _rss_bytes() - before
    assert growth < 300 * _MB
    assert (plate.width_px, plate.height_px) == (3840, 2160)
    del encoded, image, frame
