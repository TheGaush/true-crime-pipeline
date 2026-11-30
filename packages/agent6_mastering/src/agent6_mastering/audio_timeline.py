"""Law 6 L-cut scheduler for the four documentary audio tracks.

Track 1 places narration at the voice segment's ``timeline_start_ms``.
Track 2 starts FOIA and 911 audio 600–1000 ms before the visual cut, clamped
at the origin. Track 3 holds a music bed across the whole master timeline and
ducks it under speech and evidence. Track 4 drops 48 kHz SFX on exact samples.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


L_CUT_MIN_MS = 600
L_CUT_MAX_MS = 1_000
DEFAULT_L_CUT_MS = 800
TIMELINE_TOLERANCE_MS = 1
ADJACENT_MERGE_GAP_MS = 500
SAMPLE_RATE_HZ = 48_000
MUSIC_BASE_LUFS = -22.0
MUSIC_DUCK_LUFS = -36.0
DUCK_ATTACK_MS = 80
DUCK_RELEASE_MS = 450
TWIST_PAD_MIN_MS = 450
TWIST_PAD_MAX_MS = 750

FOIA_VISUAL_ENGINES = frozenset({"FOIA_REAL_FOOTAGE", "AUDIO_EVIDENCE_CARD"})
PARTITION_KINDS = frozenset({"NARRATION", "TWIST_PAD", "FOIA_AUDIO_SLOT"})
SPEECH_KINDS = frozenset({"NARRATION", "COMMENTATOR"})
_TIME_KEYS = ("timeline_start_ms", "start_ms", "offset_ms", "at_ms")
_PAUSE_KEYS = ("deliberate_pause_ms", "pause_pad_ms")


class AudioTimelineError(ValueError):
    """The mix plan would break the master timeline or Law 6."""


@dataclass(frozen=True, slots=True)
class Track1Segment:
    """One narration, twist-pad, commentator, or explicit mute on Track 1."""

    segment_id: str
    source_segment_id: str
    segment_kind: str
    timeline_start_ms: int
    end_ms: int
    duration_ms: int
    gain: float
    audio_path: str | None = None
    commentator: bool = False


@dataclass(frozen=True, slots=True)
class Track2Clip:
    """FOIA or 911 audio placed on Track 2, including its Law 6 pre-lap."""

    scene_id: str
    visual_engine: str
    visual_start_ms: int
    visual_end_ms: int
    timeline_start_ms: int
    end_ms: int
    l_cut_ms: int
    applied_prelap_ms: int
    foia_asset_id: str | None = None
    audio_path: str | None = None
    continuous_with_previous: bool = False
    continuous_with_next: bool = False
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    deliberate_pause_ms: int = 0


@dataclass(frozen=True, slots=True)
class DuckEnvelope:
    """One music-bed duck from the base level down to the ducked level."""

    start_ms: int
    end_ms: int
    from_lufs: float
    to_lufs: float
    attack_ms: int
    release_ms: int


@dataclass(frozen=True, slots=True)
class MusicBed:
    """Track 3 bed spanning the master timeline, plus its duck envelopes."""

    start_ms: int
    end_ms: int
    base_lufs: float
    duck_lufs: float
    attack_ms: int
    release_ms: int
    envelopes: tuple[DuckEnvelope, ...]


@dataclass(frozen=True, slots=True)
class Track4Cue:
    """One sample-accurate SFX placement on the 48 kHz clock."""

    cue_id: str
    timeline_start_ms: int
    end_ms: int
    duration_ms: int
    start_sample: int
    sample_rate_hz: int
    audio_path: str | None = None


@dataclass(frozen=True, slots=True)
class AudioMixPlan:
    """Four-track mix plan locked to the scene timeline."""

    total_master_timeline_ms: int
    scene_duration_sum_ms: int
    track1: tuple[Track1Segment, ...]
    track2: tuple[Track2Clip, ...]
    track3: MusicBed
    track4: tuple[Track4Cue, ...]


@dataclass(frozen=True, slots=True)
class _Scene:
    scene_id: str
    index: int
    visual_engine: str
    visual_start_ms: int
    visual_end_ms: int
    duration_ms: int
    is_foia: bool
    l_cut_ms: int | None
    foia_asset_id: str | None
    audio_path: str | None
    active_speech: bool
    deliberate_pause_ms: int


@dataclass(frozen=True, slots=True)
class _Segment:
    segment_id: str
    source_segment_id: str
    segment_kind: str
    timeline_start_ms: int
    end_ms: int
    gain: float
    audio_path: str | None
    commentator: bool
    foia_asset_id: str | None


@dataclass(slots=True)
class _ClipDraft:
    scene_id: str
    scene_index: int
    visual_engine: str
    foia_asset_id: str | None
    audio_path: str | None
    visual_start_ms: int
    visual_end_ms: int
    timeline_start_ms: int
    end_ms: int
    l_cut_ms: int
    applied_prelap_ms: int
    continuous_with_previous: bool = False
    continuous_with_next: bool = False
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    deliberate_pause_ms: int = 0


def _integer(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        unit = " millisecond value" if label.endswith("_ms") else ""
        raise AudioTimelineError(f"{label} must be an integer{unit}")
    return value


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AudioTimelineError(f"{label} must be a non-empty string")
    return value


def _flag(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise AudioTimelineError(f"{label} must be a boolean")
    return value


def _gain(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AudioTimelineError(f"{label} must be a number from 0 to 1")
    gain = float(value)
    if gain != gain or gain < 0.0 or gain > 1.0:
        raise AudioTimelineError(f"{label} must be between 0 and 1")
    return gain


def _validate_l_cut(value: Any, label: str) -> int:
    parsed = _integer(value, label)
    if not L_CUT_MIN_MS <= parsed <= L_CUT_MAX_MS:
        raise AudioTimelineError(
            f"{label} must be between {L_CUT_MIN_MS} and {L_CUT_MAX_MS} ms"
        )
    return parsed


def _records(value: Any, label: str) -> list[Mapping[str, Any]]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise AudioTimelineError(f"{label} must be a list")
    rows: list[Mapping[str, Any]] = []
    for index, row in enumerate(value):
        if not isinstance(row, Mapping):
            raise AudioTimelineError(f"{label}[{index}] must be an object")
        rows.append(row)
    return rows


def _optional_path(row: Mapping[str, Any], *keys: str) -> str | None:
    found: str | None = None
    for key in keys:
        if key not in row or row[key] is None:
            continue
        path = _text(row[key], key)
        if found is not None and found != path:
            raise AudioTimelineError("audio paths disagree")
        found = path
    return found


def _first_int(row: Mapping[str, Any], keys: Sequence[str], label: str) -> int | None:
    present = [key for key in keys if key in row and row[key] is not None]
    if not present:
        return None
    values = [_integer(row[key], f"{label}.{key}") for key in present]
    if any(value != values[0] for value in values):
        raise AudioTimelineError(f"{label} time fields disagree")
    return values[0]


def _segment_bounds(row: Mapping[str, Any], label: str) -> tuple[int, int]:
    start = _first_int(row, ("timeline_start_ms", "start_ms"), label)
    if start is None:
        raise AudioTimelineError(f"{label} needs timeline_start_ms")
    if start < 0:
        raise AudioTimelineError(f"{label} timeline_start_ms cannot be negative")
    end = _first_int(row, ("end_ms",), label)
    duration = _first_int(row, ("duration_ms",), label)
    if end is None and duration is None:
        raise AudioTimelineError(f"{label} needs end_ms or duration_ms")
    if end is None:
        assert duration is not None
        end = start + duration
    elif duration is not None and end - start != duration:
        raise AudioTimelineError(f"{label} duration_ms does not match end_ms")
    if end <= start:
        raise AudioTimelineError(f"{label} duration must be positive")
    return start, end


def _row_is_commentator(row: Mapping[str, Any], label: str) -> bool:
    kind = row.get("segment_kind")
    if kind == "COMMENTATOR":
        flagged = False
        if "commentator" in row:
            flagged = _flag(row["commentator"], f"{label}.commentator")
            if not flagged:
                raise AudioTimelineError(f"{label} commentator flag contradicts its kind")
        return True
    if "commentator" in row and _flag(row["commentator"], f"{label}.commentator"):
        return True
    if "is_commentator" in row and _flag(row["is_commentator"], f"{label}.is_commentator"):
        return True
    role = row.get("role")
    if role is None:
        return False
    if not isinstance(role, str):
        raise AudioTimelineError(f"{label}.role must be a string")
    return role.lower() in {"commentator", "commentator_interjection"}


def _scene_bounds(row: Mapping[str, Any], scene_id: str) -> tuple[int, int]:
    start_key = next(
        (key for key in ("timing_start_ms", "visual_start_ms") if key in row),
        None,
    )
    end_key = next(
        (key for key in ("timing_end_ms", "visual_end_ms") if key in row),
        None,
    )
    if start_key is None or end_key is None:
        raise AudioTimelineError(f"{scene_id} needs both a start and an end")
    start = _integer(row[start_key], f"{scene_id}.{start_key}")
    end = _integer(row[end_key], f"{scene_id}.{end_key}")
    for key, expected in (
        ("timing_start_ms", start),
        ("visual_start_ms", start),
        ("timing_end_ms", end),
        ("visual_end_ms", end),
    ):
        if key in row and _integer(row[key], f"{scene_id}.{key}") != expected:
            raise AudioTimelineError(f"{scene_id} timeline bounds disagree")
    if "duration_ms" in row and _integer(row["duration_ms"], f"{scene_id}.duration_ms") != end - start:
        raise AudioTimelineError(f"{scene_id} duration_ms does not match its bounds")
    return start, end


def _uses_bounds(row: Mapping[str, Any]) -> bool:
    return any(
        key in row
        for key in ("timing_start_ms", "timing_end_ms", "visual_start_ms", "visual_end_ms")
    )


def _parse_scenes(scenes: Sequence[Mapping[str, Any]]) -> tuple[list[_Scene], int, int]:
    rows = _records(scenes, "scenes")
    if not rows:
        raise AudioTimelineError("at least one scene is required")
    modes = {"bounds" if _uses_bounds(row) else "duration" for row in rows}
    if len(modes) != 1:
        raise AudioTimelineError("scenes must all use durations or all use timeline bounds")
    use_bounds = modes == {"bounds"}
    parsed: list[_Scene] = []
    seen: set[str] = set()
    cursor = 0
    for index, row in enumerate(rows):
        scene_id = _text(row.get("scene_id"), f"scenes[{index}].scene_id")
        if scene_id in seen:
            raise AudioTimelineError(f"duplicate scene_id {scene_id}")
        seen.add(scene_id)
        engine = _text(row.get("visual_engine"), f"{scene_id}.visual_engine")
        if use_bounds:
            start, end = _scene_bounds(row, scene_id)
            if end <= start:
                raise AudioTimelineError(f"{scene_id} duration must be positive")
            if index == 0:
                if start < 0 or start > TIMELINE_TOLERANCE_MS:
                    raise AudioTimelineError("timeline must start at 0 ms")
            elif start - cursor > TIMELINE_TOLERANCE_MS:
                raise AudioTimelineError(f"{scene_id} leaves a gap in the scene timeline")
            elif cursor - start > TIMELINE_TOLERANCE_MS:
                raise AudioTimelineError(f"{scene_id} overlaps the previous scene")
            cursor = end
        else:
            if "duration_ms" not in row:
                raise AudioTimelineError(f"{scene_id} needs duration_ms")
            duration = _integer(row["duration_ms"], f"{scene_id}.duration_ms")
            if duration <= 0:
                raise AudioTimelineError(f"{scene_id} duration must be positive")
            start = cursor
            end = cursor + duration
            cursor = end
        is_foia = engine in FOIA_VISUAL_ENGINES
        l_cut: int | None = None
        if "l_cut_ms" in row and row["l_cut_ms"] is not None:
            l_cut = _validate_l_cut(row["l_cut_ms"], f"{scene_id}.l_cut_ms")
        pause = _first_int(row, _PAUSE_KEYS, scene_id)
        if pause is None:
            pause = 0
        elif pause < 0:
            raise AudioTimelineError(f"{scene_id} deliberate pause cannot be negative")
        if "active_speech" in row:
            active_speech = _flag(row["active_speech"], f"{scene_id}.active_speech")
        else:
            active_speech = not is_foia
        parsed.append(
            _Scene(
                scene_id=scene_id,
                index=index,
                visual_engine=engine,
                visual_start_ms=start,
                visual_end_ms=end,
                duration_ms=end - start,
                is_foia=is_foia,
                l_cut_ms=l_cut,
                foia_asset_id=_optional_path(row, "foia_asset_id") if row.get("foia_asset_id") is not None else None,
                audio_path=_optional_path(row, "audio_path"),
                active_speech=active_speech,
                deliberate_pause_ms=pause,
            )
        )
    span = parsed[-1].visual_end_ms
    duration_sum = sum(scene.duration_ms for scene in parsed)
    if abs(span - duration_sum) > TIMELINE_TOLERANCE_MS:
        raise AudioTimelineError("scene durations do not lock to the master timeline")
    return parsed, span, duration_sum


def _asset_id(row: Mapping[str, Any], label: str) -> str | None:
    if "foia_asset_id" not in row or row["foia_asset_id"] is None:
        return None
    return _text(row["foia_asset_id"], f"{label}.foia_asset_id")


def _parse_segment(row: Mapping[str, Any], label: str, *, commentator: bool) -> _Segment:
    segment_id = _text(row.get("segment_id"), f"{label}.segment_id")
    if not commentator:
        commentator = _row_is_commentator(row, label)
    elif "commentator" in row and not _flag(row["commentator"], f"{label}.commentator"):
        raise AudioTimelineError(f"{label} is listed as a commentator segment")
    kind = row.get("segment_kind", "COMMENTATOR" if commentator else "NARRATION")
    if not isinstance(kind, str):
        raise AudioTimelineError(f"{label}.segment_kind must be a string")
    start, end = _segment_bounds(row, label)
    gain = _gain(row["gain"], f"{label}.gain") if "gain" in row else 1.0
    if commentator:
        if kind not in {"NARRATION", "COMMENTATOR"}:
            raise AudioTimelineError(f"{label} commentator segment cannot be {kind}")
        kind = "COMMENTATOR"
    elif kind not in PARTITION_KINDS:
        raise AudioTimelineError(f"{label} has unsupported segment_kind {kind}")
    elif kind == "TWIST_PAD" and not TWIST_PAD_MIN_MS <= (end - start) <= TWIST_PAD_MAX_MS:
        raise AudioTimelineError(f"{label} TWIST_PAD duration must be 450-750 ms")
    audio_path = _optional_path(row, "audio_path", "path")
    if kind == "FOIA_AUDIO_SLOT" and audio_path is not None:
        raise AudioTimelineError(f"{label} FOIA_AUDIO_SLOT stays silent on Track 1")
    return _Segment(
        segment_id=segment_id,
        source_segment_id=segment_id,
        segment_kind=kind,
        timeline_start_ms=start,
        end_ms=end,
        gain=gain,
        audio_path=audio_path,
        commentator=commentator,
        foia_asset_id=_asset_id(row, label),
    )


def _parse_manifest(
    voice_manifest: Mapping[str, Any],
) -> tuple[list[_Segment], list[_Segment], int | None]:
    if not isinstance(voice_manifest, Mapping):
        raise AudioTimelineError("voice_manifest must be an object")
    rows = _records(voice_manifest.get("segments"), "segments")
    if not rows:
        raise AudioTimelineError("voice manifest requires segments")
    overlays = _records(voice_manifest.get("commentator_segments"), "commentator_segments")
    declared = _first_int(
        voice_manifest,
        ("total_master_timeline_ms", "total_master_ms"),
        "voice_manifest",
    )
    partition: list[_Segment] = []
    commentators: list[_Segment] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        segment = _parse_segment(row, f"segments[{index}]", commentator=False)
        if segment.segment_id in seen:
            raise AudioTimelineError(f"duplicate segment_id {segment.segment_id}")
        seen.add(segment.segment_id)
        if segment.commentator:
            commentators.append(segment)
        else:
            partition.append(segment)
    for index, row in enumerate(overlays):
        segment = _parse_segment(row, f"commentator_segments[{index}]", commentator=True)
        if segment.segment_id in seen:
            raise AudioTimelineError(f"duplicate segment_id {segment.segment_id}")
        seen.add(segment.segment_id)
        commentators.append(segment)
    return partition, commentators, declared


def _assert_coverage(segments: Sequence[_Segment], total_ms: int) -> None:
    ordered = sorted(segments, key=lambda segment: (segment.timeline_start_ms, segment.segment_id))
    if not ordered:
        raise AudioTimelineError("voice manifest has no timeline segments")
    if ordered[0].timeline_start_ms > TIMELINE_TOLERANCE_MS:
        raise AudioTimelineError("voice timeline must start at 0 ms")
    cursor = ordered[0].timeline_start_ms
    covered = 0
    for segment in ordered:
        if segment.timeline_start_ms - cursor > TIMELINE_TOLERANCE_MS:
            raise AudioTimelineError(f"{segment.segment_id} leaves a gap at {cursor} ms")
        if cursor - segment.timeline_start_ms > TIMELINE_TOLERANCE_MS:
            raise AudioTimelineError(f"{segment.segment_id} overlaps the previous segment")
        covered += segment.end_ms - segment.timeline_start_ms
        cursor = segment.end_ms
    if abs(cursor - total_ms) > TIMELINE_TOLERANCE_MS or abs(covered - total_ms) > TIMELINE_TOLERANCE_MS:
        raise AudioTimelineError(
            "Track 1 narration, Track 2 FOIA slots, and twist pads must equal total_master_timeline_ms"
        )


def _align_slots(slots: Sequence[_Segment], clips: Sequence[Track2Clip]) -> None:
    if not slots:
        return
    ordered = sorted(slots, key=lambda segment: (segment.timeline_start_ms, segment.segment_id))
    if len(ordered) != len(clips):
        raise AudioTimelineError("FOIA_AUDIO_SLOT count must match FOIA scenes")
    for slot, clip in zip(ordered, clips):
        if (
            slot.foia_asset_id
            and clip.foia_asset_id
            and slot.foia_asset_id != clip.foia_asset_id
        ):
            raise AudioTimelineError(
                f"{slot.segment_id} asset {slot.foia_asset_id} does not match {clip.scene_id}"
            )
        end_ok = abs(slot.end_ms - clip.end_ms) <= TIMELINE_TOLERANCE_MS
        start_ok = (
            abs(slot.timeline_start_ms - clip.timeline_start_ms) <= TIMELINE_TOLERANCE_MS
            or abs(slot.timeline_start_ms - clip.visual_start_ms) <= TIMELINE_TOLERANCE_MS
        )
        if not start_ok or not end_ok:
            raise AudioTimelineError(
                f"{slot.segment_id} is not aligned with {clip.scene_id} "
                f"(slot {slot.timeline_start_ms}-{slot.end_ms}, "
                f"L-cut {clip.timeline_start_ms}, visual {clip.visual_start_ms}-{clip.visual_end_ms})"
            )


def _check_declared_total(declared: int | None, duration_sum: int, label: str) -> None:
    if declared is None:
        return
    if abs(declared - duration_sum) > TIMELINE_TOLERANCE_MS:
        raise AudioTimelineError(
            f"{label} must equal the sum of scene durations within {TIMELINE_TOLERANCE_MS} ms"
        )


def _resolve_l_cut(scene: _Scene, override: int | None, default_l_cut_ms: int) -> int:
    if scene.l_cut_ms is not None:
        return scene.l_cut_ms
    if override is not None:
        return override
    return default_l_cut_ms


def _build_track2(
    scenes: Sequence[_Scene],
    override: int | None,
    default_l_cut_ms: int,
) -> tuple[Track2Clip, ...]:
    drafts: list[_ClipDraft] = []
    for scene in scenes:
        if not scene.is_foia:
            continue
        l_cut = _resolve_l_cut(scene, override, default_l_cut_ms)
        start = max(0, scene.visual_start_ms - l_cut)
        pause = scene.deliberate_pause_ms
        adjacent = bool(drafts) and scene.index == drafts[-1].scene_index + 1
        continuous = False
        if pause > 0 and not adjacent:
            raise AudioTimelineError(
                f"{scene.scene_id} deliberate pause only applies between back-to-back FOIA clips"
            )
        if adjacent and pause > 0:
            previous = drafts[-1]
            start = previous.visual_end_ms + pause
            previous.continuous_with_next = False
            previous.fade_out_ms = 0
        elif adjacent:
            previous = drafts[-1]
            continuous = True
            previous.continuous_with_next = True
            previous.fade_out_ms = 0
            if start > previous.end_ms:
                raise AudioTimelineError(f"{scene.scene_id} opened a gap after {previous.scene_id}")
        if start < 0 or start >= scene.visual_end_ms:
            raise AudioTimelineError(f"{scene.scene_id} audio start leaves the scene")
        applied = scene.visual_start_ms - start if start <= scene.visual_start_ms else 0
        drafts.append(
            _ClipDraft(
                scene_id=scene.scene_id,
                scene_index=scene.index,
                visual_engine=scene.visual_engine,
                foia_asset_id=scene.foia_asset_id,
                audio_path=scene.audio_path,
                visual_start_ms=scene.visual_start_ms,
                visual_end_ms=scene.visual_end_ms,
                timeline_start_ms=start,
                end_ms=scene.visual_end_ms,
                l_cut_ms=l_cut,
                applied_prelap_ms=applied,
                continuous_with_previous=continuous,
                fade_in_ms=0,
                fade_out_ms=0,
                deliberate_pause_ms=pause if adjacent else 0,
            )
        )
    return tuple(_freeze_clip(draft) for draft in drafts)


def _freeze_clip(draft: _ClipDraft) -> Track2Clip:
    return Track2Clip(
        scene_id=draft.scene_id,
        visual_engine=draft.visual_engine,
        visual_start_ms=draft.visual_start_ms,
        visual_end_ms=draft.visual_end_ms,
        timeline_start_ms=draft.timeline_start_ms,
        end_ms=draft.end_ms,
        l_cut_ms=draft.l_cut_ms,
        applied_prelap_ms=draft.applied_prelap_ms,
        foia_asset_id=draft.foia_asset_id,
        audio_path=draft.audio_path,
        continuous_with_previous=draft.continuous_with_previous,
        continuous_with_next=draft.continuous_with_next,
        fade_in_ms=draft.fade_in_ms,
        fade_out_ms=draft.fade_out_ms,
        deliberate_pause_ms=draft.deliberate_pause_ms,
    )


def _synthesized_speech(scenes: Sequence[_Scene]) -> list[_Segment]:
    segments: list[_Segment] = []
    for scene in scenes:
        if scene.is_foia or not scene.active_speech:
            continue
        segments.append(
            _Segment(
                segment_id=scene.scene_id,
                source_segment_id=scene.scene_id,
                segment_kind="NARRATION",
                timeline_start_ms=scene.visual_start_ms,
                end_ms=scene.visual_end_ms,
                gain=1.0,
                audio_path=scene.audio_path,
                commentator=False,
                foia_asset_id=None,
            )
        )
    return segments


def _split_against_windows(segment: _Segment, windows: Sequence[tuple[int, int]]) -> list[_Segment]:
    if segment.commentator:
        return [segment]
    pieces: list[tuple[int, int, float]] = [
        (segment.timeline_start_ms, segment.end_ms, segment.gain)
    ]
    for window_start, window_end in windows:
        updated: list[tuple[int, int, float]] = []
        for start, end, gain in pieces:
            if gain == 0.0 or end <= window_start or start >= window_end:
                updated.append((start, end, gain))
                continue
            if start < window_start:
                updated.append((start, window_start, gain))
            muted_start = max(start, window_start)
            muted_end = min(end, window_end)
            if muted_end > muted_start:
                updated.append((muted_start, muted_end, 0.0))
            if end > window_end:
                updated.append((window_end, end, gain))
        pieces = updated
    split: list[_Segment] = []
    for index, (start, end, gain) in enumerate(pieces):
        if end <= start:
            continue
        suffix = "" if index == 0 else f"#{index}"
        split.append(
            _Segment(
                segment_id=f"{segment.segment_id}{suffix}",
                source_segment_id=segment.source_segment_id,
                segment_kind=segment.segment_kind,
                timeline_start_ms=start,
                end_ms=end,
                gain=gain,
                audio_path=segment.audio_path,
                commentator=False,
                foia_asset_id=None,
            )
        )
    return split


def _holes(window: tuple[int, int], blocks: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    holes = [window]
    for block_start, block_end in sorted(blocks):
        updated: list[tuple[int, int]] = []
        for hole_start, hole_end in holes:
            if block_end <= hole_start or block_start >= hole_end:
                updated.append((hole_start, hole_end))
                continue
            if hole_start < block_start:
                updated.append((hole_start, min(block_start, hole_end)))
            if block_end < hole_end:
                updated.append((max(block_end, hole_start), hole_end))
        holes = [(start, end) for start, end in updated if end > start]
    return holes


def _build_track1(
    scenes: Sequence[_Scene],
    clips: Sequence[Track2Clip],
    voice_manifest: Mapping[str, Any] | None,
    total_ms: int,
) -> tuple[Track1Segment, ...]:
    if voice_manifest is None:
        partition = _synthesized_speech(scenes)
        commentators: list[_Segment] = []
    else:
        partition, commentators, _declared = _parse_manifest(voice_manifest)
        _assert_coverage(partition, total_ms)
        _align_slots(
            [segment for segment in partition if segment.segment_kind == "FOIA_AUDIO_SLOT"],
            clips,
        )
    windows = [(clip.visual_start_ms, clip.visual_end_ms) for clip in clips]
    placed: list[_Segment] = []
    for segment in partition:
        if segment.segment_kind == "FOIA_AUDIO_SLOT":
            continue
        if segment.end_ms > total_ms + TIMELINE_TOLERANCE_MS:
            raise AudioTimelineError(f"{segment.segment_id} extends past the master timeline")
        placed.extend(_split_against_windows(segment, windows))
    for segment in commentators:
        if segment.timeline_start_ms < 0 or segment.end_ms > total_ms:
            raise AudioTimelineError(f"{segment.segment_id} clips past the master timeline")
        placed.append(segment)
    for clip in clips:
        window = (clip.visual_start_ms, clip.visual_end_ms)
        blocks = [
            (segment.timeline_start_ms, segment.end_ms)
            for segment in placed
            if not segment.commentator
            and segment.end_ms > window[0]
            and segment.timeline_start_ms < window[1]
        ]
        for start, end in _holes(window, blocks):
            ident = f"{clip.scene_id}:muted" if (start, end) == window else f"{clip.scene_id}:muted:{start}"
            placed.append(
                _Segment(
                    segment_id=ident,
                    source_segment_id=ident,
                    segment_kind="NARRATION",
                    timeline_start_ms=start,
                    end_ms=end,
                    gain=0.0,
                    audio_path=None,
                    commentator=False,
                    foia_asset_id=clip.foia_asset_id,
                )
            )
    placed.sort(key=lambda segment: (segment.timeline_start_ms, segment.segment_id))
    return tuple(
        Track1Segment(
            segment_id=segment.segment_id,
            source_segment_id=segment.source_segment_id,
            segment_kind=segment.segment_kind,
            timeline_start_ms=segment.timeline_start_ms,
            end_ms=segment.end_ms,
            duration_ms=segment.end_ms - segment.timeline_start_ms,
            gain=segment.gain,
            audio_path=segment.audio_path,
            commentator=segment.commentator,
        )
        for segment in placed
    )


def _merge_windows(windows: Sequence[tuple[int, int]], total_ms: int) -> list[tuple[int, int]]:
    ordered = []
    for start, end in windows:
        start = max(0, start)
        end = min(total_ms, end)
        if end > start:
            ordered.append((start, end))
    ordered.sort()
    if not ordered:
        return []
    merged: list[list[int]] = [[ordered[0][0], ordered[0][1]]]
    for start, end in ordered[1:]:
        # Gaps under 500 ms stay ducked so adjacent FOIA does not pump the bed.
        if start - merged[-1][1] < ADJACENT_MERGE_GAP_MS:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _build_track3(
    total_ms: int,
    clips: Sequence[Track2Clip],
    segments: Sequence[Track1Segment],
) -> MusicBed:
    windows = [(clip.timeline_start_ms, clip.end_ms) for clip in clips]
    windows.extend(
        (segment.timeline_start_ms, segment.end_ms)
        for segment in segments
        if segment.gain > 0.0 and segment.segment_kind in SPEECH_KINDS
    )
    envelopes = tuple(
        DuckEnvelope(
            start_ms=start,
            end_ms=end,
            from_lufs=MUSIC_BASE_LUFS,
            to_lufs=MUSIC_DUCK_LUFS,
            attack_ms=DUCK_ATTACK_MS,
            release_ms=DUCK_RELEASE_MS,
        )
        for start, end in _merge_windows(windows, total_ms)
    )
    return MusicBed(
        start_ms=0,
        end_ms=total_ms,
        base_lufs=MUSIC_BASE_LUFS,
        duck_lufs=MUSIC_DUCK_LUFS,
        attack_ms=DUCK_ATTACK_MS,
        release_ms=DUCK_RELEASE_MS,
        envelopes=envelopes,
    )


def _build_track4(
    sfx_cues: Sequence[Mapping[str, Any]] | None,
    total_ms: int,
    sample_rate_hz: int,
) -> tuple[Track4Cue, ...]:
    rows = _records(sfx_cues, "sfx_cues")
    cues: list[Track4Cue] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        label = f"sfx_cues[{index}]"
        cue_id = _text(row.get("cue_id"), f"{label}.cue_id")
        if cue_id in seen:
            raise AudioTimelineError(f"duplicate cue_id {cue_id}")
        seen.add(cue_id)
        start = _first_int(row, _TIME_KEYS, cue_id)
        if start is None:
            raise AudioTimelineError(f"{cue_id} needs timeline_start_ms")
        duration = _integer(row["duration_ms"], f"{cue_id}.duration_ms") if "duration_ms" in row else 0
        if duration < 0:
            raise AudioTimelineError(f"{cue_id} duration cannot be negative")
        end = start + duration
        if start < 0:
            raise AudioTimelineError(f"{cue_id} starts before 0 ms")
        if start > total_ms or end > total_ms:
            raise AudioTimelineError(f"{cue_id} clips past the master timeline")
        rate = sample_rate_hz
        if "sample_rate_hz" in row and row["sample_rate_hz"] is not None:
            rate = _integer(row["sample_rate_hz"], f"{cue_id}.sample_rate_hz")
            if rate != SAMPLE_RATE_HZ:
                raise AudioTimelineError(f"{cue_id} must be {SAMPLE_RATE_HZ} Hz")
        start_sample = start * rate // 1000
        if "start_sample" in row and _integer(row["start_sample"], f"{cue_id}.start_sample") != start_sample:
            raise AudioTimelineError(f"{cue_id} start_sample is not on the {rate} Hz grid")
        cues.append(
            Track4Cue(
                cue_id=cue_id,
                timeline_start_ms=start,
                end_ms=end,
                duration_ms=duration,
                start_sample=start_sample,
                sample_rate_hz=rate,
                audio_path=_optional_path(row, "audio_path", "path", "wav_path"),
            )
        )
    cues.sort(key=lambda cue: (cue.start_sample, cue.cue_id))
    return tuple(cues)


def _overlaps(start: int, end: int, window_start: int, window_end: int) -> bool:
    return start < window_end and end > window_start


def _covered(envelopes: Sequence[DuckEnvelope], start: int, end: int) -> bool:
    if end <= start:
        return True
    cursor = start
    for envelope in envelopes:
        if envelope.end_ms <= cursor:
            continue
        if envelope.start_ms > cursor:
            return False
        cursor = max(cursor, envelope.end_ms)
        if cursor >= end:
            return True
    return cursor >= end


def _assert_plan(plan: AudioMixPlan) -> None:
    if abs(plan.total_master_timeline_ms - plan.scene_duration_sum_ms) > TIMELINE_TOLERANCE_MS:
        raise AudioTimelineError("total_master_timeline_ms drifted from the scene durations")
    bed = plan.track3
    if bed.start_ms != 0 or bed.end_ms != plan.total_master_timeline_ms:
        raise AudioTimelineError("music bed must span the master timeline")
    exclusive = [(clip.visual_start_ms, clip.visual_end_ms) for clip in plan.track2]
    for segment in plan.track1:
        if segment.timeline_start_ms < 0 or segment.end_ms < segment.timeline_start_ms:
            raise AudioTimelineError(f"{segment.segment_id} has a negative placement")
        if not 0.0 <= segment.gain <= 1.0:
            raise AudioTimelineError(f"{segment.segment_id} gain is outside 0..1")
        if segment.duration_ms != segment.end_ms - segment.timeline_start_ms:
            raise AudioTimelineError(f"{segment.segment_id} duration drifted")
        if segment.commentator:
            continue
        for window_start, window_end in exclusive:
            if _overlaps(segment.timeline_start_ms, segment.end_ms, window_start, window_end) and segment.gain != 0.0:
                raise AudioTimelineError(
                    f"{segment.segment_id} keeps gain during an exclusive Track 2 window"
                )
    for index, clip in enumerate(plan.track2):
        if clip.timeline_start_ms < 0:
            raise AudioTimelineError(f"{clip.scene_id} L-cut starts before 0 ms")
        if not L_CUT_MIN_MS <= clip.l_cut_ms <= L_CUT_MAX_MS:
            raise AudioTimelineError(f"{clip.scene_id} L-cut is outside 600-1000 ms")
        if clip.timeline_start_ms <= clip.visual_start_ms:
            expected_prelap = clip.visual_start_ms - clip.timeline_start_ms
        else:
            expected_prelap = 0
        if clip.applied_prelap_ms != expected_prelap:
            raise AudioTimelineError(f"{clip.scene_id} applied pre-lap drifted")
        if clip.deliberate_pause_ms == 0:
            expected_start = max(0, clip.visual_start_ms - clip.l_cut_ms)
            if clip.timeline_start_ms != expected_start:
                raise AudioTimelineError(f"{clip.scene_id} is not {clip.l_cut_ms} ms before the visual cut")
        else:
            if index == 0:
                raise AudioTimelineError(f"{clip.scene_id} pause has no previous FOIA clip")
            previous = plan.track2[index - 1]
            if clip.timeline_start_ms - previous.end_ms != clip.deliberate_pause_ms:
                raise AudioTimelineError(f"{clip.scene_id} pause pad is not continuous silence")
            if clip.continuous_with_previous or previous.continuous_with_next:
                raise AudioTimelineError(f"{clip.scene_id} pause was marked continuous")
        if clip.continuous_with_previous:
            previous = plan.track2[index - 1]
            if clip.timeline_start_ms > previous.end_ms:
                raise AudioTimelineError(f"{clip.scene_id} left a silence gap after {previous.scene_id}")
            if clip.fade_in_ms != 0 or previous.fade_out_ms != 0:
                raise AudioTimelineError(f"{clip.scene_id} double-fades a back-to-back FOIA join")
        if not _covered(bed.envelopes, clip.timeline_start_ms, clip.end_ms):
            raise AudioTimelineError(f"{clip.scene_id} is missing a music duck")
    for segment in plan.track1:
        if segment.gain <= 0.0 or segment.segment_kind not in SPEECH_KINDS:
            continue
        if not _covered(bed.envelopes, segment.timeline_start_ms, segment.end_ms):
            raise AudioTimelineError(f"{segment.segment_id} speech is missing a music duck")
    for cue in plan.track4:
        if cue.sample_rate_hz != SAMPLE_RATE_HZ:
            raise AudioTimelineError(f"{cue.cue_id} is not on the 48 kHz clock")
        if cue.start_sample != cue.timeline_start_ms * cue.sample_rate_hz // 1000:
            raise AudioTimelineError(f"{cue.cue_id} is not sample-accurate")
        if cue.timeline_start_ms < 0 or cue.end_ms > plan.total_master_timeline_ms:
            raise AudioTimelineError(f"{cue.cue_id} clips the master timeline")


class AudioTimelineScheduler:
    """Build a 4-track Law 6 mix plan from scenes, voice segments, and SFX cues."""

    def __init__(
        self,
        *,
        default_l_cut_ms: int = DEFAULT_L_CUT_MS,
        sample_rate_hz: int = SAMPLE_RATE_HZ,
    ) -> None:
        self.default_l_cut_ms = _validate_l_cut(default_l_cut_ms, "default_l_cut_ms")
        if isinstance(sample_rate_hz, bool) or sample_rate_hz != SAMPLE_RATE_HZ:
            raise AudioTimelineError(f"sample_rate_hz must be {SAMPLE_RATE_HZ}")
        self.sample_rate_hz = SAMPLE_RATE_HZ

    def build(
        self,
        scenes: Sequence[Mapping[str, Any]],
        sfx_cues: Sequence[Mapping[str, Any]] | None = None,
        voice_manifest: Mapping[str, Any] | None = None,
        *,
        l_cut_ms: int | None = None,
        total_master_timeline_ms: int | None = None,
    ) -> AudioMixPlan:
        """Return the narration, evidence, music, and SFX plan for ``scenes``."""
        parsed, span, duration_sum = _parse_scenes(scenes)
        if l_cut_ms is not None:
            l_cut_ms = _validate_l_cut(l_cut_ms, "l_cut_ms")
        if total_master_timeline_ms is not None:
            total_master_timeline_ms = _integer(total_master_timeline_ms, "total_master_timeline_ms")
        _check_declared_total(total_master_timeline_ms, duration_sum, "total_master_timeline_ms")
        manifest_total: int | None = None
        if voice_manifest is not None:
            if not isinstance(voice_manifest, Mapping):
                raise AudioTimelineError("voice_manifest must be an object")
            manifest_total = _first_int(
                voice_manifest,
                ("total_master_timeline_ms", "total_master_ms"),
                "voice_manifest",
            )
            _check_declared_total(manifest_total, duration_sum, "voice manifest total")
        track2 = _build_track2(parsed, l_cut_ms, self.default_l_cut_ms)
        track1 = _build_track1(parsed, track2, voice_manifest, span)
        plan = AudioMixPlan(
            total_master_timeline_ms=span,
            scene_duration_sum_ms=duration_sum,
            track1=track1,
            track2=track2,
            track3=_build_track3(span, track2, track1),
            track4=_build_track4(sfx_cues, span, self.sample_rate_hz),
        )
        _assert_plan(plan)
        return plan

    def schedule(
        self,
        scenes: Sequence[Mapping[str, Any]],
        sfx_cues: Sequence[Mapping[str, Any]] | None = None,
        voice_manifest: Mapping[str, Any] | None = None,
        *,
        l_cut_ms: int | None = None,
        total_master_timeline_ms: int | None = None,
    ) -> AudioMixPlan:
        """Schedule the mix. Same plan as ``build``."""
        return self.build(
            scenes,
            sfx_cues,
            voice_manifest,
            l_cut_ms=l_cut_ms,
            total_master_timeline_ms=total_master_timeline_ms,
        )


def schedule(
    scenes: Sequence[Mapping[str, Any]],
    sfx_cues: Sequence[Mapping[str, Any]] | None = None,
    voice_manifest: Mapping[str, Any] | None = None,
    *,
    l_cut_ms: int = DEFAULT_L_CUT_MS,
    total_master_timeline_ms: int | None = None,
) -> AudioMixPlan:
    """Build a mix plan with the default 800 ms L-cut unless ``l_cut_ms`` is set."""
    return AudioTimelineScheduler(default_l_cut_ms=l_cut_ms).build(
        scenes,
        sfx_cues,
        voice_manifest,
        total_master_timeline_ms=total_master_timeline_ms,
    )


__all__ = [
    "ADJACENT_MERGE_GAP_MS",
    "AudioMixPlan",
    "AudioTimelineError",
    "AudioTimelineScheduler",
    "DEFAULT_L_CUT_MS",
    "DUCK_ATTACK_MS",
    "DUCK_RELEASE_MS",
    "DuckEnvelope",
    "FOIA_VISUAL_ENGINES",
    "L_CUT_MAX_MS",
    "L_CUT_MIN_MS",
    "MUSIC_BASE_LUFS",
    "MUSIC_DUCK_LUFS",
    "MusicBed",
    "SAMPLE_RATE_HZ",
    "TIMELINE_TOLERANCE_MS",
    "Track1Segment",
    "Track2Clip",
    "Track4Cue",
    "schedule",
]
