# Task 151 Handoff

- Task: 151
- Branch: `task/151-aspect-stress`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/crime_scene_2k/tests/test_aspect_stress.py`, `.agent-handoffs/task-151.md`
- Dependencies added: none (`pyproject.toml` and production modules were not edited)
- Verification: `python3 -m pytest packages/crime_scene_2k/tests/test_aspect_stress.py -q` — 8 passed in 5.20s. Offline. ffmpeg 6.1.1 was present, so the 0.5s clip muxed at `30/1`, 15 frames, `1920x1080`.
- Incomplete: none in the owned files
- Notes for the next agent: Import `crop_window` from `crime_scene_2k.crop_math` and `warp_frame` / `render_mp4` from `crime_scene_2k.lanczos_renderer` on main. Do not copy those modules. A 3440x1440 still has naive `W * 9/16 = 1935`, which is taller than `H`. The widest 16:9 window is `min(W, H * 16/9) = 2560`, and the returned crop stays inside that ceiling at zoom 1.6. 4:3 stills (`2048x1536`, `2400x1800`) use a shorter 16:9 window and the 1920x1080 plate has no letterbox or pillarbox. `load_plate` rejects width under 1920 (`1919x1080`, `1280x720`) and accepts `1920x1080`. It reads PNG IHDR, so an `Orientation=6` phone still is transposed with `PIL.ImageOps.exif_transpose` before measuring: stored `2160x3840` becomes `3840x2160`, and the cleaned PNG has no orientation tag. One 4K decode plus one Lanczos warp stayed under 300 MB RSS. Do not merge.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 151
TC-Track: Part 2
TC-Never-Merge: true
```
