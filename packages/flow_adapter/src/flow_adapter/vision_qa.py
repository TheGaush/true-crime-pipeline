"""Three-frame vision QA for one hero clip.

The judge receives three stills sampled at 0.2s, mid-duration, and T-0.2s.
The video file stays on disk and is never attached to the request. A dead
judge is retried once, then the clip fails closed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

RETRY_BACKOFF_SEC = 0.5
JPEG_WIDTH = 1280
JPEG_HEIGHT = 720
ANALYSIS_WIDTH = 160
ANALYSIS_HEIGHT = 90
BLANK_STD_MAX = 2.0
BLANK_MEAN_MAX = 8.0
CRIMSON_FRACTION = 0.02
FLASH_LUMA_DELTA = 80.0

RUBRIC = (
    "You are Gemini Flash vision QA for one hero clip. "
    "You receive exactly three still frames sampled at 0.2s, mid-duration, and T-0.2s. "
    "Never ask for the video file and never expect the remaining frames. "
    "Return JSON with passed, failure_codes, confidence, and retry_hint. "
    "Fail GARBLED_TEXT when letters are hallucinated, garbled, or legible nonsense. "
    "Fail MORPH when a figure duplicates, grows extra limbs, breaks its silhouette, "
    "or body-horror morphs between these frames. "
    "Do not fail smooth documentary shadow motion or a gentle silhouette lighting change. "
    "Those are not morphs. Fail extreme unmotivated lighting flicker only."
)

_HINTS = {
    "BLANK_FRAME": "Blank frame. Regenerate the hero clip.",
    "CRIMSON_BURST": "Crimson burst. Regenerate without blood.",
    "FLASH_CUT": "Lighting flash. Keep the exposure stable.",
}


class FfmpegUnavailable(RuntimeError):
    """Raised when a video cannot be sampled because ffmpeg or ffprobe is missing."""


class ClipReadError(RuntimeError):
    """Raised when a local clip cannot be probed or sampled."""


@dataclass(frozen=True)
class ClipVisionVerdict:
    passed: bool
    failure_codes: tuple[str, ...]
    confidence: float
    retry_hint: str
    state: str
    qa_verdict: str
    frames: tuple[str, ...]
    timestamps_sec: tuple[float, float, float]


@dataclass(frozen=True)
class VisionFrame:
    timestamp_sec: float
    uri: str
    image: bytes
    media_type: str


@dataclass(frozen=True)
class VisionRequest:
    scene_id: str
    rubric: str
    frames: tuple[VisionFrame, ...]


@dataclass(frozen=True)
class StillFrame:
    timestamp_sec: float
    rgb: bytes
    width: int
    height: int


Judge = Callable[[VisionRequest], dict]
Sleeper = Callable[[float], None]


def ffmpeg_ready() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def sample_timestamps(duration: float) -> tuple[float, float, float]:
    span = float(duration)
    if span <= 0.4:
        return (0.0, span * 0.5, max(span - 0.001, 0.0))
    return (0.2, span * 0.5, span - 0.2)


def review(
    path: str,
    scene_id: str,
    out_dir: str,
    judge: Judge,
    sleep: Sleeper | None = None,
) -> ClipVisionVerdict:
    if not ffmpeg_ready():
        raise FfmpegUnavailable(
            "ffmpeg and ffprobe are required to sample a clip; review_stills covers the verdict"
        )
    video = Path(path)
    if not video.is_file():
        raise ClipReadError(f"missing clip {video}")
    times = sample_timestamps(_duration(video))
    folder = _scene_dir(out_dir, scene_id)
    with tempfile.TemporaryDirectory(prefix="vision-qa-") as raw_dir:
        raw_root = Path(raw_dir)
        _extract(video, folder, raw_root, times)
        samples = []
        for index, stamp in enumerate(times):
            jpeg_path = folder / f"frame_{index}.jpg"
            jpeg = jpeg_path.read_bytes()
            _refuse_video_container(jpeg)
            width, height = _jpeg_size(jpeg)
            if (width, height) != (JPEG_WIDTH, JPEG_HEIGHT):
                raise ClipReadError(f"frame {index} is {width}x{height}, want {JPEG_WIDTH}x{JPEG_HEIGHT}")
            raw = (raw_root / f"frame_{index}.rgb").read_bytes()
            stats = frame_stats(raw, ANALYSIS_WIDTH, ANALYSIS_HEIGHT)
            samples.append(_Sample(stamp, jpeg_path.as_posix(), jpeg, "image/jpeg", stats))
    return _decide(scene_id, folder, samples, judge, sleep)


def review_stills(
    frames: tuple[StillFrame, ...] | list[StillFrame],
    scene_id: str,
    out_dir: str,
    judge: Judge,
    sleep: Sleeper | None = None,
) -> ClipVisionVerdict:
    """Run the same gate on stills when ffmpeg cannot sample a video."""
    if len(frames) != 3:
        raise ClipReadError("vision QA needs the three sampled stills")
    folder = _scene_dir(out_dir, scene_id)
    samples = []
    for index, frame in enumerate(frames):
        expected = frame.width * frame.height * 3
        if len(frame.rgb) != expected:
            raise ClipReadError(f"still {index} has {len(frame.rgb)} bytes, want {expected}")
        thumb = folder / f"frame_{index}.ppm"
        thumb.write_bytes(_ppm(frame.rgb, frame.width, frame.height))
        stats = frame_stats(frame.rgb, frame.width, frame.height)
        samples.append(
            _Sample(float(frame.timestamp_sec), thumb.as_posix(), thumb.read_bytes(), "image/x-portable-pixmap", stats)
        )
    return _decide(scene_id, folder, samples, judge, sleep)


def frame_stats(rgb: bytes, width: int, height: int) -> dict[str, float]:
    count = width * height
    expected = count * 3
    if width < 1 or height < 1 or len(rgb) != expected:
        raise ValueError(f"expected {expected} rgb bytes, got {len(rgb)}")
    sum_r = 0
    sum_g = 0
    sum_b = 0
    sum_y = 0.0
    sum_y2 = 0.0
    crimson = 0
    view = memoryview(rgb)
    for index in range(0, expected, 3):
        red = view[index]
        green = view[index + 1]
        blue = view[index + 2]
        sum_r += red
        sum_g += green
        sum_b += blue
        luma = (red + green + blue) / 3.0
        sum_y += luma
        sum_y2 += luma * luma
        if red > 160 and green < 100 and blue < 100 and red > green * 1.8 and red > blue * 1.8:
            crimson += 1
    mean_y = sum_y / count
    variance = sum_y2 / count - mean_y * mean_y
    return {
        "mean_r": sum_r / count,
        "mean_g": sum_g / count,
        "mean_b": sum_b / count,
        "luma": mean_y,
        "std": (variance if variance > 0 else 0.0) ** 0.5,
        "crimson_fraction": crimson / count,
    }


@dataclass(frozen=True)
class _Sample:
    timestamp_sec: float
    uri: str
    image: bytes
    media_type: str
    stats: dict[str, float]


def _decide(
    scene_id: str,
    folder: Path,
    samples: list[_Sample],
    judge: Judge,
    sleep: Sleeper | None,
) -> ClipVisionVerdict:
    times = tuple(sample.timestamp_sec for sample in samples)
    uris = tuple(sample.uri for sample in samples)
    codes = _heuristic_codes([sample.stats for sample in samples])
    if codes:
        verdict = ClipVisionVerdict(
            False,
            tuple(codes),
            0.93,
            " ".join(_HINTS[code] for code in codes),
            "qa_failed",
            "qa_failed",
            uris,
            times,
        )
        _store(folder, scene_id, verdict, samples)
        return verdict
    request = VisionRequest(
        scene_id=scene_id,
        rubric=RUBRIC,
        frames=tuple(
            VisionFrame(sample.timestamp_sec, sample.uri, sample.image, sample.media_type) for sample in samples
        ),
    )
    payload = _ask(judge, request, time.sleep if sleep is None else sleep)
    if payload is None:
        verdict = ClipVisionVerdict(
            False,
            ("PENDING_MANUAL_SPOT_CHECK",),
            0.0,
            "Judge unreachable after one retry. Hold for manual spot check.",
            "PENDING_MANUAL_SPOT_CHECK",
            "PENDING_MANUAL_SPOT_CHECK",
            uris,
            times,
        )
        _store(folder, scene_id, verdict, samples)
        return verdict
    passed, model_codes, confidence, hint = _from_judge(payload)
    state = "qa_passed" if passed else "qa_failed"
    verdict = ClipVisionVerdict(passed, model_codes, confidence, hint, state, state, uris, times)
    _store(folder, scene_id, verdict, samples)
    return verdict


def _ask(judge: Judge, request: VisionRequest, sleep: Sleeper) -> dict | None:
    for attempt in (0, 1):
        try:
            payload = judge(request)
        except AssertionError:
            raise
        except Exception:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("passed"), bool):
            return payload
        if attempt == 0:
            sleep(RETRY_BACKOFF_SEC)
    return None


def _from_judge(payload: dict) -> tuple[bool, tuple[str, ...], float, str]:
    codes = tuple(str(code) for code in payload.get("failure_codes") or ())
    passed = bool(payload["passed"]) and not codes
    if not passed and not codes:
        codes = ("VISION_REJECTED",)
    try:
        confidence = float(payload.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = min(1.0, max(0.0, confidence))
    return passed, codes, confidence, str(payload.get("retry_hint") or "")


def _heuristic_codes(stats: list[dict[str, float]]) -> list[str]:
    codes: list[str] = []
    if any(item["std"] < BLANK_STD_MAX and item["luma"] < BLANK_MEAN_MAX for item in stats):
        codes.append("BLANK_FRAME")
    if any(item["crimson_fraction"] > CRIMSON_FRACTION for item in stats):
        codes.append("CRIMSON_BURST")
    lumas = [item["luma"] for item in stats]
    if lumas and max(lumas) - min(lumas) > FLASH_LUMA_DELTA:
        codes.append("FLASH_CUT")
    return codes


def _store(folder: Path, scene_id: str, verdict: ClipVisionVerdict, samples: list[_Sample]) -> None:
    payload = {
        "scene_id": scene_id,
        "passed": verdict.passed,
        "failure_codes": list(verdict.failure_codes),
        "confidence": verdict.confidence,
        "retry_hint": verdict.retry_hint,
        "state": verdict.state,
        "qa_verdict": verdict.qa_verdict,
        "timestamps_sec": list(verdict.timestamps_sec),
        "thumbnails": list(verdict.frames),
        "frame_mean_rgb": [
            [round(sample.stats["mean_r"], 2), round(sample.stats["mean_g"], 2), round(sample.stats["mean_b"], 2)]
            for sample in samples
        ],
    }
    target = folder / "verdict.json"
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf8")
    temporary.replace(target)


def _scene_dir(out_dir: str, scene_id: str) -> Path:
    folder = Path(out_dir) / scene_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _duration(video: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    if result.returncode != 0:
        raise ClipReadError(result.stderr.strip() or "ffprobe failed")
    try:
        duration = float(result.stdout.strip())
    except ValueError as exc:
        raise ClipReadError("ffprobe returned no duration") from exc
    if duration <= 0:
        raise ClipReadError("clip duration is empty")
    return duration


def _extract(video: Path, folder: Path, raw_root: Path, times: tuple[float, float, float]) -> None:
    labels = ("a", "b", "c")
    steps = ["[0:v]split=3[a][b][c]"]
    command = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-filter_complex"]
    maps: list[str] = []
    for index, (label, stamp) in enumerate(zip(labels, times, strict=True)):
        steps.append(
            f"[{label}]trim=start={stamp:.3f}:duration=0.034,setpts=PTS-STARTPTS,split=2[j{index}][r{index}]"
        )
        steps.append(f"[j{index}]scale={JPEG_WIDTH}:{JPEG_HEIGHT}:flags=bilinear[jpg{index}]")
        steps.append(f"[r{index}]scale={ANALYSIS_WIDTH}:{ANALYSIS_HEIGHT}:flags=bilinear[raw{index}]")
        maps.extend(
            [
                "-map",
                f"[jpg{index}]",
                "-frames:v",
                "1",
                str(folder / f"frame_{index}.jpg"),
                "-map",
                f"[raw{index}]",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                str(raw_root / f"frame_{index}.rgb"),
            ]
        )
    command.append(";".join(steps))
    command.extend(maps)
    result = subprocess.run(command, check=False, capture_output=True, timeout=5)
    if result.returncode != 0:
        raise ClipReadError(result.stderr.decode("utf8", "replace")[-500:] or "ffmpeg failed to sample frames")


def _refuse_video_container(image: bytes) -> None:
    if b"ftyp" in image[:64]:
        raise ClipReadError("refusing to send a video container to the vision judge")


def _jpeg_size(data: bytes) -> tuple[int, int]:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ClipReadError("sampled frame is not a jpeg")
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return width, height
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if index + 4 > len(data):
            break
        length = int.from_bytes(data[index + 2 : index + 4], "big")
        if length < 2:
            break
        index += 2 + length
    raise ClipReadError("jpeg size is missing")


def _ppm(rgb: bytes, width: int, height: int) -> bytes:
    return f"P6\n{width} {height}\n255\n".encode("ascii") + rgb
