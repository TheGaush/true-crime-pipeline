# Task 155 Handoff

- Task: 155
- Branch: `task/155-batch-desk`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: packages/flow_adapter/src/flow_adapter/batch_desk_backend.py, packages/flow_adapter/tests/test_batch_desk_backend.py, .agent-handoffs/task-155.md
- Dependencies added: none
- Verification: `python3 -m pytest packages/flow_adapter/tests/test_batch_desk_backend.py -q` (15 passed). `tests/integration/test_conveyor_chaos_soak.py` also passed.
- Incomplete: none in the owned files
- Notes for the next agent: `flow_adapter` is already on main. This module does not import the task 153 interactions backend, and the tests load the file directly. The clock is `SimulatedClock`. Each account unlocks at first spend plus 86700000 ms, not at midnight. At most 3 episodes wait, oldest first. Spent credits above half finish the episode when the 14-day wave is at most 5. A wave above 3 with under half spent aborts and refunds the open hold. Daily credits drop only on a confirmed clip or a safety fail. Do not merge.

Commit only on the task branch. Do not merge or change git config.

```
TC-Task-ID: 155
TC-Track: Part 2
TC-Never-Merge: true
```
