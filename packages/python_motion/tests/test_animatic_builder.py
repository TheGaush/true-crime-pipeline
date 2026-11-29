"""480p animatic cards, duration math, and a 1,200 second pre-flight mux."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "python_motion" / "animatic_builder.py"
_SPEC = importlib.util.spec_from_file_location("tc_task138_animatic", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_anim = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _anim
_SPEC.loader.exec_module(_anim)

INK = (0x1B, 0x1B, 0x1D)
PARCHMENT = (0xE9, 0xE2, 0xD2)
CRIMSON = (0xC9, 0x2A, 0x2A)
SLATE = (0x3A, 0x4F, 0x66)


def test_cards_carry_ids_and_a_missing_foia_stub():
    scene = {"scene_id": "scene_foia", "visual_engine": "FOIA_REAL_FOOTAGE", "word_count": 12, "duration_ms": 1500}
    card = _anim.render_card(scene, True)
    plain = _anim.render_card(scene, False)
    other = _anim.render_card({**scene, "scene_id": "scene_other", "word_count": 3}, True)
    assert card.size == (854, 480)
    assert card.getpixel((50, 320)) == INK
    assert plain.getpixel((50, 320)) == PARCHMENT
    assert card.crop((24, 24, 560, 80)).tobytes() != other.crop((24, 24, 560, 80)).tobytes()
    assert card.crop((24, 80, 280, 112)).tobytes() != other.crop((24, 80, 280, 112)).tobytes()
    assert card.getpixel((800, 64)) == _anim.BADGE_COLORS["FOIA"]


def test_engine_badges_timing_bar_and_previews():
    total = 8.0
    code = _anim.render_card({"scene_id": "s_code", "engine": "CODE", "word_count": 4, "duration_sec": 2}, False, 0.0, total)
    hero = _anim.render_card({"scene_id": "s_hero", "engine": "FLOW_HERO", "word_count": 6, "duration_sec": 2}, False, 2.0, total)
    still = _anim.render_card(
        {"scene_id": "s_still", "engine": "2K", "word_count": 5, "duration_sec": 2, "grid_cell": "E10"},
        False,
        4.0,
        total,
    )
    later = _anim.render_card({"scene_id": "s_code_b", "engine": "CODE", "word_count": 4, "duration_sec": 2}, False, 6.0, total)
    assert code.getpixel((800, 64)) == _anim.BADGE_COLORS["CODE"]
    assert hero.getpixel((800, 64)) == _anim.BADGE_COLORS["FLOW_HERO"]
    assert still.getpixel((800, 64)) == _anim.BADGE_COLORS["2K"]
    assert _count(still, CRIMSON) > 20
    assert _count(hero, CRIMSON) == 0
    assert _count(code, CRIMSON) == 0
    assert _slate_on_left(code) > _slate_on_right(code)
    assert _slate_on_right(later) > _slate_on_left(later)
    assert hero.getpixel((40, 200)) == INK
    assert hero.getpixel((430, 220)) == INK


def test_missing_foia_silence_matches_duration(tmp_path: Path):
    path = _anim.write_silence_wav(tmp_path / "foia.wav", 1.5)
    with wave.open(str(path)) as handle:
        assert handle.getframerate() == 48_000
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getnframes() == 72_000
        assert set(handle.readframes(handle.getnframes())) == {0}
    manifest = {
        "episode_id": "ep_foia",
        "scenes": [
            {"scene_id": "foia_a", "visual_engine": "FOIA_REAL_FOOTAGE", "duration_sec": 1.5, "word_count": 4, "foia_audio_path": str(tmp_path / "missing.wav")},
            {"scene_id": "code_a", "visual_engine": "CODE_STICKMAN", "duration_ms": 500, "word_count": 2},
        ],
    }
    result = _anim.build_animatic(manifest, str(tmp_path / "out"))
    body = json.loads(Path(result.telemetry_path).read_text(encoding="utf8"))
    assert body["foia_stub_scene_ids"] == ["foia_a"]
    assert body["foia_silence_sec"] == 1.5
    assert result.total_duration_sec == 2.0
    assert body["remote_calls"] == 0


def test_frame_plan_stays_within_a_tenth():
    awkward = [17] * 180
    frames = _anim.frame_counts(awkward)
    assert abs(sum(frames) / 30 - sum(awkward) / 1000) <= 0.1
    thousand = [1001] * 50
    planned = _anim.frame_counts(thousand)
    assert abs(sum(planned) / 30 - 50.05) <= 0.1
    episode = [6667] * 120 + [6666] * 60
    assert sum(episode) == 1_200_000
    full = _anim.frame_counts(episode)
    assert abs(sum(full) / 30 - 1200) <= 0.1


def test_short_manifest_matches_duration_and_telemetry(tmp_path: Path):
    manifest = _short_manifest()
    calls: list[list[str]] = []
    real = _anim.subprocess.run

    def spy(cmd, **kwargs):
        calls.append(list(cmd))
        return real(cmd, **kwargs)

    _anim.subprocess.run = spy
    try:
        result = _anim.build_animatic(manifest, str(tmp_path))
    finally:
        _anim.subprocess.run = real
    body = json.loads(Path(result.telemetry_path).read_text(encoding="utf8"))
    assert result.hero_clip_count == 1
    assert result.max_code_streak_sec == 3.0
    assert result.total_duration_sec == 5.0
    assert body["remote_calls"] == 0
    concat = (tmp_path / "concat.txt").read_text(encoding="utf8")
    assert concat.startswith("ffconcat version 1.0\n")
    assert concat.count("\nduration ") == 4
    assert len(list(tmp_path.glob("card_*.png"))) == 4
    if result.mux_skipped:
        assert body["mux_skipped"] is True
        assert calls == []
        return
    assert calls and calls[0][0].endswith("ffmpeg")
    assert sum(1 for call in calls if Path(call[0]).name == "ffmpeg") == 1
    assert "concat" in calls[0]
    probe = _probe(result.mp4_path)
    assert probe["width"] == "854"
    assert probe["height"] == "480"
    assert probe["r_frame_rate"] == "30/1"
    assert abs(float(probe["duration"]) - 5.0) <= 0.1


def test_missing_ffmpeg_records_mux_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(_anim.shutil, "which", lambda _name: None)

    def boom(*_args, **_kwargs):
        raise AssertionError("ffmpeg should not be spawned")

    monkeypatch.setattr(_anim.subprocess, "run", boom)
    result = _anim.build_animatic(_short_manifest(), str(tmp_path))
    body = json.loads(Path(result.telemetry_path).read_text(encoding="utf8"))
    assert result.mux_skipped is True
    assert body["mux_skipped"] is True
    assert "skipped" in body["mux_skip_reason"]
    assert result.total_duration_sec == 5.0
    assert result.max_code_streak_sec == 3.0
    assert len(list(tmp_path.glob("card_*.png"))) == 4
    assert not Path(result.mp4_path).exists()


def test_builder_does_not_call_flow():
    source = _PATH.read_text(encoding="utf8")
    for banned in ("requests", "httpx", "urllib", "generativelanguage", "GEMINI_API_KEY", "veo.googleapis"):
        assert banned not in source
    assert source.count("subprocess.run") == 1


def test_twenty_minute_animatic_finishes_quickly(tmp_path: Path):
    manifest = {
        "episode_id": "ep_golden_01",
        "scenes": [
            {
                "scene_id": f"s{index:03d}",
                "visual_engine": "FLOW_HERO_VIDEO" if index % 5 == 0 else "CODE_STICKMAN",
                "duration_ms": 12000,
                "word_count": 20,
            }
            for index in range(100)
        ],
    }
    started = time.perf_counter()
    result = _anim.build_animatic(manifest, str(tmp_path))
    elapsed = time.perf_counter() - started
    assert result.total_duration_sec == 1200.0
    assert result.hero_clip_count == 20
    assert result.max_code_streak_sec == 48.0
    assert elapsed < 25.0
    body = json.loads(Path(result.telemetry_path).read_text(encoding="utf8"))
    assert body["remote_calls"] == 0
    assert body["nb_frames"] == 36_000
    if result.mux_skipped:
        assert body["mux_skipped"] is True
        return
    probe = _probe(result.mp4_path)
    assert probe["width"] == "854"
    assert probe["height"] == "480"
    assert probe["r_frame_rate"] == "30/1"
    assert abs(float(probe["duration"]) - 1200.0) <= 0.1
    assert abs(float(probe["duration"]) - result.total_duration_sec) <= 0.1


def _short_manifest() -> dict:
    return {
        "episode_id": "ep_short",
        "scenes": [
            {"scene_id": "a", "visual_engine": "CODE_STICKMAN", "duration_ms": 1000, "word_count": 4},
            {"scene_id": "b", "visual_engine": "CODE_STICKMAN", "duration_ms": 2000, "word_count": 8},
            {"scene_id": "c", "visual_engine": "FLOW_HERO_VIDEO", "duration_ms": 1000, "word_count": 3},
            {"scene_id": "d", "visual_engine": "STILL_2K_PANZOOM", "duration_ms": 1000, "word_count": 2},
        ],
    }


def _slate_on_left(image) -> int:
    return _slate_between(image, 40, 420)


def _slate_on_right(image) -> int:
    return _slate_between(image, 421, 814)


def _slate_between(image, x0: int, x1: int) -> int:
    count = 0
    for x in range(x0, x1):
        if image.getpixel((x, 130)) == SLATE:
            count += 1
    return count


def _count(image, color: tuple[int, int, int]) -> int:
    total = 0
    for count, pixel in image.getcolors(maxcolors=854 * 480):
        if pixel == color:
            total += count
    return total


def _probe(path: str) -> dict[str, str]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=width,height,r_frame_rate,codec_type",
            "-of",
            "json",
            path,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    body = json.loads(result.stdout)
    video = next(stream for stream in body["streams"] if stream.get("codec_type") == "video")
    return {
        "duration": body["format"]["duration"],
        "r_frame_rate": video["r_frame_rate"],
        "width": str(video["width"]),
        "height": str(video["height"]),
    }
