"""Offline vision QA. The judge is a mock. No network and no spend."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "flow_adapter" / "vision_qa.py"
_SPEC = importlib.util.spec_from_file_location("tc157_qa", _PATH)
assert _SPEC and _SPEC.loader
qa = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = qa
_SPEC.loader.exec_module(qa)

_PASS = {"passed": True, "failure_codes": [], "confidence": 0.84, "retry_hint": ""}


@pytest.fixture(scope="module", autouse=True)
def _runtime_budget():
    started = time.perf_counter()
    yield
    elapsed = time.perf_counter() - started
    assert elapsed < 2.0, f"vision QA tests took {elapsed:.3f}s"


def test_sample_points_follow_the_clip_duration():
    assert qa.sample_timestamps(1.0) == (0.2, 0.5, 0.8)
    assert qa.sample_timestamps(2.0) == (0.2, 1.0, 1.8)
    assert qa.RETRY_BACKOFF_SEC == 0.5


def test_stills_catch_blank_crimson_garbled_and_morph(tmp_path: Path):
    out = tmp_path / "stills"
    blank = qa.review_stills(_trio((0, 0, 0)), "blank", str(out), _forbid_judge, sleep=_no_sleep)
    assert blank.passed is False
    assert blank.failure_codes == ("BLANK_FRAME",)
    assert blank.state == "qa_failed"

    crimson = qa.review_stills(_trio((201, 42, 42)), "crimson", str(out), _forbid_judge, sleep=_no_sleep)
    assert crimson.passed is False
    assert "CRIMSON_BURST" in crimson.failure_codes

    garbled_calls: list[qa.VisionRequest] = []
    garbled = qa.review_stills(
        _trio((233, 226, 210)),
        "garbled",
        str(out),
        _script(garbled_calls, {"passed": False, "failure_codes": ["GARBLED_TEXT"], "confidence": 0.91, "retry_hint": "strip text"}),
        sleep=_no_sleep,
    )
    assert garbled.passed is False
    assert garbled.failure_codes == ("GARBLED_TEXT",)
    assert garbled.retry_hint == "strip text"
    _assert_stills_only(garbled_calls[0])

    morph_calls: list[qa.VisionRequest] = []
    morph = qa.review_stills(
        _trio((233, 226, 210)),
        "morph",
        str(out),
        _script(morph_calls, {"passed": False, "failure_codes": ["MORPH"], "confidence": 0.88, "retry_hint": "simplify motion"}),
        sleep=_no_sleep,
    )
    assert morph.passed is False
    assert morph.failure_codes == ("MORPH",)
    assert morph.state == "qa_failed"
    assert "MORPH" in morph_calls[0].rubric
    assert "GARBLED_TEXT" in morph_calls[0].rubric
    assert "shadow" in morph_calls[0].rubric.lower()

    clean_calls: list[qa.VisionRequest] = []
    clean = qa.review_stills(
        _trio((233, 226, 210), (0.2, 0.5, 0.8)),
        "clean",
        str(out),
        _script(clean_calls, _PASS),
        sleep=_no_sleep,
    )
    assert clean.passed is True
    assert clean.state == "qa_passed"
    assert clean.qa_verdict == "qa_passed"
    assert clean.failure_codes == ()
    assert clean.timestamps_sec == (0.2, 0.5, 0.8)
    assert len(clean.frames) == 3
    stored = json.loads((out / "clean" / "verdict.json").read_text(encoding="utf8"))
    assert stored["thumbnails"] == list(clean.frames)
    assert stored["qa_verdict"] == "qa_passed"


def test_shadow_motion_passes_and_a_flash_does_not(tmp_path: Path):
    frames = tuple(
        qa.StillFrame(stamp, _solid(16, 16, (80 + offset, 82 + offset, 78 + offset)), 16, 16)
        for stamp, offset in ((0.2, 0), (0.5, 12), (0.8, 24))
    )
    seen: list[qa.VisionRequest] = []
    shadow = qa.review_stills(frames, "shadow", str(tmp_path), _script(seen, _PASS), sleep=_no_sleep)
    assert shadow.passed is True
    assert "gentle silhouette lighting change" in seen[0].rubric

    flash = qa.review_stills(
        (
            qa.StillFrame(0.2, _solid(16, 16, (12, 12, 12)), 16, 16),
            qa.StillFrame(0.5, _solid(16, 16, (240, 240, 240)), 16, 16),
            qa.StillFrame(0.8, _solid(16, 16, (12, 12, 12)), 16, 16),
        ),
        "flash",
        str(tmp_path),
        _forbid_judge,
        sleep=_no_sleep,
    )
    assert flash.passed is False
    assert "FLASH_CUT" in flash.failure_codes


def test_unreachable_mock_fails_closed(tmp_path: Path):
    sleeps: list[float] = []
    calls = {"n": 0}

    def down(_request):
        calls["n"] += 1
        raise RuntimeError("rate limit")

    closed = qa.review_stills(
        _trio((233, 226, 210)),
        "down",
        str(tmp_path),
        down,
        sleep=sleeps.append,
    )
    assert calls["n"] == 2
    assert sleeps == [0.5]
    assert closed.passed is False
    assert closed.state == "PENDING_MANUAL_SPOT_CHECK"
    assert closed.qa_verdict == "PENDING_MANUAL_SPOT_CHECK"
    assert closed.failure_codes == ("PENDING_MANUAL_SPOT_CHECK",)
    stored = json.loads((tmp_path / "down" / "verdict.json").read_text(encoding="utf8"))
    assert stored["state"] == "PENDING_MANUAL_SPOT_CHECK"


def test_one_retry_can_still_pass(tmp_path: Path):
    sleeps: list[float] = []
    calls = {"n": 0}

    def flaky(_request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("transient")
        return _PASS

    verdict = qa.review_stills(_trio((233, 226, 210)), "retry", str(tmp_path), flaky, sleep=sleeps.append)
    assert calls["n"] == 2
    assert sleeps == [0.5]
    assert verdict.passed is True
    assert verdict.state == "qa_passed"


def test_missing_ffmpeg_does_not_pass_a_clip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(qa.shutil, "which", lambda *_args, **_kwargs: None)
    assert qa.ffmpeg_ready() is False
    with pytest.raises(qa.FfmpegUnavailable):
        qa.review(str(tmp_path / "clip.mp4"), "missing", str(tmp_path), lambda _request: _PASS)
    verdict = qa.review_stills(_trio((233, 226, 210)), "manual-stills", str(tmp_path), lambda _request: _PASS, sleep=_no_sleep)
    assert verdict.passed is True


def test_video_samples_three_frames_and_never_sends_the_file(tmp_path: Path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg missing; still-frame verdicts cover this run")
    video = tmp_path / "hue.mp4"
    _hue_clip(video)
    video_bytes = video.read_bytes()
    seen: list[qa.VisionRequest] = []
    verdict = qa.review(str(video), "hue", str(tmp_path / "out"), _script(seen, _PASS), sleep=_no_sleep)
    assert verdict.passed is True
    assert len(seen) == 1
    request = seen[0]
    assert [round(frame.timestamp_sec, 2) for frame in request.frames] == [0.2, 0.5, 0.8]
    assert all(frame.media_type == "image/jpeg" for frame in request.frames)
    sent = b"".join(frame.image for frame in request.frames)
    assert b"ftyp" not in sent
    assert sent != video_bytes
    assert all(frame.image != video_bytes for frame in request.frames)
    assert all(not frame.uri.endswith(".mp4") for frame in request.frames)
    assert str(video) not in request.rubric
    stored = json.loads((tmp_path / "out" / "hue" / "verdict.json").read_text(encoding="utf8"))
    means = stored["frame_mean_rgb"]
    assert means[0][0] > means[0][1] > means[0][2]
    assert means[1][1] > means[1][0] and means[1][1] > means[1][2]
    assert means[2][2] > means[2][0] and means[2][2] > means[2][1]
    for uri in stored["thumbnails"]:
        image = Path(uri).read_bytes()
        assert image[:2] == b"\xff\xd8"
        assert _jpeg_size(image) == (1280, 720)

    blank = qa.review(str(_flat(tmp_path / "blank.mp4", "black")), "blank", str(tmp_path / "out"), _forbid_judge, sleep=_no_sleep)
    assert blank.passed is False
    assert "BLANK_FRAME" in blank.failure_codes

    crimson = qa.review(
        str(_flat(tmp_path / "crimson.mp4", "0xC92A2A")),
        "crimson",
        str(tmp_path / "out"),
        _forbid_judge,
        sleep=_no_sleep,
    )
    assert crimson.passed is False
    assert "CRIMSON_BURST" in crimson.failure_codes


def _trio(color: tuple[int, int, int], stamps: tuple[float, float, float] = (0.2, 0.5, 0.8)):
    return tuple(qa.StillFrame(stamp, _solid(16, 16, color), 16, 16) for stamp in stamps)


def _solid(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    return bytes(color) * (width * height)


def _script(sink: list, payload: dict):
    def judge(request):
        sink.append(request)
        return payload

    return judge


def _forbid_judge(_request):
    raise AssertionError("the heuristic gate should not spend a vision call")


def _no_sleep(_seconds: float) -> None:
    return None


def _assert_stills_only(request) -> None:
    assert request.frames and all(frame.media_type == "image/x-portable-pixmap" for frame in request.frames)
    assert all(frame.image.startswith(b"P6\n") for frame in request.frames)
    assert all(b"ftyp" not in frame.image[:64] for frame in request.frames)


def _flat(path: Path, color: str) -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s=160x90:d=1:r=30",
            "-g", "1", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=5,
    )
    return path


def _hue_clip(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0xC4A882:s=160x90:d=0.40:r=30",
            "-f", "lavfi", "-i", "color=c=0x7EAA78:s=160x90:d=0.30:r=30",
            "-f", "lavfi", "-i", "color=c=0x6E93B8:s=160x90:d=0.30:r=30",
            "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0",
            "-g", "1", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
        timeout=5,
    )


def _jpeg_size(data: bytes) -> tuple[int, int]:
    return qa._jpeg_size(data)
