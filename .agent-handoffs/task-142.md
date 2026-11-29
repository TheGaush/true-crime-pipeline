# Task 142 Handoff

- Task: 142
- Branch: `task/142-motion-replay`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: packages/python_motion/tests/test_determinism_replay.py, packages/python_motion/pyproject.toml, .agent-handoffs/task-142.md
- Dependencies added: none. Exact pins only: numpy==2.5.5, opencv-python-headless==5.1.0.95, pillow==13.0.0, scipy==1.18.1
- Verification: python3 -m pytest packages/python_motion/tests/test_determinism_replay.py -q — 2 passed in 4.50s. Both cold runs are inside that total, under the 15s bound.
- Incomplete: none in the owned files
- Notes for the next agent: `MotionAssetService` imported from `python_motion` on main, so the local stand-in `_LocalMotionAssetService` in the test file was not used for the pytest replay. The stand-in stays for the case where that import fails. It calls `BookendGenerator`, `SfxSynthesizer`, `TrajectoryRenderer`, and `AssetCache` from main and does not copy task 141 `service.py`. A separate smoke of the stand-in also matched PNG, WAV, and report digests in 4.17s. Digests ignore wall-clock JSON fields and replace the output-directory prefix. PNG `tEXt` / `zTXt` / `iTXt` / `tIME` and WAV `LIST` chunks are stripped before SHA-256. Two one-frame trajectory MP4s are rendered and are not part of the byte digest. Bookend plates on main are already saved without `pnginfo`. SFX on main already uses `numpy.random.Generator(PCG64(seed))`. Do not merge. Do not commit benchmark artifacts.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 142
TC-Track: Part 2
TC-Never-Merge: true
```
