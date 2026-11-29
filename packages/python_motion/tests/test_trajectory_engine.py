"""Spline, cone, zero-length, and 30 fps checks for the trajectory engine."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

_PATH = Path(__file__).resolve().parents[1] / "src" / "python_motion" / "trajectory_engine.py"
_SPEC = importlib.util.spec_from_file_location("tc_task136_trajectory", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_traj = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _traj
_SPEC.loader.exec_module(_traj)


def _red_pixels(frame: np.ndarray) -> int:
    red = frame[..., 0].astype(np.int16)
    green = frame[..., 1].astype(np.int16)
    blue = frame[..., 2].astype(np.int16)
    return int(np.count_nonzero((red > 160) & (red > green * 1.8) & (red > blue * 1.8)))


def test_spline_easing_and_bearing():
    points = [(100.0, 200.0), (400.0, 220.0), (700.0, 500.0), (900.0, 300.0)]
    start = _traj.catmull_rom(points, 0.0)
    end = _traj.catmull_rom(points, 1.0)
    mid = _traj.catmull_rom(points, 0.5)
    assert start == (100.0, 200.0)
    assert abs(end[0] - 900.0) < 1.0
    assert abs(end[1] - 300.0) < 1.0
    assert mid != start
    assert _traj.ease_in_out_cubic(0.0) == 0.0
    assert _traj.ease_in_out_cubic(1.0) == 1.0
    assert _traj.ease_in_out_cubic(0.5) == 0.5
    assert _traj.bearing_deg((0.0, 0.0), (0.0, -10.0)) == 0.0
    assert _traj.bearing_deg((0.0, 0.0), (10.0, 0.0)) == 90.0
    assert _traj.bearing_deg((0.0, 0.0), (0.0, 10.0)) == 180.0
    assert _traj.bearing_deg((0.0, 0.0), (-10.0, 0.0)) == 270.0


def test_zero_length_and_long_polylines_do_not_crash():
    still = _traj.catmull_rom([(40.0, 40.0), (40.0, 40.0)], 0.7)
    assert still == (40.0, 40.0)
    near = _traj.catmull_rom([(5.0, 5.0), (5.0 + 5e-7, 5.0)], 0.4)
    assert near == (5.0, 5.0)
    dense = [(float(index), 10.0) for index in range(240)]
    simplified = _traj.rdp(dense, 1.5)
    assert len(simplified) < 10
    assert _traj.catmull_rom(dense, 1.0)[0] == 239.0
    kept = [(float(index), 0.0) for index in range(200)]
    assert len(_traj.prepare_points(kept)) == 200
    dropped = [(float(index), 0.0) for index in range(201)]
    assert len(_traj.prepare_points(dropped)) == 2
    spike = list(dropped)
    spike[100] = (100.0, 1.6)
    assert any(abs(point[1] - 1.6) < 1e-9 for point in _traj.rdp(spike, 1.5))
    flat = list(dropped)
    flat[100] = (100.0, 1.4)
    assert all(abs(point[1]) < 1e-9 for point in _traj.rdp(flat, 1.5))


def test_frame_clock_and_flow_palette(tmp_path: Path):
    assert _traj.frame_count(7.33) == 220
    assert _traj.progress_at(0, 220) == 0.0
    assert _traj.progress_at(219, 220) == 1.0
    assert _traj.progress_at(0, 1) == 1.0
    request = _traj.TrajectoryRequest(
        waypoints=((200.0, 400.0), (900.0, 500.0), (1400.0, 700.0)),
        duration_sec=0.5,
        out_path=str(tmp_path / "route.mp4"),
        for_flow_keyframe=True,
    )
    result = _traj.TrajectoryRenderer().render_mp4(request)
    assert result["nb_frames"] == 15
    assert result["pix_fmt"] == "yuv420p"
    assert result["r_frame_rate"] == "30/1"
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate,avg_frame_rate,nb_frames,pix_fmt,width,height",
            "-of",
            "json",
            request.out_path,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    assert stream["r_frame_rate"] == "30/1"
    assert stream["avg_frame_rate"] == "30/1"
    assert stream["nb_frames"] == "15"
    assert stream["pix_fmt"] == "yuv420p"
    assert int(stream["width"]) == 1920
    assert int(stream["height"]) == 1080
    frame = np.asarray(_traj.TrajectoryRenderer().render_frame(request, 0))
    assert frame.shape == (1080, 1920, 3)
    assert _red_pixels(frame) == 0


def test_overlay_target_uses_crimson_and_flow_does_not():
    renderer = _traj.TrajectoryRenderer()
    overlay = _traj.TrajectoryRequest(
        waypoints=((16.0, 24.0), (48.0, 24.0)),
        duration_sec=1 / 30,
        width=64,
        height=48,
        for_flow_keyframe=False,
        show_compass=False,
        show_ticks=False,
    )
    flow = _traj.TrajectoryRequest(
        waypoints=((16.0, 24.0), (48.0, 24.0)),
        duration_sec=1 / 30,
        width=64,
        height=48,
        for_flow_keyframe=True,
        show_compass=False,
        show_ticks=False,
    )
    assert _red_pixels(np.asarray(renderer.render_frame(overlay, 0))) > 0
    assert _red_pixels(np.asarray(renderer.render_frame(flow, 0))) == 0


def test_stationary_pulse_changes_without_dividing():
    renderer = _traj.TrajectoryRenderer()
    request = _traj.TrajectoryRequest(
        waypoints=((32.0, 24.0), (32.0, 24.0)),
        duration_sec=0.2,
        width=64,
        height=48,
        show_compass=False,
        show_ticks=False,
        for_flow_keyframe=False,
    )
    assert _traj.frame_count(0.2) == 6
    first = renderer.render_frame(request, 0)
    middle = renderer.render_frame(request, 3)
    assert first.tobytes() != middle.tobytes()
    assert _traj.catmull_rom(list(request.waypoints), _traj.progress_at(3, 6)) == (32.0, 24.0)
    assert _traj.pulse_amount(0.0) == 0.0
    assert _traj.pulse_amount(_traj.progress_at(3, 6)) > 0.5


def test_timestamp_ticks_and_cell_tower_arc():
    points = [(0.0, 0.0), (100.0, 0.0)]
    ticks = _traj.timestamp_ticks(points, duration_sec=4.0, step_sec=1.0, progress=1.0)
    assert [tick.time_sec for tick in ticks] == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert ticks[2].position[0] == 50.0
    assert abs(ticks[2].position[1]) < 1e-6
    early = _traj.timestamp_ticks(points, duration_sec=4.0, step_sec=1.0, progress=0.0)
    assert [tick.time_sec for tick in early] == [0.0]
    east = _traj.arc_intersections([(100.0, 100.0), (200.0, 100.0)], (100.0, 100.0), 90.0, 60.0, 50.0)
    assert len(east) == 1
    assert east[0][0] == 150.0
    assert east[0][1] == 100.0
    north = _traj.arc_intersections([(100.0, 100.0), (100.0, 0.0)], (100.0, 100.0), 90.0, 60.0, 50.0)
    assert north == []
    wrapped = _traj.arc_intersections([(0.0, 0.0), (0.0, -80.0)], (0.0, 0.0), 0.0, 40.0, 40.0)
    assert len(wrapped) == 1
    assert abs(wrapped[0][0]) < 1e-6
    assert abs(wrapped[0][1] + 40.0) < 1e-6


def test_gps_projection_north_and_east():
    west, east = _traj.project_gps([(40.0, -74.0), (40.0, -73.0)], width=200, height=200, margin_px=20)
    assert east[0] > west[0]
    assert abs(east[1] - west[1]) < 1e-6
    south, north = _traj.project_gps([(40.0, -74.0), (41.0, -74.0)], width=200, height=200, margin_px=20)
    assert north[1] < south[1]
    assert abs(north[0] - south[0]) < 1e-6


def test_transparent_png_sequence_is_deterministic(tmp_path: Path):
    request = _traj.TrajectoryRequest(
        waypoints=((12.0, 24.0), (52.0, 24.0)),
        duration_sec=2 / 30,
        width=64,
        height=48,
        transparent=True,
        show_compass=False,
    )
    renderer = _traj.TrajectoryRenderer()
    first = renderer.render_png_sequence(request, tmp_path / "a")
    second = renderer.render_png_sequence(request, tmp_path / "b")
    assert _traj.frame_count(request.duration_sec) == 2
    assert len(first) == 2
    assert Path(first[0]).name == "frame_00000.png"
    assert Path(first[1]).name == "frame_00001.png"
    plate = Image.open(first[0])
    assert plate.mode == "RGBA"
    assert plate.size == (64, 48)
    assert plate.getpixel((0, 47))[3] == 0
    assert Path(first[0]).read_bytes() == Path(second[0]).read_bytes()
    assert Path(first[1]).read_bytes() == Path(second[1]).read_bytes()
    repeated = renderer.render_frame(request, 1)
    assert repeated.tobytes() == Image.open(first[1]).tobytes()


def test_supersample_and_optional_manim(caplog):
    assert _traj.SUPERSAMPLE == 2
    assert _traj.supersampled_size(1920, 1080) == (3840, 2160)
    assert _traj.manim_available() is False
    assert _traj.resolve_backend("auto") == "pil"
    with caplog.at_level("WARNING"):
        assert _traj.resolve_backend("manim") == "pil"
    assert "pure PIL fallback" in caplog.text
    frame = _traj.TrajectoryRenderer().render_frame(
        _traj.TrajectoryRequest(
            waypoints=((8.0, 8.0), (40.0, 30.0)),
            duration_sec=1 / 30,
            width=48,
            height=32,
            show_compass=False,
            show_ticks=False,
        ),
        0,
        backend="manim",
    )
    assert frame.size == (48, 32)


def test_cone_and_long_track_render_on_a_small_plate():
    renderer = _traj.TrajectoryRenderer()
    cone = _traj.AzimuthCone(40.0, 24.0, 90.0, 50.0, 18.0)
    request = _traj.TrajectoryRequest(
        waypoints=((8.0, 8.0), (8.0, 8.0)),
        duration_sec=1 / 30,
        width=80,
        height=48,
        cones=(cone,),
        for_flow_keyframe=True,
        show_compass=False,
        show_ticks=False,
        show_target=False,
    )
    frame = np.asarray(renderer.render_frame(request, 0))
    assert _red_pixels(frame) == 0
    inked = frame[24, 50]
    assert int(inked.sum()) < int(sum(_traj.PARCHMENT)) - 30
    dense = _traj.TrajectoryRequest(
        waypoints=tuple((float(index), 20.0) for index in range(220)),
        duration_sec=1 / 30,
        width=64,
        height=48,
        show_compass=False,
        for_flow_keyframe=True,
    )
    rendered = renderer.render_frame(dense, 0)
    assert rendered.size == (64, 48)
    assert len(_traj.prepare_points(list(dense.waypoints))) == 2


def test_eased_marker_is_behind_the_linear_quarter():
    points = [(0.0, 0.0), (100.0, 0.0)]
    quarter = _traj.catmull_rom(points, 0.25)
    assert quarter[0] < 15.0
    assert abs(quarter[1]) < 1e-6
