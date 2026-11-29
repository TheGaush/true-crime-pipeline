# Task 143 Handoff

- Task: 143
- Branch: `task/143-anchor-loader`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/crime_scene_2k/pyproject.toml`, `packages/crime_scene_2k/src/crime_scene_2k/anchor_loader.py`, `packages/crime_scene_2k/src/crime_scene_2k/__init__.py`, `packages/crime_scene_2k/tests/test_anchor_loader.py`, `.agent-handoffs/task-143.md`
- Dependencies added: `pydantic>=2.6,<3` (OpenCV, NumPy, and Pillow were already declared)
- Verification: `python3 -m pytest packages/crime_scene_2k/tests/test_anchor_loader.py -q` — 10 passed. `packages/crime_scene_2k/tests/test_aspect_stress.py` also passed.
- Incomplete: none in the owned files
- Notes for the next agent: Read-only consumer of locked `spatial_anchors`. Accepts `col`/`row` or `grid_cell`. Missing `x_px`/`y_px` become the cell center `((index + 0.5) / 10) * size`; pixels without a cell derive the cell. Provided pixels must sit within one cell of that center and inside `[0, W] x [0, H]`. Width under 1920 or height under 1080 raises `AnchorBoundsError` before OpenCV decodes. Missing, empty, or non-PNG bytes raise `Missing2KAssetError`. A burned-in 10x10 grid raises `BakedGridError`. Output frame is `1920x1080`; cell size uses the still's own dimensions. Do not merge.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 143
TC-Track: Part 2
TC-Never-Merge: true
```
