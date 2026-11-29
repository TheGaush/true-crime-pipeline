# Task 141 Handoff

- Task: 141
- Branch: `task/141-python-motion-service`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/python_motion/src/python_motion/service.py`, `packages/python_motion/src/python_motion/__init__.py`, `packages/python_motion/src/python_motion/__main__.py`, `packages/python_motion/tests/test_service_e2e.py`, `.agent-handoffs/task-141.md`
- Dependencies added: none (`pyproject.toml` was not edited). The service imports Pydantic v2, which was already installed in this environment and is the contracts stack used by `shared_contracts`. It is not declared on `python_motion` itself.
- Verification: `python3 -m pytest packages/python_motion/tests/test_service_e2e.py packages/python_motion/tests/test_determinism_replay.py -q` — 6 passed. Spend stays `$0` (`spend_usd: 0`, `remote_calls: 0`).
- Incomplete: `fixtures/ep_golden_01.json` is not in the repo. The e2e test writes a tiny local stand-in (two `FLOW_HERO_VIDEO` scenes, ten `CUE_IDS`, one 12-frame trajectory, a 1.2s 480p animatic). `python_motion.gauntlet` is not on main. The service stubs that hook and does not import or copy Task 140. `packages/python_motion/tests/test_adversarial_gauntlet.py` is already on `origin/main` (`7bb0710`); it is a test module, not a library, and this branch does not modify it.
- Notes for the next agent: `MotionAssetService.build` and `python -m python_motion build --manifest ... --out-dir ...` write `motion_assets_report.json`. Paths are `Path.as_posix()`. `--only-sfx` and `--only-bookends` skip the other stages and cannot be combined (exit 2). `--animatic` adds the 480p pre-flight on a full build. Every Flow start/end plate is re-checked with `InputImageSafetyValidator`; a failure writes the report with `ok: false` and exits 1. Bookends, the validator, SFX, trajectories, the animatic, and `AssetCache` are imported from main. Do not merge.

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 141
TC-Track: Part 2
TC-Never-Merge: true
```
