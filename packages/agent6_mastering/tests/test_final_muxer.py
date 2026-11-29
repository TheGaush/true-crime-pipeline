import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "agent6_mastering" / "final_muxer.py"
_SPEC = importlib.util.spec_from_file_location("tc168_mux", _PATH)
assert _SPEC and _SPEC.loader
mux = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = mux
_SPEC.loader.exec_module(mux)

_TITLE = "Café #1; a=b \\ path\nnext"


def test_escape_chapter_titles_for_ffmetadata():
    assert mux.escape_chapter_title("a=b") == "a\\=b"
    assert mux.escape_chapter_title("a;b") == "a\\;b"
    assert mux.escape_chapter_title("a#b") == "a\\#b"
    assert mux.escape_chapter_title("a\\b") == "a\\\\b"
    assert mux.escape_chapter_title("a\nb") == "a\\\nb"
    assert mux.escape_chapter_title("Zürich — Rue") == "Zürich — Rue"

    chapters = [{"start_ms": 0, "end_ms": 1500, "title": _TITLE}, {"start_ms": 65000, "end_ms": 70000, "title": "Act two"}]
    meta = mux.render_ffmetadata(chapters)
    assert meta.startswith(";FFMETADATA1\n")
    assert "title=Café \\#1\\; a\\=b \\\\ path\\\nnext\n" in meta
    text = mux.render_chapters_txt(chapters)
    assert text.splitlines()[0] == "00:00 Café #1; a=b \\ path next"
    assert text.splitlines()[1] == "01:05 Act two"
    assert mux.format_youtube_timestamp(3_661_000) == "01:01:01"


def test_duration_check_allows_fifty_milliseconds():
    assert mux.assert_av_duration(30.0, 30.05) == pytest.approx(0.05)
    assert mux.assert_av_duration(30.021, 30.0) < 0.05
    with pytest.raises(mux.MuxerError, match="0.05"):
        mux.assert_av_duration(30.0, 30.051)


def test_shortest_only_when_stems_already_agree():
    aligned = mux.priming_plan(10.0, 10.0)
    assert aligned["use_shortest"] is True
    assert aligned["strategy"] == "shortest"

    picture_slightly_longer = mux.priming_plan(10.0, 9.97)
    assert picture_slightly_longer["use_shortest"] is True

    overhang = mux.priming_plan(10.0, 10.04)
    assert overhang["use_shortest"] is False
    assert overhang["audio_pad_sec"] >= 0.05

    far = mux.priming_plan(10.0, 12.0)
    assert far["use_shortest"] is False
    assert far["audio_pad_sec"] >= 0.05
    assert far["video_pad_sec"] >= 2.0

    short_audio = mux.priming_plan(10.0, 8.0)
    assert short_audio["use_shortest"] is False
    assert short_audio["audio_pad_sec"] >= 2.0


def test_encode_command_carries_youtube_flags_and_skips_shortest_when_padding():
    shortest = mux.build_ffmpeg_command(
        ffmpeg="ffmpeg",
        video="master_video_silent.mp4",
        audio="master_audio.wav",
        metadata="chapters.ffmeta",
        out_path="final.mp4",
        plan=mux.priming_plan(1.0, 1.0),
    )
    assert shortest[shortest.index("-crf") + 1] == "18"
    assert shortest[shortest.index("-profile:v") + 1] == "high"
    assert shortest[shortest.index("-level:v") + 1] == "4.1"
    assert shortest[shortest.index("-b:a") + 1] == "320k"
    assert "+faststart" in shortest
    assert shortest.count("bt709") >= 3
    assert shortest[-1] == "final.mp4"
    assert "-shortest" in shortest

    padded = mux.build_ffmpeg_command(
        ffmpeg="ffmpeg",
        video="master_video_silent.mp4",
        audio="master_audio.wav",
        metadata="chapters.ffmeta",
        out_path="final.mp4",
        plan=mux.priming_plan(1.0, 2.0),
    )
    assert "-shortest" not in padded
    graph = padded[padded.index("-filter_complex") + 1]
    assert "apad=pad_dur=" in graph
    assert "tpad=stop_mode=clone" in graph


def test_chapters_follow_act_changes_and_forensic_reveals():
    manifest = {
        "scenes": [
            {"scene_id": "s1", "act": "Cold open", "duration_ms": 5000, "chapter_title": "Cold open"},
            {"scene_id": "s2", "act": "Cold open", "duration_ms": 8000},
            {
                "scene_id": "s3",
                "act": "The file",
                "duration_ms": 6000,
                "forensic_reveal": True,
                "chapter_title": "Porch light = #12; Rue",
            },
            {"scene_id": "s4", "act": "The file", "duration_ms": 4000},
        ]
    }
    chapters = mux.chapters_from_manifest(manifest)
    assert [(item["start_ms"], item["end_ms"]) for item in chapters] == [(0, 13000), (13000, 23000)]
    assert chapters[1]["title"] == "Porch light = #12; Rue"
    assert "\\=" in mux.render_ffmetadata(chapters)
    assert "\\#" in mux.render_ffmetadata(chapters)
    assert mux.render_chapters_txt(chapters).splitlines()[1] == "00:13 Porch light = #12; Rue"


