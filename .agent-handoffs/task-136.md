# Task 136 Handoff

- Task: 136
- Branch: `task/136-trajectory-renderer`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented, tests passed, not merged
- Owned paths touched:
  - `packages/python_motion/src/python_motion/trajectory_engine.py`
  - `packages/python_motion/tests/test_trajectory_engine.py`
  - `.agent-handoffs/task-136.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/python_motion/tests/test_trajectory_engine.py -q` — 11 passed in 1.35s. Offline. No GPU and no network.
- Incomplete: none in the owned files
- Notes for the next agent: import `TrajectoryRenderer` and `TrajectoryRequest` from `trajectory_engine.py`. Do not merge this branch (`TC-Never-Merge: true`).

Commit only on the task branch. Do not merge or change git config.

```
TC-Task-ID: 136
TC-Track: part2
TC-Never-Merge: true
```

## What landed

`trajectory_engine.py` keeps the API already called by `service.py` and the adversarial gauntlet: `TrajectoryRequest(waypoints, duration_sec, out_path, for_flow_keyframe, show_target)`, `TrajectoryRenderer.render_frame` / `render_mp4`, `TrajectoryError`, `catmull_rom`, `frame_count`, `progress_at`, `rdp`, and `bearing_deg`.

The route is an eased Catmull-Rom spline (`ease_in_out_cubic`). More than 200 points are simplified with Ramer-Douglas-Peucker at 1.5 px before sampling. A path whose length is under `1e-6` returns the first waypoint and draws a stationary pulse. It does not normalize a zero tangent.

Azimuth cones are compass bearings, clockwise from north, in slate `#3A4F66`. `arc_intersections` reports where a polyline crosses the arc. `project_gps` fits lat/lon into the frame with north up. Timestamp ticks sit on the spline and reveal up to the eased playhead.

Frames are drawn at 2x. Plates at or above 1280x720 resolve with a box filter so a 1080p sequence stays under the offline budget; smaller plates use Lanczos. Palette is ink `#1B1B1D`, parchment `#E9E2D2`, and slate `#3A4F66`. Crimson `#C92A2A` is the target ring only when `for_flow_keyframe` is false.

`render_png_sequence` writes `frame_00000.png` and up. Transparent requests stay RGBA. `render_mp4` muxes CFR `30/1` `yuv420p` and checks the stream with ffprobe. `nb_frames = max(1, round(duration_sec * 30))`. The last frame is `t = 1`, including a one-frame clip.

`resolve_backend("auto")` and `"pil"` stay on Pillow. `"manim"` falls back to Pillow when Manim is not installed and does not import it. `pyproject.toml` was not changed.

## Verification

```
python3 -m pytest packages/python_motion/tests/test_trajectory_engine.py -q
```

11 passed in 1.35s. The 1080p check encodes 15 frames at `30/1`, `yuv420p`, `1920x1080`, and finds no flow-keyframe pixels with `R > 160` and `R > 1.8 G` and `R > 1.8 B`.
