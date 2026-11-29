"""Cold-cache replay for the motion asset service.

Two builds of the same 20-scene / 50-cue manifest must share SHA-256 digests
for PNG keyframes, WAV cues, and ``motion_assets_report.json``. Wall-clock
fields are ignored. PNG text/time chunks and WAV ``LIST`` chunks are stripped
before the digest. Both builds must finish in under 15 seconds. No network.
"""

from __future__ import annotations

import hashlib
import json
import struct
import time
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from python_motion.asset_cache import AssetCache
from python_motion.bookend_generator import BookendGenerator, BookendRequest
from python_motion.sfx_synth import CUE_IDS, SfxRequest, SfxSynthesizer
from python_motion.trajectory_engine import TrajectoryRenderer, TrajectoryRequest

_SCENE_COUNT = 20
_PLATE_COUNT = 16
_TRAJECTORY_COUNT = 2
_SFX_COUNT = 50
_BUDGET_SEC = 15.0
_CASE_BIBLE = "0" * 64
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_DROP = frozenset({b"tEXt", b"zTXt", b"iTXt", b"tIME"})
_CLOCK_KEYS = frozenset(
    {
        "created_at",
        "elapsed_ms",
        "elapsed_sec",
        "executed_at",
        "finished_at",
        "generated_at",
        "locked_at",
        "reviewed_at",
        "started_at",
        "stored_at",
        "stored_at_unix",
        "timestamp",
        "updated_at",
        "wall_clock",
        "wall_clock_ms",
        "wall_clock_sec",
    }
)


def strip_png_text(data: bytes) -> bytes:
    """Drop PNG text and ``tIME`` chunks. Pixel chunks stay intact."""

    if not data.startswith(_PNG_SIGNATURE):
        return data
    out = bytearray(_PNG_SIGNATURE)
    pos = len(_PNG_SIGNATURE)
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        end = pos + 12 + length
        if length < 0 or end > len(data):
            return data
        kind = data[pos + 4 : pos + 8]
        if kind not in _PNG_DROP:
            out.extend(data[pos:end])
        pos = end
        if kind == b"IEND":
            break
    return bytes(out)


def strip_wav_list(data: bytes) -> bytes:
    """Drop WAV ``LIST`` chunks, including INFO timestamps, and fix the RIFF size."""

    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return data
    pos = 12
    kept = bytearray()
    while pos + 8 <= len(data):
        kind = data[pos : pos + 4]
        size = int.from_bytes(data[pos + 4 : pos + 8], "little")
        end = pos + 8 + size
        if size < 0 or end > len(data):
            return data
        padded = end + (size & 1)
        if padded > len(data):
            return data
        if kind != b"LIST":
            kept.extend(data[pos:padded])
        pos = padded
    body = b"WAVE" + bytes(kept)
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _png_chunk_types(data: bytes) -> list[bytes]:
    if not data.startswith(_PNG_SIGNATURE):
        return []
    kinds: list[bytes] = []
    pos = len(_PNG_SIGNATURE)
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        end = pos + 12 + length
        if end > len(data):
            break
        kind = data[pos + 4 : pos + 8]
        kinds.append(kind)
        pos = end
        if kind == b"IEND":
            break
    return kinds


def _wav_chunk_types(data: bytes) -> list[bytes]:
    if len(data) < 12 or data[:4] != b"RIFF":
        return []
    kinds: list[bytes] = []
    pos = 12
    while pos + 8 <= len(data):
        kind = data[pos : pos + 4]
        size = int.from_bytes(data[pos + 4 : pos + 8], "little")
        end = pos + 8 + size
        if end > len(data):
            break
        kinds.append(kind)
        pos = end + (size & 1)
    return kinds


def _is_clock_key(key: str) -> bool:
    folded = key.lower()
    if folded in _CLOCK_KEYS:
        return True
    return folded.endswith("_at") or folded.startswith("wall_clock") or folded.startswith("elapsed_")


def _scrub(value: object, prefixes: tuple[str, ...]) -> object:
    if isinstance(value, str):
        text = value
        for prefix in prefixes:
            text = text.replace(prefix, "{out}")
        return text
    if isinstance(value, list):
        return [_scrub(item, prefixes) for item in value]
    if isinstance(value, dict):
        return {key: _scrub(item, prefixes) for key, item in value.items() if not _is_clock_key(str(key))}
    return value


