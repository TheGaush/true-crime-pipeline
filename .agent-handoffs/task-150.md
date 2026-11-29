# Task 150 Handoff

- Task: 150
- Branch: `task/150-crime-scene-cli`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/crime_scene_2k/src/crime_scene_2k/cli.py`, `packages/crime_scene_2k/tests/test_cli_batch.py`, `.agent-handoffs/task-150.md`
- Dependencies added: none (`pyproject.toml` and `__init__.py` were not edited)
- Verification: `python3 -m pytest packages/crime_scene_2k/tests/test_cli_batch.py -q` — 3 passed in 2.42s.
- Incomplete: none in the owned files
- Notes for the next agent: `crime-scene-2k render --manifest --stills-dir --out-dir [--scene]` plans each `STILL_2K_PANZOOM` scene with `SpatialTourSequencer`, sizes crops with `crop_window`, projects the callout with `project` / `place_label`, and encodes through `warp_frame` plus the Lanczos `ffmpeg_command`. Workers are threads, at most `min(4, cpu_count)`. Each worker opens the still itself. A missing still raises `MISSING_STILL` with a structured list before `ThreadPoolExecutor` starts, and `--scene` for an unknown id exits 2. Success writes `2k_render_report.json` and merges `scene_grade_manifest.json` (`apply_grain: true`). With ffmpeg present, each MP4 is probed at `1920x1080` and `30/1` before the report is written. `fixtures/ep_golden_01.json` is not in the tree; the tests used a tiny local `2560x1440` fixture (`room.png`, two `0.2s` scenes) and recorded `local_tiny`. ffmpeg and ffprobe are installed here (`/usr/bin/ffmpeg`), so the live run muxed and probed. The suite also hides ffmpeg and checks that the report and the missing-still error still happen with `mux: skipped` and no pool. Do not merge.

```
TC-Task-ID: 150
TC-Track: Part 2
TC-Never-Merge: true
```
