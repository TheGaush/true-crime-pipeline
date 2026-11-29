# Task 145 Handoff

- Task: 145
- Branch: `task/145-crop-math`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/crime_scene_2k/src/crime_scene_2k/crop_math.py`, `packages/crime_scene_2k/tests/test_crop_math.py`, `.agent-handoffs/task-145.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/crime_scene_2k/tests/test_crop_math.py -q` — 8 passed in 0.03s.
- Incomplete: none in the owned files
- Notes for the next agent: `crime_scene_2k` is already on main. The module is stdlib-only. Tests load `crop_math.py` by path so they do not import the package CLI. Zoom is `min(zoom_x, zoom_y)` with a 25% margin, clamped to `[1.6, 3.8]` and to a crop at least 540px wide when the still allows it. The window stays 16:9. An edge hit slides the window and does not change the zoom. Covered: corners A1, J1, A10, J10; A1 at `(100, 60)` clamps to `(0, 0)` at 3.2x; a 1x1 span caps at 3.8; a 1x4 span uses 2.0; wide 5x3 and 6x4 spans floor at 1.6. Upscale to 1920 is logged when `crop_w < 1920`. Do not merge.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 145
TC-Track: Part 2
TC-Never-Merge: true
```
