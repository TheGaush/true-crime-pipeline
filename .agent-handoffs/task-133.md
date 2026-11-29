# Task 133 Handoff

- Task: 133 — Implement Monochrome PIL Stickman Parity Engine
- Branch: `task/133-pil-stickman-parity`
- Worktree: primary checkout (`/agent/repos/true-crime-pipeline`)
- Track: Part 2
- Status: stroke floor fixed on top of the merged renderer, tests passed, not merged
- Owned paths touched:
  - `packages/python_motion/src/python_motion/stickman_pil.py`
  - `packages/python_motion/tests/test_stickman_pil.py`
  - `.agent-handoffs/task-133.md`
- Dependencies added: none in this commit. `packages/python_motion/pyproject.toml` already declares `numpy`, `pillow`, `scipy`, and `opencv-python-headless` for Python 3.12.
- Verification: `python3 -m pytest packages/python_motion/tests/test_stickman_pil.py -q` — 13 passed in 2.28s. Offline. No paid API calls.
- Incomplete: `@tc/render_catalog` has no stickman PNG snapshot, so SSIM is a repeat plate against itself (1.0) and against a different stride (< 0.999).
- Notes for the next agent: `StickmanRenderer.render` draws at 2x and Lanczos-downsamples with OpenCV. Flow plates (`for_flow_keyframe=True`, the default) remap crimson props to slate, or to amber when the prop is a lamp, and drop caption, watermark, timestamp, label, and text props. The red trigger is `R > 160 and R > G * 1.8 and R > B * 1.8`. Eight poses: idle, walking, pointing, seated, evidence_hold, doorway_entry, detective_silhouette, arms_crossed. Frames are only 1280x720 (6px stroke) or 1920x1080 (9px stroke). The draw width is that floor times 2, plus one extra output pixel, so Lanczos does not leave the head ring or torso under the floor. `seed` does not move pixels. Do not merge.

Commit only on the task branch. Do not merge, push, or change git config. This branch is pushed only because the task assignment asked for a PR.

```
TC-Task-ID: 133
TC-Track: Part 2
TC-Never-Merge: true
```
