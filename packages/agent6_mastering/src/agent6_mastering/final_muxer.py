"""Mux a silent 1080p30 master and a -14 LUFS wav into a YouTube MP4.

The picture is H.264 High Profile level 4.1, CRF 18, bt.709, CFR 30.
The soundtrack is AAC-LC at 320 kb/s, 48 kHz. ``+faststart`` parks the
moov atom before mdat. Chapter titles are embedded as FFMETADATA1 and
written beside the file as a YouTube ``chapters.txt`` block.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

DURATION_TOLERANCE_SEC = 0.05
SILENT_TAIL_SEC = 0.05
FRAME_RATE = 30
_METADATA_SPECIALS = frozenset("=;#\\\n")


class MuxerError(RuntimeError):
    """The final MP4 could not be encoded or broke a deliverable invariant."""


def tool_path(name: str) -> str | None:
    return shutil.which(name)


def escape_chapter_title(title: str) -> str:
    """Escape ``=``, ``;``, ``#``, ``\\``, and newlines for FFMETADATA1."""
    normalized = title.replace("\r\n", "\n").replace("\r", "\n")
    escaped: list[str] = []
    for char in normalized:
        if char in _METADATA_SPECIALS:
            escaped.append("\\")
        escaped.append(char)
    return "".join(escaped)


def format_youtube_timestamp(start_ms: int) -> str:
    if start_ms < 0:
        raise MuxerError(f"chapter start_ms must be >= 0, got {start_ms}")
    total = int(start_ms) // 1000
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def render_ffmetadata(chapters: list[dict]) -> str:
    lines = [";FFMETADATA1"]
    for item in _normalize_chapters(chapters):
        lines.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={item['start_ms']}",
                f"END={item['end_ms']}",
                f"title={escape_chapter_title(item['title'])}",
            ]
        )
    return "\n".join(lines) + "\n"


def render_chapters_txt(chapters: list[dict]) -> str:
    rows = []
    for item in _normalize_chapters(chapters):
        title = " ".join(item["title"].replace("\r\n", "\n").replace("\r", "\n").splitlines())
        rows.append(f"{format_youtube_timestamp(item['start_ms'])} {title}".rstrip())
    return "\n".join(rows) + ("\n" if rows else "")


def chapters_from_manifest(manifest: dict) -> list[dict]:
    """Open a chapter on the first scene, each act change, and each forensic reveal."""
    scenes = list(manifest.get("scenes") or [])
    if not scenes:
        return []
    bounds: list[tuple[dict, int, int]] = []
    cursor = 0
    for scene in scenes:
        if "start_ms" in scene and "end_ms" in scene:
            start = int(scene["start_ms"])
            end = int(scene["end_ms"])
        else:
            start = cursor
            end = start + int(scene["duration_ms"])
        if end <= start:
            raise MuxerError(f"scene {scene.get('scene_id', '?')!r} has an empty range")
        cursor = end
        bounds.append((scene, start, end))
    opened: list[tuple[dict, int]] = []
    previous_act: str | None = None
    for index, (scene, start, _end) in enumerate(bounds):
        act = scene.get("act", scene.get("act_id"))
        act_key = None if act is None else str(act)
        act_changed = act_key is not None and act_key != previous_act
        if index == 0 or act_changed or bool(scene.get("forensic_reveal")):
            opened.append((scene, start))
        if act_key is not None:
            previous_act = act_key
    timeline_end = bounds[-1][2]
    chapters = []
    for index, (scene, start) in enumerate(opened):
        end = opened[index + 1][1] if index + 1 < len(opened) else timeline_end
        if end <= start:
            raise MuxerError(f"chapter {start} ms does not advance")
        chapters.append(
            {
                "start_ms": start,
                "end_ms": end,
                "title": _chapter_title(scene),
                "scene_id": scene.get("scene_id"),
            }
        )
    return chapters


