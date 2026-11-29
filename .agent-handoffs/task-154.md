# Task 154 Handoff

- Task: 154
- Branch: `task/154-image-api`
- Track: Part 2
- Status: implemented and verified offline
- Owned paths touched:
  - `packages/flow_adapter/src/flow_adapter/image_api.py`
  - `packages/flow_adapter/tests/test_image_api.py`
  - `.agent-handoffs/task-154.md`
- Dependencies added: none (`pyproject.toml` unchanged; the module imports Pillow and numpy, which the previous stub already imported)
- Verification: `python3 -m pytest packages/flow_adapter/tests/test_image_api.py -q`
- Incomplete: none in the owned files
- Notes for the next agent: `packages/flow_adapter` is already on main. This module does not import its siblings. Tests load `image_api.py` by path. `generate_clean_2k_still` re-requests `image_size="2K"` once, then refuses a plate under 2048 px wide, plus baked-in text, a 10x10 grid, crimson blood, and a photorealistic face. `edit_still_multiturn` reads a file path and keeps the three quadrants outside the clue at SSIM >= 0.85, with one geometry retry. The transport is injected. `OfflineMockTransport` paints locally. There is no live client and no spend. Do not merge.

```
TC-Task-ID: 154
TC-Track: Part 2
TC-Never-Merge: true
```
