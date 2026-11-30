"""Offline checks for hero-clip drop ingest."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "flow_adapter" / "drop_ingestor.py"
_SPEC = importlib.util.spec_from_file_location("tc156_drop", _PATH)
assert _SPEC and _SPEC.loader
drop = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = drop
_SPEC.loader.exec_module(drop)

INCOMPLETE = "Download incomplete — wait for browser to finish saving .mp4"
CONFORM_SKIPPED = "conform skipped: ffmpeg missing"
_needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason=CONFORM_SKIPPED,
)


def test_rejects_empty_truncated_and_partial_downloads(tmp_path: Path):
    source = tmp_path / "drops"
    source.mkdir()
    cases = {
        "empty.mp4": b"",
        "empty.webm": b"",
        "empty.mov": b"",
        "partial.mp4": _truncated_mp4(),
        "partial.mov": _truncated_mp4(),
        "partial.webm": b"\x1a\x45\xdf\xa3\x9f",
        "clip.mp4.crdownload": _minimal_mp4(),
        "clip.tmp": _minimal_mp4(),
    }
    for name, payload in cases.items():
        path = source / name
        path.write_bytes(payload)
        with pytest.raises(drop.DropRejectedError, match="Download incomplete") as caught:
            drop.ingest(str(path), "scene", str(tmp_path / "out"), 1.0)
        assert str(caught.value) == INCOMPLETE
        assert path.read_bytes() == payload
    foreign = source / "notes.txt"
    foreign.write_bytes(b"not a clip")
    with pytest.raises(drop.DropRejectedError, match="unrecognized container"):
        drop.ingest(str(foreign), "scene", str(tmp_path / "out"), 1.0)
    disguised = source / "disguised.mp4"
    disguised.write_bytes(_minimal_webm())
    with pytest.raises(drop.DropRejectedError, match="unrecognized container"):
        drop.ingest(str(disguised), "scene", str(tmp_path / "out"), 1.0)
    same = tmp_path / "flow_ingested" / "hero.mp4"
    same.parent.mkdir()
    same.write_bytes(_minimal_mp4())
    with pytest.raises(drop.DropRejectedError, match="overwrite"):
        drop.ingest(str(same), "hero", str(same.parent), 1.0)
    assert same.read_bytes() == _minimal_mp4()


def test_sha256_duplicate_uses_file_bytes(tmp_path: Path):
    payload = _minimal_mp4(b"hero-card")
    path = tmp_path / "hero.mp4"
    path.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    assert drop.file_sha256(path) == digest
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps({digest: "scene-a"}) + "\n", encoding="utf-8")
    with pytest.raises(drop.DuplicateClipDropError, match="already on scene-a"):
        drop.ingest(str(path), "scene-b", str(tmp_path / "out"), 1.0, str(ledger))
    assert path.read_bytes() == payload
    assert json.loads(ledger.read_text(encoding="utf-8")) == {digest: "scene-a"}
    assert not (tmp_path / "out" / "scene-b.mp4").exists()


def test_missing_ffmpeg_records_conform_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(drop.shutil, "which", lambda _name: None)
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(drop.DropRejectedError, match="Download incomplete") as rejected:
        drop.ingest(str(empty), "empty", str(tmp_path / "out"), 1.0)
    assert str(rejected.value) == INCOMPLETE
    payload = _minimal_mp4(b"fresh-card")
    path = tmp_path / "fresh.mp4"
    path.write_bytes(payload)
    digest = drop.file_sha256(path)
    assert digest == hashlib.sha256(payload).hexdigest()
    ledger = tmp_path / "ledger.json"
    with pytest.raises(drop.DropRejectedError, match=CONFORM_SKIPPED) as skipped:
        drop.ingest(str(path), "scene-c", str(tmp_path / "skipped"), 1.0, str(ledger))
    assert str(skipped.value) == CONFORM_SKIPPED
    assert path.read_bytes() == payload
    assert not ledger.exists()
    assert not (tmp_path / "skipped" / "scene-c.mp4").exists()
    seeded = tmp_path / "seeded.mp4"
    seeded_bytes = _minimal_mp4(b"seeded")
    seeded.write_bytes(seeded_bytes)
    seeded_digest = drop.file_sha256(seeded)
    assert seeded_digest == hashlib.sha256(seeded_bytes).hexdigest()
    seeded_ledger = tmp_path / "seeded.json"
    seeded_ledger.write_text(json.dumps({seeded_digest: "scene-a"}) + "\n", encoding="utf-8")
    with pytest.raises(drop.DuplicateClipDropError, match="already on scene-a"):
        drop.ingest(str(seeded), "scene-b", str(tmp_path / "dup"), 1.0, str(seeded_ledger))
    assert seeded.read_bytes() == seeded_bytes
    for name, body in (("clip.mp4", _minimal_mp4()), ("clip.mov", _minimal_mp4()), ("clip.webm", _minimal_webm())):
        candidate = tmp_path / name
        candidate.write_bytes(body)
        with pytest.raises(drop.DropRejectedError, match=CONFORM_SKIPPED):
            drop.ingest(str(candidate), "scene", str(tmp_path / name), 1.0)


@_needs_ffmpeg
def test_24fps_source_conforms_to_1080p30(tmp_path: Path):
    source = tmp_path / "drops" / "good.mp4"
    source.parent.mkdir()
    _make(source, 1.0, 24, "1280x720")
    source_video = _video(source)
    assert source_video["width"] == 1280 and source_video["height"] == 720
    assert source_video["r_frame_rate"] == "24/1"
    blob = source.read_bytes()
    before = source.stat()
    out = tmp_path / "flow_ingested"
    receipt = drop.FlowDropIngestor(out).ingest(source, "hero", 1.0)
    assert receipt.scene_id == "hero"
    assert receipt.width == 1920 and receipt.height == 1080 and receipt.fps == "30/1"
    assert receipt.sha256 == hashlib.sha256(blob).hexdigest()
    assert receipt.path == (out / "hero.mp4").as_posix()
    video = _video(Path(receipt.path))
    audio = _audio(Path(receipt.path))
    assert video["width"] == 1920 and video["height"] == 1080
    assert video["r_frame_rate"] == "30/1" and video["avg_frame_rate"] == "30/1"
    assert video["nb_read_frames"] == "30"
    assert audio["codec_name"] == "pcm_s16le"
    assert audio["sample_rate"] == "48000" and audio["channels"] == 2
    assert source.read_bytes() == blob
    after = source.stat()
    assert after.st_ino == before.st_ino and after.st_size == before.st_size and after.st_mtime_ns == before.st_mtime_ns
    again = drop.ingest(str(source), "hero", str(out), 1.0)
    assert again.sha256 == receipt.sha256 and again.fps == "30/1"
    clone = source.with_name("clone.mp4")
    clone.write_bytes(blob)
    with pytest.raises(drop.DuplicateClipDropError, match="already on hero"):
        drop.ingest(str(clone), "other", str(out), 1.0)
    assert clone.read_bytes() == blob
    assert not (out / "other.mp4").exists()
    assert list(out.glob(".*work")) == []
    ledger = json.loads((out / "drop_ledger.json").read_text(encoding="utf-8"))
    assert ledger[receipt.sha256] == "hero"


@_needs_ffmpeg
def test_webm_and_mov_conform_to_1080p30(tmp_path: Path):
    webm = tmp_path / "clip.webm"
    mov = tmp_path / "clip.mov"
    _make(webm, 1.0, 24, "1280x720")
    _make(mov, 1.0, 30, "1920x1080")
    assert _video(webm)["r_frame_rate"] == "24/1"
    assert _video(mov)["r_frame_rate"] == "30/1"
    out = tmp_path / "flow_ingested"
    for path, scene in ((webm, "from-webm"), (mov, "from-mov")):
        blob = path.read_bytes()
        receipt = drop.ingest(str(path), scene, str(out), 1.0)
        assert path.read_bytes() == blob
        video = _video(Path(receipt.path))
        assert receipt.fps == "30/1"
        assert video["width"] == 1920 and video["height"] == 1080
        assert video["r_frame_rate"] == "30/1" and video["avg_frame_rate"] == "30/1"
        assert _audio(Path(receipt.path))["codec_name"] == "pcm_s16le"


@_needs_ffmpeg
def test_corrupt_moov_is_rejected(tmp_path: Path):
    path = tmp_path / "broken.mp4"
    payload = _minimal_mp4()
    path.write_bytes(payload)
    with pytest.raises(drop.DropRejectedError, match="corrupt media"):
        drop.ingest(str(path), "broken", str(tmp_path / "out"), 1.0)
    assert path.read_bytes() == payload
    assert not (tmp_path / "out" / "broken.mp4").exists()


@_needs_ffmpeg
def test_narrow_or_short_clip_is_rejected(tmp_path: Path):
    narrow = tmp_path / "narrow.mp4"
    short = tmp_path / "short.mp4"
    _make(narrow, 1.0, 30, "640x360")
    _make(short, 0.4, 30, "1280x720")
    out = tmp_path / "flow_ingested"
    for path, scene in ((narrow, "narrow"), (short, "short")):
        blob = path.read_bytes()
        with pytest.raises(drop.DropRejectedError, match="duration or resolution gate"):
            drop.ingest(str(path), scene, str(out), 1.0)
        assert path.read_bytes() == blob
        assert not (out / f"{scene}.mp4").exists()


def _box(kind: bytes, payload: bytes) -> bytes:
    return (len(payload) + 8).to_bytes(4, "big") + kind + payload


def _minimal_mp4(token: bytes = b"") -> bytes:
    ftyp = _box(b"ftyp", b"isom" + b"\x00\x00\x02\x00" + b"isom")
    return ftyp + _box(b"moov", token)


def _truncated_mp4() -> bytes:
    ftyp = _box(b"ftyp", b"isom" + b"\x00\x00\x02\x00" + b"isom")
    return ftyp + (4096).to_bytes(4, "big") + b"mdat" + b"\x00" * 8


def _ebml(element_id: bytes, payload: bytes) -> bytes:
    assert len(payload) < 127
    return element_id + bytes([0x80 | len(payload)]) + payload


def _minimal_webm() -> bytes:
    header = _ebml(b"\x1a\x45\xdf\xa3", b"\x42\x86\x81\x01")
    segment = _ebml(b"\x18\x53\x80\x67", b"\x00")
    return header + segment


def _make(path: Path, seconds: float, fps: int, size: str) -> None:
    frames = str(round(seconds * fps))
    suffix = path.suffix.lower()
    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=0xE9E2D2:s={size}:d={seconds}:r={fps}",
        "-frames:v", frames, "-pix_fmt", "yuv420p",
    ]
    if suffix == ".webm":
        command += ["-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "400k"]
    elif suffix == ".mov":
        command += ["-c:v", "libx264", "-preset", "ultrafast", "-f", "mov"]
    else:
        command += ["-c:v", "libx264", "-preset", "ultrafast"]
    command.append(str(path))
    subprocess.run(command, check=True, capture_output=True)


def _probe(path: Path) -> dict:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-count_frames",
            "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,nb_read_frames,sample_rate,channels",
            "-of", "json", str(path),
        ],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def _video(path: Path) -> dict:
    return next(stream for stream in _probe(path)["streams"] if stream["codec_type"] == "video")


def _audio(path: Path) -> dict:
    return next(stream for stream in _probe(path)["streams"] if stream["codec_type"] == "audio")