def assert_av_duration(video_duration_sec: float, audio_duration_sec: float) -> float:
    """Raise unless ``abs(video_duration_sec - audio_duration_sec) <= 0.05``."""
    delta = abs(float(video_duration_sec) - float(audio_duration_sec))
    if delta > DURATION_TOLERANCE_SEC + 1e-6:
        raise MuxerError(
            "abs(video_duration_sec - audio_duration_sec) = "
            f"{delta:.6f}s exceeds 0.05s"
        )
    return delta


def priming_plan(video_duration_sec: float, audio_duration_sec: float) -> dict:
    """Keep AAC priming (~21 ms / 1024 samples at 48 kHz) off the last word.

    ``-shortest`` is used only when the stems already agree within 50 ms and
    the narration does not stick out past the picture. Otherwise the picture
    holds on a whole frame and the audio gets a silent tail of at least 50 ms
    so the encoder frame cannot clip speech.
    """
    video_sec = float(video_duration_sec)
    audio_sec = float(audio_duration_sec)
    gap = abs(video_sec - audio_sec)
    audio_overhangs = audio_sec > video_sec + 1e-6
    if gap <= DURATION_TOLERANCE_SEC + 1e-6 and not audio_overhangs:
        return {
            "strategy": "shortest",
            "use_shortest": True,
            "video_pad_sec": 0.0,
            "audio_pad_sec": 0.0,
        }
    target = max(video_sec, audio_sec) + SILENT_TAIL_SEC
    video_frames = int(round(video_sec * FRAME_RATE))
    end_frames = max(video_frames, math.ceil(target * FRAME_RATE - 1e-6))
    video_end = end_frames / FRAME_RATE
    return {
        "strategy": "pad",
        "use_shortest": False,
        "video_pad_sec": max(0.0, video_end - video_sec),
        "audio_pad_sec": max(0.0, video_end - audio_sec),
    }


def validate_stems(video: dict, audio: dict) -> None:
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if (width, height) != (1920, 1080):
        raise MuxerError(f"silent master must be 1920x1080, got {width}x{height}")
    rate = str(video.get("r_frame_rate") or "")
    if rate != "30/1":
        raise MuxerError(f"silent master must be CFR r_frame_rate 30/1, got {rate}")
    sample_rate = str(audio.get("sample_rate") or "")
    if sample_rate != "48000":
        raise MuxerError(f"master audio must be 48000 Hz, got {sample_rate}")


def build_ffmpeg_command(
    *,
    ffmpeg: str,
    video: str,
    audio: str,
    metadata: str,
    out_path: str,
    plan: dict,
) -> list[str]:
    if plan["use_shortest"] and plan["strategy"] != "shortest":
        raise MuxerError("-shortest is only valid when stems are already within 50 ms")
    video_pad = float(plan["video_pad_sec"])
    audio_pad = float(plan["audio_pad_sec"])
    filters: list[str] = []
    if video_pad > 1e-4:
        filters.append(f"[0:v]tpad=stop_mode=clone:stop_duration={video_pad:.6f}[v]")
        video_map = "[v]"
    else:
        video_map = "0:v:0"
    if audio_pad > 1e-4:
        filters.append(f"[1:a]apad=pad_dur={audio_pad:.6f}[a]")
        audio_map = "[a]"
    else:
        audio_map = "1:a:0"
    command = [ffmpeg, "-y", "-i", video, "-i", audio, "-i", metadata]
    if filters:
        command.extend(["-filter_complex", ";".join(filters)])
    command.extend(
        [
            "-map", video_map,
            "-map", audio_map,
            "-map_chapters", "2",
            "-dn",
            "-c:v", "libx264",
            # ultrafast forces Constrained Baseline on this ffmpeg, so it cannot
            # carry High Profile level 4.1.
            "-preset", "superfast",
            "-profile:v", "high",
            "-level:v", "4.1",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-r", "30",
            "-color_range", "tv",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
            "-colorspace", "bt709",
            "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709",
            "-c:a", "aac",
            "-b:a", "320k",
            "-ar", "48000",
            "-ac", "2",
            "-movflags", "+faststart",
        ]
    )
    if plan["use_shortest"]:
        command.append("-shortest")
    command.extend(["-f", "mp4", out_path])
    return command


