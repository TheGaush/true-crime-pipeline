"""Validate a dropped hero clip and conform it without touching the source.

Accepted containers are ``.mp4``, ``.webm``, and ``.mov``. Empty files,
browser partials, and truncated containers are rejected. A valid clip is
copied into an isolated workspace and rewritten to 1920x1080 CFR 30fps
with silent 48 kHz stereo PCM. The same SHA-256 on a different scene
raises DuplicateClipDropError. When ffmpeg is absent, hashing and
rejection still run, and conform raises ``conform skipped: ffmpeg missing``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

INCOMPLETE_DOWNLOAD = "Download incomplete — wait for browser to finish saving .mp4"
CONFORM_SKIPPED = "conform skipped: ffmpeg missing"
_ACCEPTED = {".mp4", ".mov", ".webm"}
_PARTIAL = {".crdownload", ".tmp"}
_EBML = b"\x1a\x45\xdf\xa3"
_SEGMENT_ID = 0x18538067


class DropRejectedError(RuntimeError):
    pass


class DuplicateClipDropError(RuntimeError):
    pass


class _CutShort(Exception):
    pass


@dataclass(frozen=True)
class DropReceipt:
    scene_id: str
    path: str
    sha256: str
    width: int
    height: int
    fps: str
    duration_sec: float


@dataclass(frozen=True)
class _VideoFacts:
    width: int
    height: int
    r_frame_rate: str
    avg_frame_rate: str
    frames: int
    duration_sec: float


class FlowDropIngestor:
    """Ingest one hero clip into ``workspace/<scene_id>.mp4``."""

    def __init__(self, workspace: str | Path, ledger_path: str | Path | None = None) -> None:
        self.workspace = Path(workspace)
        self.ledger_path = Path(ledger_path) if ledger_path is not None else self.workspace / "drop_ledger.json"

    def ingest(self, path: str | Path, scene_id: str, expected_sec: float) -> DropReceipt:
        scene = _scene_name(scene_id)
        expected = _expected_seconds(expected_sec)
        source = Path(path)
        final = self.workspace / f"{scene}.mp4"
        if _same_file(source, final):
            raise DropRejectedError("refusing to overwrite the source file")
        data = _read_source(source)
        digest = hashlib.sha256(data).hexdigest()
        known = _load_ledger(self.ledger_path)
        owner = known.get(digest)
        if owner is not None and owner != scene:
            raise DuplicateClipDropError(f"{digest} is already on {owner}")
        if not _ffmpeg_ready():
            raise DropRejectedError(CONFORM_SKIPPED)
        facts = _video_facts(_media_probe(source))
        if facts.frames < 1:
            raise DropRejectedError("corrupt media")
        if facts.width < 1280 or facts.duration_sec < 0.85 * expected:
            raise DropRejectedError(f"{scene} failed the duration or resolution gate")
        self.workspace.mkdir(parents=True, exist_ok=True)
        work = self.workspace / f".{scene}.work"
        if work.exists():
            shutil.rmtree(work)
        work.mkdir()
        try:
            copied = work / f"source{source.suffix.lower()}"
            copied.write_bytes(data)
            staged = work / f"{scene}.mp4"
            _conform(copied, staged)
            if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
                raise DropRejectedError("source file was modified")
            produced = _media_probe(staged)
            checked = _video_facts(produced)
            _require_cfr(checked)
            _require_pcm(produced)
            os.replace(staged, final)
            duration = checked.duration_sec
        finally:
            shutil.rmtree(work, ignore_errors=True)
        known[digest] = scene
        _save_ledger(self.ledger_path, known)
        return DropReceipt(scene, final.as_posix(), digest, 1920, 1080, "30/1", duration)


def ingest(path: str, scene_id: str, out_dir: str, expected_sec: float, ledger_path: str | None = None) -> DropReceipt:
    return FlowDropIngestor(out_dir, ledger_path).ingest(path, scene_id, expected_sec)


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scene_name(scene_id: str) -> str:
    if not isinstance(scene_id, str) or scene_id.strip() == "":
        raise DropRejectedError("scene id is not a single file name")
    if any(char in scene_id for char in ("/", "\\", "\x00")) or scene_id in {".", ".."}:
        raise DropRejectedError("scene id is not a single file name")
    if scene_id != Path(scene_id).name:
        raise DropRejectedError("scene id is not a single file name")
    return scene_id


def _expected_seconds(value: float) -> float:
    try:
        expected = float(value)
    except (TypeError, ValueError) as error:
        raise DropRejectedError("expected duration is not a number") from error
    if expected < 0:
        raise DropRejectedError("expected duration is not a number")
    return expected


def _same_file(source: Path, final: Path) -> bool:
    try:
        return source.resolve() == final.resolve()
    except OSError:
        return False


def _read_source(source: Path) -> bytes:
    if not source.is_file():
        raise DropRejectedError(INCOMPLETE_DOWNLOAD)
    suffix = source.suffix.lower()
    if suffix in _PARTIAL:
        raise DropRejectedError(INCOMPLETE_DOWNLOAD)
    try:
        data = source.read_bytes()
    except OSError as error:
        raise DropRejectedError(INCOMPLETE_DOWNLOAD) from error
    if len(data) == 0:
        raise DropRejectedError(INCOMPLETE_DOWNLOAD)
    if suffix not in _ACCEPTED:
        raise DropRejectedError("unrecognized container")
    kind = _webm_kind(data) if suffix == ".webm" else _isobmff_kind(data)
    if kind == "truncated":
        raise DropRejectedError(INCOMPLETE_DOWNLOAD)
    if kind != "ok":
        raise DropRejectedError("unrecognized container")
    return data


def _isobmff_kind(data: bytes) -> str:
    if len(data) < 8 or data[4:8] != b"ftyp":
        return "foreign"
    index = 0
    size_total = len(data)
    has_moov = False
    while index < size_total:
        start = index
        if size_total - index < 8:
            return "truncated"
        box_size = int.from_bytes(data[index:index + 4], "big")
        box_type = data[index + 4:index + 8]
        header = 8
        if box_size == 1:
            if size_total - index < 16:
                return "truncated"
            box_size = int.from_bytes(data[index + 8:index + 16], "big")
            header = 16
        elif box_size == 0:
            box_size = size_total - index
        if box_size < header or index + box_size > size_total:
            return "truncated"
        if box_type == b"moov":
            has_moov = True
        index += box_size
        if index <= start:
            return "truncated"
    if not has_moov:
        return "truncated"
    return "ok"


def _webm_kind(data: bytes) -> str:
    if not data.startswith(_EBML):
        return "foreign"
    try:
        index = 0
        saw_segment = False
        while index < len(data):
            start = index
            element_id, index = _vint(data, index, keep_marker=True)
            size, index = _vint(data, index, keep_marker=False)
            if element_id == _SEGMENT_ID:
                saw_segment = True
            if size is None:
                return "ok" if saw_segment else "truncated"
            if index + size > len(data):
                return "truncated"
            index += size
            if index <= start:
                return "truncated"
        return "ok" if saw_segment else "truncated"
    except _CutShort:
        return "truncated"


def _vint(data: bytes, index: int, *, keep_marker: bool) -> tuple[int | None, int]:
    if index >= len(data):
        raise _CutShort
    first = data[index]
    if first == 0:
        raise _CutShort
    width = 1
    mask = 0x80
    while width <= 8 and first & mask == 0:
        width += 1
        mask >>= 1
    if width > 8 or index + width > len(data):
        raise _CutShort
    raw = int.from_bytes(data[index:index + width], "big")
    index += width
    if keep_marker:
        return raw, index
    bits = (8 * width) - width
    value_mask = (1 << bits) - 1
    value = raw & value_mask
    if value == value_mask:
        return None, index
    return value, index


def _ffmpeg_ready() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _load_ledger(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise DropRejectedError("drop ledger is unreadable") from error
    if not isinstance(payload, dict):
        raise DropRejectedError("drop ledger is unreadable")
    known: dict[str, str] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise DropRejectedError("drop ledger is unreadable")
        known[key] = value
    return known


def _save_ledger(path: Path, known: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(known, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _conform(source: Path, target: Path) -> None:
    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(source),
        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "fps=30,scale=1920:1080:flags=lanczos:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1",
        "-fps_mode", "cfr", "-r", "30",
        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2",
        "-shortest", "-movflags", "+faststart",
        "-f", "mp4", str(target),
    ]
    _run(command, kind="conform")


def _media_probe(path: Path) -> dict:
    command = [
        "ffprobe", "-v", "error", "-count_frames",
        "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,nb_read_frames,nb_frames,duration,sample_rate,channels,channel_layout",
        "-show_entries", "format=duration",
        "-of", "json", str(path),
    ]
    completed = _run(command, kind="probe")
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as error:
        raise DropRejectedError("corrupt media") from error
    if not isinstance(payload, dict) or not payload.get("streams"):
        raise DropRejectedError("corrupt media")
    return payload


def _run(command: list[str], *, kind: str) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=120,
        )
    except FileNotFoundError as error:
        raise DropRejectedError(CONFORM_SKIPPED) from error
    except subprocess.TimeoutExpired as error:
        message = "corrupt media" if kind == "probe" else "conform failed: timed out"
        raise DropRejectedError(message) from error
    if completed.returncode != 0:
        if kind == "probe":
            raise DropRejectedError("corrupt media")
        tail = (completed.stderr or "").strip().splitlines()
        detail = tail[-1] if tail else "ffmpeg failed"
        raise DropRejectedError(f"conform failed: {detail}")
    return completed


def _video_facts(payload: dict) -> _VideoFacts:
    video = next((stream for stream in payload["streams"] if stream.get("codec_type") == "video"), None)
    if video is None:
        raise DropRejectedError("corrupt media")
    return _VideoFacts(
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        r_frame_rate=str(video.get("r_frame_rate") or ""),
        avg_frame_rate=str(video.get("avg_frame_rate") or ""),
        frames=_frame_count(video),
        duration_sec=_duration(payload, video),
    )


def _frame_count(stream: dict) -> int:
    for key in ("nb_read_frames", "nb_frames"):
        raw = stream.get(key)
        if raw in (None, "", "N/A"):
            continue
        try:
            return int(raw)
        except (TypeError, ValueError):
            continue
    return 0


def _duration(payload: dict, stream: dict) -> float:
    raw = (payload.get("format") or {}).get("duration")
    if raw in (None, "", "N/A"):
        raw = stream.get("duration")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def _require_cfr(facts: _VideoFacts) -> None:
    if facts.width != 1920 or facts.height != 1080:
        raise DropRejectedError("conformed clip is not 1920x1080 CFR 30")
    if not _exact_hz(facts.r_frame_rate, 30) or not _exact_hz(facts.avg_frame_rate, 30):
        raise DropRejectedError("conformed clip is not 1920x1080 CFR 30")
    if facts.r_frame_rate != "30/1":
        raise DropRejectedError("conformed clip is not 1920x1080 CFR 30")


def _exact_hz(rate: str, hz: int) -> bool:
    if "/" not in rate:
        return False
    numerator, denominator = rate.split("/", 1)
    try:
        num = int(numerator)
        den = int(denominator)
    except ValueError:
        return False
    return den > 0 and num == hz * den


def _require_pcm(payload: dict) -> None:
    audio = [stream for stream in payload["streams"] if stream.get("codec_type") == "audio"]
    if len(audio) != 1:
        raise DropRejectedError("conformed clip is missing 48 kHz stereo PCM")
    stream = audio[0]
    channels = stream.get("channels")
    if channels is None and stream.get("channel_layout") == "stereo":
        channels = 2
    if stream.get("codec_name") != "pcm_s16le" or int(stream.get("sample_rate") or 0) != 48000 or int(channels or 0) != 2:
        raise DropRejectedError("conformed clip is missing 48 kHz stereo PCM")
