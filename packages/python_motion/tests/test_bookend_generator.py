"""Bookend pair tests for hero prompt modes and the safety gate."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from PIL import Image

_PATH = Path(__file__).resolve().parents[1] / "src" / "python_motion" / "bookend_generator.py"
_SPEC = importlib.util.spec_from_file_location("tc_task135_bookend", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_book = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _book
_SPEC.loader.exec_module(_book)


def test_text_to_video_writes_no_plates(tmp_path: Path):
    pair = _book.BookendGenerator().generate(
        _book.BookendRequest("scene_t2v", "TEXT_TO_VIDEO", 8.0, str(tmp_path))
    )
    assert pair.start_frame is None
    assert pair.end_frame is None
    assert pair.safety_passed is True
    assert list(tmp_path.glob("*.png")) == []
    meta = json.loads(Path(pair.meta_path).read_text(encoding="utf8"))
    assert meta["prompt_mode"] == "TEXT_TO_VIDEO"
    assert meta["start_sha256"] is None


def test_first_frame_and_pair_pass_safety_and_keep_continuity(tmp_path: Path):
    engine = _book.BookendGenerator()
    first = engine.generate(
        _book.BookendRequest("scene_one", "FIRST_FRAME", 6.0, str(tmp_path), actor_x=0.4)
    )
    pair = engine.generate(
        _book.BookendRequest(
            "scene_two",
            "FIRST_AND_LAST_FRAME",
            8.0,
            str(tmp_path),
            actor_x=0.35,
            end_actor_x=0.55,
            pose="idle",
            end_pose="walking",
            end_walk_phase=0.3,
        )
    )
    assert first.end_frame is None
    assert Image.open(first.start_frame).size == (1280, 720)
    assert pair.start_sha256 != pair.end_sha256
    assert pair.safety_passed is True
    meta = json.loads(Path(pair.meta_path).read_text(encoding="utf8"))
    assert meta["safety_passed"] is True
    assert meta["translation_clamped"] is False
    start = Image.open(pair.start_frame)
    end = Image.open(pair.end_frame)
    assert start.size == end.size == (1280, 720)


def test_large_jump_is_clamped_and_static_beats_gain_parallax(tmp_path: Path):
    engine = _book.BookendGenerator()
    jumped = engine.generate(
        _book.BookendRequest(
            "scene_jump",
            "FIRST_AND_LAST_FRAME",
            4.0,
            str(tmp_path),
            actor_x=0.1,
            end_actor_x=0.95,
            pose="pointing",
            end_pose="pointing",
            end_walk_phase=0.4,
        )
    )
    assert any(item["code"] == "TRANSLATION_CLAMP" for item in jumped.warnings)
    static = engine.generate(
        _book.BookendRequest("scene_static", "FIRST_AND_LAST_FRAME", 5.0, str(tmp_path / "b"))
    )
    meta = json.loads(Path(static.meta_path).read_text(encoding="utf8"))
    assert meta["parallax_applied"] is True
    assert static.start_sha256 != static.end_sha256


def test_safety_failure_writes_nothing_and_reserves_no_budget(tmp_path: Path):
    class _Reject:
        def validate(self, _image: object) -> object:
            return type("Verdict", (), {"passed": False, "violations": ["CRIMSON_BLOOD_CLUSTER"]})()

    out = tmp_path / "unsafe"
    generator = _book.BookendGenerator(validator=_Reject())
    try:
        generator.generate(_book.BookendRequest("scene_bad", "FIRST_FRAME", 4.0, str(out)))
    except _book.BookendSafetyError as exc:
        assert exc.spend_allowed is False
        assert exc.budget_reserved_micro_usd == 0
        assert exc.network_calls == 0
        assert exc.violations == ["CRIMSON_BLOOD_CLUSTER"]
    else:
        raise AssertionError("unsafe frame was saved")
    assert generator.budget_reserved_micro_usd == 0
    assert generator.network_calls == 0
    assert not out.exists()


def test_golden_hero_scenes_pass_safety(tmp_path: Path):
    pack_path = Path(__file__).resolve().parents[3] / "fixtures" / "golden_manifests" / "ep_golden_01_20min" / "pack.json"
    pack = json.loads(pack_path.read_text(encoding="utf8"))
    heroes = [scene for scene in pack["scenes"] if scene["visual_engine"] == "FLOW_HERO_VIDEO"]
    modes = {scene["timeline_spec_json"]["prompt_mode"] for scene in heroes}
    assert modes == {"TEXT_TO_VIDEO", "FIRST_FRAME", "FIRST_AND_LAST_FRAME"}
    engine = _book.BookendGenerator()
    for scene in heroes:
        out = tmp_path / scene["scene_id"]
        pair = engine.generate(_book.BookendRequest.from_scene(scene, str(out)))
        assert pair.safety_passed is True
        assert pair.prompt_mode == scene["timeline_spec_json"]["prompt_mode"]
        assert pair.duration_sec == 8.0
        assert engine.budget_reserved_micro_usd == 0
        meta = json.loads(Path(pair.meta_path).read_text(encoding="utf8"))
        assert meta["prompt_mode"] == pair.prompt_mode
        assert meta["safety_passed"] is True
        pngs = list(out.glob("*.png"))
        if pair.prompt_mode == "TEXT_TO_VIDEO":
            assert pair.start_frame is None and pair.end_frame is None
            assert pngs == []
        elif pair.prompt_mode == "FIRST_FRAME":
            assert pair.end_frame is None
            assert Image.open(pair.start_frame).size == (1280, 720)
            assert len(pngs) == 1
        else:
            assert pair.start_sha256 != pair.end_sha256
            assert Image.open(pair.start_frame).size == Image.open(pair.end_frame).size == (1280, 720)
            assert len(pngs) == 2
    other = next(scene for scene in pack["scenes"] if scene["visual_engine"] != "FLOW_HERO_VIDEO")
    rejected = tmp_path / "other"
    try:
        _book.BookendRequest.from_scene(other, str(rejected))
    except _book.BookendError as exc:
        assert exc.code == "ENGINE"
    else:
        raise AssertionError("non-hero scene was accepted")
    assert not rejected.exists()


def test_duration_and_size_bounds(tmp_path: Path):
    short = _book.BookendGenerator().generate(
        _book.BookendRequest("scene_short", "FIRST_AND_LAST_FRAME", 1.0, str(tmp_path), width=1920, height=1080)
    )
    assert short.duration_sec == 3.0
    assert Image.open(short.start_frame).size == (1920, 1080)
    long = _book.BookendGenerator().generate(
        _book.BookendRequest("scene_long", "FIRST_FRAME", 40.0, str(tmp_path))
    )
    assert long.duration_sec == 15.0
