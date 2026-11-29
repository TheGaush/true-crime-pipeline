"""Content-addressed cache and keyframe index for python_motion.

The cache key is the SHA-256 of the normalized SceneSpec visual payload, the
CaseBible palette hash, and the generator version. Bookend PNGs, trajectory
overlays, and procedural SFX WAVs each occupy their own slot. A slot is
promoted by writing a ``.tmp`` file, fsyncing it, then ``os.replace``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
RIFF_MAGIC = b"RIFF"
GENERATOR_VERSION = "python_motion.asset_cache.v1"
ASSET_KINDS = frozenset({"bookend", "trajectory", "sfx"})
KEYFRAME_KINDS = frozenset({"bookend", "trajectory"})
_DAY_SECONDS = 86400
_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")

_NON_VISUAL = frozenset(
    {
        "acceptance_criteria",
        "acceptance_criteria_json",
        "approved_narration_text",
        "asset_version_sha256",
        "case_bible_hash",
        "cited_fact_ids",
        "cited_fact_ids_json",
        "contract_version",
        "created_at",
        "edit_instructions",
        "episode_id",
        "expected_output_summary",
        "intended_audience_effect",
        "keyframe_refs_json",
        "locked_at",
        "narration_version_sha256",
        "palette_hash",
        "plan_status",
        "plan_version",
        "reviewed_at",
        "reviewed_by",
        "scene_plan_id",
        "seq_index",
        "story_purpose",
        "updated_at",
        "visual_payload",
    }
)
_PALETTE_KEYS = {
    "amberhex": "amber_hex",
    "evidencecrimsonhex": "evidence_crimson_hex",
    "flowkeyframesafepalette": "flow_keyframe_safe_palette",
    "inkhex": "ink_hex",
    "paperbghex": "paper_bg_hex",
    "slatehex": "slate_hex",
}
_STYLE_CONTAINERS = frozenset({"palette", "styledna", "stylednajson"})
_CHARACTER_LISTS = frozenset({"characterprops", "characters", "charactersjson"})

Telemetry = Callable[[dict[str, Any]], None]
Clock = Callable[[], float]


class CacheStorageError(OSError):
    """The slot could not be written. The partial ``.tmp`` file is removed."""


@dataclass(frozen=True)
class CacheHit:
    key: str
    path: str
    data: bytes
    hit: bool


@dataclass(frozen=True)
class KeyframeRecord:
    cache_key: str
    scene_id: str
    role: str
    kind: str
    path: str
    content_sha256: str
    case_bible_hash: str
    generator_version: str
    stored_at_unix: int


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _fold(key: str) -> str:
    return "".join(char for char in key.lower() if char.isalnum())


def _plain(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if _HEX_COLOR.fullmatch(text):
            return text.upper()
        return text
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Path):
        return value.as_posix()
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _plain(model_dump(mode="json"))
    if is_dataclass(value) and not isinstance(value, type):
        return _plain(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "__dict__"):
        return {
            str(key): _plain(item)
            for key, item in vars(value).items()
            if not str(key).startswith("_")
        }
    raise TypeError(f"cannot normalize {type(value).__name__} for the asset cache")


def _drop_null_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _drop_null_keys(item)
            for key, item in value.items()
            if item is not None
        }
    if isinstance(value, list):
        return [_drop_null_keys(item) for item in value]
    return value


def normalize_visual_payload(scene_spec: Any) -> dict[str, Any]:
    """Keep visual fields. Narration, review metadata, and output refs drop out."""
    plain = _drop_null_keys(_plain(scene_spec))
    if not isinstance(plain, dict):
        raise TypeError("SceneSpec visual payload must be an object")
    source = plain.get("visual_payload", plain)
    if not isinstance(source, dict):
        raise TypeError("visual_payload must be an object")
    visual = {key: value for key, value in source.items() if key not in _NON_VISUAL}
    if not visual:
        raise ValueError("SceneSpec visual payload is empty")
    return visual


def _palette_from(mapping: Mapping[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in mapping.items():
        name = _PALETTE_KEYS.get(_fold(str(key)))
        if name is not None and name not in found:
            found[name] = value
    return found


def _accents_from(entries: list[Any]) -> list[dict[str, str]]:
    accents: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        character_id: str | None = None
        color: str | None = None
        for key, value in entry.items():
            if not isinstance(value, str):
                continue
            folded = _fold(str(key))
            if folded in {"characterid", "id"}:
                character_id = value
            elif folded in {"accenthex", "color", "colorhex"}:
                color = value
        if character_id and color:
            accents.append({"character_id": character_id, "color_hex": color})
    accents.sort(key=lambda item: item["character_id"])
    return accents


def palette_material(case_bible: Any) -> dict[str, Any]:
    if isinstance(case_bible, str) and _SHA256.fullmatch(case_bible.strip()):
        return {"case_bible_hash": case_bible.strip().lower()}
    plain = _drop_null_keys(_plain(case_bible))
    if isinstance(plain, str) and _SHA256.fullmatch(plain):
        return {"case_bible_hash": plain.lower()}
    if not isinstance(plain, dict):
        raise TypeError("CaseBible must be an object or a SHA-256 hex digest")
    colors = _palette_from(plain)
    accents: list[dict[str, str]] = []
    for key, value in plain.items():
        folded = _fold(str(key))
        if folded in _STYLE_CONTAINERS and isinstance(value, dict):
            for name, color in _palette_from(value).items():
                colors.setdefault(name, color)
        elif folded in _CHARACTER_LISTS and isinstance(value, list):
            accents.extend(_accents_from(value))
    accents.sort(key=lambda item: item["character_id"])
    if colors or accents:
        return {"palette": colors, "accents": accents}
    preset = plain.get("case_bible_hash", plain.get("palette_hash"))
    if isinstance(preset, str) and _SHA256.fullmatch(preset):
        return {"case_bible_hash": preset.lower()}
    raise ValueError("CaseBible palette is empty")


def palette_hash(case_bible: Any) -> str:
    """SHA-256 of the normalized palette, or the digest when one is supplied."""
    material = palette_material(case_bible)
    if set(material) == {"case_bible_hash"}:
        return str(material["case_bible_hash"])
    return sha256_hex(canonical_json(material))


def _version(generator_version: str) -> str:
    if not isinstance(generator_version, str) or not generator_version.strip():
        raise ValueError("generator_version must be a non-empty string")
    return generator_version.strip()


def _kind(kind: str) -> str:
    if kind not in ASSET_KINDS:
        raise ValueError(f"unknown asset kind: {kind}")
    return kind


def _role(role: str | None) -> str | None:
    if role is None:
        return None
    if not isinstance(role, str):
        raise TypeError("role must be a string or None")
    text = role.strip()
    return text or None


def cache_key(
    scene_spec: Any,
    case_bible: Any,
    generator_version: str,
    *,
    kind: str,
    role: str | None = None,
) -> str:
    material = {
        "visual": normalize_visual_payload(scene_spec),
        "case_bible_hash": palette_hash(case_bible),
        "generator_version": _version(generator_version),
        "kind": _kind(kind),
        "role": _role(role),
    }
    return sha256_hex(canonical_json(material))


def header_kind(header: bytes) -> str | None:
    """Return ``png`` or ``riff`` when ``header`` holds a full magic header."""
    if len(header) >= len(PNG_MAGIC) and header.startswith(PNG_MAGIC):
        return "png"
    if len(header) >= 12 and header.startswith(RIFF_MAGIC):
        return "riff"
    return None


def _normalize_key(value: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError("cache key must be a SHA-256 hex digest")
    return value.lower()


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return


def _fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        return
    finally:
        os.close(descriptor)


class AssetCache:
    """Filesystem cache. Standalone telemetry is ``telemetry_events.jsonl``."""

    def __init__(
        self,
        root: str | Path,
        *,
        generator_version: str = GENERATOR_VERSION,
        telemetry: Telemetry | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.root = Path(root)
        self.generator_version = _version(generator_version)
        self._telemetry = telemetry
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)

    def key_for(
        self,
        scene_spec: Any,
        case_bible: Any,
        kind: str,
        role: str | None = None,
    ) -> str:
        return cache_key(
            scene_spec,
            case_bible,
            self.generator_version,
            kind=kind,
            role=role,
        )

    def slot_path(self, key: str, kind: str) -> Path:
        suffix = ".wav" if _kind(kind) == "sfx" else ".png"
        digest = _normalize_key(key)
        return self.root / "assets" / digest[:2] / f"{digest}{suffix}"

    def get(self, key: str) -> CacheHit | None:
        """Return the slot only when the file exists and has a PNG or RIFF header."""
        status, path, data = self._read(key)
        if status == "hit" and path is not None and data is not None:
            self._emit("cache_hit", key, hit=True)
            return CacheHit(key.lower(), path.as_posix(), data, True)
        self._emit(
            "cache_corrupt_miss" if status == "corrupt" else "cache_miss",
            _normalize_key(key),
            hit=False,
        )
        return None

    def put(
        self,
        key: str,
        data: bytes,
        *,
        kind: str,
        scene_id: str | None = None,
        role: str | None = None,
        case_bible_hash: str | None = None,
    ) -> CacheHit:
        """Write ``data`` atomically, replacing a corrupt slot at this key."""
        asset_kind = _kind(kind)
        payload = _require_payload(data, asset_kind)
        digest = _normalize_key(key)
        suffix = ".wav" if header_kind(payload) == "riff" else ".png"
        dest = self.root / "assets" / digest[:2] / f"{digest}{suffix}"
        slot_role = _role(role)
        with self._lock:
            self._atomic_write(dest, payload)
            sibling = dest.with_suffix(".png" if suffix == ".wav" else ".wav")
            if sibling != dest:
                _unlink_quiet(sibling)
            if asset_kind in KEYFRAME_KINDS and scene_id and slot_role:
                self._index_upsert(
                    {
                        "cache_key": digest,
                        "scene_id": scene_id,
                        "role": slot_role,
                        "kind": asset_kind,
                        "relative_path": dest.relative_to(self.root).as_posix(),
                        "content_sha256": sha256_hex(payload),
                        "case_bible_hash": case_bible_hash or "",
                        "generator_version": self.generator_version,
                        "stored_at_unix": int(self._clock()),
                    }
                )
            self._emit("cache_store", digest, hit=False, kind=asset_kind, role=slot_role)
        return CacheHit(digest, dest.as_posix(), payload, False)

    def get_or_create(
        self,
        scene_spec: Any,
        case_bible: Any,
        *,
        kind: str,
        producer: Callable[[], bytes],
        role: str | None = None,
        scene_id: str | None = None,
    ) -> CacheHit:
        """Reuse a valid slot. A corrupt file is a miss and is replaced."""
        asset_kind = _kind(kind)
        digest = self.key_for(scene_spec, case_bible, asset_kind, role)
        visual = normalize_visual_payload(scene_spec)
        resolved_scene = scene_id if isinstance(scene_id, str) else visual.get("scene_id")
        if not isinstance(resolved_scene, str):
            resolved_scene = None
        status, path, data = self._read(digest)
        if status == "hit" and path is not None and data is not None:
            self._emit("cache_hit", digest, hit=True, kind=asset_kind, role=role)
            return CacheHit(digest, path.as_posix(), data, True)
        self._emit(
            "cache_corrupt_miss" if status == "corrupt" else "cache_miss",
            digest,
            hit=False,
            kind=asset_kind,
            role=role,
        )
        produced = producer()
        status, path, data = self._read(digest)
        if status == "hit" and path is not None and data is not None:
            self._emit("cache_hit", digest, hit=True, kind=asset_kind, role=role)
            return CacheHit(digest, path.as_posix(), data, True)
        stored = self.put(
            digest,
            produced,
            kind=asset_kind,
            scene_id=resolved_scene,
            role=role,
            case_bible_hash=palette_hash(case_bible),
        )
        return stored

    def prune_stale(self, max_age_days: float = 30, now: float | None = None) -> int:
        """Delete asset files and ``.tmp`` debris older than ``max_age_days``."""
        if isinstance(max_age_days, bool) or not isinstance(max_age_days, (int, float)):
            raise TypeError("max_age_days must be a number")
        if max_age_days < 0:
            raise ValueError("max_age_days must be >= 0")
        clock = self._clock() if now is None else float(now)
        cutoff = clock - (float(max_age_days) * _DAY_SECONDS)
        removed = 0
        with self._lock:
            assets = self.root / "assets"
            if assets.exists():
                for path in assets.rglob("*"):
                    if not path.is_file() or path.suffix not in {".png", ".wav", ".tmp"}:
                        continue
                    try:
                        stale = path.stat().st_mtime <= cutoff
                    except OSError:
                        continue
                    if not stale:
                        continue
                    try:
                        path.unlink()
                    except OSError:
                        continue
                    removed += 1
            self._index_drop_missing()
            self._emit("cache_prune", None, hit=False, removed=removed, max_age_days=max_age_days)
        return removed

    def keyframe(self, scene_id: str, role: str) -> KeyframeRecord | None:
        """Newest valid keyframe for this scene and role. Corrupt rows are dropped."""
        slot_role = _role(role)
        if not scene_id or slot_role is None:
            raise ValueError("scene_id and role are required")
        with self._lock:
            matches = [
                row
                for row in self._load_index().values()
                if row.get("scene_id") == scene_id and row.get("role") == slot_role
            ]
            matches.sort(key=lambda row: int(row.get("stored_at_unix") or 0), reverse=True)
            for row in matches:
                record = self._record_if_valid(row)
                if record is not None:
                    return record
                cache_key_hex = row.get("cache_key")
                if isinstance(cache_key_hex, str):
                    self._index_remove(cache_key_hex)
            return None

    def _read(self, key: str) -> tuple[str, Path | None, bytes | None]:
        digest = _normalize_key(key)
        saw_file = False
        for suffix in (".png", ".wav"):
            path = self.root / "assets" / digest[:2] / f"{digest}{suffix}"
            if not path.is_file():
                continue
            saw_file = True
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if header_kind(data) is not None:
                return "hit", path, data
        return ("corrupt" if saw_file else "miss"), None, None

    def _atomic_write(self, dest: Path, payload: bytes) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        temporary = dest.with_name(f"{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        promoted = False
        try:
            with temporary.open("wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, dest)
            promoted = True
        except OSError as exc:
            raise CacheStorageError(
                f"cache write failed for {dest.name}: {exc.strerror or exc}"
            ) from exc
        finally:
            if not promoted:
                _unlink_quiet(temporary)
        _fsync_directory(dest.parent)

    def _index_path(self) -> Path:
        return self.root / "keyframe_index.json"

    def _load_index(self) -> dict[str, dict[str, Any]]:
        path = self._index_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeError):
            return {}
        records = data.get("records") if isinstance(data, dict) else None
        if not isinstance(records, dict):
            return {}
        return {
            str(key): row
            for key, row in records.items()
            if isinstance(row, dict)
        }

    def _write_index(self, records: dict[str, dict[str, Any]]) -> None:
        self._atomic_write(self._index_path(), canonical_json({"version": 1, "records": records}))

    def _index_upsert(self, row: dict[str, Any]) -> None:
        records = self._load_index()
        records[str(row["cache_key"])] = row
        self._write_index(records)

    def _index_remove(self, cache_key_hex: str) -> None:
        records = self._load_index()
        if cache_key_hex not in records:
            return
        del records[cache_key_hex]
        self._write_index(records)

    def _index_drop_missing(self) -> None:
        records = self._load_index()
        kept = {
            key: row
            for key, row in records.items()
            if self._record_if_valid(row) is not None
        }
        if kept != records:
            self._write_index(kept)

    def _record_if_valid(self, row: Mapping[str, Any]) -> KeyframeRecord | None:
        relative = row.get("relative_path")
        cache_key_hex = row.get("cache_key")
        scene_id = row.get("scene_id")
        role = row.get("role")
        kind = row.get("kind")
        if not all(isinstance(item, str) for item in (relative, cache_key_hex, scene_id, role, kind)):
            return None
        path = _safe_relative(self.root, str(relative))
        if path is None or not path.is_file():
            return None
        try:
            data = path.read_bytes()
        except OSError:
            return None
        if header_kind(data) is None:
            return None
        stored = row.get("stored_at_unix")
        return KeyframeRecord(
            cache_key=str(cache_key_hex),
            scene_id=str(scene_id),
            role=str(role),
            kind=str(kind),
            path=path.as_posix(),
            content_sha256=str(row.get("content_sha256") or ""),
            case_bible_hash=str(row.get("case_bible_hash") or ""),
            generator_version=str(row.get("generator_version") or ""),
            stored_at_unix=int(stored) if isinstance(stored, int) and not isinstance(stored, bool) else 0,
        )

    def _emit(self, event: str, key: str | None, *, hit: bool, **extra: Any) -> None:
        record: dict[str, Any] = {
            "event": event,
            "hit": hit,
            "key": key,
            "generator_version": self.generator_version,
            "created_at": int(self._clock()),
        }
        record.update(extra)
        if self._telemetry is not None:
            self._telemetry(record)
            return
        line = canonical_json(record) + b"\n"
        path = self.root / "telemetry_events.jsonl"
        try:
            with self._lock:
                with path.open("ab") as handle:
                    handle.write(line)
                    handle.flush()
                    os.fsync(handle.fileno())
        except OSError:
            return


def _require_payload(data: bytes | bytearray, kind: str) -> bytes:
    if isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise TypeError("cache payload must be bytes")
    magic = header_kind(data)
    if magic is None:
        raise ValueError("cache payload must start with a PNG or RIFF header")
    if kind == "sfx" and magic != "riff":
        raise ValueError("sfx assets must start with a RIFF header")
    if kind != "sfx" and magic != "png":
        raise ValueError(f"{kind} assets must start with a PNG header")
    return data


def _safe_relative(root: Path, relative: str) -> Path | None:
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    path = (root / candidate).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return None
    return path
