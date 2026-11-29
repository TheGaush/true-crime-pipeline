# Peg-doll cinematic look
- Task: peg-doll cinematic look
- Branch: `task/peg-doll-cinematic-look`
- Status: scene script landed. Render skipped. Blender is not installed (`blender` is not on PATH).
- Owned paths touched: `packages/integration_bridge/src/integration_bridge/cinematic_scene.py`, `.agent-handoffs/task-peg-doll.md`
- Dependencies added: none
- Verification: `python3 -m pytest packages/integration_bridge/tests/test_live_episode.py -q` (15 passed, 9.95s). `ast.parse` of the scene script succeeded. No assertion in that file had to change.
- Incomplete: no pixels were rendered. `blender_scene.CINEMATIC_VERSION` is still `"2"`. A machine that already stamped a picture will reuse the old video until that stamp changes. This task did not edit `blender_scene.py`.

## What changed
The six kits keep their names (`overview`, `porch`, `document`, `merge`, `desk`, `scale`) and the same CLI flags (`--out`, `--seconds`, `--kit`, `--fps`, `--samples`, `--width`, `--height`, `--frame`, `--heading`).

Figures are peg dolls: a sphere head, a pill body (cylinder plus round caps), and sphere hands. There are no fingers, toes, or modeled eyes or mouths. Dot eyes and a simple mouth are a flat image on the front of the head. A collar and tie are painted on the body shader. Dolls stand or sit and never translate. Only the shoulder empties and the neck empty rotate.

The world is a dim night color. Screens, charts, and the tabletop map emit orange, cyan, or red. Wood keeps a light bump. There is no film-grain pass and motion blur stays off. Eevee bloom turns on only when that build still has `use_bloom`. Every kit calls `fly()`, so the camera dollies, orbits, or both. It is never a single locked pose.

Kit contents:
- `overview`: planted host, tabletop map (PORCH / FILE / DESK), RECORD and CHART screens, SYNTHETIC card. Dolly plus orbit.
- `porch`: night house, porch camera, PORCH CAM monitor, standing resident. Dolly in.
- `document`: seated reader, glowing STATEMENT with redaction bars, magnifier. Dolly in.
- `merge`: two standing dolls, tabletop map, EVIDENCE chart. Orbit.
- `desk`: seated clerk, CASE FILE and TIMELINE monitors, BOARD chart. Dolly.
- `scale`: tipping ACCURACY / PRIVACY beam, BALANCE chart, standing weigher. Dolly plus orbit.

## Render one scene
From the repo root, with Blender on PATH:

```bash
blender --background --factory-startup --python packages/integration_bridge/src/integration_bridge/cinematic_scene.py -- \
  --out /tmp/peg-overview.png \
  --kit overview \
  --seconds 4 \
  --fps 30 \
  --samples 16 \
  --width 1920 \
  --height 1080 \
  --frame 72 \
  --heading "Synthetic Media Warning"
```

A `.png` path, or `--frame`, writes one still. Drop `--frame` and point `--out` at a `.mp4` to render the shot. Swap `--kit` for `porch`, `document`, `merge`, `desk`, or `scale`.

`render_with_blender()` in `blender_scene.py` passes those same flags. No change there.

Do not merge.
TC-Task-ID: peg-doll
TC-Never-Merge: true
