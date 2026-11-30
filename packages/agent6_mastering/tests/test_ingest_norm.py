"""Offline synthetic conform tests for TimelineIngestNormalizer."""

from __future__ import annotations

import importlib.util
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "agent6_mastering" / "ingest_norm.py"
_SPEC = importlib.util.spec_from_file_location("tc163_ingest_norm", _PATH)
assert _SPEC and _SPEC.loader
norm = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = norm
_SPEC.loader.exec_module(norm)

ENGINES = (
    ("foia_2997", "FOIA_REAL_FOOTAGE", "30000/1001", "640x360", "0x3A4F66"),
    ("code", "CODE_STICKMAN", "30", "1920x1080", "0xE9E2D2"),
    ("still", "STILL_2K_PANZOOM", "30", "1280x720", "0xC4BBA8"),
    ("hero", "FLOW_HERO_VIDEO", "60", "640x360", "0x1F3A4D"),
)


def test_frame_count_and_portrait_geometry():
    normalizer = norm.TimelineIngestNormalizer()
    assert normalizer.frame_count(1200) == 36_000
    assert normalizer.frame_count(1) == 30
    assert normalizer.frame_count(2.5 / 30) == 2
    assert normalizer.frame_count(3.5 / 30) == 4
    assert normalizer.frame_count(0.5 / 30) == 0
    with pytest.raises(norm.IngestNormError, match="rounds to 0"):
        normalizer.conform(
            "missing.mp4",
            "out",
            scene_id="tiny",
            engine="CODE_STICKMAN",
            duration_sec=0.5 / 30,
        )

    portrait = normalizer.geometry(1080, 1920)
    assert portrait.content_width == 608
    assert portrait.content_height == 1080
    assert portrait.pad_x == 656
    assert portrait.pad_y == 0
    assert portrait.side_bars
    assert portrait.pad_x == (1920 - portrait.content_width) // 2
    assert portrait.horizontally_stretched is False
    assert abs(portrait.content_width / portrait.content_height - 1080 / 1920) < 0.002
    assert portrait.content_width < 1920

    landscape = normalizer.geometry(1920, 1080)
    assert (landscape.content_width, landscape.content_height) == (1920, 1080)
    assert landscape.pad_x == 0 and landscape.pad_y == 0
    assert landscape.horizontally_stretched is False

    four_three = normalizer.geometry(1440, 1080)
    assert four_three.content_width == 1440
    assert four_three.pad_x == 240
    assert four_three.horizontally_stretched is False

    text = norm.video_filter(30)
    assert "fps=30" in text
    assert "scale=1920:1080:force_original_aspect_ratio=decrease" in text
    assert "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=0x1B1B1D" in text
    assert "flags=lanczos" in text
    assert "force_original_aspect_ratio=increase" not in text


def test_rate_mismatch_is_rejected_without_ffmpeg():
    normalizer = norm.TimelineIngestNormalizer(ffmpeg="ffmpeg-not-installed", ffprobe="ffprobe-not-installed")
    video = {
        "width": "1920",
        "height": "1080",
        "pix_fmt": "yuv420p",
        "avg_frame_rate": "30000/1001",
        "r_frame_rate": "30/1",
        "nb_frames": "30",
    }
    audio = {
        "codec_name": "pcm_s16le",
        "sample_rate": "48000",
        "channels": "2",
        "nb_frames": "48000",
    }
    with pytest.raises(norm.IngestNormError, match=r"avg_frame_rate 30000/1001 differs from r_frame_rate 30/1"):
        normalizer.validate_output(video, audio, scene_id="body", expected_frames=30)
    norm.reject_variable_frame_rate("30/1", "30/1", scene_id="body")
    with pytest.raises(norm.IngestNormError, match="AUDIO_EVIDENCE_CARD"):
        normalizer.conform("missing.mp4", "out", scene_id="body", engine="AUDIO_EVIDENCE_CARD", duration_sec=1)


