# Task 135 Handoff

- Task: 135
- Branch: `task/135-bookend-keyframes`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented, tests passed, not merged
- Owned paths touched:
  - `packages/python_motion/src/python_motion/bookend_generator.py`
  - `packages/python_motion/tests/test_bookend_generator.py`
  - `.agent-handoffs/task-135.md`
- Dependencies added: none (`pyproject.toml` unchanged)
- Verification: `python3 -m pytest packages/python_motion/tests/test_bookend_generator.py -q` passed 6/6 in 2.35s. Related adversarial bookend checks also passed. No Flow call and no network.
- Incomplete: none in the owned files
- Notes for the next agent: `BookendRequest` stays the caller API (`service.py` and the adversarial gauntlet construct it positionally). `BookendRequest.from_scene` reads a `FLOW_HERO_VIDEO` scene mapping, including golden `scenes[]` rows. Law 12 is `InputImageSafetyValidator` on main. A failed verdict raises `BookendSafetyError` before any PNG or meta is written, with `budget_reserved_micro_usd == 0`. Do not merge (`TC-Never-Merge: true`).

Commit only on the task branch. Do not merge or change git config. This branch is pushed only because the task assignment asked for a PR.

```
TC-Task-ID: 135
TC-Track: Part 2
TC-Never-Merge: true
```

## What landed

`BookendGenerator.generate` still writes local bookends for a `BookendRequest`:

- `TEXT_TO_VIDEO`: no PNGs. Meta only. `start_frame` and `end_frame` are null.
- `FIRST_FRAME` (3s–15s, clamped): `<scene_id>_start.png` only.
- `FIRST_AND_LAST_FRAME` (3s–10s, clamped): a continuous pair. Actor travel above 65% of the frame is clamped. An identical beat gets a 3% position shift plus a 3% shadow scale.
- Default size is 1280x720. 1920x1080 is used only when the request or scene asks for it.
- Every plate is passed through `InputImageSafetyValidator` before the output directory is created.

`BookendRequest.from_scene` accepts a hero scene dict (`prompt_mode` on the scene or under `timeline_spec_json`, duration from `duration_sec` or start/end milliseconds). Other engines raise `BookendError` with code `ENGINE` and write nothing.

## Verification

```
python3 -m pytest packages/python_motion/tests/test_bookend_generator.py -q
6 passed in 2.35s
```
