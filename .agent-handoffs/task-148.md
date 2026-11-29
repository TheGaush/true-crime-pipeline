# Task 148 Handoff

- Task: 148
- Branch: `task/148-tour-sequencer`
- Worktree: `/agent/repos/true-crime-pipeline`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched: `packages/crime_scene_2k/src/crime_scene_2k/tour_sequencer.py`, `packages/crime_scene_2k/tests/test_tour_sequencer.py`, `.agent-handoffs/task-148.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/crime_scene_2k/tests/test_tour_sequencer.py -q` — 6 passed in 0.06s.
- Incomplete: no MP4. `lanczos_renderer.py` is on main, but `render_mp4` only interpolates one start/end pair. This task does not copy that renderer. Timing, frame counts, cue lock, breathing, and the parabolic swoop are checked on the plan.
- Notes for the next agent: `SpatialTourSequencer.sequence` plans a `STILL_2K_PANZOOM` tour. Frame count is `round(duration_sec * 30)`. A 50s four-anchor plan is exactly 1500 frames. Peak zoom stays at or under 3.8, including the 1.5% hold breath. Opposite corners dip through a 1.15x apex. An empty anchor list is a center push from 1.0x to 1.18x. A cue earlier than 0.9s uses a travel in `[0.45s, 2.0s]` and, below 0.45s, starts the wide shot closer instead of arriving early. `write_grade_manifest` updates `scene_grade_manifest.json` with `apply_grain: true` and `paper_grain: 0`. Do not merge.

```
TC-Task-ID: 148
TC-Track: Part 2
TC-Never-Merge: true
```
