"""Adversarial gauntlet for the merged python_motion package.

Imports the safety validator, bookends, trajectory engine, SFX synth,
animatic builder, and asset cache. Every filesystem test writes under the
pytest ``tmp_path`` for that function. No network and no Flow spend.
"""

from __future__ import annotations

import gc
import json
import resource
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, UnidentifiedImageError

from python_motion.animatic_builder import AnimaticError, build_animatic, frame_counts, render_card
from python_motion.asset_cache import AssetCache
from python_motion.bookend_generator import (
    FIRST_AND_LAST_FRAME,
    FIRST_FRAME,
    BookendError,
    BookendGenerator,
    BookendRequest,
)
from python_motion.safety_validator import (
    CRIMSON_BLOOD_CLUSTER,
    PHOTOREALISTIC_FACE,
    SKIN_TONE_CLUSTER,
    InputImageSafetyValidator,
)
from python_motion.sfx_synth import SfxRequest, SfxSynthesizer
from python_motion.trajectory_engine import (
    TrajectoryError,
    TrajectoryRenderer,
    TrajectoryRequest,
    arc_intersections,
    catmull_rom,
    frame_count,
    progress_at,
    project_gps,
)

PARCHMENT = (233, 226, 210)  # #E9E2D2
AMBER = (184, 134, 11)  # #B8860B
WARM_LAMP = (210, 140, 10)
WARM_PAPER = (236, 220, 190)
CRIMSON = (201, 42, 42)  # #C92A2A
SKIN = (180, 133, 109)
BIBLE = {
    "ink_hex": "#1B1B1D",
    "paper_bg_hex": "#E9E2D2",
    "slate_hex": "#3A4F66",
    "amber_hex": "#B8860B",
    "evidence_crimson_hex": "#C92A2A",
}
_SEEN_TMP: set[str] = set()
_LEAKS = (KeyError, ZeroDivisionError, UnidentifiedImageError)
_RSS_CEILING_KB = 250 * 1024


def _claim(tmp_path: Path) -> None:
    key = str(tmp_path.resolve())
    assert key not in _SEEN_TMP
    _SEEN_TMP.add(key)


def _red_count(rgb: np.ndarray) -> int:
    red = rgb[..., 0].astype(np.int16)
    green = rgb[..., 1].astype(np.int16)
    blue = rgb[..., 2].astype(np.int16)
    return int(np.count_nonzero((red > 160) & (red > green * 1.8) & (red > blue * 1.8)))


def _rgb(image: object) -> np.ndarray:
    array = np.asarray(image)
    if array.ndim == 3 and array.shape[2] == 4:
        array = array[..., :3]
    return array


def _rss_kb() -> int:
    for line in Path("/proc/self/status").read_text(encoding="utf8").splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    raise AssertionError("VmRSS missing")


def _run(label: str, fn):
    try:
        return fn()
    except _LEAKS as exc:
        pytest.fail(f"{label} raised unhandled {type(exc).__name__}: {exc}")


def _plate(color: tuple[int, int, int], height: int = 200, width: int = 200) -> np.ndarray:
    image = np.empty((height, width, 3), dtype=np.uint8)
    image[:] = color
    return image


def test_nested_crimson_props_are_stripped_and_raw_crimson_is_rejected(tmp_path: Path) -> None:
    _claim(tmp_path)
    scene = {
        "scene_id": "scene_red",
        "visual_engine": "FLOW_HERO_VIDEO",
        "prompt_mode": FIRST_AND_LAST_FRAME,
        "duration_sec": 4.0,
        "timeline_spec_json": {"prompt_mode": FIRST_AND_LAST_FRAME, "fps": 30},
        "keyframe_props": [
            {"kind": "arrow", "color_hex": "#C92A2A"},
            {"kind": "lamp", "color_hex": "#c92a2a"},
            {"kind": "caption", "color_hex": "#C92A2A", "text": "BLOOD"},
            {
                "kind": "marker",
                "color_hex": "#3A4F66",
                "props": [{"kind": "splatter", "color_hex": "#C92A2A"}],
                "style": {"fill": "#C92A2A"},
            },
        ],
    }
    out = tmp_path / "bookends"
    engine = BookendGenerator()
    pair = engine.generate(BookendRequest.from_scene(scene, str(out)))
    assert engine.network_calls == 0
    assert engine.budget_reserved_micro_usd == 0
    assert pair.safety_passed is True
    assert pair.start_frame is not None and pair.end_frame is not None
    assert Path(pair.start_frame).is_relative_to(out)
    assert Path(pair.end_frame).is_relative_to(out)
    validator = InputImageSafetyValidator()
    for plate in (pair.start_frame, pair.end_frame):
        rgb = _rgb(Image.open(plate).convert("RGB"))
        assert _red_count(rgb) == 0
        verdict = validator.validate(plate)
        assert verdict.passed is True
        assert verdict.violations == []
        assert CRIMSON_BLOOD_CLUSTER not in verdict.violations

    raw = _rgb(Image.open(pair.start_frame).convert("RGB")).copy()
    raw[48:88, 48:88] = CRIMSON
    rejected = validator.validate(raw)
    assert rejected.passed is False
    assert CRIMSON_BLOOD_CLUSTER in rejected.violations
    raw_path = tmp_path / "raw_crimson.png"
    Image.fromarray(raw, mode="RGB").save(raw_path, format="PNG")
    from_path = validator.validate(raw_path)
    assert from_path.passed is False
    assert CRIMSON_BLOOD_CLUSTER in from_path.violations