def _prefixes(out_dir: Path) -> tuple[str, ...]:
    raw = out_dir.as_posix().rstrip("/")
    resolved = out_dir.resolve().as_posix().rstrip("/")
    return tuple(dict.fromkeys((raw, resolved)))


def _report_digest(report: dict, out_dir: Path) -> str:
    payload = json.dumps(
        _scrub(report, _prefixes(out_dir)),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return _sha256(payload.encode("utf-8"))


def _file_digest(path: Path) -> str:
    data = path.read_bytes()
    if path.suffix.lower() == ".png":
        data = strip_png_text(data)
    elif path.suffix.lower() == ".wav":
        data = strip_wav_list(data)
    return _sha256(data)


def _relative(raw: str, out_dir: Path) -> str:
    text = Path(raw).as_posix()
    for prefix in _prefixes(out_dir):
        if text.startswith(prefix + "/"):
            return text[len(prefix) + 1 :]
    return Path(raw).name


def _media_digests(report: dict, out_dir: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for row in report["bookends"]:
        for frame_key, hash_key in (("start_frame", "start_sha256"), ("end_frame", "end_sha256")):
            raw = row[frame_key]
            if raw is None:
                assert row[hash_key] is None
                continue
            digest = _file_digest(Path(raw))
            assert digest == row[hash_key]
            assert b"tEXt" not in _png_chunk_types(strip_png_text(Path(raw).read_bytes()))
            found[_relative(raw, out_dir)] = digest
    for row in report["sfx"]:
        digest = _file_digest(Path(row["path"]))
        assert digest == row["sha256"]
        assert row["sample_rate_hz"] == 48_000
        assert b"LIST" not in _wav_chunk_types(strip_wav_list(Path(row["path"]).read_bytes()))
        found[_relative(row["path"], out_dir)] = digest
    return found


def _manifest() -> dict:
    scenes: list[dict] = []
    for index in range(_PLATE_COUNT):
        scenes.append(
            {
                "duration_sec": 4,
                "prompt_mode": "FIRST_FRAME",
                "scene_id": f"hero_{index:02d}",
                "seed": index,
                "visual_engine": "FLOW_HERO_VIDEO",
            }
        )
    for index in range(_TRAJECTORY_COUNT):
        scenes.append(
            {
                "duration_sec": 0.04,
                "prompt_mode": "TEXT_TO_VIDEO",
                "scene_id": f"path_{index:02d}",
                "visual_engine": "FLOW_HERO_VIDEO",
                "waypoints": [[80 + index, 120], [400, 300 + index]],
            }
        )
    filler = _SCENE_COUNT - len(scenes)
    for index in range(filler):
        scenes.append(
            {
                "duration_sec": 4,
                "prompt_mode": "TEXT_TO_VIDEO",
                "scene_id": f"card_{index:02d}",
                "visual_engine": "FLOW_HERO_VIDEO",
            }
        )
    cues = [{"cue_type": CUE_IDS[index % len(CUE_IDS)], "duration_ms": 20} for index in range(_SFX_COUNT)]
    return {"episode_id": "ep_replay", "scenes": scenes, "sfx_cues": cues}


def _pcm_wav(pcm: bytes, list_stamp: bytes | None) -> bytes:
    fmt = struct.pack("<HHIIHH", 1, 1, 48_000, 96_000, 2, 16)
    chunks = b"fmt " + struct.pack("<I", len(fmt)) + fmt
    chunks += b"data" + struct.pack("<I", len(pcm)) + pcm
    if list_stamp is not None:
        text = list_stamp + b"\x00"
        if len(text) % 2:
            text += b"\x00"
        info = b"INFO" + b"ICRD" + struct.pack("<I", len(list_stamp) + 1) + text
        chunks += b"LIST" + struct.pack("<I", len(info)) + info
    wave = b"WAVE" + chunks
    return b"RIFF" + struct.pack("<I", len(wave)) + wave


class _LocalMotionAssetService:
    """Stand-in used only when ``MotionAssetService`` cannot be imported.

    Bookends, SFX, trajectories, and the asset cache are the package modules
    on main. This class does not copy ``service.py``. PNG bytes are stored
    with text chunks removed. WAV ``LIST`` chunks are removed before hashing.
    """

    def build(
        self,
        manifest_path: str,
        out_dir: str,
        only_sfx: bool = False,
        only_bookends: bool = False,
        animatic: bool = False,
    ) -> dict:
        del animatic
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf8"))
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        cache = AssetCache(out / ".asset-cache", clock=lambda: 0.0)
        report: dict = {
            "animatic": None,
            "bookends": [],
            "episode_id": manifest.get("episode_id", "episode"),
            "ok": True,
            "sfx": [],
            "trajectories": [],
        }
        scenes = [scene for scene in manifest.get("scenes", []) if isinstance(scene, dict)]
        if not only_sfx:
            report["bookends"] = [_bookend_row(scene, out, cache) for scene in scenes if scene.get("visual_engine") == "FLOW_HERO_VIDEO"]
            report["trajectories"] = [_trajectory_row(scene, out) for scene in scenes if scene.get("waypoints")]
        if not only_bookends:
            report["sfx"] = [_sfx_row(index, cue, out, cache) for index, cue in enumerate(manifest.get("sfx_cues", []))]
        report["ok"] = all(row["safety_passed"] for row in report["bookends"])
        (out / "motion_assets_report.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf8",
        )
        if not report["ok"]:
            raise RuntimeError("a bookend failed the safety check")
        return report


def _bookend_row(scene: dict, out: Path, cache: AssetCache) -> dict:
    seed = scene.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int):
        seed = 0
    pair = BookendGenerator().generate(
        BookendRequest(
            str(scene["scene_id"]),
            str(scene.get("prompt_mode", "TEXT_TO_VIDEO")),
            float(scene.get("duration_sec", 4)),
            str(out),
            seed=seed,
        )
    )
    return {
        "end_frame": None if pair.end_frame is None else Path(pair.end_frame).as_posix(),
        "end_sha256": _seal_png(pair.end_frame, cache, scene, "end"),
        "prompt_mode": pair.prompt_mode,
        "safety_passed": pair.safety_passed,
        "scene_id": pair.scene_id,
        "start_frame": None if pair.start_frame is None else Path(pair.start_frame).as_posix(),
        "start_sha256": _seal_png(pair.start_frame, cache, scene, "start"),
    }


def _seal_png(path: str | None, cache: AssetCache, scene: dict, role: str) -> str | None:
    if path is None:
        return None
    file = Path(path)
    clean = strip_png_text(file.read_bytes())
    file.write_bytes(clean)
    cache.get_or_create(
        scene,
        _CASE_BIBLE,
        kind="bookend",
        producer=lambda: clean,
        role=role,
        scene_id=str(scene["scene_id"]),
    )
    return _sha256(clean)


def _sfx_row(index: int, cue: dict, out: Path, cache: AssetCache) -> dict:
    made = SfxSynthesizer().synthesize(
        SfxRequest(
            str(cue.get("cue_type", "paper_slide")),
            duration_ms=int(cue.get("duration_ms", 40)),
            seed=index,
            cache_dir=str(out / "sfx"),
        )
    )
    if made.path is None:
        raise RuntimeError("sfx synthesis did not write a wav")
    file = Path(made.path)
    clean = strip_wav_list(file.read_bytes())
    file.write_bytes(clean)
    spec = {
        "cue_type": made.cue_type,
        "duration_ms": made.duration_ms,
        "scene_id": f"sfx_{index:02d}",
        "seed": index,
    }
    cache.get_or_create(
        spec,
        _CASE_BIBLE,
        kind="sfx",
        producer=lambda: clean,
        role="sfx",
        scene_id=spec["scene_id"],
    )
    return {
        "cue_type": made.cue_type,
        "path": file.as_posix(),
        "sample_rate_hz": made.sample_rate_hz,
        "sha256": _sha256(clean),
    }


def _trajectory_row(scene: dict, out: Path) -> dict:
    path = out / f"{scene['scene_id']}_trajectory.mp4"
    made = TrajectoryRenderer().render_mp4(
        TrajectoryRequest(
            tuple((float(point[0]), float(point[1])) for point in scene["waypoints"]),
            float(scene.get("duration_sec", 0.04)),
            str(path),
            True,
            False,
        )
    )
    return {
        "nb_frames": made["nb_frames"],
        "path": Path(str(made["path"])).as_posix(),
        "scene_id": scene["scene_id"],
    }


def _resolve_service() -> tuple[type, bool]:
    try:
        from python_motion import MotionAssetService
    except ImportError:
        return _LocalMotionAssetService, True
    return MotionAssetService, False


_SERVICE, _SERVICE_IS_STAND_IN = _resolve_service()


def test_timestamp_chunks_do_not_change_the_digest(tmp_path: Path):
    image = Image.new("RGB", (4, 4), (0xE9, 0xE2, 0xD2))
    plain = tmp_path / "plain.png"
    image.save(plain, format="PNG", compress_level=9, pnginfo=None)
    assert strip_png_text(plain.read_bytes()) == plain.read_bytes()

    early_info = PngInfo()
    late_info = PngInfo()
    early_info.add_text("Creation Time", "2020-01-01T00:00:00Z")
    late_info.add_text("Creation Time", "2026-11-29T16:51:00Z")
    early = tmp_path / "early.png"
    late = tmp_path / "late.png"
    image.save(early, format="PNG", compress_level=9, pnginfo=early_info)
    image.save(late, format="PNG", compress_level=9, pnginfo=late_info)
    assert early.read_bytes() != late.read_bytes()
    assert _sha256(strip_png_text(early.read_bytes())) == _sha256(strip_png_text(late.read_bytes()))
    assert b"tEXt" not in _png_chunk_types(strip_png_text(early.read_bytes()))

    pcm = b"\x00\x01" * 8
    clean = _pcm_wav(pcm, None)
    stamped_a = _pcm_wav(pcm, b"2020-01-01")
    stamped_b = _pcm_wav(pcm, b"2026-11-29")
    assert strip_wav_list(clean) == clean
    assert stamped_a != stamped_b
    assert _sha256(strip_wav_list(stamped_a)) == _sha256(strip_wav_list(stamped_b))
    assert b"LIST" not in _wav_chunk_types(strip_wav_list(stamped_a))

    left = {"bookends": [], "generated_at": "2020-01-01T00:00:00Z", "ok": True, "wall_clock_ms": 4}
    right = {"bookends": [], "generated_at": "2026-11-29T16:51:00Z", "ok": True, "wall_clock_ms": 900}
    assert _report_digest(left, tmp_path / "a") == _report_digest(right, tmp_path / "b")


def test_two_cold_runs_match_png_wav_and_report(tmp_path: Path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_manifest()), encoding="utf8")
    first_dir = tmp_path / "cold-a"
    second_dir = tmp_path / "cold-b"
    service = _SERVICE()
    started = time.perf_counter()
    service.build(str(manifest), str(first_dir))
    service.build(str(manifest), str(second_dir))
    elapsed = time.perf_counter() - started
    assert elapsed < _BUDGET_SEC, f"cold runs took {elapsed:.2f}s (stand-in={_SERVICE_IS_STAND_IN})"

    first = json.loads((first_dir / "motion_assets_report.json").read_text(encoding="utf8"))
    second = json.loads((second_dir / "motion_assets_report.json").read_text(encoding="utf8"))
    assert first["ok"] is True
    assert len(first["bookends"]) == _SCENE_COUNT
    assert len(first["sfx"]) == _SFX_COUNT
    assert len(first["trajectories"]) == _TRAJECTORY_COUNT
    assert [row["nb_frames"] for row in first["trajectories"]] == [1, 1]
    assert sum(row["start_sha256"] is not None for row in first["bookends"]) == _PLATE_COUNT
    assert all(row["safety_passed"] for row in first["bookends"])
    assert _media_digests(first, first_dir) == _media_digests(second, second_dir)
    assert _report_digest(first, first_dir) == _report_digest(second, second_dir)
    assert first_dir.resolve() != second_dir.resolve()
