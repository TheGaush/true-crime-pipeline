# M1-P2 exit check

Milestone M1-P2 is not signed off from this run unless every required piece is on the checkout and every offline suite exits 0. Pass counts below are copied from runner summaries. A summary that was not printed is left blank.

- Checkout: `0dbb5a6abab1da376c86da22e9c8e5f551319c6a`
- Recorded at: `2026-11-29T17:42:28Z` (UTC)
- Spend: zero. `ALLOW_PAID_SANDBOX` was not used to place a call. Vitest was not started with `--live-sandbox`. Pytest kept the repo `zero_spend_guard` addopts.

## Required pieces

| Piece | On this checkout |
| --- | --- |
| `fixtures/ep_golden_01.json` | missing |

`fixtures/ep_golden_01.json` is not on this checkout. No sha256 was computed. The integrated compile of `@tc/render_catalog`, `python_motion`, and `crime_scene_2k` against that file was not run, so that compile has no pass count and no timing.

`fixtures/golden_manifests/ep_golden_01_20min/pack.json` is on this checkout. It is a golden pack, not `fixtures/ep_golden_01.json`, and it is not checksummed here as the required fixture.

## Path normalization

Windows and POSIX forms of one repo path normalize to the same relative POSIX path. A `..` segment is rejected. This check lives in `tools/verify_m1_p2.ps1` and does not assign a package pass count.

## Offline suites

Chrome binary used for the render catalog bench, when that bench asks for one: `/usr/bin/google-chrome`.

### python_motion

- Command: `python3 -m pytest packages/python_motion/tests -q --tb=line`
- Exit: 0
- Wall time: 36.61s
- Runner summary: `96 passed in 36.36s`
- Pass rate: 96/96 (from the runner summary)
- Log: `artifacts/milestones/m1-p2-python_motion.log`

### crime_scene_2k

- Command: `python3 -m pytest packages/crime_scene_2k/tests -q --tb=line`
- Exit: 0
- Wall time: 12.90s
- Runner summary: `60 passed in 12.70s`
- Pass rate: 60/60 (from the runner summary)
- Log: `artifacts/milestones/m1-p2-crime_scene_2k.log`

### render_catalog

- Command: `pnpm exec vitest run --config artifacts/milestones/.m1-p2-vitest.config.mjs`
- Exit: 1
- Wall time: 18.33s
- Runner summary: `Tests  15 failed | 418 passed (433)`
- Pass rate: 418/433 (from the runner summary)
- Log: `artifacts/milestones/m1-p2-render_catalog.log`

Failure lines from the runner:

- FAIL  packages/render_catalog/tests/grade.test.tsx [ packages/render_catalog/tests/grade.test.tsx ]
- FAIL  packages/render_catalog/tests/motifs/hero_video_bridge.test.tsx [ packages/render_catalog/tests/motifs/hero_video_bridge.test.tsx ]
- Error: Cannot find package 'react' imported from '/agent/repos/true-crime-pipeline/packages/render_catalog/src/theme/CaseBibleContext.tsx'
- FAIL  packages/render_catalog/tests/safe_callout.test.tsx [ packages/render_catalog/tests/safe_callout.test.tsx ]
- Error: Cannot find package 'react' imported from '/agent/repos/true-crime-pipeline/packages/render_catalog/tests/safe_callout.test.tsx'
- FAIL  packages/render_catalog/tests/theme.test.tsx [ packages/render_catalog/tests/theme.test.tsx ]
- Error: Cannot find package 'react' imported from '/agent/repos/true-crime-pipeline/packages/render_catalog/tests/theme.test.tsx'
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > bundles once and keeps input order under the concurrency cap
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > renders one in-flight scene once and misses the cache when the scene changes
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > ffprobes the tmp mp4 before renaming it
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > uses a Task 109 grade module for apply_grade and keeps FOIA ungraded
- FAIL  packages/render_catalog/tests/render_pool.test.ts > default headless encoder > bundles once, encodes a 1920x1080 @ 30 fps plate, and serves the cache
- FAIL  packages/render_catalog/tests/render_pool.test.ts > ffprobe publish > renames a leftover valid tmp mp4 and re-renders a corrupt one
- FAIL  packages/render_catalog/tests/render_pool.test.ts > golden single-scene re-render > re-renders one CODE_STICKMAN scene from ep_golden_01_20min in under 5s
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > does not publish a scene that misses the 5s budget
- AssertionError: expected [Function] to throw error matching /budget is 5000 ms/ but got 'failed to import /agent/repos/true-cr…'
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > drops a failed render and accepts the retry
- AssertionError: expected [Function] to throw error matching /interrupted/ but got 'failed to import /agent/repos/true-cr…'
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > rejects a renderer that writes the final path directly
- AssertionError: expected [Function] to throw error matching /rename/ but got 'failed to import /agent/repos/true-cr…'
- FAIL  packages/render_catalog/tests/render_pool.test.ts > worker pool > rejects a 60 fps root, a bad boil module, grain, and SVG scenes before rendering
- AssertionError: expected { id: 'TrueCrimeEpisode', …(3) } to be null
- FAIL  packages/render_catalog/tests/rig_consistency.test.tsx > rig_consistency source tree has no SVG turbulence filters
- AssertionError: /agent/repos/true-crime-pipeline/packages/render_catalog/src/renderer/RenderPool.ts
- FAIL  packages/render_catalog/tests/sfx.test.ts > places a frame on an integer 48 kHz sample using the 30 fps clock
- AssertionError: expected { id: 'TrueCrimeEpisode', …(3) } to be undefined
- FAIL  packages/render_catalog/tests/visual_regression.test.ts > task 107 and 109 imports > finds no dependency modules on this branch
- AssertionError: expected { emotions: { …(2) }, …(2) } to deeply equal { emotions: null, grade: null, …(1) }
- FAIL  packages/render_catalog/tests/voice_sync_motion.test.tsx > voice_sync_motion imports task 106 and 107 without vendoring their files
- AssertionError: Missing expected rejection.

### render_catalog node:test

These files import node:test. Node refused .tsx (ERR_UNKNOWN_FILE_EXTENSION), so the assertions did not run. @tc/render_catalog has no test script on main. The # pass / # fail lines are a loader failure, not an assertion pass rate.

- Command: `node --experimental-strip-types --test packages/render_catalog/tests/line_boil.test.tsx packages/render_catalog/tests/stick_emotions.test.tsx`
- Exit: 1
- Wall time: 0.06s
- Runner summary: `# tests 2; # pass 0; # fail 2`
- Pass rate: not reported by the runner
- Log: `artifacts/milestones/m1-p2-render_catalog-node-test.log`

Failure lines from the runner:

- error: 'test failed'
- error: 'test failed'

## Package source touched by the suites

A suite rewrote tracked package files. The gate restored them from HEAD. Package source is not an owned file for this task, and a suite that edits it is not a clean golden compile.

- `packages/render_catalog/src/rig/StickEmotions.tsx`

## Result

Exit non-zero.
- fixtures/ep_golden_01.json is not on this checkout
- a suite rewrote package source and the gate restored it
- render_catalog exited 1
- render_catalog node:test exited 1

TC-Task-ID: 152
TC-Track: Part 2
TC-Never-Merge: true
