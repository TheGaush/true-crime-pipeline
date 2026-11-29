# Task 156 Handoff

- Task: 156
- Branch: `task/156-drop-ingestor`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: packages/flow_adapter/src/flow_adapter/drop_ingestor.py, packages/flow_adapter/tests/test_drop_ingestor.py
- Dependencies added: none
- Verification: python3 -m pytest packages/flow_adapter/tests/test_drop_ingestor.py -q (7 passed)
- Incomplete: none in the owned files
- Notes for the next agent: `flow_adapter` is already on main, so this module lives in that package. mp4, webm, and mov are accepted. Empty and truncated files are rejected with the incomplete-download error. A 24fps source is conformed to 1920x1080 CFR 30/1 with silent 48 kHz stereo PCM, and the source bytes are not modified. The same SHA-256 on another scene raises DuplicateClipDropError. If ffmpeg is missing, hash and rejection still run and conform is recorded as skipped (`conform skipped: ffmpeg missing`). This run had ffmpeg, so conform was executed. Do not merge.

Commit only on the task branch. Do not merge.

```
TC-Task-ID: 156
TC-Track: Part 2
TC-Never-Merge: true
```
