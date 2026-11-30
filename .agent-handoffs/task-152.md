# Task 152 Handoff

- Task: 152 — Validate Milestone M1-P2 Visual Engines Exit Gate
- Branch: `task/152-m1-p2-exit`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: gate recorded, not signed off
- Owned paths touched: `artifacts/milestones/M1_P2_EXIT_CHECK.md`, `tools/verify_m1_p2.ps1`, `.agent-handoffs/task-152.md`
- Dependencies added: none
- Verification: `pwsh -NoProfile -File tools/verify_m1_p2.ps1` exited 1. Offline. No paid call.
- Incomplete: `fixtures/ep_golden_01.json` is not on main, so the three packages were not compiled against it and that compile has no checksum, timing, or pass count. `python_motion` pytest printed `96 passed in 36.36s`. `crime_scene_2k` pytest printed `60 passed in 12.70s`. Vitest for `render_catalog` printed `Tests  15 failed | 418 passed (433)` and exited 1. `line_boil.test.tsx` and `stick_emotions.test.tsx` are `node:test` files; Node refused `.tsx` (`ERR_UNKNOWN_FILE_EXTENSION`) and `@tc/render_catalog` has no test script, so those assertions did not run. `visual_regression.test.ts` deleted `packages/render_catalog/src/rig/StickEmotions.tsx`; the gate restored it from HEAD.
- Notes for the next agent: Do not treat the package-suite summaries as a golden-fixture pass. Do not add `fixtures/ep_golden_01.json` in this task; `packages/python_motion/tests/test_service_e2e.py` and `packages/crime_scene_2k/tests/test_cli_batch.py` assert that the file is absent. `react` is not installed for `@tc/render_catalog`, and several vitest files fail with `Cannot find package 'react'`. Do not merge.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 152
TC-Track: Part 2
TC-Never-Merge: true
```
