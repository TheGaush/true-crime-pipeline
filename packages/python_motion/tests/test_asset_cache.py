"""Filesystem tests for the asset cache. No network."""

from __future__ import annotations

import errno
import hashlib
import importlib.util
import inspect
import io
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "python_motion" / "asset_cache.py"
_SPEC = importlib.util.spec_from_file_location("tc_task139_asset_cache", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_cache = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _cache
_SPEC.loader.exec_module(_cache)

AssetCache = _cache.AssetCache
CacheStorageError = _cache.CacheStorageError
cache_key = _cache.cache_key
palette_hash = _cache.palette_hash

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 16
PNG_LARGE = b"\x89PNG\r\n\x1a\n" + (b"B" * 262144)


def _wav() -> bytes:
    fmt = struct.pack("<HHIIHH", 1, 1, 48000, 96000, 2, 16)
    body = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", 0)
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WAVE" + body


WAV = _wav()


def _scene(**overrides: object) -> dict:
    payload: dict = {
        "scene_id": "sc_hero_01",
        "visual_engine": "FLOW_HERO_VIDEO",
        "motif_component": "StickmanStage",
        "prompt_mode": "FIRST_AND_LAST_FRAME",
        "visual_prompt": "charcoal detective at the doorway",
        "visual_concept": "doorway entry",
        "keyframe_props": [{"id": "badge", "color": "#3a4f66"}],
        "duration_ms": 8000,
        "approved_narration_text": "The detective paused.",
        "story_purpose": "cold open",
        "created_at": 10,
        "keyframe_refs_json": [{"role": "START", "sha256": "ab" * 32}],
    }
    payload.update(overrides)
    return payload


def _bible(accent: str = "#3A4F66") -> dict:
    return {
        "episode_id": "ep_01",
        "locked_at": 5,
        "style_dna_json": {
            "evidence_crimson_hex": "#C92A2A",
            "paper_bg_hex": "#e9e2d2",
            "ink_hex": "#1B1B1D",
            "slate_hex": "#3A4F66",
            "flow_keyframe_safe_palette": ["#1B1B1D", "#E9E2D2", "#3A4F66", "#C4A574"],
        },
        "characters_json": [
            {"character_id": "suspect_01", "prop": "folder", "color_hex": "#C4A574"},
            {"character_id": "detective_01", "prop": "coat", "color_hex": accent},
        ],
    }


def test_identical_inputs_reuse_the_same_bytes(tmp_path: Path) -> None:
    store = AssetCache(tmp_path)
    calls = {"n": 0}

    def produce() -> bytes:
        calls["n"] += 1
        return PNG

    first = store.get_or_create(_scene(), _bible(), kind="bookend", role="START", producer=produce)
    second = store.get_or_create(_scene(), _bible(), kind="bookend", role="START", producer=produce)
    assert calls["n"] == 1
    assert first.hit is False and second.hit is True
    assert first.key == second.key
    assert first.data == second.data == PNG
    assert Path(second.path).read_bytes() == PNG
    assert list(tmp_path.rglob("*.tmp")) == []

    again = AssetCache(tmp_path).get_or_create(
        _scene(), _bible(), kind="bookend", role="START", producer=produce
    )
    assert again.hit is True
    assert calls["n"] == 1


def test_prompt_change_misses_and_narration_does_not(tmp_path: Path) -> None:
    store = AssetCache(tmp_path)
    original = store.key_for(_scene(), _bible(), "bookend", "START")
    narrated = store.key_for(
        _scene(approved_narration_text="Another sentence.", story_purpose="recap"),
        _bible(),
        "bookend",
        "START",
    )
    assert original == narrated
    reordered = _scene()
    reordered["keyframe_props"] = [{"color": "#3A4F66", "id": "badge"}]
    assert store.key_for(reordered, _bible(), "bookend", "START") == original
    assert store.key_for(_scene(visual_prompt="empty doorway"), _bible(), "bookend", "START") != original
    assert store.key_for(_scene(), _bible(), "bookend", "END") != original


def test_palette_hash_invalidates_an_unchanged_prompt(tmp_path: Path) -> None:
    store = AssetCache(tmp_path)
    calls = {"n": 0}

    def produce() -> bytes:
        calls["n"] += 1
        return PNG

    first = store.get_or_create(
        _scene(), _bible("#3A4F66"), kind="bookend", role="START", producer=produce
    )
    shifted = store.get_or_create(
        _scene(), _bible("#C4A574"), kind="bookend", role="START", producer=produce
    )
    assert first.key != shifted.key
    assert calls["n"] == 2
    assert Path(first.path).read_bytes() == PNG
    reused = store.get_or_create(
        _scene(), _bible("#3a4f66"), kind="bookend", role="START", producer=produce
    )
    assert reused.hit is True and reused.key == first.key
    assert calls["n"] == 2


def test_palette_hash_ignores_prop_order_and_lock_time() -> None:
    base = palette_hash(_bible())
    swapped = _bible()
    swapped["characters_json"] = list(reversed(swapped["characters_json"]))
    swapped["characters_json"][0]["prop"] = "hat"
    swapped["locked_at"] = 99
    assert palette_hash(swapped) == base
    camel = {
        "styleDna": {
            "evidenceCrimsonHex": "#c92a2a",
            "paperBgHex": "#E9E2D2",
            "inkHex": "#1B1B1D",
            "slateHex": "#3A4F66",
            "flowKeyframeSafePalette": ["#1b1b1d", "#E9E2D2", "#3A4F66", "#C4A574"],
        },
        "characters": [
            {"characterId": "detective_01", "prop": "coat", "colorHex": "#3A4F66"},
            {"characterId": "suspect_01", "prop": "folder", "colorHex": "#c4a574"},
        ],
    }
    assert palette_hash(camel) == base
    assert palette_hash(base) == base
    stale = _bible()
    stale["case_bible_hash"] = "0" * 64
    assert palette_hash(stale) == base


def test_generator_version_changes_the_key(tmp_path: Path) -> None:
    scene = _scene()
    bible = _bible()
    assert cache_key(scene, bible, "v1", kind="trajectory", role="OVERLAY") != cache_key(
        scene, bible, "v2", kind="trajectory", role="OVERLAY"
    )
    first = AssetCache(tmp_path, generator_version="v1")
    second = AssetCache(tmp_path, generator_version="v2")
    calls = {"n": 0}

    def produce() -> bytes:
        calls["n"] += 1
        return PNG

    first.get_or_create(scene, bible, kind="trajectory", role="OVERLAY", producer=produce)
    result = second.get_or_create(scene, bible, kind="trajectory", role="OVERLAY", producer=produce)
    assert result.hit is False
    assert calls["n"] == 2


def test_orphan_tmp_is_never_returned(tmp_path: Path) -> None:
    store = AssetCache(tmp_path)
    key = store.key_for(_scene(), _bible(), "bookend", "START")
    slot = store.slot_path(key, "bookend")
    slot.parent.mkdir(parents=True)
    partial = PNG + b"PARTIAL"
    orphan = slot.with_name(slot.name + ".tmp")
    orphan.write_bytes(partial)
    assert store.get(key) is None

    slot.write_bytes(PNG)
    found = store.get(key)
    assert found is not None
    assert found.data == PNG
    assert found.path.endswith(".tmp") is False
    assert orphan.read_bytes() == partial


def test_corrupt_file_is_a_miss_and_is_replaced(tmp_path: Path) -> None:
    store = AssetCache(tmp_path)
    key = store.key_for(_scene(), _bible(), "bookend", "END")
    slot = store.slot_path(key, "bookend")
    slot.parent.mkdir(parents=True)
    slot.write_bytes(b"NOT A PNG AND NOT RIFF")
    short = store.slot_path(store.key_for(_scene(), _bible(), "bookend", "START"), "bookend")
    short.parent.mkdir(parents=True, exist_ok=True)
    short.write_bytes(PNG[:7])
    assert store.get(key) is None
    assert store.get(store.key_for(_scene(), _bible(), "bookend", "START")) is None

    calls = {"n": 0}

    def produce() -> bytes:
        calls["n"] += 1
        return PNG

    replaced = store.get_or_create(_scene(), _bible(), kind="bookend", role="END", producer=produce)
    assert replaced.hit is False and calls["n"] == 1
    assert Path(replaced.path).read_bytes() == PNG
    again = store.get_or_create(_scene(), _bible(), kind="bookend", role="END", producer=produce)
    assert again.hit is True and calls["n"] == 1
    assert list(tmp_path.rglob("*.tmp")) == []


def test_riff_wav_round_trip(tmp_path: Path) -> None:
    store = AssetCache(tmp_path, generator_version="sfx-1")
    calls = {"n": 0}

    def produce() -> bytes:
        calls["n"] += 1
        return WAV

    cue = _scene(cue_type="typewriter_key", variant_seed=7, duration_ms=80)
    first = store.get_or_create(cue, _bible(), kind="sfx", role="HIT", producer=produce)
    second = store.get_or_create(cue, _bible(), kind="sfx", role="HIT", producer=produce)
    assert calls["n"] == 1 and second.hit is True
    assert first.data.startswith(b"RIFF") and first.data[8:12] == b"WAVE"
    assert first.path.endswith(".wav")


def test_disk_full_unlinks_tmp_and_keeps_the_previous_slot(tmp_path: Path, monkeypatch) -> None:
    store = AssetCache(tmp_path)
    key = store.key_for(_scene(), _bible(), "bookend", "START")
    stored = store.put(key, PNG, kind="bookend", scene_id="sc_hero_01", role="START")
    real_open = io.open

    def flaky(file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        mode_text = mode if isinstance(mode, str) else ""
        if "w" in mode_text and "b" in mode_text and str(file).endswith(".tmp"):
            original = handle.write

            def write(data):
                original(data[:4])
                raise OSError(errno.ENOSPC, "No space left on device")

            handle.write = write
        return handle

    monkeypatch.setattr(io, "open", flaky)
    with pytest.raises(CacheStorageError) as caught:
        store.put(key, PNG_LARGE, kind="bookend", scene_id="sc_hero_01", role="START")
    assert caught.value.__cause__ is not None
    assert caught.value.__cause__.errno == errno.ENOSPC
    assert list(tmp_path.rglob("*.tmp")) == []
    assert Path(stored.path).read_bytes() == PNG


def test_disk_full_on_fsync_unlinks_tmp(tmp_path: Path, monkeypatch) -> None:
    store = AssetCache(tmp_path)
    key = store.key_for(_scene(), _bible(), "trajectory", "OVERLAY")

    def explode(_descriptor: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(_cache.os, "fsync", explode)
    with pytest.raises(CacheStorageError):
        store.put(key, PNG, kind="trajectory", scene_id="sc_hero_01", role="OVERLAY")
    assert store.get(key) is None
    assert list(tmp_path.rglob("*.tmp")) == []


def test_promote_fsyncs_before_replace(tmp_path: Path, monkeypatch) -> None:
    order: list[str] = []
    real_fsync = os.fsync
    real_replace = os.replace

    def fsync(descriptor: int) -> None:
        order.append("fsync")
        real_fsync(descriptor)

    def replace(src, dst) -> None:
        order.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(_cache.os, "fsync", fsync)
    monkeypatch.setattr(_cache.os, "replace", replace)
    store = AssetCache(tmp_path)
    key = store.key_for(_scene(), _bible(), "bookend", "START")
    store.put(key, PNG, kind="bookend", scene_id="sc_hero_01", role="START")
    assert order.index("fsync") < order.index("replace")
    assert store.get(key) is not None
    assert list(tmp_path.rglob("*.tmp")) == []


def test_payload_without_magic_is_rejected(tmp_path: Path) -> None:
    store = AssetCache(tmp_path)
    key = store.key_for(_scene(), _bible(), "bookend", "START")
    with pytest.raises(ValueError):
        store.put(key, b"hello", kind="bookend")
    assert store.get(key) is None
    assert list(tmp_path.rglob("*.tmp")) == []
    with pytest.raises(ValueError):
        store.put(key, PNG, kind="sfx")
    with pytest.raises(ValueError):
        cache_key({}, _bible(), "v1", kind="bookend")
    with pytest.raises(ValueError):
        AssetCache(tmp_path, generator_version="  ")


def test_prune_stale_defaults_to_30_days(tmp_path: Path) -> None:
    assert inspect.signature(AssetCache.prune_stale).parameters["max_age_days"].default == 30
    store = AssetCache(tmp_path)
    old_key = store.key_for(_scene(), _bible(), "bookend", "START")
    fresh_key = store.key_for(_scene(), _bible(), "bookend", "END")
    store.put(old_key, PNG, kind="bookend", scene_id="sc_hero_01", role="START")
    fresh = store.put(fresh_key, PNG_LARGE[:32], kind="bookend", scene_id="sc_hero_01", role="END")
    now = time.time()
    old_stamp = now - (31 * 86400)
    fresh_stamp = now - (29 * 86400)
    found_old = store.get(old_key)
    assert found_old is not None
    old_path = Path(found_old.path)
    os.utime(old_path, (old_stamp, old_stamp))
    os.utime(fresh.path, (fresh_stamp, fresh_stamp))
    stale_tmp = old_path.with_name(old_path.name + ".9.tmp")
    stale_tmp.write_bytes(PNG + b"PARTIAL")
    os.utime(stale_tmp, (old_stamp, old_stamp))
    fresh_tmp = Path(fresh.path).with_name(Path(fresh.path).name + ".1.tmp")
    fresh_tmp.write_bytes(b"in-progress")
    os.utime(fresh_tmp, (now, now))

    assert store.prune_stale() == 2
    assert store.get(old_key) is None
    assert store.keyframe("sc_hero_01", "START") is None
    assert not stale_tmp.exists()
    kept = store.get(fresh_key)
    assert kept is not None and kept.data == PNG_LARGE[:32]
    assert fresh_tmp.exists()
    record = store.keyframe("sc_hero_01", "END")
    assert record is not None and record.path == kept.path


def test_keyframe_index_drops_a_corrupt_file(tmp_path: Path) -> None:
    store = AssetCache(tmp_path)
    bible = _bible()
    start = store.key_for(_scene(), bible, "bookend", "START")
    end = store.key_for(_scene(), bible, "bookend", "END")
    store.put(
        start,
        PNG,
        kind="bookend",
        scene_id="sc_hero_01",
        role="START",
        case_bible_hash=palette_hash(bible),
    )
    store.put(end, PNG_LARGE[:64], kind="bookend", scene_id="sc_hero_01", role="END")
    record = store.keyframe("sc_hero_01", "START")
    assert record is not None
    assert record.content_sha256 == hashlib.sha256(PNG).hexdigest()
    assert record.case_bible_hash == palette_hash(bible)
    assert Path(record.path).read_bytes() == PNG
    Path(record.path).write_bytes(b"CORRUPT")
    assert store.keyframe("sc_hero_01", "START") is None
    assert store.get(start) is None
    assert store.keyframe("sc_hero_01", "END") is not None


def test_telemetry_callback_or_jsonl(tmp_path: Path) -> None:
    events: list[dict] = []
    store = AssetCache(tmp_path / "callback", telemetry=events.append)
    store.get_or_create(_scene(), _bible(), kind="bookend", role="START", producer=lambda: PNG)
    store.get_or_create(_scene(), _bible(), kind="bookend", role="START", producer=lambda: PNG)
    assert [event["event"] for event in events] == ["cache_miss", "cache_store", "cache_hit"]
    assert not (tmp_path / "callback" / "telemetry_events.jsonl").exists()

    standalone = AssetCache(tmp_path / "log")
    standalone.get_or_create(_scene(), _bible(), kind="sfx", role="HIT", producer=lambda: WAV)
    lines = (tmp_path / "log" / "telemetry_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines] == ["cache_miss", "cache_store"]


def test_concurrent_readers_see_only_complete_files(tmp_path: Path) -> None:
    store = AssetCache(tmp_path, telemetry=lambda _event: None)
    key = store.key_for(_scene(), _bible(), "bookend", "START")
    store.put(key, PNG, kind="bookend", scene_id="sc_hero_01", role="START")
    errors: list[str] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            found = store.get(key)
            if found is None or found.data not in (PNG, PNG_LARGE):
                errors.append("partial" if found is None else f"partial:{len(found.data)}")
                return

    threads = [threading.Thread(target=reader) for _ in range(8)]
    for thread in threads:
        thread.start()
    for turn in range(12):
        payload = PNG_LARGE if turn % 2 else PNG
        store.put(key, payload, kind="bookend", scene_id="sc_hero_01", role="START")
    stop.set()
    for thread in threads:
        thread.join()
    assert errors == []
    final = store.get(key)
    assert final is not None and final.data in (PNG, PNG_LARGE)


def test_concurrent_replace_hides_corrupt_bytes(tmp_path: Path) -> None:
    store = AssetCache(tmp_path, telemetry=lambda _event: None)
    key = store.key_for(_scene(), _bible(), "bookend", "END")
    slot = store.slot_path(key, "bookend")
    slot.parent.mkdir(parents=True)
    slot.write_bytes(b"CORRUPT-BYTES")
    errors: list[bytes] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            found = store.get(key)
            if found is None:
                continue
            if found.data != PNG:
                errors.append(found.data[:24])
                return

    threads = [threading.Thread(target=reader) for _ in range(6)]
    for thread in threads:
        thread.start()
    result = store.get_or_create(_scene(), _bible(), kind="bookend", role="END", producer=lambda: PNG)
    stop.set()
    for thread in threads:
        thread.join()
    assert errors == []
    assert result.data == PNG


def test_object_narration_does_not_change_the_key() -> None:
    class Spec:
        def __init__(self, narration: str) -> None:
            self.scene_id = "sc_hero_01"
            self.visual_prompt = "charcoal detective at the doorway"
            self.approved_narration_text = narration

    left = cache_key(Spec("one"), _bible(), "g1", kind="bookend", role="START")
    right = cache_key(Spec("two"), _bible(), "g1", kind="bookend", role="START")
    assert left == right
