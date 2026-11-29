# Task 149 Handoff

- Task: 149
- Branch: `task/149-drift-benchmark`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: packages/crime_scene_2k/tests/test_drift_regression.py, .agent-handoffs/task-149.md
- Dependencies added: none
- Verification: python3 -m pytest packages/crime_scene_2k/tests/test_drift_regression.py -q — 5 passed.
- Incomplete: none in the owned files
- Notes for the next agent: Twenty synthetic layouts warp through crop math, the callout projector, and the Lanczos renderer. OpenCV measures the crimson circle against the marker. The widest miss in this run was 0.26px, and every layout stayed inside 1920x1080. Corner plates A1, J10, J1, and A10 are not pinned to screen center. The 4x1 counter and 1x4 bookcase stay inside the span crop; a dot-only 3.8x zoom clips them. The illustrative label sits inside the 96 by 54 safe margin. The directional miss rate is measured (15/20 on this run) and is not a preset. The benchmark JSON is written under artifacts/benchmarks/ and must not be committed. Do not merge.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 149
TC-Track: Part 2
TC-Never-Merge: true
```
