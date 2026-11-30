"""Conform Part 1 timeline segments onto one CFR 30/1 1080p PCM geometry.

Portrait 9:16 frames are fit inside 1920x1080 with lanczos and centered on
charcoal side bars. The scale never stretches the picture horizontally.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

FPS = 30
CANVAS_W = 1920
CANVAS_H = 1080
SAMPLE_RATE_HZ = 48_000
AUDIO_CODEC = "pcm_s16le"
PIX_FMT = "yuv420p"
RATE = "30/1"
CHARCOAL = "0x1B1B1D"
MAX_AV_DRIFT_SEC = 0.015
SAMPLES_PER_FRAME = SAMPLE_RATE_HZ // FPS

ENGINES = (
    "CODE_STICKMAN",
    "STILL_2K_PANZOOM",
    "FLOW_HERO_VIDEO",
    "FOIA_REAL_FOOTAGE",
)
FOIA_ENGINE = "FOIA_REAL_FOOTAGE"


class IngestNormError(RuntimeError):
    """A segment cannot enter the timeline concat."""


@dataclass(frozen=True, slots=True)
class FittedFrame:
    """Square-pixel content box after fit-inside scaling, before the canvas pad."""

    src_width: int
    src_height: int
    content_width: int
    content_height: int
    pad_x: int
    pad_y: int
    canvas_width: int = CANVAS_W
    canvas_height: int = CANVAS_H

    @property
    def side_bars(self) -> bool:
        return self.pad_x > 0

    @property
    def horizontally_stretched(self) -> bool:
        """True when width and height were scaled by different factors."""
        if self.src_width <= 0 or self.src_height <= 0:
            return True
        if self.content_width <= 0 or self.content_height <= 0:
            return True
        scale_x = self.content_width / self.src_width
        scale_y = self.content_height / self.src_height
        return abs(scale_x - scale_y) / max(scale_x, scale_y) > 0.02


@dataclass(frozen=True, slots=True)
class NormalizedSegment:
    scene_id: str
    engine: str
    path: str
    nb_frames: int
    duration_sec: float
    width: int
    height: int
    pix_fmt: str
    r_frame_rate: str
    avg_frame_rate: str
    sample_rate_hz: int
    audio_codec: str
    channels: int
    is_foia: bool
    exempt_from_grain: bool


def frame_count_for(duration_sec: float) -> int:
    """Return ``round(duration_sec * 30)`` using half-to-even rounding."""
    if isinstance(duration_sec, bool) or not isinstance(duration_sec, (int, float)):
        raise IngestNormError(f"duration_sec must be a positive number, got {duration_sec!r}")
    if not math.isfinite(duration_sec) or duration_sec <= 0:
        raise IngestNormError(f"duration_sec must be positive and finite, got {duration_sec!r}")
    return int(round(float(duration_sec) * FPS))


def samples_for_frames(frames: int) -> int:
    return frames * SAMPLES_PER_FRAME


def _av_rescale(a: int, b: int, c: int) -> int:
    """FFmpeg ``av_rescale`` for positive integers (nearest, halfway away from 0)."""
    if c <= 0:
        raise IngestNormError(f"cannot rescale by {c}")
    return (a * b + c // 2) // c


def fit_frame(
    src_width: int,
    src_height: int,
    *,
    canvas_width: int = CANVAS_W,
    canvas_height: int = CANVAS_H,
    divisible_by: int = 2,
) -> FittedFrame:
    """Match ``scale=W:H:force_original_aspect_ratio=decrease:force_divisible_by=2``.

    This is ``ff_scale_adjust_dimensions`` from FFmpeg 6.1: each axis is the
    minimum of the requested canvas and the aspect-preserving size, then
    rounded down to a multiple of ``divisible_by``. The pad is the integer
    center used by ``pad=W:H:(ow-iw)/2:(oh-ih)/2``.
    """
    if src_width <= 0 or src_height <= 0:
        raise IngestNormError(f"source dimensions must be positive, got {src_width}x{src_height}")
    if divisible_by < 1:
        raise IngestNormError(f"divisible_by must be >= 1, got {divisible_by}")
    tmp_w = _av_rescale(canvas_height, src_width, src_height * divisible_by) * divisible_by
    tmp_h = _av_rescale(canvas_width, src_height, src_width * divisible_by) * divisible_by
    content_w = min(tmp_w, canvas_width)
    content_h = min(tmp_h, canvas_height)
    if divisible_by > 1:
        content_w = content_w // divisible_by * divisible_by
        content_h = content_h // divisible_by * divisible_by
    if content_w < divisible_by or content_h < divisible_by:
        raise IngestNormError(f"fitted frame collapsed for {src_width}x{src_height}")
    pad_x = (canvas_width - content_w) // 2
    pad_y = (canvas_height - content_h) // 2
    return FittedFrame(
        src_width=src_width,
        src_height=src_height,
        content_width=content_w,
        content_height=content_h,
        pad_x=pad_x,
        pad_y=pad_y,
        canvas_width=canvas_width,
        canvas_height=canvas_height,
    )


def video_filter(frames: int) -> str:
    """CFR fit-inside filter. Portrait frames gain charcoal side bars, not a stretch."""
    if frames < 1:
        raise IngestNormError(f"frame count must be positive, got {frames}")
    return (
        f"fps={FPS},"
        f"scale={CANVAS_W}:{CANVAS_H}:force_original_aspect_ratio=decrease:"
        f"force_divisible_by=2:flags=lanczos,"
        f"pad={CANVAS_W}:{CANVAS_H}:(ow-iw)/2:(oh-ih)/2:color={CHARCOAL},"
        "setsar=1,"
        f"format={PIX_FMT},"
        "tpad=stop=-1:stop_mode=clone,"
        f"trim=end_frame={frames},"
        "setpts=PTS-STARTPTS"
    )


def reject_variable_frame_rate(avg_frame_rate: str, r_frame_rate: str, *, scene_id: str) -> None:
    """Hard-reject a segment whose average rate is not the constant rate."""
    avg = str(avg_frame_rate).strip()
    rate = str(r_frame_rate).strip()
    if avg != rate:
        raise IngestNormError(
            f"rejected {scene_id}: avg_frame_rate {avg} differs from r_frame_rate {rate}"
        )


def av_drift_seconds(nb_frames: int, audio_samples: int) -> float:
    return abs(nb_frames / FPS - audio_samples / SAMPLE_RATE_HZ)


class TimelineIngestNormalizer:
    """Conform CODE, 2K, Flow, and FOIA segments onto one concat-safe geometry."""

    def __init__(self, ffmpeg: str | None = None, ffprobe: str | None = None) -> None:
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe

    def frame_count(self, duration_sec: float) -> int:
        return frame_count_for(duration_sec)

    def geometry(self, src_width: int, src_height: int) -> FittedFrame:
        return fit_frame(src_width, src_height)

    def conform(
        self,
        source: str | Path,
        out_dir: str | Path,
        *,
        scene_id: str,
        engine: str,
        duration_sec: float,
    ) -> NormalizedSegment:
        frames = self._checked_frames(scene_id, engine, duration_sec)
        ffmpeg, ffprobe = self._require_tools()
        src = Path(source)
        if not src.is_file():
            raise IngestNormError(f"source media not found: {src}")
        destination = Path(out_dir)
        destination.mkdir(parents=True, exist_ok=True)
        out = destination / f"{scene_id}.mp4"
        has_audio = self._source_has_audio(ffprobe, src)
        samples = samples_for_frames(frames)
        if has_audio:
            audio = (
                "[0:a]aresample=48000,"
                "aformat=sample_fmts=s16:channel_layouts=stereo,"
                f"apad,atrim=end_sample={samples},asetpts=PTS-STARTPTS[a]"
            )
            inputs = ["-i", str(src)]
        else:
            audio = f"[1:a]atrim=end_sample={samples},asetpts=PTS-STARTPTS[a]"
            inputs = [
                "-i",
                str(src),
                "-f",
                "lavfi",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
            ]
        command = [
            ffmpeg,
            "-y",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            *inputs,
            "-filter_complex",
            f"[0:v]{video_filter(frames)}[v];{audio}",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-frames:v",
            str(frames),
            "-r",
            str(FPS),
            "-fps_mode",
            "cfr",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "stillimage",
            "-pix_fmt",
            PIX_FMT,
            "-c:a",
            AUDIO_CODEC,
            "-ar",
            str(SAMPLE_RATE_HZ),
            "-ac",
            "2",
            str(out),
        ]
        self._run(command)
        video, audio_stream = self._probe_streams(ffprobe, out)
        self.validate_output(
            video,
            audio_stream,
            scene_id=scene_id,
            expected_frames=frames,
        )
        foia = engine == FOIA_ENGINE
        return NormalizedSegment(
            scene_id=scene_id,
            engine=engine,
            path=out.as_posix(),
            nb_frames=frames,
            duration_sec=frames / FPS,
            width=CANVAS_W,
            height=CANVAS_H,
            pix_fmt=PIX_FMT,
            r_frame_rate=RATE,
            avg_frame_rate=RATE,
            sample_rate_hz=SAMPLE_RATE_HZ,
            audio_codec=AUDIO_CODEC,
            channels=2,
            is_foia=foia,
            exempt_from_grain=foia,
        )

    def validate_output(
        self,
        video: Mapping[str, object],
        audio: Mapping[str, object],
        *,
        scene_id: str,
        expected_frames: int,
    ) -> None:
        """Reject VFR, wrong geometry, or audio that would drift at concat."""
        avg = str(video.get("avg_frame_rate", ""))
        rate = str(video.get("r_frame_rate", ""))
        reject_variable_frame_rate(avg, rate, scene_id=scene_id)
        if rate != RATE:
            raise IngestNormError(f"rejected {scene_id}: frame rate {rate} is not CFR {RATE}")
        width = _as_int(video.get("width"), "width", scene_id)
        height = _as_int(video.get("height"), "height", scene_id)
        if width != CANVAS_W or height != CANVAS_H:
            raise IngestNormError(f"rejected {scene_id}: geometry {width}x{height} is not {CANVAS_W}x{CANVAS_H}")
        if str(video.get("pix_fmt")) != PIX_FMT:
            raise IngestNormError(f"rejected {scene_id}: pix_fmt {video.get('pix_fmt')} is not {PIX_FMT}")
        frames = _first_int(video, "nb_frames", "nb_read_frames", scene_id=scene_id, label="nb_frames")
        if frames != expected_frames:
            raise IngestNormError(
                f"rejected {scene_id}: nb_frames {frames} is not round(duration_sec * 30) = {expected_frames}"
            )
        if str(audio.get("codec_name")) != AUDIO_CODEC:
            raise IngestNormError(
                f"rejected {scene_id}: audio codec {audio.get('codec_name')} is not {AUDIO_CODEC}"
            )
        sample_rate = _as_int(audio.get("sample_rate"), "sample_rate", scene_id)
        channels = _as_int(audio.get("channels"), "channels", scene_id)
        if sample_rate != SAMPLE_RATE_HZ or channels != 2:
            raise IngestNormError(
                f"rejected {scene_id}: audio is {sample_rate} Hz x{channels}, expected {SAMPLE_RATE_HZ} Hz stereo"
            )
        audio_samples = _first_int(audio, "nb_samples", "nb_frames", scene_id=scene_id, label="nb_samples")
        drift = av_drift_seconds(frames, audio_samples)
        if drift >= MAX_AV_DRIFT_SEC:
            raise IngestNormError(
                f"rejected {scene_id}: A/V drift {drift * 1000:.3f} ms exceeds {MAX_AV_DRIFT_SEC * 1000:.0f} ms"
            )

    def write_manifest(self, segments: list[NormalizedSegment], path: str | Path) -> None:
        body = {
            "width": CANVAS_W,
            "height": CANVAS_H,
            "pix_fmt": PIX_FMT,
            "r_frame_rate": RATE,
            "sample_rate_hz": SAMPLE_RATE_HZ,
            "audio_codec": AUDIO_CODEC,
            "segments": [
                {
                    "scene_id": item.scene_id,
                    "engine": item.engine,
                    "path": item.path,
                    "nb_frames": item.nb_frames,
                    "duration_sec": item.duration_sec,
                    "is_foia": item.is_foia,
                    "exempt_from_grain": item.exempt_from_grain,
                }
                for item in segments
            ],
        }
        Path(path).write_text(json.dumps(body, indent=2) + "\n", encoding="utf8")

    def _checked_frames(self, scene_id: str, engine: str, duration_sec: float) -> int:
        if engine not in ENGINES:
            allowed = ", ".join(ENGINES)
            raise IngestNormError(f"unsupported engine {engine!r}; expected one of {allowed}")
        if not isinstance(scene_id, str) or not scene_id or any(char in scene_id for char in "/\\"):
            raise IngestNormError(f"scene_id must be a single path segment, got {scene_id!r}")
        frames = frame_count_for(duration_sec)
        if frames < 1:
            raise IngestNormError(
                f"{scene_id} duration_sec {duration_sec} rounds to {frames} frames at {RATE}"
            )
        return frames

    def _require_tools(self) -> tuple[str, str]:
        ffmpeg = self._resolve_tool(self._ffmpeg, "ffmpeg")
        ffprobe = self._resolve_tool(self._ffprobe, "ffprobe")
        return ffmpeg, ffprobe

    def _resolve_tool(self, explicit: str | None, name: str) -> str:
        candidate = explicit or name
        found = shutil.which(candidate)
        if found:
            return found
        direct = Path(candidate)
        if explicit and direct.is_file() and _executable(direct):
            return str(direct)
        raise IngestNormError(
            "ffmpeg is required to conform timeline media to "
            f"{CANVAS_W}x{CANVAS_H} {PIX_FMT} CFR {RATE} and "
            f"{SAMPLE_RATE_HZ} Hz {AUDIO_CODEC}, but `{candidate}` was not found on PATH"
        )

    def _source_has_audio(self, ffprobe: str, path: Path) -> bool:
        payload = self._probe_json(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "json",
                str(path),
            ]
        )
        return any(stream.get("codec_type") == "audio" for stream in payload.get("streams") or [])

    def _probe_streams(self, ffprobe: str, path: Path) -> tuple[dict, dict]:
        payload = self._probe_json(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,nb_frames,nb_samples,sample_rate,channels",
                "-of",
                "json",
                str(path),
            ]
        )
        streams = payload.get("streams") or []
        video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        if video is None or audio is None:
            raise IngestNormError(f"conformed media at {path} is missing a video or audio stream")
        if video.get("nb_frames") in (None, "N/A", ""):
            counted = self._probe_json(
                [
                    ffprobe,
                    "-v",
                    "error",
                    "-count_frames",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=nb_read_frames",
                    "-of",
                    "json",
                    str(path),
                ]
            )
            video = dict(video)
            video["nb_frames"] = (counted.get("streams") or [{}])[0].get("nb_read_frames")
        return video, audio

    def _probe_json(self, command: list[str]) -> dict:
        result = self._run(command)
        try:
            return json.loads(result.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise IngestNormError(f"ffprobe returned unreadable JSON for {command[-1]}") from exc

    def _run(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(command, capture_output=True, text=True)
        except FileNotFoundError as exc:
            raise IngestNormError(
                "ffmpeg is required to conform timeline media, "
                f"but `{command[0]}` was not found on PATH"
            ) from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-800:]
            raise IngestNormError(f"ffmpeg conform failed ({command[0]}): {detail}")
        return result


def _as_int(value: object, label: str, scene_id: str) -> int:
    if value is None or value == "N/A" or value == "":
        raise IngestNormError(f"rejected {scene_id}: missing {label}")
    try:
        return int(str(value))
    except (TypeError, ValueError) as exc:
        raise IngestNormError(f"rejected {scene_id}: bad {label} {value!r}") from exc


def _first_int(stream: Mapping[str, object], *names: str, scene_id: str, label: str) -> int:
    for name in names:
        value = stream.get(name)
        if value not in (None, "", "N/A"):
            return _as_int(value, label, scene_id)
    raise IngestNormError(f"rejected {scene_id}: missing {label}")


def _executable(path: Path) -> bool:
    return path.is_file() and path.stat().st_mode & 0o111 != 0