def test_zero_and_one_eighty_second_edges_clamp_or_raise(tmp_path: Path) -> None:
    _claim(tmp_path)
    engine = BookendGenerator()
    ceilings = {FIRST_FRAME: 15.0, FIRST_AND_LAST_FRAME: 10.0}
    for mode, ceiling in ceilings.items():
        short = engine.generate(
            BookendRequest("edge0", mode, 0.0, str(tmp_path / f"{mode}_0"))
        )
        long = engine.generate(
            BookendRequest("edge180", mode, 180.0, str(tmp_path / f"{mode}_180"))
        )
        assert short.duration_sec == 3.0
        assert long.duration_sec == ceiling
        assert any(item["code"] == "DURATION_CLAMP" and item["to"] == "3.0" for item in short.warnings)
        assert any(item["code"] == "DURATION_CLAMP" and item["to"] == str(ceiling) for item in long.warnings)
        assert engine.network_calls == 0
        assert engine.budget_reserved_micro_usd == 0

    with pytest.raises(TrajectoryError) as zero_frames:
        frame_count(0.0)
    assert zero_frames.value.code == "DURATION"
    assert issubclass(TrajectoryError, ValueError)
    assert frame_count(180.0) == 180 * 30

    with pytest.raises(AnimaticError) as zero_scene:
        build_animatic(
            {"episode_id": "edge", "scenes": [{"scene_id": "z", "duration_sec": 0.0}]},
            str(tmp_path / "animatic0"),
        )
    assert zero_scene.value.code == "DURATION"
    assert issubclass(AnimaticError, ValueError)
    assert frame_counts([180_000]) == [180 * 30]

    silent = SfxSynthesizer().synthesize(SfxRequest("siren", duration_ms=0, seed=1))
    assert silent.cue_type == "paper_slide"
    assert silent.duration_ms == 10
    assert any(item["code"] == "DURATION_CLAMP" for item in silent.warnings)
    long_cue = SfxSynthesizer().synthesize(SfxRequest("paper_slide", duration_ms=180_000, seed=1))
    assert long_cue.duration_ms == 8_000
    assert any(item["code"] == "DURATION_CLAMP" and item["to"] == "8000" for item in long_cue.warnings)


def test_warm_parchment_passes_and_a_face_patch_fails(tmp_path: Path) -> None:
    _claim(tmp_path)
    validator = InputImageSafetyValidator()
    parchment = _plate(PARCHMENT)
    parchment[40:120, 30:90] = WARM_PAPER
    parchment[70:110, 100:150] = AMBER
    parchment[130:160, 40:80] = WARM_LAMP
    warm = validator.validate(parchment)
    assert warm.passed is True
    assert warm.violations == []
    assert SKIN_TONE_CLUSTER not in warm.violations
    assert PHOTOREALISTIC_FACE not in warm.violations

    skin = _plate(PARCHMENT, 128, 128)
    skin[40:100, 40:100] = SKIN
    skin_verdict = validator.validate(skin)
    assert skin_verdict.passed is False
    assert SKIN_TONE_CLUSTER in skin_verdict.violations

    face = _plate(PARCHMENT)
    face[60:88, 80:106] = SKIN
    face[66:71, 84:89] = (15, 12, 10)
    face[66:71, 96:101] = (15, 12, 10)
    face[78:83, 88:98] = (25, 18, 16)
    face_path = tmp_path / "face.png"
    Image.fromarray(face, mode="RGB").save(face_path, format="PNG")
    face_verdict = validator.validate(face_path)
    assert face_verdict.passed is False
    assert PHOTOREALISTIC_FACE in face_verdict.violations