def test_stem_contract_rejects_the_wrong_raster_or_rate():
    good_video = {"width": 1920, "height": 1080, "r_frame_rate": "30/1"}
    good_audio = {"sample_rate": "48000"}
    mux.validate_stems(good_video, good_audio)
    with pytest.raises(mux.MuxerError, match="1920x1080"):
        mux.validate_stems({"width": 640, "height": 360, "r_frame_rate": "30/1"}, good_audio)
    with pytest.raises(mux.MuxerError, match="30/1"):
        mux.validate_stems({"width": 1920, "height": 1080, "r_frame_rate": "30000/1001"}, good_audio)
    with pytest.raises(mux.MuxerError, match="48000"):
        mux.validate_stems(good_video, {"sample_rate": "44100"})


def test_faststart_is_moov_before_mdat(tmp_path: Path):
    early = tmp_path / "early.mp4"
    late = tmp_path / "late.mp4"
    early.write_bytes(_atom(b"ftyp", b"isom") + _atom(b"moov", b"xxxx") + _atom(b"mdat", b"yyyy"))
    late.write_bytes(_atom(b"ftyp", b"isom") + _atom(b"mdat", b"yyyy") + _atom(b"moov", b"xxxx"))
    assert mux.moov_before_mdat(early) is True
    assert mux.moov_before_mdat(late) is False


def test_encode_fails_clearly_when_ffmpeg_is_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(mux, "tool_path", lambda _name: None)
    with pytest.raises(mux.MuxerError, match="ffmpeg"):
        mux.mux("video.mp4", "audio.wav", [{"start_ms": 0, "end_ms": 1000, "title": "Open"}], str(tmp_path / "final.mp4"))


def test_mux_writes_bt709_aac_and_chapters(tmp_path: Path):
    out = tmp_path / "final.mp4"
    chapters = [{"start_ms": 0, "end_ms": 1000, "title": _TITLE}]
    if mux.tool_path("ffmpeg") is None or mux.tool_path("ffprobe") is None:
        with pytest.raises(mux.MuxerError, match="not installed"):
            mux.mux(str(tmp_path / "video.mp4"), str(tmp_path / "audio.wav"), chapters, str(out))
        return

    video = tmp_path / "video.mp4"
    audio = tmp_path / "audio.wav"
    _silent_video(video, "1")
    _wav(audio, "1")
    info = mux.mux(str(video), str(audio), chapters, str(out))
    assert info["color_primaries"] == "bt709"
    assert info["color_trc"] == "bt709"
    assert info["colorspace"] == "bt709"
    assert info["r_frame_rate"] == "30/1"
    assert info["sample_rate"] == "48000"
    assert info["profile"] == "High"
    assert info["level"] == "4.1"
    assert info["faststart"] is True
    assert info["video_codec"] == "h264"
    assert info["audio_codec"] == "aac"
    assert info["width"] == 1920
    assert info["height"] == 1080
    assert info["priming"] == "shortest"
    assert abs(info["video_duration_sec"] - info["audio_duration_sec"]) <= 0.05
    assert info["chapter_titles"] == [_TITLE]
    assert "\\#" in (tmp_path / "chapters.ffmeta").read_text(encoding="utf-8")
    assert (tmp_path / "chapters.txt").read_text(encoding="utf-8").splitlines()[0] == "00:00 Café #1; a=b \\ path next"
    assert mux.moov_before_mdat(out) is True


def test_longer_narration_is_padded_instead_of_clipped(tmp_path: Path):
    out = tmp_path / "final.mp4"
    chapters = [{"start_ms": 0, "end_ms": 1400, "title": "Last word"}]
    if mux.tool_path("ffmpeg") is None or mux.tool_path("ffprobe") is None:
        with pytest.raises(mux.MuxerError, match="not installed"):
            mux.mux(str(tmp_path / "video.mp4"), str(tmp_path / "audio.wav"), chapters, str(out))
        return
    video = tmp_path / "video.mp4"
    audio = tmp_path / "audio.wav"
    _silent_video(video, "1")
    _wav(audio, "1.4")
    info = mux.mux(str(video), str(audio), chapters, str(out))
    assert info["priming"] == "pad"
    assert info["audio_duration_sec"] >= 1.4
    assert abs(info["video_duration_sec"] - info["audio_duration_sec"]) <= 0.05
    assert info["r_frame_rate"] == "30/1"
    assert info["sample_rate"] == "48000"
    assert info["chapter_titles"] == ["Last word"]


def _atom(name: bytes, payload: bytes) -> bytes:
    size = 8 + len(payload)
    return size.to_bytes(4, "big") + name + payload


def _silent_video(path: Path, duration: str) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"color=c=0xE9E2D2:s=1920x1080:d={duration}:r=30",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def _wav(path: Path, duration: str) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi",
            "-i", f"sine=frequency=220:sample_rate=48000:duration={duration}",
            "-c:a", "pcm_s16le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