def test_missing_ffmpeg_fails_conform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(norm.shutil, "which", lambda _name: None)
    normalizer = norm.TimelineIngestNormalizer()
    portrait = normalizer.geometry(1080, 1920)
    assert portrait.pad_x == 656 and portrait.content_width == 608
    assert portrait.horizontally_stretched is False
    with pytest.raises(norm.IngestNormError, match="was not found on PATH"):
        normalizer.conform(
            tmp_path / "body.mp4",
            tmp_path,
            scene_id="body",
            engine="FOIA_REAL_FOOTAGE",
            duration_sec=1,
        )


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg is not installed")
def test_engines_share_cfr_geometry_and_foia_tags(tmp_path: Path):
    normalizer = norm.TimelineIngestNormalizer()
    segments = []
    for scene_id, engine, rate, size, color in ENGINES:
        source = tmp_path / f"{scene_id}_src.mp4"
        _make_video(source, rate=rate, size=size, duration=1, color=color)
        segments.append(
            normalizer.conform(source, tmp_path / "norm", scene_id=scene_id, engine=engine, duration_sec=1)
        )
    assert {item.nb_frames for item in segments} == {30}
    assert {item.width for item in segments} == {1920}
    assert {item.height for item in segments} == {1080}
    assert {item.pix_fmt for item in segments} == {"yuv420p"}
    assert {item.r_frame_rate for item in segments} == {"30/1"}
    assert {item.avg_frame_rate for item in segments} == {"30/1"}
    assert {item.sample_rate_hz for item in segments} == {48000}
    assert {item.audio_codec for item in segments} == {"pcm_s16le"}
    foia = next(item for item in segments if item.engine == "FOIA_REAL_FOOTAGE")
    assert foia.is_foia is True and foia.exempt_from_grain is True
    assert all(item.is_foia is False and item.exempt_from_grain is False for item in segments if item is not foia)
    for item in segments:
        probed = _probe(Path(item.path))
        assert probed["video"]["avg_frame_rate"] == probed["video"]["r_frame_rate"] == "30/1"
        assert probed["video"]["pix_fmt"] == "yuv420p"
        assert probed["audio"]["codec_name"] == "pcm_s16le"
        assert probed["audio"]["sample_rate"] == "48000"
        assert norm.av_drift_seconds(int(probed["video"]["nb_frames"]), int(probed["audio"]["nb_frames"])) < 0.015
    landscape = next(item for item in segments if item.engine == "CODE_STICKMAN")
    frame = _rgb_frame(landscape.path)
    assert min(_pixel(frame, 8, 8)) > 150
    normalizer.write_manifest(segments, tmp_path / "timeline.json")
    saved = json.loads((tmp_path / "timeline.json").read_text(encoding="utf8"))
    assert saved["segments"][0]["is_foia"] is True
    assert saved["segments"][0]["exempt_from_grain"] is True
    assert saved["r_frame_rate"] == "30/1"
    assert saved["audio_codec"] == "pcm_s16le"


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg is not installed")
def test_silent_track_when_source_has_no_audio(tmp_path: Path):
    normalizer = norm.TimelineIngestNormalizer()
    silent_src = tmp_path / "silent.mp4"
    tone_src = tmp_path / "tone.mp4"
    _make_video(silent_src, rate="30", size="320x180", duration=1, color="0x112233")
    _make_video(tone_src, rate="30", size="320x180", duration=1, color="0x112233", sine=True)
    silent = normalizer.conform(
        silent_src, tmp_path / "norm", scene_id="silent", engine="STILL_2K_PANZOOM", duration_sec=1
    )
    tone = normalizer.conform(
        tone_src, tmp_path / "norm", scene_id="tone", engine="FLOW_HERO_VIDEO", duration_sec=1
    )
    assert _peak(_pcm(silent.path)) == 0
    assert _peak(_pcm(tone.path)) > 10_000
    assert silent.audio_codec == "pcm_s16le" and tone.sample_rate_hz == 48000


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg is not installed")
def test_portrait_keeps_crisp_center_and_charcoal_bars(tmp_path: Path):
    normalizer = norm.TimelineIngestNormalizer()
    source = tmp_path / "phone.mp4"
    _make_portrait_split(source)
    fitted = normalizer.geometry(1080, 1920)
    segment = normalizer.conform(
        source, tmp_path / "norm", scene_id="phone", engine="FOIA_REAL_FOOTAGE", duration_sec=1
    )
    assert segment.is_foia is True and segment.exempt_from_grain is True
    frame = _rgb_frame(segment.path)
    bar = _pixel(frame, 8, 540)
    right_bar = _pixel(frame, 1910, 540)
    left = _pixel(frame, fitted.pad_x + 40, 540)
    right = _pixel(frame, fitted.pad_x + fitted.content_width - 40, 540)
    assert max(bar) < 48 and max(right_bar) < 48
    assert left[0] > left[2] + 40
    assert right[2] > right[0] + 20
    assert _pixel(frame, fitted.pad_x - 2, 540)[0] < 48
    content_runs = _content_span(frame, 540, bar)
    assert abs(content_runs[0] - fitted.pad_x) <= 1
    assert abs((content_runs[1] - content_runs[0]) - fitted.content_width) <= 1


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="ffmpeg is not installed")
def test_twenty_minute_mixed_fps_concat_drift(tmp_path: Path):
    normalizer = norm.TimelineIngestNormalizer()
    pieces = (
        ("foia_2997", "FOIA_REAL_FOOTAGE", "30000/1001", 300.0),
        ("foia_23976", "FOIA_REAL_FOOTAGE", "24000/1001", 180.0),
        ("foia_5994", "FOIA_REAL_FOOTAGE", "60000/1001", 180.0),
        ("code", "CODE_STICKMAN", "30", 300.0),
        ("still", "STILL_2K_PANZOOM", "30", 160.0),
        ("hero", "FLOW_HERO_VIDEO", "60", 80.0),
    )
    assert sum(duration for *_rest, duration in pieces) == 1200
    segments = []
    for scene_id, engine, rate, duration in pieces:
        source = tmp_path / f"{scene_id}_src.mp4"
        _make_video(source, rate=rate, size="160x90", duration=duration, color="0x1B1B1D")
        segments.append(
            normalizer.conform(
                source,
                tmp_path / "norm",
                scene_id=scene_id,
                engine=engine,
                duration_sec=duration,
            )
        )
    assert sum(item.nb_frames for item in segments) == 36_000
    assert all(item.is_foia and item.exempt_from_grain for item in segments if item.engine == "FOIA_REAL_FOOTAGE")
    script = tmp_path / "concat.txt"
    lines = ["ffconcat version 1.0", *[f"file '{item.path}'" for item in segments]]
    script.write_text("\n".join(lines) + "\n", encoding="utf8")
    joined = tmp_path / "joined.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(script),
            "-c",
            "copy",
            str(joined),
        ],
        check=True,
        capture_output=True,
    )
    probed = _probe(joined)
    assert probed["video"]["avg_frame_rate"] == probed["video"]["r_frame_rate"] == "30/1"
    frames = int(probed["video"]["nb_frames"])
    samples = int(probed["audio"]["nb_frames"])
    assert frames == 36_000
    assert norm.av_drift_seconds(frames, samples) < 0.015
    assert int(probed["video"]["width"]) == 1920
    assert int(probed["video"]["height"]) == 1080
    assert probed["video"]["pix_fmt"] == "yuv420p"
    assert probed["audio"]["codec_name"] == "pcm_s16le"
    assert int(probed["audio"]["sample_rate"]) == 48000


