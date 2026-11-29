# Task 144 Handoff

- Task: 144
- Branch: `task/144-margin-grid`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/crime_scene_2k/src/crime_scene_2k/margin_grid.py`, `packages/crime_scene_2k/tests/test_margin_grid.py`, `.agent-handoffs/task-144.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/crime_scene_2k/tests/test_margin_grid.py -q` — 6 passed.
- Incomplete: none in the owned files
- Notes for the next agent: `packages/crime_scene_2k` is already on main (`pyproject.toml` declares Pillow). Tests still load `margin_grid.py` by path, same as the other package tests, so plain pytest does not need an editable install. `render_margin_grid` pads 64px `#1B1B1D` and paints A–J, 1–10, crisp ticks, and 12% hairlines in that margin only. Stops are `round(i * length / 10)` with the last stop pinned to the far edge, so a 2048px still does not drift 8px before column J. Interior pixels match the source. `write_preview` writes a new `*_grid_preview.png` and refuses the source path. Optional `footprints` and `crop_boxes` mark the copy only. Do not merge.

```
TC-Task-ID: 144
TC-Track: Part 2
TC-Never-Merge: true
```
