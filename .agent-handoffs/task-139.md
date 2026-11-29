# Task 139 Handoff

- Task: 139 SHA-256 asset cache and keyframe indexer
- Branch: `task/139-asset-cache`
- Worktree: `/agent/repos/true-crime-pipeline` (branch checkout, not a separate worktree)
- Track: Part 2
- Status: implemented, tests passed, not merged
- Owned paths touched:
  - `packages/python_motion/src/python_motion/asset_cache.py`
  - `packages/python_motion/tests/test_asset_cache.py`
  - `.agent-handoffs/task-139.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/python_motion/tests/test_asset_cache.py -q` — 18 passed in 0.19s. The run loaded the repo zero-spend guard from `pyproject.toml`. No network from the tests.
- Incomplete: `python_motion/__init__.py` still exports the service, not this cache. That file is outside this task.
- Notes for the next agent: construct `AssetCache(root)`. `key_for(scene, case_bible, kind, role)` hashes the normalized visual payload, the CaseBible palette (`case_bible_hash`), and `generator_version` (`python_motion.asset_cache.v1` unless overridden). Kinds are `bookend`, `trajectory`, and `sfx`. `get` returns a hit only when the file exists and starts with a PNG or RIFF header. `get_or_create` replaces a corrupt slot. `put` writes `name.pid.tid.tmp`, fsyncs, then `os.replace`. Disk-full `OSError` unlinks that tmp and raises `CacheStorageError`. `prune_stale()` drops assets and tmp files older than 30 days. `keyframe(scene_id, role)` reads `keyframe_index.json`. Pass a telemetry callback or read `telemetry_events.jsonl`. Do not merge.

Commit only on the task branch. Do not merge or change git config. This branch is pushed only because the task assignment asked for a PR.

```
TC-Task-ID: 139
TC-Track: Part 2
TC-Never-Merge: true
```
