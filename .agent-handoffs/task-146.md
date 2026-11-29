# Task 146 Handoff

- Task: 146
- Branch: `task/146-callout-projector`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: packages/crime_scene_2k/src/crime_scene_2k/callout_projector.py, packages/crime_scene_2k/tests/test_callout_projector.py, .agent-handoffs/task-146.md
- Dependencies added: none
- Verification: python3 -m pytest packages/crime_scene_2k/tests/test_callout_projector.py -q — 5 passed.
- Incomplete: none in the owned files
- Notes for the next agent: Crop math is on main (`crop_window` in crop_math.py) and is not copied or imported here. This module projects a supplied crop window: screen = ((anchor - origin) / crop) * 1920x1080. The crimson ring is that projected point. It is the plate center only when the anchor is the crop center (E5 at rest). Corner clamps (A1, J1, A10, J10) leave it offset. Labels flip to stay inside a 96px by 54px margin. Draw-in is 0.35s and fade-out is 0.25s, both using the crop at that instant. Do not merge.

Commit only on the task branch. Do not merge or change git config.

```
TC-Task-ID: 146
TC-Track: Part 2
TC-Never-Merge: true
```
