# Task 147 Handoff

- Task: 147
- Branch: `task/147-lanczos-renderer`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: packages/crime_scene_2k/src/crime_scene_2k/lanczos_renderer.py, packages/crime_scene_2k/tests/test_lanczos_renderer.py, .agent-handoffs/task-147.md
- Dependencies added: none (`pyproject.toml` was not edited)
- Verification: `python3 -m pytest packages/crime_scene_2k/tests/test_lanczos_renderer.py -q` — 9 passed. Synthetic 2560x1440 plate. ffmpeg 6.1.1 was present, so the CFR mux ran (`30/1`, `yuv420p`, 15 frames). A missing ffmpeg path is covered by monkeypatch and records `mux: skipped`.
- Incomplete: none in the owned files
- Notes for the next agent: Tasks 145 and 146 are on origin/main. This module calls `crop_math.crop_window` and `callout_projector.project` / `place_label`. It does not copy those files. `cv2.warpAffine` uses `INTER_LANCZOS4` and a float32 matrix, with `BORDER_REPLICATE`. The ease is hold, then quintic travel, then hold, so velocity is 0 at both ends. Crimson callouts are drawn after the warp at 1920x1080. No film grain and no vignette. The intermediate is CFR 30 fps yuv420p (`libx264`, crf 15, preset medium) plus `scene_grade_manifest.json` (`apply_grain: true`). Do not merge.

```
TC-Task-ID: 147
TC-Track: Part 2
TC-Never-Merge: true
```
