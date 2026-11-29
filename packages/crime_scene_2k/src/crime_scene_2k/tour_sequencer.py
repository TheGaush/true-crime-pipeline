"""Frame-exact multi-anchor still tours.

A tour's frame count is ``round(duration_sec * 30)``. Holds lock onto
narration word cues, dwells breathe by 1.5%, and opposite-corner
travels dip through a 1.15x apex. Peak zoom stays at or under 3.8.
The on-main Lanczos renderer only interpolates one waypoint pair, so
this module plans the tour and writes the grade record without
encoding an MP4.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

FPS = 30
ZOOM_MAX = 3.8
ZOOM_FLOOR = 1.0
PUSH_END = 1.18
BREATH = 0.015
TRAVEL_DEFAULT = 1.2
TRAVEL_LO = 0.9
TRAVEL_HI = 1.6
EARLY_LO = 0.45
EARLY_HI = 2.0
APEX_ZOOM = 1.15
OPPOSITE_SPAN = 0.75
GRADE_SCHEMA = "scene_grade_manifest.v1"


class TourError(ValueError):
    pass


@dataclass(frozen=True)
class WordStamp:
    word: str
    start_sec: float
    end_sec: float | None = None


@dataclass(frozen=True)
class VoiceSegment:
    words: tuple[WordStamp, ...]
    kind: str = "NARRATION"
    start_sec: float = 0.0


@dataclass(frozen=True)
class Anchor:
    x_px: float
    y_px: float
    zoom: float = 2.4
    anchor_id: str = ""
    cue_phrase: str = ""
    col: str = ""
    row: int = 0


TourAnchor = Anchor


@dataclass(frozen=True)
class SceneSpec:
    duration_sec: float
    anchors: tuple[Anchor, ...] = ()
    words: tuple[WordStamp, ...] = ()
    voice_segments: tuple[VoiceSegment, ...] = ()
    scene_id: str = "still-tour"
    width: int = 2560
    height: int = 1440
    episode_id: str = ""
    still_asset_id: str = ""


@dataclass(frozen=True)
class TourFrame:
    index: int
    t_sec: float
    cx: float
    cy: float
    zoom: float
    anchor_index: int | None
    kind: str


@dataclass(frozen=True)
class TourSegment:
    kind: str
    start_frame: int
    end_frame: int
    anchor_index: int | None
    hold_start: float | None
    hold_end: float | None
    apex_zoom: float | None = None

    @property
    def frame_count(self) -> int:
        return self.end_frame - self.start_frame


@dataclass(frozen=True)
class TourPlan:
    frames: tuple[TourFrame, ...]
    segments: tuple[TourSegment, ...]
    duration_sec: float
    scene_id: str = "still-tour"
    episode_id: str = ""
    still_asset_id: str = ""

    @property
    def nb_frames(self) -> int:
        return len(self.frames)

    @property
    def peak_zoom(self) -> float:
        return max(frame.zoom for frame in self.frames)


@dataclass(frozen=True)
class _Stop:
    x: float
    y: float
    zoom: float
    anchor_index: int | None


class SpatialTourSequencer:
    def sequence(self, scene: SceneSpec | dict) -> TourPlan:
        spec = scene_from_dict(scene) if isinstance(scene, dict) else scene
        _require_scene(spec)
        total = int(round(spec.duration_sec * FPS))
        if total < 1:
            raise TourError("duration_sec rounds to zero frames")
        words = _scene_words(spec)
        if not spec.anchors:
            frames, segments = _push(total, spec.width / 2.0, spec.height / 2.0)
        else:
            frames, segments = _anchored(spec, words, total)
        _require_clock(frames, segments, total)
        return TourPlan(
            tuple(frames),
            tuple(segments),
            spec.duration_sec,
            spec.scene_id,
            spec.episode_id,
            spec.still_asset_id,
        )

    def grade_record(self, plan: TourPlan, mp4_relpath: str | None = None) -> dict:
        return _grade_document([plan], {plan.scene_id: mp4_relpath} if mp4_relpath else None)

    def write_grade_manifest(
        self,
        path: str | Path,
        plan: TourPlan | list[TourPlan] | tuple[TourPlan, ...],
        mp4_relpath: str | None = None,
    ) -> dict:
        plans = [plan] if isinstance(plan, TourPlan) else list(plan)
        if not plans:
            raise TourError("no tour to record")
        target = Path(path)
        existing = _read_manifest(target)
        incoming = _grade_document(plans, None if mp4_relpath is None else {plans[0].scene_id: mp4_relpath})
        merged = _merge_manifest(existing, incoming)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf8")
        return merged


def plan_tour(
    duration_sec: float,
    anchors: list[Anchor],
    width: int = 2560,
    height: int = 1440,
    cue_sec: float | None = None,
) -> TourPlan:
    built: list[Anchor] = []
    for index, anchor in enumerate(anchors):
        phrase = anchor.cue_phrase
        if index == 0 and cue_sec is not None and not phrase:
            phrase = "clue"
        built.append(
            Anchor(
                anchor.x_px,
                anchor.y_px,
                anchor.zoom,
                anchor.anchor_id or f"a{index}",
                phrase,
                anchor.col,
                anchor.row,
            )
        )
    words: list[WordStamp] = []
    if cue_sec is not None and built:
        words.append(WordStamp(built[0].cue_phrase or "clue", float(cue_sec)))
    scene = SceneSpec(duration_sec, tuple(built), tuple(words), width=width, height=height)
    return SpatialTourSequencer().sequence(scene)


def scene_from_dict(data: dict) -> SceneSpec:
    if "duration_sec" in data:
        duration = float(data["duration_sec"])
    elif "duration_ms" in data:
        duration = float(data["duration_ms"]) / 1000.0
    else:
        raise TourError("scene is missing duration_sec")
    anchors = tuple(_anchor_from_dict(item, index) for index, item in enumerate(data.get("anchors") or []))
    words = tuple(_word_from_dict(item, 0.0) for item in data.get("words") or [])
    segments = tuple(_segment_from_dict(item) for item in data.get("voice_segments") or [])
    return SceneSpec(
        duration,
        anchors,
        words,
        segments,
        str(data.get("scene_id") or "still-tour"),
        int(data.get("width") or 2560),
        int(data.get("height") or 1440),
        str(data.get("episode_id") or ""),
        str(data.get("still_asset_id") or ""),
    )


def _anchored(spec: SceneSpec, words: tuple[WordStamp, ...], total: int) -> tuple[list[TourFrame], list[TourSegment]]:
    cues = [_cue_second(anchor, words) for anchor in spec.anchors]
    wide = _wide_zoom(cues[0] if cues else None)
    stops = [_Stop(spec.width / 2.0, spec.height / 2.0, wide, None)]
    for index, anchor in enumerate(spec.anchors):
        stops.append(_Stop(anchor.x_px, anchor.y_px, _clamp_zoom(anchor.zoom), index))
    holds, travels = _schedule(total, cues)
    apexes = [
        _apex(stops[index], stops[index + 1], spec.width, spec.height) for index in range(len(travels))
    ]
    segments = _layout(holds, travels, apexes)
    frames = _sample(segments, stops, holds, travels, spec.width, spec.height)
    return frames, segments


def _schedule(total: int, cues: list[float | None]) -> tuple[list[int], list[int]]:
    if all(cue is None for cue in cues):
        return _even_counts(total, len(cues))
    desired = _resolve_arrivals(total, cues)
    travels: list[int] = []
    arrivals: list[int] = []
    prev = 0
    for target in desired:
        travel, arrival = _place_hop(prev, target)
        travels.append(travel)
        arrivals.append(arrival)
        prev = arrival
    if arrivals and arrivals[-1] > total:
        travels, arrivals = _pull_inside(total, travels, arrivals)
    holds = _holds_from_arrivals(total, travels, arrivals)
    if any(hold < 0 for hold in holds) or any(travel <= 0 for travel in travels):
        raise TourError("segment frames drifted from the scene clock")
    if sum(holds) + sum(travels) != total:
        raise TourError("segment frames drifted from the scene clock")
    return holds, travels


def _place_hop(prev: int, target: int) -> tuple[int, int]:
    normal_lo, normal_hi = _frames(TRAVEL_LO), _frames(TRAVEL_HI)
    early_lo, early_hi = _frames(EARLY_LO), _frames(EARLY_HI)
    preferred = min(normal_hi, max(normal_lo, _frames(TRAVEL_DEFAULT)))
    gap = target - prev
    if gap >= normal_lo:
        travel = preferred if gap >= preferred else min(normal_hi, gap)
        return travel, target
    if gap >= early_lo:
        return min(early_hi, gap), target
    return early_lo, prev + early_lo


def _pull_inside(total: int, travels: list[int], arrivals: list[int]) -> tuple[list[int], list[int]]:
    """Keep a pathological late cue from running past the scene clock."""
    travels = list(travels)
    arrivals = list(arrivals)
    overflow = arrivals[-1] - total
    early_lo = _frames(EARLY_LO)
    for index in range(len(travels) - 1, -1, -1):
        if overflow <= 0:
            break
        cut = min(overflow, max(0, travels[index] - early_lo))
        travels[index] -= cut
        for later in range(index, len(arrivals)):
            arrivals[later] -= cut
        overflow -= cut
    if arrivals[-1] > total:
        raise TourError("cues do not fit inside the scene")
    return travels, arrivals


def _holds_from_arrivals(total: int, travels: list[int], arrivals: list[int]) -> list[int]:
    holds = [arrivals[0] - travels[0]]
    for index in range(1, len(arrivals)):
        holds.append(arrivals[index] - arrivals[index - 1] - travels[index])
    holds.append(total - arrivals[-1])
    return holds


def _resolve_arrivals(total: int, cues: list[float | None]) -> list[int]:
    count = len(cues)
    desired: list[int | None] = [None if cue is None else min(total - 1, max(0, _frames(cue))) for cue in cues]
    known = [index for index, frame in enumerate(desired) if frame is not None]
    if not known:
        raise TourError("missing cue")
    first = known[0]
    for step in range(first):
        span_end = int(desired[first])
        desired[step] = int(round((step + 1) / (first + 1) * span_end))
    for left, right in zip(known, known[1:]):
        start = int(desired[left])
        end = int(desired[right])
        span = right - left
        for step in range(1, span):
            desired[left + step] = int(round(start + (end - start) * step / span))
    last = known[-1]
    for step, index in enumerate(range(last + 1, count), start=1):
        start = int(desired[last])
        desired[index] = int(round(start + (total - start) * step / (count - last + 1)))
    return [int(frame) for frame in desired]


def _even_counts(total: int, anchors: int) -> tuple[list[int], list[int]]:
    lo = _frames(TRAVEL_LO)
    preferred = _frames(TRAVEL_DEFAULT)
    travels = [preferred] * anchors
    while sum(travels) + anchors + 1 > total and any(item > lo for item in travels):
        index = max(range(anchors), key=lambda item: travels[item])
        travels[index] -= 1
    while sum(travels) > total and any(item > 1 for item in travels):
        index = max(range(anchors), key=lambda item: travels[item])
        travels[index] -= 1
    if sum(travels) > total:
        raise TourError("duration cannot fit the anchor travels")
    return _split(total - sum(travels), anchors + 1), travels


def _layout(holds: list[int], travels: list[int], apexes: list[float | None]) -> list[TourSegment]:
    segments: list[TourSegment] = []
    frame = 0
    for index, hold in enumerate(holds):
        if hold > 0:
            segments.append(
                TourSegment(
                    "hold",
                    frame,
                    frame + hold,
                    None if index == 0 else index - 1,
                    frame / FPS,
                    (frame + hold) / FPS,
                    None,
                )
            )
            frame += hold
        if index < len(travels) and travels[index] > 0:
            segments.append(
                TourSegment(
                    "travel",
                    frame,
                    frame + travels[index],
                    index,
                    None,
                    None,
                    apexes[index],
                )
            )
            frame += travels[index]
    return segments


def _sample(
    segments: list[TourSegment],
    stops: list[_Stop],
    holds: list[int],
    travels: list[int],
    width: int,
    height: int,
) -> list[TourFrame]:
    frames: list[TourFrame] = []
    travel_ordinal = 0
    for segment in segments:
        if segment.kind == "hold":
            stop = stops[0 if segment.anchor_index is None else segment.anchor_index + 1]
            for local in range(segment.frame_count):
                cx, cy, zoom = _breathe(local, segment.frame_count, stop, width, height)
                frames.append(_frame(len(frames), cx, cy, zoom, stop.anchor_index, "hold"))
            continue
        src = stops[travel_ordinal]
        dst = stops[travel_ordinal + 1]
        include_start = holds[travel_ordinal] == 0
        include_end = holds[travel_ordinal + 1] == 0
        for step in range(segment.frame_count):
            progress = _progress(step, segment.frame_count, include_start, include_end)
            frames.append(_blend(len(frames), src, dst, progress, segment.apex_zoom))
        travel_ordinal += 1
    if travel_ordinal != len(travels):
        raise TourError("travel segments drifted")
    return frames


def _push(total: int, cx: float, cy: float) -> tuple[list[TourFrame], list[TourSegment]]:
    frames = []
    for index in range(total):
        progress = 0.0 if total == 1 else index / (total - 1)
        zoom = ZOOM_FLOOR + (PUSH_END - ZOOM_FLOOR) * progress
        frames.append(_frame(index, cx, cy, zoom, None, "push"))
    segment = TourSegment("push", 0, total, None, 0.0, total / FPS, None)
    return frames, [segment]


def _blend(index: int, src: _Stop, dst: _Stop, progress: float, apex: float | None) -> TourFrame:
    eased = _smoother(progress)
    zoom = src.zoom + (dst.zoom - src.zoom) * eased
    if apex is not None:
        dip = 4.0 * eased * (1.0 - eased)
        zoom = zoom * (1.0 - dip) + apex * dip
    return _frame(
        index,
        src.x + (dst.x - src.x) * eased,
        src.y + (dst.y - src.y) * eased,
        _limit_zoom(zoom),
        None,
        "travel",
    )


def _breathe(local: int, count: int, stop: _Stop, width: int, height: int) -> tuple[float, float, float]:
    if count <= 1:
        return stop.x, stop.y, stop.zoom
    progress = local / (count - 1)
    envelope = math.sin(math.pi * progress)
    room = ZOOM_MAX / stop.zoom - 1.0
    amp = min(BREATH, max(0.0, room))
    zoom = _limit_zoom(stop.zoom * (1.0 + amp * envelope))
    crop_w = width / stop.zoom
    crop_h = crop_w * 9.0 / 16.0
    cx = _clamp(stop.x + envelope * BREATH * crop_w, 0.0, float(width))
    cy = _clamp(stop.y + envelope * BREATH * crop_h, 0.0, float(height))
    return cx, cy, zoom


def _apex(src: _Stop, dst: _Stop, width: int, height: int) -> float | None:
    span = math.hypot((dst.x - src.x) / width, (dst.y - src.y) / height)
    if span < OPPOSITE_SPAN or min(src.zoom, dst.zoom) <= APEX_ZOOM + 0.05:
        return None
    return APEX_ZOOM


def _wide_zoom(first_cue: float | None) -> float:
    if first_cue is None or first_cue >= TRAVEL_LO:
        return ZOOM_FLOOR
    closeness = (TRAVEL_LO - max(0.0, first_cue)) / TRAVEL_LO
    return _limit_zoom(ZOOM_FLOOR + 0.40 * closeness)


def _cue_second(anchor: Anchor, words: tuple[WordStamp, ...]) -> float | None:
    if not anchor.cue_phrase.strip():
        return None
    start = _phrase_start(words, anchor.cue_phrase)
    if start is None:
        raise TourError(f"cue phrase not in voice words: {anchor.cue_phrase}")
    return start


def _phrase_start(words: tuple[WordStamp, ...], phrase: str) -> float | None:
    want = _tokens(phrase)
    if not want:
        return None
    flat: list[tuple[str, int]] = []
    for index, word in enumerate(words):
        for token in _tokens(word.word):
            flat.append((token, index))
    for start in range(len(flat) - len(want) + 1):
        if [flat[start + offset][0] for offset in range(len(want))] == want:
            return words[flat[start][1]].start_sec
    return None


def _scene_words(spec: SceneSpec) -> tuple[WordStamp, ...]:
    words = list(spec.words)
    for segment in spec.voice_segments:
        for word in segment.words:
            end = None if word.end_sec is None else word.end_sec + segment.start_sec
            words.append(WordStamp(word.word, word.start_sec + segment.start_sec, end))
    return tuple(words)


def _grade_document(plans: list[TourPlan], paths: dict[str, str | None] | None) -> dict:
    scenes = []
    for plan in plans:
        relpath = None if paths is None else paths.get(plan.scene_id)
        if relpath is None:
            relpath = f"{plan.scene_id}.mp4"
        scenes.append(
            {
                "scene_id": plan.scene_id,
                "episode_id": plan.episode_id,
                "still_asset_id": plan.still_asset_id,
                "visual_engine": "STILL_2K_PANZOOM",
                "motif_component": "Illustrative2KPanZoom",
                "apply_grade": True,
                "apply_grain": True,
                "needs_grade": True,
                "is_foia": False,
                "exempt_from_grain": False,
                "remotion_grain_applied": False,
                "remotion_vignette_applied": False,
                "paper_grain": 0,
                "vignette": 0,
                "grain_phase": None,
                "cfr": "30/1",
                "fps": FPS,
                "nb_frames": plan.nb_frames,
                "duration_sec": plan.duration_sec,
                "duration_frames": plan.nb_frames,
                "peak_zoom": plan.peak_zoom,
                "mp4_relpath": relpath,
            }
        )
    return {
        "schema": GRADE_SCHEMA,
        "contract_version": "v4",
        "fps": FPS,
        "width": 1920,
        "height": 1080,
        "grade_owner": "agent6_single_pass",
        "single_grade_pass": True,
        "paper_grain": 0,
        "vignette": 0,
        "remotion_grain_applied": False,
        "remotion_vignette_applied": False,
        "scenes": scenes,
    }


def _merge_manifest(existing: dict | None, incoming: dict) -> dict:
    if not existing:
        return incoming
    merged = dict(existing)
    merged["schema"] = GRADE_SCHEMA
    merged["paper_grain"] = 0
    merged["vignette"] = 0
    merged["remotion_grain_applied"] = False
    merged["remotion_vignette_applied"] = False
    current = list(merged.get("scenes") or [])
    for scene in incoming["scenes"]:
        current = [item for item in current if item.get("scene_id") != scene["scene_id"]]
        current.append(scene)
    merged["scenes"] = current
    return merged


def _read_manifest(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf8"))
    except json.JSONDecodeError as exc:
        raise TourError(f"grade manifest is not valid JSON: {path}") from exc
    if not isinstance(loaded, dict):
        raise TourError("grade manifest must be an object")
    return loaded


def _anchor_from_dict(raw: dict, index: int) -> Anchor:
    zoom = raw.get("zoom", raw.get("target_zoom", 2.4))
    return Anchor(
        float(raw["x_px"]),
        float(raw["y_px"]),
        float(zoom),
        str(raw.get("anchor_id") or f"a{index}"),
        str(raw.get("cue_phrase") or raw.get("phrase") or ""),
        str(raw.get("col") or ""),
        int(raw.get("row") or 0),
    )


def _segment_from_dict(raw: dict) -> VoiceSegment:
    origin = float(raw.get("start_sec") or 0.0)
    if "start_ms" in raw and "start_sec" not in raw:
        origin = float(raw["start_ms"]) / 1000.0
    words = tuple(_word_from_dict(item, 0.0) for item in raw.get("words") or [])
    return VoiceSegment(words, str(raw.get("kind") or "NARRATION"), origin)


def _word_from_dict(raw: dict, origin_sec: float) -> WordStamp:
    if "start_sec" in raw:
        start = float(raw["start_sec"]) + origin_sec
    elif "start_ms" in raw:
        start = float(raw["start_ms"]) / 1000.0 + origin_sec
    elif "start" in raw:
        start = float(raw["start"]) + origin_sec
    else:
        raise TourError("word is missing a timestamp")
    end = None
    if "end_sec" in raw:
        end = float(raw["end_sec"]) + origin_sec
    elif "end_ms" in raw:
        end = float(raw["end_ms"]) / 1000.0 + origin_sec
    return WordStamp(str(raw.get("word") or raw.get("text") or ""), start, end)


def _require_scene(spec: SceneSpec) -> None:
    if not math.isfinite(spec.duration_sec) or spec.duration_sec <= 0:
        raise TourError("duration_sec must be positive")
    if spec.width <= 0 or spec.height <= 0:
        raise TourError("still size must be positive")
    for index, anchor in enumerate(spec.anchors):
        if not math.isfinite(anchor.x_px) or not math.isfinite(anchor.y_px):
            raise TourError(f"anchor {index} coordinates must be finite")
        if not math.isfinite(anchor.zoom) or anchor.zoom <= 0:
            raise TourError(f"anchor {index} zoom must be positive")


def _require_clock(frames: list[TourFrame], segments: list[TourSegment], total: int) -> None:
    if len(frames) != total or sum(segment.frame_count for segment in segments) != total:
        raise TourError("segment frames drifted from the scene clock")
    if any(frame.index != index for index, frame in enumerate(frames)):
        raise TourError("frame indexes drifted")
    if any(frame.zoom > ZOOM_MAX + 1e-9 for frame in frames):
        raise TourError("zoom exceeded 3.8")


def _frame(index: int, cx: float, cy: float, zoom: float, anchor_index: int | None, kind: str) -> TourFrame:
    return TourFrame(index, index / FPS, cx, cy, _limit_zoom(zoom), anchor_index, kind)


def _progress(step: int, count: int, include_start: bool, include_end: bool) -> float:
    if count <= 1:
        if include_start and include_end:
            return 0.0
        if include_start:
            return 0.0
        if include_end:
            return 1.0
        return 0.5
    if include_start and include_end:
        return step / (count - 1)
    if include_start:
        return step / count
    if include_end:
        return (step + 1) / count
    return (step + 1) / (count + 1)


def _smoother(progress: float) -> float:
    value = min(1.0, max(0.0, progress))
    return value * value * value * (value * (value * 6.0 - 15.0) + 10.0)


def _split(total: int, parts: int) -> list[int]:
    if parts <= 0:
        return []
    if total < 0:
        raise TourError("hold budget went negative")
    base = total // parts
    extra = total % parts
    return [base + (1 if index >= parts - extra else 0) for index in range(parts)]


def _frames(seconds: float) -> int:
    return int(round(seconds * FPS))


def _clamp_zoom(zoom: float) -> float:
    return _limit_zoom(max(ZOOM_FLOOR, zoom))


def _limit_zoom(zoom: float) -> float:
    return min(ZOOM_MAX, max(ZOOM_FLOOR, zoom))


def _clamp(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def _tokens(text: str) -> list[str]:
    cleaned = "".join(ch.lower() if ch.isalnum() or ch.isspace() else " " for ch in text)
    return [part for part in cleaned.split() if part]
