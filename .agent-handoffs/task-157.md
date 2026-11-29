# Task 157 Handoff

- Task: 157
- Branch: `task/157-vision-qa`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: packages/flow_adapter/src/flow_adapter/vision_qa.py, packages/flow_adapter/tests/test_vision_qa.py, .agent-handoffs/task-157.md
- Dependencies added: none (`pyproject.toml` unchanged)
- Verification: `python3 -m pytest packages/flow_adapter/tests/test_vision_qa.py -q` — 7 passed in 0.76s
- Incomplete: none in the owned files
- Notes for the next agent: `flow_adapter` is already on main. This module stays self-contained (stdlib plus local ffmpeg) and does not import sibling tasks. The judge is injected. No live vision API and no spend. Three stills are sampled at 0.2s, mid-duration, and T-0.2s and stored as 720p JPEGs. The video file is never attached to the judge request. Blank frames and crimson bursts fail before the model. Garbled text and a morph fail from the mocked rubric. A clean clip passes. Smooth shadow motion is called out in the rubric and does not trip the flash heuristic. An unreachable mock is retried once (`sleep(0.5)`) and then fails closed: `state` and `qa_verdict` are `PENDING_MANUAL_SPOT_CHECK`. ffmpeg 6.1.1 was present for this run, so the video sampling test ran. When ffmpeg is missing, `review` raises `FfmpegUnavailable` and `review_stills` runs the same verdict logic on still frames (covered by hiding ffmpeg in the test). Do not merge.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 157
TC-Track: Part 2
TC-Never-Merge: true
```
