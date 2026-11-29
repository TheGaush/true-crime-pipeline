# Task 138 Handoff

- Task: 138
- Branch: `task/138-animatic-wireframe`
- Worktree: repo checkout on `task/138-animatic-wireframe` (no extra worktree)
- Track: Part 2
- Status: implemented, tests passed, not merged
- Owned paths touched:
  - `packages/python_motion/src/python_motion/animatic_builder.py`
  - `packages/python_motion/tests/test_animatic_builder.py`
  - `.agent-handoffs/task-138.md`
- Dependencies added: none (`pyproject.toml` unchanged; Pillow was already declared)
- Verification: `python3 -m pytest packages/python_motion/tests/test_animatic_builder.py` — 8 passed in 20.59s. The 1,200s mux is inside that run and finished under 25s. Offline. No Flow calls.
- Incomplete: none for this task. Task 141's service already calls `build_animatic(manifest, out_dir)` and still reads `mp4_path`, `telemetry_path`, and `total_duration_sec`.
- Notes for the next agent: do not merge this branch (`TC-Never-Merge: true`). Do not import Task 135/137 modules from here.

Commit only on the task branch. Do not merge or change git config. This branch is pushed only because the task assignment asked for a PR.

```
TC-Task-ID: 138
TC-Track: Part 2
TC-Never-Merge: true
```

## What landed

`build_animatic(manifest, out_dir, voice_wav=None, foia_wav=None)` draws one 854x480 PNG per scene and repeats it with a single FFmpeg concat demuxer at CFR 30 fps. Cards show `scene_id`, an engine badge (`CODE`, `2K`, `FLOW_HERO`, `FOIA`; `AUDIO_EVIDENCE_CARD` stays `AUDIO`), the word count, a timing bar for that scene's place in the episode, a waveform ribbon, and either Flow `START`/`END` stub thumbnails or a 10x10 grid with one crimson target cell. Crimson is not used on CODE or FLOW_HERO cards.

Frame counts come from cumulative milliseconds, so `sum(frames) / 30` stays within 0.1s of `sum(duration_sec)`. A missing FOIA file (or any FOIA scene with no preview file) is 48 kHz mono silence for that scene's `duration_sec`, and the card is marked `[FOIA STUB]`. `write_silence_wav` writes that PCM. The mux uses `anullsrc` at 48 kHz when the bed file is absent, inside the same FFmpeg invocation rather than one process per scene.

Episodes of 9,000 frames or more are split into two contiguous concat encodes and joined with `-c:v copy`. That keeps a 1,200s preflight under 25s. Shorter manifests stay one process. If `ffmpeg` is not on `PATH`, cards, the concat script, and pacing JSON are still written, `mux_skipped` is true, and `mux_skip_reason` says the mux was skipped.

Pacing JSON is `<episode_id>_pacing.json` next to `<episode_id>_preflight_480p.mp4`. Required fields: `max_code_streak_sec`, `hero_clip_count`, `total_duration_sec`. Also `remote_calls: 0`. No network client is imported.

Accepted scene timing: `duration_ms`, `duration_sec`, `timing_start_ms`/`timing_end_ms`, or `start_ms`/`end_ms`. Engines accept the short badge or the `visual_engine` enum.

## Verification

```
python3 -m pytest packages/python_motion/tests/test_animatic_builder.py
```

8 passed in 20.59s. Covers slate burn-in, badge colors, the 2K target, FOIA stub silence at 48 kHz, cumulative duration math (including a 180-scene millisecond case and a 1,200s sum), one concat demuxer on a short manifest, a forced missing-ffmpeg skip, a source scan with no Flow client, and the 1,200s / 36,000-frame preflight (854x480, `r_frame_rate` 30/1, duration within 0.1s, `hero_clip_count` 20, `max_code_streak_sec` 48, under 25s).
