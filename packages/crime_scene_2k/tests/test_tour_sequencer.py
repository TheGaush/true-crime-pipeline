"""A 50 second tour keeps an exact frame count and a bounded zoom."""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "src" / "crime_scene_2k" / "tour_sequencer.py"
_SPEC = importlib.util.spec_from_file_location("tc_task148_tour", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_tour = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _tour
_SPEC.loader.exec_module(_tour)


def _four_anchors():
    return [
        _tour.Anchor(128, 72, 1.4, "a1", col="A", row=1),
        _tour.Anchor(2432, 1368, 2.6, "j10", col="J", row=10),
        _tour.Anchor(400, 200, 2.2, "c3"),
        _tour.Anchor(1800, 900, 2.4, "g7"),
    ]


def test_four_anchor_tour_is_1500_frames_and_opposite_corners_dip():
    plan = _tour.plan_tour(50.0, _four_anchors())
    assert plan.nb_frames == round(50.0 * 30) == 1500
    assert sum(segment.frame_count for segment in plan.segments) == 1500
    assert plan.peak_zoom <= 3.8
    swoop = next(segment for segment in plan.segments if segment.apex_zoom == 1.15)
    zooms = [plan.frames[index].zoom for index in range(swoop.start_frame, swoop.end_frame)]
    assert abs(min(zooms) - 1.15) < 0.03
    assert min(zooms) < 1.2
    assert min(zooms) < min(zooms[0], zooms[-1]) - 0.15
    assert zooms.index(min(zooms)) not in {0, len(zooms) - 1}


def test_empty_tour_pushes_and_an_early_cue_shortens_travel():
    empty = _tour.plan_tour(4.0, [])
    assert empty.nb_frames == round(4.0 * 30) == 120
    assert empty.frames[0].kind == "push"
    assert abs(empty.frames[0].zoom - 1.0) < 1e-6
    assert abs(empty.frames[-1].zoom - 1.18) < 1e-6
    assert empty.frames[0].cx == empty.frames[-1].cx
    assert empty.peak_zoom <= 3.8

    early = _tour.plan_tour(
        10.0,
        [_tour.Anchor(200, 200, 2.0), _tour.Anchor(1800, 900, 2.4)],
        cue_sec=0.3,
    )
    assert early.nb_frames == round(10.0 * 30) == 300
    assert early.peak_zoom <= 3.8
    assert early.frames[0].zoom > 1.05
    first_travel = next(segment for segment in early.segments if segment.kind == "travel")
    assert first_travel.frame_count == round(0.45 * 30)
    assert 0.45 <= first_travel.frame_count / 30 <= 2.0


def test_voice_phrase_locks_the_hold_to_the_spoken_clue():
    words = (
        _tour.WordStamp("The", 11.8),
        _tour.WordStamp("lamp", 12.0),
        _tour.WordStamp("was", 12.2),
        _tour.WordStamp("near", 12.4),
        _tour.WordStamp("the", 12.55),
        _tour.WordStamp("entryway", 12.7),
        _tour.WordStamp("beside", 28.0),
        _tour.WordStamp("the", 28.2),
        _tour.WordStamp("overturned", 28.4),
        _tour.WordStamp("chair", 28.7),
    )
    anchors = (
        _tour.Anchor(400, 300, 2.4, "entry", "near the entryway"),
        _tour.Anchor(1800, 900, 2.2, "chair", "beside the overturned chair"),
    )
    scene = _tour.SceneSpec(40.0, anchors, words, scene_id="s-tour")
    plan = _tour.SpatialTourSequencer().sequence(scene)
    assert plan.nb_frames == round(40.0 * 30)
    entry = next(segment for segment in plan.segments if segment.kind == "hold" and segment.anchor_index == 0)
    chair = next(segment for segment in plan.segments if segment.kind == "hold" and segment.anchor_index == 1)
    assert entry.hold_start == 12.4
    assert chair.hold_start == 28.0
    locked = plan.frames[entry.start_frame]
    assert locked.cx == 400
    assert locked.cy == 300
    assert abs(locked.zoom - 2.4) < 1e-9
    assert plan.peak_zoom <= 3.8


def test_breathing_returns_to_the_anchor_and_never_passes_3_8():
    plan = _tour.plan_tour(12.0, [_tour.Anchor(900, 500, 3.8, "tight")])
    hold = next(segment for segment in plan.segments if segment.anchor_index == 0 and segment.kind == "hold")
    samples = [plan.frames[index] for index in range(hold.start_frame, hold.end_frame)]
    assert abs(samples[0].zoom - 3.8) < 1e-9
    assert abs(samples[-1].zoom - 3.8) < 1e-9
    assert abs(samples[0].cx - 900) < 1e-6
    assert max(frame.cx for frame in samples) > samples[0].cx
    assert plan.peak_zoom <= 3.8
    softer = _tour.plan_tour(12.0, [_tour.Anchor(900, 500, 2.4, "soft")])
    soft_hold = next(segment for segment in softer.segments if segment.anchor_index == 0 and segment.kind == "hold")
    soft = [softer.frames[index].zoom for index in range(soft_hold.start_frame, soft_hold.end_frame)]
    assert abs(max(soft) - 2.4 * 1.015) < 1e-3
    assert abs(soft[0] - 2.4) < 1e-9
    assert abs(soft[-1] - 2.4) < 1e-9


def test_travel_is_slow_at_both_ends():
    plan = _tour.plan_tour(50.0, _four_anchors())
    swoop = next(segment for segment in plan.segments if segment.apex_zoom == 1.15)
    points = [(plan.frames[index].cx, plan.frames[index].cy) for index in range(swoop.start_frame, swoop.end_frame)]

    def step(index: int) -> float:
        return math.hypot(points[index + 1][0] - points[index][0], points[index + 1][1] - points[index][1])

    middle = step(len(points) // 2)
    assert step(0) < middle
    assert step(len(points) - 2) < middle


def test_grade_manifest_updates_the_still_scene(tmp_path: Path):
    payload = {
        "scene_id": "s-entry",
        "episode_id": "ep_golden_01",
        "still_asset_id": "still-entry",
        "duration_sec": 20.0,
        "anchors": [
            {
                "anchor_id": "entry",
                "x_px": 500,
                "y_px": 400,
                "target_zoom": 2.5,
                "cue_phrase": "near the entryway",
            }
        ],
        "voice_segments": [
            {
                "kind": "NARRATION",
                "words": [
                    {"word": "near", "start_ms": 4000},
                    {"word": "the", "start_ms": 4200},
                    {"word": "entryway,", "start_ms": 4400},
                ],
            }
        ],
    }
    plan = _tour.SpatialTourSequencer().sequence(payload)
    assert plan.nb_frames == 600
    hold = next(segment for segment in plan.segments if segment.anchor_index == 0 and segment.kind == "hold")
    assert hold.hold_start == 4.0
    path = tmp_path / "scene_grade_manifest.json"
    path.write_text(
        json.dumps(
            {
                "schema": "scene_grade_manifest.v1",
                "scenes": [
                    {"scene_id": "other", "apply_grade": False},
                    {"scene_id": "s-entry", "apply_grade": False, "nb_frames": 1},
                ],
            }
        ),
        encoding="utf8",
    )
    document = _tour.SpatialTourSequencer().write_grade_manifest(path, plan)
    assert [scene["scene_id"] for scene in document["scenes"]] == ["other", "s-entry"]
    saved = json.loads(path.read_text(encoding="utf8"))
    scene = saved["scenes"][1]
    assert scene["visual_engine"] == "STILL_2K_PANZOOM"
    assert scene["apply_grain"] is True
    assert scene["apply_grade"] is True
    assert scene["paper_grain"] == 0
    assert scene["vignette"] == 0
    assert scene["remotion_grain_applied"] is False
    assert scene["nb_frames"] == 600
    assert scene["peak_zoom"] <= 3.8
    assert saved["paper_grain"] == 0