def test_sfx_hashes_are_deterministic_under_the_rss_ceiling(tmp_path: Path) -> None:
    _claim(tmp_path)
    gc.collect()
    rss_before = _rss_kb()
    peak_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    engine = SfxSynthesizer()
    first = engine.synthesize(SfxRequest("paper_slide", duration_ms=10, seed=0))
    digest = first.sha256
    wav = first.wav_bytes
    del first
    for index in range(1, 500):
        cue = engine.synthesize(SfxRequest("paper_slide", duration_ms=10, seed=index % 8))
        if index % 8 == 0:
            assert cue.sha256 == digest
            assert cue.wav_bytes == wav
        del cue
    again = SfxSynthesizer().synthesize(SfxRequest("paper_slide", duration_ms=10, seed=0))
    assert again.sha256 == digest
    assert again.wav_bytes == wav
    gc.collect()
    rss_after = _rss_kb()
    peak_after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    assert rss_after < _RSS_CEILING_KB
    assert rss_after - rss_before < _RSS_CEILING_KB
    assert peak_after - peak_before < _RSS_CEILING_KB

    cache = tmp_path / "sfx"
    other = tmp_path / "sfx_repeat"
    gavel = SfxSynthesizer().synthesize(SfxRequest("gavel", duration_ms=40, seed=2, cache_dir=str(cache)))
    stamp = SfxSynthesizer().synthesize(SfxRequest("stamp_thud", duration_ms=40, seed=2, cache_dir=str(other)))
    unknown = SfxSynthesizer().synthesize(SfxRequest("not_a_cue", duration_ms=40, seed=2))
    paper = SfxSynthesizer().synthesize(SfxRequest("paper_slide", duration_ms=40, seed=2))
    assert gavel.sha256 == stamp.sha256
    assert gavel.wav_bytes == stamp.wav_bytes
    assert gavel.cue_type == "stamp_thud"
    assert unknown.cue_type == "paper_slide"
    assert unknown.sha256 == paper.sha256
    assert unknown.path is None
    assert Path(gavel.path).parent == cache
    assert Path(stamp.path).parent == other
    assert Path(gavel.path) != Path(stamp.path)
    repeat = SfxSynthesizer().synthesize(SfxRequest("gavel", duration_ms=40, seed=2, cache_dir=str(cache)))
    assert repeat.cache_hit is True
    assert repeat.sha256 == gavel.sha256


def test_cache_roots_stay_inside_each_tmp_path(tmp_path: Path) -> None:
    _claim(tmp_path)
    left_root = tmp_path / "worker_a"
    right_root = tmp_path / "worker_b"
    scene = {
        "scene_id": "cache_scene",
        "visual_engine": "FLOW_HERO_VIDEO",
        "keyframe_props": [{"kind": "arrow", "color_hex": "#C92A2A"}],
    }
    left = AssetCache(left_root)
    right = AssetCache(right_root)
    key = left.key_for(scene, BIBLE, "bookend", "start")
    assert right.key_for(scene, BIBLE, "bookend", "start") == key
    slot = left.slot_path(key, "bookend")
    slot.parent.mkdir(parents=True, exist_ok=True)
    slot.write_bytes(b"not-a-real-png")
    assert left.get(key) is None
    png = b"\x89PNG\r\n\x1a\n" + b"gauntlet"
    stored = left.put(key, png, kind="bookend", scene_id="cache_scene", role="start")
    assert stored.hit is False
    assert Path(stored.path).is_relative_to(left_root)
    assert left.get(key) is not None
    assert right.get(key) is None
    assert not any(right_root.rglob("*.png"))

    animatic_dir = tmp_path / "animatic"
    result = build_animatic(
        {
            "episode_id": "gauntlet",
            "scenes": [{"scene_id": "a", "visual_engine": "CODE_STICKMAN", "duration_ms": 200}],
        },
        str(animatic_dir),
    )
    body = json.loads(Path(result.telemetry_path).read_text(encoding="utf8"))
    assert body["remote_calls"] == 0
    assert Path(result.telemetry_path).is_relative_to(animatic_dir)
    assert result.nb_frames >= 1