def _make_video(path: Path, *, rate: str, size: str, duration: float, color: str, sine: bool = False) -> None:
    command = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s={size}:r={rate}:d={duration}",
    ]
    if sine:
        command += [
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc=0.8*sin(2*PI*440*t):sample_rate=48000:duration={duration}",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-shortest",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            "-ac",
            "2",
        ]
    else:
        command.append("-an")
    command += [
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "stillimage",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    subprocess.run(command, check=True, capture_output=True)


def _make_portrait_split(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0xC92A2A:s=540x1920:r=30:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x3A4F66:s=540x1920:r=30:d=1",
            "-filter_complex",
            "hstack=inputs=2",
            "-frames:v",
            "30",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def _probe(path: Path) -> dict[str, dict]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,nb_frames,sample_rate,channels",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    streams = json.loads(result.stdout)["streams"]
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    audio = next(stream for stream in streams if stream["codec_type"] == "audio")
    return {"video": video, "audio": audio}


def _rgb_frame(path: str) -> bytes:
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-i",
            path,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    assert len(result.stdout) == 1920 * 1080 * 3
    return result.stdout


def _pixel(frame: bytes, x: int, y: int, width: int = 1920) -> tuple[int, int, int]:
    index = (y * width + x) * 3
    return frame[index], frame[index + 1], frame[index + 2]


def _content_span(frame: bytes, y: int, bar: tuple[int, int, int]) -> tuple[int, int]:
    start = None
    end = None
    for x in range(1920):
        pixel = _pixel(frame, x, y)
        content = any(abs(channel - base) > 18 for channel, base in zip(pixel, bar))
        if content and start is None:
            start = x
        if content:
            end = x + 1
    assert start is not None and end is not None
    return start, end


def _pcm(path: str) -> bytes:
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-f", "s16le", "-ac", "2", "-"],
        capture_output=True,
        check=True,
    )
    return result.stdout


def _peak(pcm: bytes) -> int:
    count = len(pcm) // 2
    if count == 0:
        return 0
    samples = struct.unpack("<" + "h" * count, pcm[: count * 2])
    return max(abs(sample) for sample in samples)
