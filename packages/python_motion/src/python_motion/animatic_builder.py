"""480p pre-flight animatic wireframe cards.

One PNG is drawn per scene. A single FFmpeg concat demuxer holds each card
for that scene's frame count. Nothing here calls Flow or spends credits.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH = 854
HEIGHT = 480
FPS = 30
SAMPLE_RATE = 48_000
PARCHMENT = (0xE9, 0xE2, 0xD2)
INK = (0x1B, 0x1B, 0x1D)
SLATE = (0x3A, 0x4F, 0x66)
CRIMSON = (0xC9, 0x2A, 0x2A)
BADGE_COLORS = {
    "CODE": (0x3A, 0x4F, 0x66),
    "2K": (0xC4, 0xA5, 0x74),
    "FLOW_HERO": (0x5A, 0x7A, 0x8C),
    "FOIA": (0x7A, 0x5C, 0x40),
    "AUDIO": (0x5C, 0x5C, 0x6E),
}
ENGINE_BADGE = {
    "CODE": "CODE",
    "CODE_STICKMAN": "CODE",
    "2K": "2K",
    "STILL_2K_PANZOOM": "2K",
    "FLOW_HERO": "FLOW_HERO",
    "FLOW_HERO_VIDEO": "FLOW_HERO",
    "FOIA": "FOIA",
    "FOIA_REAL_FOOTAGE": "FOIA",
    "AUDIO_EVIDENCE_CARD": "AUDIO",
}
CODE_ENGINES = {"CODE", "CODE_STICKMAN"}
HERO_ENGINES = {"FLOW_HERO", "FLOW_HERO_VIDEO"}
BADGE_BOX = (620, 28, 830, 76)
STUB_MARK = (40, 300, 72, 332)
TIMING_BAR = (40, 116, 814, 148)
_FONTS: dict[int, ImageFont.ImageFont | ImageFont.FreeTypeFont] = {}


class AnimaticError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class AnimaticResult:
    mp4_path: str
    telemetry_path: str
    total_duration_sec: float
    hero_clip_count: int
    max_code_streak_sec: float
    nb_frames: int
    mux_skipped: bool = False


def render_card(
    scene: dict,
    foia_missing: bool,
    start_sec: float = 0.0,
    total_sec: float | None = None,
) -> Image.Image:
    """Draw one 854x480 slate. ``foia_missing`` stamps ``[FOIA STUB]`` on FOIA cards."""
    image = Image.new("RGB", (WIDTH, HEIGHT), PARCHMENT)
    draw = ImageDraw.Draw(image)
    badge = badge_for(scene)
    scene_id = str(scene.get("scene_id", "scene"))
    words = word_count(scene)
    duration_sec = _duration_ms(scene) / 1000 if _has_duration(scene) else 0.0
    draw.rectangle([16, 16, WIDTH - 16, HEIGHT - 16], outline=INK, width=2)
    draw.text((40, 32), scene_id, fill=INK, font=_font(28))
    chip = BADGE_COLORS.get(badge, SLATE)
    draw.rectangle(list(BADGE_BOX), fill=chip)
    draw.text((BADGE_BOX[0] + 12, BADGE_BOX[1] + 10), badge, fill=PARCHMENT, font=_font(22))
    draw.text((40, 84), f"WORDS {words}", fill=INK, font=_font(18))
    _timing_bar(draw, start_sec, duration_sec, total_sec if total_sec is not None else max(duration_sec, 0.001))
    if badge == "FLOW_HERO":
        _flow_thumbs(draw)
    elif badge == "2K":
        _grid(draw, scene)
    else:
        _stick(draw)
    stub = foia_missing and badge == "FOIA"
    _waveform(draw, scene_id, flat=stub)
    if stub:
        draw.rectangle(list(STUB_MARK), fill=INK)
        draw.text((80, 304), "[FOIA STUB]", fill=INK, font=_font(22))
    return image


def frame_counts(durations_ms: list[int], fps: int = FPS) -> list[int]:
    """Frame counts from cumulative milliseconds so the total stays within one frame."""
    if not durations_ms:
        return []
    elapsed = 0
    bounds = [0]
    for ms in durations_ms:
        if ms <= 0:
            raise AnimaticError("DURATION", "duration must be positive")
        elapsed += ms
        bounds.append(int(round(elapsed * fps / 1000)))
    return [right - left for left, right in zip(bounds, bounds[1:])]


def write_silence_wav(path: Path, duration_sec: float, sample_rate: int = SAMPLE_RATE) -> Path:
    """Write mono 16-bit PCM silence whose length is ``duration_sec``."""
    if duration_sec <= 0:
        raise AnimaticError("DURATION", "silence duration must be positive")
    frames = int(round(duration_sec * sample_rate))
    path.parent.mkdir(parents=True, exist_ok=True)
    chunk = b"\x00\x00" * sample_rate
    full, remainder = divmod(frames, sample_rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        for _ in range(full):
            handle.writeframes(chunk)
        if remainder:
            handle.writeframes(b"\x00\x00" * remainder)
    return path


def build_animatic(
    manifest: dict,
    out_dir: str,
    voice_wav: str | None = None,
    foia_wav: str | None = None,
) -> AnimaticResult:
    scenes = manifest.get("scenes") or manifest.get("scene_plans")
    if not isinstance(scenes, list) or not scenes:
        raise AnimaticError("MANIFEST", "manifest needs scenes")
    episode = _episode_id(manifest)
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    durations_ms = [_duration_ms(scene) if isinstance(scene, dict) else 0 for scene in scenes]
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise AnimaticError("MANIFEST", f"scene {index} must be an object")
    counts = frame_counts(durations_ms)
    engines = [_engine_name(scene) for scene in scenes]
    badges = [badge_for(scene) for scene in scenes]
    total_ms = sum(durations_ms)
    total_sec = total_ms / 1000
    starts = _starts(durations_ms)
    cards: list[Path] = []
    stub_ids: list[str] = []
    for index, scene in enumerate(scenes):
        missing = _foia_missing(scene, foia_wav)
        if missing and badges[index] == "FOIA":
            stub_ids.append(str(scene.get("scene_id", index)))
        image = render_card(scene, missing, starts[index], total_sec)
        path = root / f"card_{index:03d}.png"
        image.save(path, format="PNG", compress_level=1)
        cards.append(path)
    script = root / "concat.txt"
    _write_concat(script, cards, counts)
    telemetry = {
        "episode_id": episode,
        "total_duration_sec": total_sec,
        "hero_clip_count": sum(1 for engine in engines if engine in HERO_ENGINES),
        "max_code_streak_sec": _code_streak(engines, durations_ms),
        "nb_frames": sum(counts),
        "remote_calls": 0,
        "foia_silence_sec": _silence_sec(durations_ms, stub_ids, scenes),
        "foia_stub_scene_ids": stub_ids,
        "mux_skipped": False,
        "mux_skip_reason": None,
    }
    mp4 = root / f"{episode}_preflight_480p.mp4"
    telemetry_path = root / f"{episode}_pacing.json"
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        telemetry["mux_skipped"] = True
        telemetry["mux_skip_reason"] = "ffmpeg not found; mux skipped"
        _write_telemetry(telemetry_path, telemetry)
        return AnimaticResult(
            str(mp4),
            str(telemetry_path),
            total_sec,
            telemetry["hero_clip_count"],
            telemetry["max_code_streak_sec"],
            telemetry["nb_frames"],
            True,
        )
    _encode(ffmpeg, script, mp4, cards, counts, voice_wav, foia_wav)
    _write_telemetry(telemetry_path, telemetry)
    return AnimaticResult(
        str(mp4),
        str(telemetry_path),
        total_sec,
        telemetry["hero_clip_count"],
        telemetry["max_code_streak_sec"],
        telemetry["nb_frames"],
        False,
    )


def badge_for(scene: dict) -> str:
    return ENGINE_BADGE.get(_engine_name(scene), "CODE")


def word_count(scene: dict) -> int:
    if "word_count" in scene and scene["word_count"] is not None:
        return int(scene["word_count"])
    text = scene.get("approved_narration_text") or scene.get("narration_text") or ""
    return len(str(text).split())


def _encode(
    ffmpeg: str,
    script: Path,
    mp4: Path,
    cards: list[Path],
    counts: list[int],
    voice_wav: str | None,
    foia_wav: str | None,
) -> None:
    """Mux cards through the concat demuxer.

    A short episode is one FFmpeg process. A long one is split into two
    contiguous concat jobs and joined with a stream copy, still not one
    process per scene. Missing voice or FOIA media becomes 48 kHz silence.
    """
    duration = f"{sum(counts) / FPS:.6f}"
    if sum(counts) < 9_000 or len(cards) < 2:
        _run(_direct_command(ffmpeg, script, mp4, duration, voice_wav, foia_wav))
        return
    midpoint = _split_index(counts)
    groups = ((cards[:midpoint], counts[:midpoint]), (cards[midpoint:], counts[midpoint:]))
    parts: list[tuple[Path, Path, str]] = []
    for index, (group_cards, group_counts) in enumerate(groups):
        if not group_cards:
            continue
        part_script = script.with_name(f"{script.stem}_part{index}.txt")
        part_mp4 = mp4.with_name(f"{mp4.stem}_part{index}.mp4")
        _write_concat(part_script, group_cards, group_counts)
        parts.append((part_script, part_mp4, f"{sum(group_counts) / FPS:.6f}"))
    if len(parts) < 2:
        _run(_direct_command(ffmpeg, script, mp4, duration, voice_wav, foia_wav))
        return
    with ThreadPoolExecutor(max_workers=len(parts)) as pool:
        list(pool.map(lambda item: _run(_video_command(ffmpeg, item[0], item[1], item[2])), parts))
    join = script.with_name(f"{script.stem}_join.txt")
    lines = ["ffconcat version 1.0"]
    for _part_script, part_mp4, _part_duration in parts:
        lines.append(f"file '{part_mp4.resolve().as_posix()}'")
    join.write_text("\n".join(lines) + "\n", encoding="utf8")
    _run(_copy_command(ffmpeg, join, mp4, duration, voice_wav, foia_wav))
    for _part_script, part_mp4, _part_duration in parts:
        part_mp4.unlink(missing_ok=True)


def _direct_command(ffmpeg: str, script: Path, mp4: Path, duration: str, voice_wav: str | None, foia_wav: str | None) -> list[str]:
    command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(script)]
    command.extend(_audio_input(voice_wav, duration))
    command.extend(_audio_input(foia_wav, duration))
    command.extend(_video_codec())
    command.extend(["-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", *_audio_codec(), "-t", duration, str(mp4)])
    return command


def _video_command(ffmpeg: str, script: Path, mp4: Path, duration: str) -> list[str]:
    return [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(script),
        *_video_codec(),
        "-an",
        "-t",
        duration,
        str(mp4),
    ]


def _copy_command(ffmpeg: str, script: Path, mp4: Path, duration: str, voice_wav: str | None, foia_wav: str | None) -> list[str]:
    command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(script)]
    command.extend(_audio_input(voice_wav, duration))
    command.extend(_audio_input(foia_wav, duration))
    command.extend(["-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0", "-c:v", "copy", *_audio_codec(), "-t", duration, str(mp4)])
    return command


def _video_codec() -> list[str]:
    return [
        "-vf",
        f"fps={FPS},format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-tune",
        "stillimage",
        "-qp",
        "32",
    ]


def _audio_codec() -> list[str]:
    return ["-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "1"]


def _run(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise AnimaticError("FFMPEG", result.stderr[-500:])


def _split_index(counts: list[int]) -> int:
    total = sum(counts)
    running = 0
    for index, count in enumerate(counts[:-1]):
        running += count
        if running >= total / 2:
            return index + 1
    return max(1, len(counts) // 2)


def _audio_input(source: str | None, duration: str) -> list[str]:
    if source and Path(source).is_file():
        return ["-i", str(source)]
    return ["-f", "lavfi", "-t", duration, "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono"]


def _write_concat(path: Path, cards: list[Path], counts: list[int]) -> None:
    lines = ["ffconcat version 1.0"]
    for card, frames in zip(cards, counts, strict=True):
        lines.append(f"file '{card.resolve().as_posix()}'")
        lines.append(f"duration {frames / FPS:.6f}")
    lines.append(f"file '{cards[-1].resolve().as_posix()}'")
    path.write_text("\n".join(lines) + "\n", encoding="utf8")


def _write_telemetry(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf8")


def _timing_bar(draw: ImageDraw.ImageDraw, start_sec: float, duration_sec: float, total_sec: float) -> None:
    x0, y0, x1, y1 = TIMING_BAR
    draw.rectangle([x0, y0, x1, y1], outline=INK, width=2)
    if total_sec <= 0:
        return
    left = x0 + int(round((x1 - x0) * (start_sec / total_sec)))
    right = x0 + int(round((x1 - x0) * ((start_sec + duration_sec) / total_sec)))
    right = min(x1 - 1, max(left + 4, right))
    left = min(left, right - 4)
    draw.rectangle([left, y0 + 3, right, y1 - 3], fill=SLATE)


def _flow_thumbs(draw: ImageDraw.ImageDraw) -> None:
    draw.rectangle([40, 176, 400, 384], outline=INK, width=3)
    draw.rectangle([430, 176, 814, 384], outline=INK, width=3)
    draw.line([(40, 176), (400, 384)], fill=SLATE, width=2)
    draw.line([(400, 176), (40, 384)], fill=SLATE, width=2)
    draw.line([(430, 176), (814, 384)], fill=SLATE, width=2)
    draw.line([(814, 176), (430, 384)], fill=SLATE, width=2)
    font = _font(18)
    draw.text((52, 184), "START", fill=INK, font=font)
    draw.text((442, 184), "END", fill=INK, font=font)


def _grid(draw: ImageDraw.ImageDraw, scene: dict) -> None:
    origin_x, origin_y, cell = 48, 176, 18
    target = _target_cell(scene)
    for row in range(10):
        for col in range(10):
            x = origin_x + col * cell
            y = origin_y + row * cell
            if (col, row) == target:
                draw.rectangle([x + 1, y + 1, x + cell - 1, y + cell - 1], fill=CRIMSON)
            else:
                draw.rectangle([x, y, x + cell, y + cell], outline=SLATE)


def _stick(draw: ImageDraw.ImageDraw) -> None:
    draw.ellipse([96, 190, 136, 230], outline=INK, width=3)
    draw.line([(116, 230), (116, 320)], fill=INK, width=3)
    draw.line([(116, 250), (70, 290)], fill=INK, width=3)
    draw.line([(116, 250), (162, 290)], fill=INK, width=3)
    draw.line([(116, 320), (78, 370)], fill=INK, width=3)
    draw.line([(116, 320), (154, 370)], fill=INK, width=3)


def _waveform(draw: ImageDraw.ImageDraw, scene_id: str, flat: bool) -> None:
    x0, y_mid, x1 = 40, 430, WIDTH - 40
    if flat:
        draw.line([(x0, y_mid), (x1, y_mid)], fill=SLATE, width=3)
        return
    bars = 72
    width = (x1 - x0) // bars
    state = 2166136261
    for char in scene_id:
        state = ((state ^ ord(char)) * 16777619) & 0xFFFFFFFF
    for index in range(bars):
        state = (state * 1664525 + 1013904223) & 0xFFFFFFFF
        height = 4 + state % 26
        x = x0 + index * width
        draw.rectangle([x, y_mid - height, x + width - 2, y_mid + height], fill=SLATE)


def _target_cell(scene: dict) -> tuple[int, int]:
    raw = str(scene.get("grid_cell") or "")
    if len(raw) >= 2 and raw[0] in "ABCDEFGHIJ":
        try:
            row = int(raw[1:]) - 1
        except ValueError:
            row = -1
        col = ord(raw[0]) - ord("A")
        if 0 <= col <= 9 and 0 <= row <= 9:
            return col, row
    total = sum(ord(char) for char in str(scene.get("scene_id", "s")))
    return total % 10, (total // 10) % 10


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    cached = _FONTS.get(size)
    if cached is not None:
        return cached
    path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont
    if path.is_file():
        font = ImageFont.truetype(str(path), size)
    else:
        font = ImageFont.load_default()
    _FONTS[size] = font
    return font


def _episode_id(manifest: dict) -> str:
    episode = manifest.get("episode_id")
    if not episode and isinstance(manifest.get("episode"), dict):
        episode = manifest["episode"].get("episode_id")
    episode = str(episode or "episode")
    if "/" in episode or "\\" in episode or ".." in episode:
        raise AnimaticError("MANIFEST", "episode_id must be a plain id")
    return episode


def _engine_name(scene: dict) -> str:
    return str(scene.get("visual_engine") or scene.get("engine") or "CODE_STICKMAN")


def _has_duration(scene: dict) -> bool:
    return any(key in scene for key in ("duration_ms", "duration_sec", "timing_end_ms", "end_ms"))


def _duration_ms(scene: dict) -> int:
    if "duration_ms" in scene:
        ms = int(scene["duration_ms"])
    elif "duration_sec" in scene:
        ms = int(round(float(scene["duration_sec"]) * 1000))
    elif "timing_end_ms" in scene and "timing_start_ms" in scene:
        ms = int(scene["timing_end_ms"]) - int(scene["timing_start_ms"])
    elif "end_ms" in scene and "start_ms" in scene:
        ms = int(scene["end_ms"]) - int(scene["start_ms"])
    else:
        raise AnimaticError("DURATION", "scene needs duration_ms or duration_sec")
    if ms <= 0:
        raise AnimaticError("DURATION", "duration must be positive")
    return ms


def _starts(durations_ms: list[int]) -> list[float]:
    elapsed = 0
    starts: list[float] = []
    for ms in durations_ms:
        starts.append(elapsed / 1000)
        elapsed += ms
    return starts


def _foia_missing(scene: dict, foia_wav: str | None) -> bool:
    for key in ("foia_audio_path", "foia_path"):
        value = scene.get(key)
        if value:
            return not Path(str(value)).is_file()
    if foia_wav:
        return not Path(foia_wav).is_file()
    return badge_for(scene) == "FOIA"


def _code_streak(engines: list[str], durations_ms: list[int]) -> float:
    best = 0
    current = 0
    for engine, ms in zip(engines, durations_ms, strict=True):
        if engine in CODE_ENGINES:
            current += ms
            best = max(best, current)
        else:
            current = 0
    return best / 1000


def _silence_sec(durations_ms: list[int], stub_ids: list[str], scenes: list[dict]) -> float:
    wanted = set(stub_ids)
    total = 0
    for index, (scene, ms) in enumerate(zip(scenes, durations_ms, strict=True)):
        if str(scene.get("scene_id", index)) in wanted:
            total += ms
    return total / 1000
