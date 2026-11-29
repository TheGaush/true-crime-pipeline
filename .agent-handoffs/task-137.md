# Task 137 Handoff

- Task: 137 — Build Procedural SciPy Documentary SFX WAV Synthesizer
- Branch: `task/137-procedural-sfx-synth`
- Worktree: primary clone on `task/137-procedural-sfx-synth`
- Track: Part 2
- Status: implemented, tests passed, not merged
- Owned paths touched:
  - `packages/python_motion/src/python_motion/sfx_synth.py`
  - `packages/python_motion/tests/test_sfx_synth.py`
  - `.agent-handoffs/task-137.md`
- Dependencies added: none. NumPy and SciPy stay as already declared in `packages/python_motion/pyproject.toml`. That file was not edited.
- Verification: `python3 -m pytest packages/python_motion/tests/test_sfx_synth.py -q` — 7 passed in 0.63s. ffprobe reads `pcm_s16le` at 48000 Hz. No `workspace/sfx_cache` directory is written by the tests.
- Incomplete: none in the owned files.
- Notes for the next agent: `SfxSynthesizer.synthesize(SfxRequest(...))` is the API `service.py` and the gauntlet already call. Do not replace it with a different signature. Do not merge (`TC-Never-Merge: true`).

Commit only on `task/137-procedural-sfx-synth`. Do not merge or change git config. This branch is pushed only because the task assignment asked for a PR.

```
TC-Task-ID: 137
TC-Track: Part 2
TC-Never-Merge: true
```

## What landed

`sfx_synth.py` was already on `origin/main`. This branch adds the missing ADSR stage and the short-cue fade rule.

Every cue is oscillators or filtered noise, then a linear ADSR, a 20 Hz high-pass, edge fades, mean removal, and int16 quantization capped at code `23197` (at or under -3.0 dBFS against both 32767 and 32768). Output is 48 kHz, mono or a duplicated stereo pair, `pcm_s16le`, with DC offset under 0.001. The same cue, seed, and duration repeat byte for byte.

Cues shorter than 40 ms use a 1 ms onset and a fade-out of `min(5 ms, total_samples // 4)`. Longer cues fade 5 ms on both ends. `gavel` maps to `stamp_thud`, `click` maps to `typewriter_key`, and any other unknown name maps to `paper_slide`. `siren`, `siren_sweep`, `911`, and the other forbidden names also map to `paper_slide` and are never synthesized. A duration below 10 ms or above 8000 ms is clamped, so `duration_ms=0` does not crash.

`cache_key` is `(resolved_cue, seed, duration_ms)`. Cache files are written only when `cache_dir` is set. The file name is `{cue}__s{seed}__d{duration}__i{intensity}__c{channels}.wav`, so intensity and channel count do not overwrite each other. Tests pass a temp directory.