def test_fuzz_matrix_has_no_unhandled_key_zero_or_image_errors(tmp_path: Path) -> None:
    _claim(tmp_path)
    validator = InputImageSafetyValidator()

    def expect_typed(label: str, fn) -> None:
        try:
            fn()
        except _LEAKS as exc:
            pytest.fail(f"{label} raised unhandled {type(exc).__name__}: {exc}")
        except (ValueError, OSError, TypeError):
            return
        raise AssertionError(f"{label} returned instead of a typed error")

    expect_typed(
        "bookend size",
        lambda: BookendGenerator().generate(BookendRequest("odd", FIRST_FRAME, 4.0, str(tmp_path / "odd"), width=100, height=100)),
    )
    expect_typed(
        "bookend duration type",
        lambda: BookendGenerator().generate(BookendRequest("nan", FIRST_FRAME, "0.0", str(tmp_path / "nan"))),  # type: ignore[arg-type]
    )
    expect_typed(
        "missing scene duration",
        lambda: BookendRequest.from_scene(
            {"scene_id": "bare", "visual_engine": "FLOW_HERO_VIDEO", "prompt_mode": FIRST_FRAME},
            str(tmp_path / "bare"),
        ),
    )
    expect_typed("zero frames", lambda: frame_count(0.0))
    expect_typed("empty spline", lambda: catmull_rom([], 0.5))
    expect_typed("nonfinite waypoint", lambda: catmull_rom([(0.0, float("nan"))], 0.0))
    expect_typed(
        "zero cone",
        lambda: arc_intersections([(0.0, 0.0), (1.0, 0.0)], (0.0, 0.0), 0.0, 20.0, 0.0),
    )
    expect_typed("animatic zero", lambda: frame_counts([0]))
    expect_typed("animatic missing duration", lambda: build_animatic({"scenes": [{"scene_id": "x"}]}, str(tmp_path / "missing")))
    expect_typed("empty manifest", lambda: build_animatic({"scenes": []}, str(tmp_path / "empty")))
    expect_typed("sfx float duration", lambda: SfxSynthesizer().synthesize(SfxRequest("paper_slide", duration_ms=1.5, seed=0)))  # type: ignore[arg-type]
    expect_typed("empty cache payload", lambda: AssetCache(tmp_path / "empty_cache").key_for({}, BIBLE, "bookend"))

    point = _run("extreme spline", lambda: catmull_rom([(0.0, 0.0), (10_000.0, -10_000.0)], 1.0))
    assert point == (10_000.0, -10_000.0)
    assert _run("coincident spline", lambda: catmull_rom([(4.0, 4.0), (4.0, 4.0)], 0.7)) == (4.0, 4.0)
    assert _run("one frame progress", lambda: progress_at(0, 1)) == 1.0
    assert _run(
        "single gps",
        lambda: project_gps([(41.0, 12.0)], width=400, height=80, margin_px=8),
    )[0] == (200.0, 40.0)

    frame = _run(
        "extreme aspect",
        lambda: TrajectoryRenderer().render_frame(
            TrajectoryRequest(
                waypoints=((-400.0, 10.0), (2_000.0, -600.0), (80.0, 4_000.0)),
                duration_sec=1 / 30,
                width=360,
                height=40,
                for_flow_keyframe=True,
                show_compass=False,
                show_ticks=False,
            ),
            0,
        ),
    )
    assert frame.size == (360, 40)
    assert _red_count(_rgb(frame)) == 0

    card = _run("sparse card", lambda: render_card({}, False))
    assert card.size == (854, 480)
    sparse = _run(
        "sparse duration card",
        lambda: render_card({"duration_sec": 1.0}, True),
    )
    assert sparse.size == (854, 480)

    props = _run(
        "missing prop keys",
        lambda: BookendGenerator().generate(
            BookendRequest(
                "sparse_props",
                FIRST_FRAME,
                4.0,
                str(tmp_path / "sparse_props"),
                keyframe_props=({}, {"kind": "arrow"}),
            )
        ),
    )
    assert props.safety_passed is True
    assert _red_count(_rgb(Image.open(props.start_frame).convert("RGB"))) == 0

    garbage = tmp_path / "garbage.png"
    garbage.write_bytes(b"\x00\x01not-an-image")
    try:
        with Image.open(garbage) as handle:
            handle.load()
        raise AssertionError("garbage decoded as an image")
    except UnidentifiedImageError:
        pass
    except _LEAKS as exc:
        pytest.fail(f"garbage image raised unhandled {type(exc).__name__}: {exc}")

    tiny = _run("tiny plate", lambda: validator.validate(_plate(PARCHMENT, 8, 8)))
    assert tiny.passed is True
