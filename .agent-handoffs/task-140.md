# Task 140 Handoff

- Task: 140 — Adversarial `python_motion` gauntlet
- Branch: `task/140-python-motion-gauntlet`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/python_motion/tests/test_adversarial_gauntlet.py`, `.agent-handoffs/task-140.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/python_motion/tests/test_adversarial_gauntlet.py -q` — 6 passed in 2.65s
- Incomplete: none in the owned files
- Notes for the next agent: Tests import the merged safety validator, bookends, trajectory engine, SFX synth, animatic builder, and asset cache. Nested `#C92A2A` props are stripped from Start/End plates; a raw crimson block is rejected. `0.0s` and `180s` clamp on bookends and SFX, and raise typed `ValueError` on trajectory `frame_count(0)` and animatic duration `0`. Warm parchment passes. A skin field fails `SKIN_TONE_CLUSTER` and a face patch fails `PHOTOREALISTIC_FACE`. 500 short cues share one SHA-256 and stay under 250 MB RSS. Each test claims a unique `tmp_path`. No Flow spend. Do not merge.

```
TC-Task-ID: 140
TC-Track: Part 2
TC-Never-Merge: true
```
