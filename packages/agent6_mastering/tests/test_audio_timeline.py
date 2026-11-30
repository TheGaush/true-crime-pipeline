"""Law 6 L-cut mix plans. Loaded from the module file so the package need not be installed."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "agent6_mastering" / "audio_timeline.py"
_SPEC = importlib.util.spec_from_file_location("tc164_audio", _PATH)
assert _SPEC and _SPEC.loader
audio = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = audio
_SPEC.loader.exec_module(audio)


def _overlaps(segment, start: int, end: int) -> bool:
    return segment.timeline_start_ms < end and segment.end_ms > start


def test_module_stands_alone():
    source = _PATH.read_text(encoding="utf-8")
    assert "ingest_norm" not in source
    assert "import agent6_mastering" not in source


def test_four_track_plan_locks_the_master_timeline():
    scenes = [
        {"scene_id": "open", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 4_000, "foia_asset_id": "cam"},
        {"scene_id": "narrate", "visual_engine": "CODE_STICKMAN", "duration_ms": 8_000, "audio_path": "narrate.wav"},
        {
            "scene_id": "call",
            "visual_engine": "AUDIO_EVIDENCE_CARD",
            "duration_ms": 5_000,
            "foia_asset_id": "call_911",
            "l_cut_ms": 1_000,
        },
    ]
    plan = audio.schedule(
        scenes,
        [{"cue_id": "key", "timeline_start_ms": 1_200, "duration_ms": 40, "audio_path": "key.wav"}],
        l_cut_ms=800,
    )
    assert plan.total_master_timeline_ms == 17_000
    assert plan.scene_duration_sum_ms == 17_000
    assert abs(plan.total_master_timeline_ms - sum(scene["duration_ms"] for scene in scenes)) <= 1
    assert plan.track2[0].timeline_start_ms == 0
    assert plan.track2[0].applied_prelap_ms == 0
    assert plan.track2[0].l_cut_ms == 800
    assert plan.track2[0].continuous_with_next is False
    call = plan.track2[1]
    assert call.visual_engine == "AUDIO_EVIDENCE_CARD"
    assert call.visual_start_ms == 12_000
    assert call.timeline_start_ms == 12_000 - 1_000
    assert call.applied_prelap_ms == 1_000
    assert call.continuous_with_previous is False
    narration = next(segment for segment in plan.track1 if segment.segment_id == "narrate")
    assert narration.timeline_start_ms == 4_000
    assert narration.end_ms == 12_000
    assert narration.gain == 1.0
    assert narration.audio_path == "narrate.wav"
    for window in ((0, 4_000), (12_000, 17_000)):
        overlapping = [segment for segment in plan.track1 if _overlaps(segment, *window)]
        assert overlapping
        assert all(segment.gain == 0.0 and not segment.commentator for segment in overlapping)
    assert plan.track3.start_ms == 0
    assert plan.track3.end_ms == 17_000
    assert plan.track3.base_lufs == audio.MUSIC_BASE_LUFS == -22.0
    assert plan.track3.duck_lufs == audio.MUSIC_DUCK_LUFS == -36.0
    assert [(item.start_ms, item.end_ms, item.to_lufs) for item in plan.track3.envelopes] == [(0, 17_000, -36.0)]
    cue = plan.track4[0]
    assert cue.sample_rate_hz == 48_000
    assert cue.start_sample == 1_200 * 48_000 // 1_000
    assert cue.start_sample * 1_000 // 48_000 == 1_200


def test_schedule_method_matches_build():
    scenes = [{"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 1_000}]
    scheduler = audio.AudioTimelineScheduler()
    assert scheduler.schedule(scenes) == scheduler.build(scenes)


def test_timeline_tolerance_is_one_millisecond():
    scenes = [{"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 4_000}]
    scheduler = audio.AudioTimelineScheduler()
    plan = scheduler.build(scenes, total_master_timeline_ms=4_001)
    assert abs(plan.total_master_timeline_ms - 4_001) <= 1
    assert abs(plan.total_master_timeline_ms - 4_000) <= 1
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, total_master_timeline_ms=4_002)
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build([{"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 1000.5}])


def test_default_l_cut_is_800ms_before_the_visual_cut():
    scenes = [
        {"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 10_000},
        {"scene_id": "f", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 3_000},
    ]
    clip = audio.AudioTimelineScheduler().build(scenes).track2[0]
    assert clip.l_cut_ms == 800
    assert clip.visual_start_ms == 10_000
    assert clip.timeline_start_ms == 10_000 - 800
    assert clip.applied_prelap_ms == 800


def test_each_scene_can_choose_an_l_cut_inside_the_law():
    scheduler = audio.AudioTimelineScheduler(default_l_cut_ms=800)
    for cut in (600, 1_000):
        scenes = [
            {"scene_id": "n", "visual_engine": "FLOW_HERO_VIDEO", "duration_ms": 5_000},
            {"scene_id": "f", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000, "l_cut_ms": cut},
        ]
        clip = scheduler.build(scenes, l_cut_ms=700).track2[0]
        assert clip.l_cut_ms == cut
        assert clip.timeline_start_ms == 5_000 - cut
        assert clip.applied_prelap_ms == cut
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(
            [
                {"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 2_000},
                {"scene_id": "f", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000, "l_cut_ms": 599},
            ]
        )
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(
            [{"scene_id": "f", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000}],
            l_cut_ms=1_001,
        )
    with pytest.raises(audio.AudioTimelineError):
        audio.AudioTimelineScheduler(default_l_cut_ms=500)


def test_l_cut_that_crosses_zero_clamps_to_zero():
    opening = audio.AudioTimelineScheduler().build(
        [{"scene_id": "open", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 3_000, "l_cut_ms": 1_000}]
    ).track2[0]
    assert opening.timeline_start_ms == 0
    assert opening.applied_prelap_ms == 0
    assert opening.l_cut_ms == 1_000

    partial = audio.AudioTimelineScheduler().build(
        [
            {"scene_id": "intro", "visual_engine": "CODE_STICKMAN", "duration_ms": 300, "audio_path": "intro.wav"},
            {"scene_id": "body", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000, "l_cut_ms": 800},
        ]
    )
    clip = partial.track2[0]
    assert clip.timeline_start_ms == 0
    assert clip.visual_start_ms == 300
    assert clip.applied_prelap_ms == 300
    intro = next(segment for segment in partial.track1 if segment.source_segment_id == "intro")
    assert intro.timeline_start_ms == 0
    assert intro.end_ms == 300
    assert intro.gain == 1.0


def test_explicit_scene_bounds_lock_the_same_timeline():
    scenes = [
        {
            "scene_id": "n",
            "visual_engine": "CODE_STICKMAN",
            "timing_start_ms": 0,
            "timing_end_ms": 2_500,
            "visual_start_ms": 0,
            "visual_end_ms": 2_500,
            "duration_ms": 2_500,
        },
        {
            "scene_id": "f",
            "visual_engine": "AUDIO_EVIDENCE_CARD",
            "visual_start_ms": 2_500,
            "visual_end_ms": 6_000,
            "l_cut_ms": 600,
        },
    ]
    plan = audio.AudioTimelineScheduler().build(scenes)
    assert plan.total_master_timeline_ms == 6_000
    assert abs(plan.total_master_timeline_ms - plan.scene_duration_sum_ms) <= 1
    assert plan.track2[0].timeline_start_ms == 2_500 - 600
    assert plan.track2[0].end_ms == 6_000


def test_track1_keeps_exact_offsets_and_mutes_exclusive_foia_windows():
    scenes = [
        {"scene_id": "intro", "visual_engine": "CODE_STICKMAN", "duration_ms": 4_000},
        {"scene_id": "tape", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 3_000, "l_cut_ms": 600},
        {"scene_id": "outro", "visual_engine": "CODE_STICKMAN", "duration_ms": 2_000},
    ]
    manifest = {
        "total_master_ms": 9_000,
        "segments": [
            {
                "segment_id": "n1",
                "segment_kind": "NARRATION",
                "timeline_start_ms": 0,
                "end_ms": 5_000,
                "audio_path": "n1.wav",
            },
            {
                "segment_id": "n2",
                "segment_kind": "NARRATION",
                "timeline_start_ms": 5_000,
                "end_ms": 9_000,
                "audio_path": "n2.wav",
            },
        ],
        "commentator_segments": [
            {"segment_id": "note", "timeline_start_ms": 4_200, "end_ms": 4_800, "audio_path": "note.wav"},
        ],
    }
    plan = audio.AudioTimelineScheduler().build(scenes, voice_manifest=manifest)
    assert [
        (segment.segment_id, segment.timeline_start_ms, segment.end_ms, segment.gain, segment.commentator)
        for segment in plan.track1
    ] == [
        ("n1", 0, 4_000, 1.0, False),
        ("n1#1", 4_000, 5_000, 0.0, False),
        ("note", 4_200, 4_800, 1.0, True),
        ("n2", 5_000, 7_000, 0.0, False),
        ("n2#1", 7_000, 9_000, 1.0, False),
    ]
    assert plan.track1[0].audio_path == "n1.wav"
    assert plan.track1[1].audio_path == "n1.wav"
    assert plan.track1[1].source_segment_id == "n1"
    assert plan.track2[0].timeline_start_ms == 3_400
    preroll = next(segment for segment in plan.track1 if segment.timeline_start_ms <= 3_600 < segment.end_ms)
    assert preroll.gain == 1.0
    assert preroll.commentator is False
    exclusive = [segment for segment in plan.track1 if _overlaps(segment, 4_000, 7_000)]
    assert any(segment.commentator and segment.gain == 1.0 and segment.timeline_start_ms == 4_200 for segment in exclusive)
    assert any(segment.gain == 0.0 and not segment.commentator for segment in exclusive)
    assert all(segment.gain == 0.0 or segment.commentator for segment in exclusive)


def test_back_to_back_foia_stays_continuous_without_a_fade_gap():
    scenes = [
        {"scene_id": "a", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 4_000, "l_cut_ms": 800, "foia_asset_id": "a"},
        {
            "scene_id": "b",
            "visual_engine": "AUDIO_EVIDENCE_CARD",
            "duration_ms": 5_000,
            "l_cut_ms": 700,
            "foia_asset_id": "b",
        },
    ]
    plan = audio.AudioTimelineScheduler().build(scenes)
    first, second = plan.track2
    assert plan.total_master_timeline_ms == 9_000
    assert second.timeline_start_ms == 4_000 - 700
    assert second.timeline_start_ms <= first.end_ms
    assert second.timeline_start_ms - first.end_ms <= 0
    assert first.continuous_with_next is True
    assert second.continuous_with_previous is True
    assert first.fade_out_ms == 0
    assert second.fade_in_ms == 0
    assert [(item.start_ms, item.end_ms) for item in plan.track3.envelopes] == [(0, 9_000)]


def test_deliberate_pause_pad_keeps_a_track2_gap():
    scenes = [
        {"scene_id": "a", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 4_000, "l_cut_ms": 800},
        {
            "scene_id": "b",
            "visual_engine": "FOIA_REAL_FOOTAGE",
            "duration_ms": 5_000,
            "l_cut_ms": 800,
            "deliberate_pause_ms": 250,
        },
    ]
    plan = audio.AudioTimelineScheduler().build(scenes)
    first, second = plan.track2
    assert second.timeline_start_ms - first.end_ms == 250
    assert second.continuous_with_previous is False
    assert first.continuous_with_next is False
    assert second.fade_in_ms == 0
    assert first.fade_out_ms == 0
    assert [(item.start_ms, item.end_ms) for item in plan.track3.envelopes] == [(0, 9_000)]
    with pytest.raises(audio.AudioTimelineError):
        audio.AudioTimelineScheduler().build(
            [
                {"scene_id": "a", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000},
                {"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 2_000},
                {"scene_id": "b", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000, "pause_pad_ms": 100},
            ]
        )


def test_duck_envelopes_merge_across_gaps_under_500ms():
    scheduler = audio.AudioTimelineScheduler()

    def bed(still_ms: int) -> list[tuple[int, int]]:
        scenes = [
            {"scene_id": "a", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000, "l_cut_ms": 800},
            {
                "scene_id": "gap",
                "visual_engine": "STILL_2K_PANZOOM",
                "duration_ms": still_ms,
                "active_speech": False,
            },
            {"scene_id": "b", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_ms": 2_000, "l_cut_ms": 600},
        ]
        plan = scheduler.build(scenes)
        assert plan.track3.start_ms == 0
        assert plan.track3.end_ms == plan.total_master_timeline_ms
        assert plan.track3.envelopes
        assert plan.track3.envelopes[0].from_lufs == -22.0
        assert plan.track3.envelopes[0].to_lufs == -36.0
        assert plan.track3.envelopes[0].attack_ms == 80
        assert plan.track3.envelopes[0].release_ms == 450
        return [(item.start_ms, item.end_ms) for item in plan.track3.envelopes]

    assert bed(1_000) == [(0, 5_000)]
    assert bed(1_100) == [(0, 2_000), (2_500, 5_100)]


def test_twist_pad_keeps_its_offset_and_does_not_duck_like_speech():
    scenes = [{"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 4_000}]
    manifest = {
        "total_master_ms": 4_000,
        "segments": [
            {"segment_id": "n1", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 2_000, "audio_path": "n1.wav"},
            {"segment_id": "tw", "segment_kind": "TWIST_PAD", "timeline_start_ms": 2_000, "end_ms": 2_600},
            {"segment_id": "n2", "segment_kind": "NARRATION", "timeline_start_ms": 2_600, "end_ms": 4_000, "audio_path": "n2.wav"},
        ],
    }
    plan = audio.AudioTimelineScheduler().build(scenes, voice_manifest=manifest)
    twist = next(segment for segment in plan.track1 if segment.segment_kind == "TWIST_PAD")
    assert twist.timeline_start_ms == 2_000
    assert twist.duration_ms == 600
    assert twist.gain == 1.0
    assert [(item.start_ms, item.end_ms) for item in plan.track3.envelopes] == [(0, 2_000), (2_600, 4_000)]
    assert sum(segment.duration_ms for segment in plan.track1) == 4_000
    assert plan.total_master_timeline_ms == 4_000


def test_foia_slot_aligns_with_the_l_cut_or_the_visual_cut():
    scenes = [
        {"scene_id": "intro", "visual_engine": "CODE_STICKMAN", "duration_ms": 5_000},
        {
            "scene_id": "tape",
            "visual_engine": "FOIA_REAL_FOOTAGE",
            "duration_ms": 4_000,
            "l_cut_ms": 800,
            "foia_asset_id": "tape_1",
        },
    ]
    scheduler = audio.AudioTimelineScheduler()
    lcut_aligned = {
        "total_master_ms": 9_000,
        "segments": [
            {"segment_id": "n", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 4_200, "audio_path": "n.wav"},
            {
                "segment_id": "slot",
                "segment_kind": "FOIA_AUDIO_SLOT",
                "start_ms": 4_200,
                "end_ms": 9_000,
                "foia_asset_id": "tape_1",
            },
        ],
    }
    plan = scheduler.build(scenes, voice_manifest=lcut_aligned)
    assert plan.track2[0].timeline_start_ms == 4_200
    narration = next(segment for segment in plan.track1 if segment.source_segment_id == "n")
    assert narration.timeline_start_ms == 0
    assert narration.end_ms == 4_200
    assert narration.gain == 1.0

    visual_aligned = {
        "total_master_ms": 9_000,
        "segments": [
            {"segment_id": "n", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 5_000, "audio_path": "n.wav"},
            {
                "segment_id": "slot",
                "segment_kind": "FOIA_AUDIO_SLOT",
                "start_ms": 5_000,
                "end_ms": 9_000,
                "foia_asset_id": "tape_1",
            },
        ],
    }
    visual_plan = scheduler.build(scenes, voice_manifest=visual_aligned)
    assert visual_plan.track2[0].timeline_start_ms == 4_200
    assert next(segment for segment in visual_plan.track1 if segment.source_segment_id == "n").end_ms == 5_000

    misaligned = {
        "total_master_ms": 9_000,
        "segments": [
            {"segment_id": "n", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 4_500},
            {
                "segment_id": "slot",
                "segment_kind": "FOIA_AUDIO_SLOT",
                "start_ms": 4_500,
                "end_ms": 9_000,
                "foia_asset_id": "tape_1",
            },
        ],
    }
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, voice_manifest=misaligned)
    wrong_asset = {
        "total_master_ms": 9_000,
        "segments": [
            {"segment_id": "n", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 4_200},
            {
                "segment_id": "slot",
                "segment_kind": "FOIA_AUDIO_SLOT",
                "start_ms": 4_200,
                "end_ms": 9_000,
                "foia_asset_id": "other",
            },
        ],
    }
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, voice_manifest=wrong_asset)


def test_voice_manifest_must_lock_within_one_millisecond():
    scenes = [{"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 4_000}]
    scheduler = audio.AudioTimelineScheduler()
    plan = scheduler.build(
        scenes,
        voice_manifest={
            "total_master_ms": 4_001,
            "segments": [
                {"segment_id": "n", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 4_000},
            ],
        },
    )
    assert plan.total_master_timeline_ms == 4_000
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(
            scenes,
            voice_manifest={
                "total_master_ms": 4_002,
                "segments": [
                    {"segment_id": "n", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 4_000},
                ],
            },
        )
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(
            scenes,
            voice_manifest={
                "total_master_ms": 4_000,
                "segments": [
                    {"segment_id": "a", "segment_kind": "NARRATION", "timeline_start_ms": 0, "end_ms": 1_000},
                    {"segment_id": "b", "segment_kind": "NARRATION", "timeline_start_ms": 1_002, "end_ms": 4_000},
                ],
            },
        )


def test_sfx_offsets_land_on_48khz_samples():
    scenes = [
        {"scene_id": "n", "visual_engine": "STILL_2K_PANZOOM", "duration_ms": 5_000, "active_speech": False}
    ]
    plan = audio.AudioTimelineScheduler().build(
        scenes,
        sfx_cues=[
            {"cue_id": "b", "timeline_start_ms": 2_500, "duration_ms": 10, "start_sample": 2_500 * 48},
            {"cue_id": "a", "at_ms": 10, "duration_ms": 5, "path": "a.wav"},
        ],
    )
    assert [cue.cue_id for cue in plan.track4] == ["a", "b"]
    assert plan.track4[0].audio_path == "a.wav"
    assert plan.track2 == ()
    assert plan.track3.envelopes == ()
    assert plan.track3.start_ms == 0
    assert plan.track3.end_ms == 5_000
    for cue in plan.track4:
        assert cue.sample_rate_hz == 48_000
        assert cue.start_sample == cue.timeline_start_ms * 48_000 // 1_000
        assert cue.start_sample * 1_000 // 48_000 == cue.timeline_start_ms
    scheduler = audio.AudioTimelineScheduler()
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, sfx_cues=[{"cue_id": "bad", "timeline_start_ms": 10, "start_sample": 999}])
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, sfx_cues=[{"cue_id": "cd", "timeline_start_ms": 0, "sample_rate_hz": 44_100}])


def test_sfx_boundaries_do_not_clip():
    scenes = [{"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 2_000}]
    scheduler = audio.AudioTimelineScheduler()
    plan = scheduler.build(
        scenes,
        sfx_cues=[
            {"cue_id": "hit", "timeline_start_ms": 0, "duration_ms": 20},
            {"cue_id": "tail", "start_ms": 2_000, "duration_ms": 0},
        ],
    )
    assert [(cue.cue_id, cue.timeline_start_ms, cue.end_ms) for cue in plan.track4] == [
        ("hit", 0, 20),
        ("tail", 2_000, 2_000),
    ]
    assert plan.track4[0].start_sample == 0
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, sfx_cues=[{"cue_id": "early", "timeline_start_ms": -1}])
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, sfx_cues=[{"cue_id": "late", "timeline_start_ms": 2_000, "duration_ms": 1}])
    with pytest.raises(audio.AudioTimelineError):
        scheduler.build(scenes, sfx_cues=[{"cue_id": "past", "timeline_start_ms": 2_001}])


def test_gain_above_unity_is_rejected():
    scenes = [{"scene_id": "n", "visual_engine": "CODE_STICKMAN", "duration_ms": 1_000}]
    with pytest.raises(audio.AudioTimelineError):
        audio.AudioTimelineScheduler().build(
            scenes,
            voice_manifest={
                "total_master_ms": 1_000,
                "segments": [
                    {
                        "segment_id": "n",
                        "segment_kind": "NARRATION",
                        "timeline_start_ms": 0,
                        "end_ms": 1_000,
                        "gain": 1.5,
                    }
                ],
            },
        )