def moov_before_mdat(path: str | Path) -> bool:
    moov_at: int | None = None
    mdat_at: int | None = None
    offset = 0
    with Path(path).open("rb") as handle:
        while True:
            header = handle.read(8)
            if len(header) < 8:
                break
            size = int.from_bytes(header[:4], "big")
            name = header[4:8]
            header_len = 8
            if size == 1:
                large = handle.read(8)
                if len(large) < 8:
                    break
                size = int.from_bytes(large, "big")
                header_len = 16
            elif size == 0:
                size = None
            if name == b"moov" and moov_at is None:
                moov_at = offset
            elif name == b"mdat" and mdat_at is None:
                mdat_at = offset
            if size is None or size < header_len:
                break
            offset += size
            handle.seek(offset)
    return moov_at is not None and mdat_at is not None and moov_at < mdat_at


def mux(video: str, audio: str, chapters: list[dict], out_path: str) -> dict:
    """Encode ``video`` and ``audio`` into ``out_path`` and return the probe."""
    ffmpeg, ffprobe = _require_encoder()
    video_info = _first_stream(_probe_json(ffprobe, video), "video", video)
    audio_info = _first_stream(_probe_json(ffprobe, audio), "audio", audio)
    validate_stems(video_info["stream"], audio_info["stream"])
    video_sec = _duration_sec(video_info["stream"], video_info["format"], video)
    audio_sec = _duration_sec(audio_info["stream"], audio_info["format"], audio)
    plan = priming_plan(video_sec, audio_sec)
    if plan["use_shortest"] and audio_sec > video_sec + 1e-6:
        raise MuxerError("refusing -shortest because it would clip the audio tail")
    if plan["use_shortest"] and abs(video_sec - audio_sec) > DURATION_TOLERANCE_SEC + 1e-6:
        raise MuxerError("-shortest is only valid when stems are already within 50 ms")

    destination = Path(out_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    normalized = _normalize_chapters(chapters)
    metadata_path = destination.parent / "chapters.ffmeta"
    chapters_path = destination.parent / "chapters.txt"
    metadata_path.write_text(render_ffmetadata(normalized), encoding="utf-8")
    chapters_path.write_text(render_chapters_txt(normalized), encoding="utf-8")

    command = build_ffmpeg_command(
        ffmpeg=ffmpeg,
        video=video,
        audio=audio,
        metadata=str(metadata_path),
        out_path=str(destination),
        plan=plan,
    )
    _run(command)
    report = _probe_deliverable(ffprobe, destination)
    report["priming"] = plan["strategy"]
    assert_av_duration(report["video_duration_sec"], report["audio_duration_sec"])
    _assert_deliverable(report)
    return report


def _require_encoder() -> tuple[str, str]:
    ffmpeg = tool_path("ffmpeg")
    ffprobe = tool_path("ffprobe")
    missing = [name for name, found in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not found]
    if missing:
        if len(missing) == 1:
            detail = f"{missing[0]} is not installed or not on PATH"
        else:
            detail = f"{' and '.join(missing)} are not installed or not on PATH"
        raise MuxerError(
            "Cannot encode the final H.264/AAC MP4 because "
            f"{detail}. Metadata escaping and the duration check do not need ffmpeg."
        )
    return str(ffmpeg), str(ffprobe)


def _chapter_title(scene: dict) -> str:
    for key in ("chapter_title", "title"):
        value = scene.get(key)
        if isinstance(value, str) and value.strip():
            return value
    reveal = scene.get("forensic_reveal")
    if isinstance(reveal, str) and reveal.strip():
        return reveal.strip()
    act = scene.get("act", scene.get("act_id"))
    if isinstance(act, str) and act.strip():
        return act
    scene_id = scene.get("scene_id")
    if scene_id:
        return str(scene_id)
    raise MuxerError("a chapter scene needs a title")


def _normalize_chapters(chapters: list[dict]) -> list[dict]:
    rows = []
    for item in chapters:
        try:
            start = int(item["start_ms"])
            end = int(item["end_ms"])
            title = str(item["title"])
        except (KeyError, TypeError, ValueError) as exc:
            raise MuxerError("each chapter needs start_ms, end_ms, and title") from exc
        if start < 0 or end <= start:
            raise MuxerError(f"chapter {title!r} has an empty range ({start}, {end})")
        rows.append({"start_ms": start, "end_ms": end, "title": title})
    rows.sort(key=lambda row: (row["start_ms"], row["end_ms"]))
    if rows and rows[0]["start_ms"] != 0:
        raise MuxerError("YouTube chapters must start at 00:00")
    return rows


def _probe_json(ffprobe: str, path: str) -> dict:
    result = subprocess.run(
        [
            ffprobe, "-v", "error",
            "-show_streams", "-show_format", "-show_chapters",
            "-of", "json", path,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "ffprobe failed").strip()
        raise MuxerError(f"ffprobe could not read {path}: {detail}")
    try:
        return json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise MuxerError(f"ffprobe returned invalid JSON for {path}") from exc


def _first_stream(payload: dict, codec_type: str, path: str) -> dict:
    for stream in payload.get("streams") or []:
        if stream.get("codec_type") == codec_type:
            return {"stream": stream, "format": payload.get("format") or {}}
    raise MuxerError(f"{path} has no {codec_type} stream")


def _duration_sec(stream: dict, fmt: dict, path: str) -> float:
    for raw in (stream.get("duration"), fmt.get("duration")):
        if raw not in (None, "", "N/A"):
            return float(raw)
    raise MuxerError(f"ffprobe did not report a duration for {path}")


def _run(command: list[str]) -> None:
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise MuxerError(
            "Cannot encode the final H.264/AAC MP4 because ffmpeg is not installed or not on PATH. "
            "Metadata escaping and the duration check do not need ffmpeg."
        ) from exc
    if result.returncode != 0:
        lines = (result.stderr or result.stdout or "ffmpeg failed").strip().splitlines()
        tail = " ".join(lines[-4:]) if lines else "ffmpeg failed"
        raise MuxerError(f"ffmpeg failed to mux the final MP4: {tail}")


def _probe_deliverable(ffprobe: str, path: Path) -> dict:
    payload = _probe_json(ffprobe, str(path))
    video = _first_stream(payload, "video", str(path))["stream"]
    audio = _first_stream(payload, "audio", str(path))["stream"]
    fmt = payload.get("format") or {}
    level = video.get("level")
    titles = []
    for chapter in payload.get("chapters") or []:
        tags = chapter.get("tags") or {}
        if "title" in tags:
            titles.append(tags["title"])
    return {
        "color_primaries": video.get("color_primaries"),
        "color_trc": video.get("color_transfer"),
        "colorspace": video.get("color_space"),
        "r_frame_rate": video.get("r_frame_rate"),
        "sample_rate": str(audio.get("sample_rate")),
        "video_duration_sec": _duration_sec(video, fmt, str(path)),
        "audio_duration_sec": _duration_sec(audio, fmt, str(path)),
        "profile": video.get("profile"),
        "level": "4.1" if level in (41, "41") else level,
        "faststart": moov_before_mdat(path),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name"),
        "chapter_titles": titles,
    }


def _assert_deliverable(report: dict) -> None:
    expected = {
        "color_primaries": "bt709",
        "color_trc": "bt709",
        "colorspace": "bt709",
        "r_frame_rate": "30/1",
        "sample_rate": "48000",
        "profile": "High",
        "level": "4.1",
        "video_codec": "h264",
        "audio_codec": "aac",
        "width": 1920,
        "height": 1080,
        "faststart": True,
    }
    for key, want in expected.items():
        if report.get(key) != want:
            raise MuxerError(f"muxed deliverable {key}={report.get(key)!r}, expected {want!r}")
