# Task 153 Handoff

- Task: 153
- Branch: `task/153-flow-adapter-backend`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/flow_adapter/pyproject.toml`, `packages/flow_adapter/src/flow_adapter/backend.py`, `packages/flow_adapter/src/flow_adapter/omni_interactions.py`, `packages/flow_adapter/src/flow_adapter/__init__.py`, `packages/flow_adapter/tests/test_omni_interactions.py`, `.agent-handoffs/task-153.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/flow_adapter/tests/test_omni_interactions.py -q` (19 passed). `packages/flow_adapter/tests/test_resilience_chaos.py` also passed.
- Incomplete: no live Interactions client is constructed or called. Dispatch uses an injected transport. Do not add a `live_sandbox` test that opens a socket.
- Notes for the next agent: `GeminiOmniInteractionsBackend` is the default `FlowAssetBackend`. Model id, SDK floor, resolution, and `usd_per_sec` come from `providers.yaml`. A paid `create` runs only after a committed `budget_reservations` row with status `RESERVED`. Timeout or in-flight crash sets `flow_jobs.state = UNKNOWN_RECONCILE` and `budget_reservations.status = UNKNOWN_HOLD`, and the same scene does not call `create` again until `reconcile` or `startup`. Missing `GEMINI_API_KEY` raises `MissingProviderCredentialsError` before any reserve. `VertexVeoEnterpriseBackend` refuses a Developer API key. The SQLite trigger `trg_budget_cap_guard` enforces the episode micro-USD cap loaded from config (`10400000` in the repo file).

Commit only on the task branch. Do not merge, push, or change git config.

```
TC-Task-ID: 153
TC-Track: Part 2
TC-Never-Merge: true
```
