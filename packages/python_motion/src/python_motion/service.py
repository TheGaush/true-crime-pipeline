"""Unified motion-asset API and command line.

Bookends, the Law 12 validator, procedural SFX, trajectories, the animatic,
and the asset cache are imported from this package. The adversarial gauntlet
is not a library on main, so that hook is a stub. Paths in the report use
forward slashes. A failed safety check is a non-zero exit. Nothing here
calls a paid provider.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from python_motion.animatic_builder import AnimaticError, build_animatic
from python_motion.asset_cache import AssetCache, CacheStorageError, palette_hash
from python_motion.bookend_generator import (
    FIRST_AND_LAST_FRAME,
    TEXT_TO_VIDEO,
    BookendError,
    BookendGenerator,
    BookendRequest,
    BookendSafetyError,
)
from python_motion.safety_validator import ImageSafetyVerdict, InputImageSafetyValidator
from python_motion.sfx_synth import (
    DEFAULT_DURATION_MS,
    SAMPLE_RATE_HZ,
    SfxRequest,
    SfxSynthError,
    SfxSynthesizer,
    resolve_cue,
)
from python_motion.trajectory_engine import TrajectoryError, TrajectoryRenderer, TrajectoryRequest

_DEFAULT_BIBLE = {
    "ink_hex": "#1B1B1D",
    "paper_bg_hex": "#E9E2D2",
    "slate_hex": "#3A4F66",
    "amber_hex": "#B8860B",
}
_GAUNTLET_REASON = (
    "python_motion.gauntlet is not on main. "
    "The adversarial gauntlet is not imported or copied."
)


class MotionServiceError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class BuildRequest(BaseModel):
    """CLI and Python inputs for one offline build.

    Positional arguments match ``BuildRequest(manifest, out_dir, only_sfx, only_bookends, animatic)``.
    """

    model_config = ConfigDict(extra="forbid")

    manifest_path: str
    out_dir: str
    only_sfx: bool = False
    only_bookends: bool = False
    animatic: bool = False

    def __init__(
        self,
        manifest_path: str,
        out_dir: str,
        only_sfx: bool = False,
        only_bookends: bool = False,
        animatic: bool = False,
    ) -> None:
        super().__init__(
            manifest_path=manifest_path,
            out_dir=out_dir,
            only_sfx=only_sfx,
            only_bookends=only_bookends,
            animatic=animatic,
        )


class ManifestDocument(BaseModel):
    """Loose manifest boundary. Scene dicts stay intact for the generators."""

    model_config = ConfigDict(extra="allow")

    episode_id: str | None = None
    scenes: list[dict[str, Any]] | None = None
    scene_plans: list[dict[str, Any]] | None = None
    sfx_cues: list[dict[str, Any]] | None = None
    case_bible: dict[str, Any] | str | None = None
    case_bible_hash: str | None = None


class VerdictModel(BaseModel):
    """JSON shape of ``ImageSafetyVerdict``."""

    model_config = ConfigDict(extra="forbid")

    passed: bool
    violations: list[str]
    red_pixel_pct: float
    skin_pixel_pct: float


class BookendAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_id: str
    prompt_mode: str
    start_frame: str | None
    end_frame: str | None
    start_sha256: str | None
    end_sha256: str | None
    safety_passed: bool
    verdict: VerdictModel
    start_verdict: VerdictModel | None = None
    end_verdict: VerdictModel | None = None


class SfxAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cue_type: str
    requested: str
    path: str
    sha256: str
    sample_rate_hz: int
    cue_id: str | None = None


class TrajectoryAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_id: str
    path: str
    nb_frames: int


class AnimaticAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mp4: str
    pacing: str
    total_duration_sec: float
    mux_skipped: bool = False


class GauntletStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(pattern="^stub$")
    reason: str


class MotionAssetsReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    episode_id: str
    bookends: list[BookendAsset]
    sfx: list[SfxAsset]
    trajectories: list[TrajectoryAsset]
    animatic: AnimaticAsset | None
    ok: bool
    spend_usd: float
    remote_calls: int
    gauntlet: GauntletStatus


class MotionAssetService:
    def build(
        self,
        manifest_path: str,
        out_dir: str,
        only_sfx: bool = False,
        only_bookends: bool = False,
        animatic: bool = False,
    ) -> dict[str, Any]:
        return build_assets(
            BuildRequest(
                manifest_path=manifest_path,
                out_dir=out_dir,
                only_sfx=only_sfx,
                only_bookends=only_bookends,
                animatic=animatic,
            )
        )


def gauntlet_status() -> dict[str, str]:
    """Stub for Task 140. There is no gauntlet module on main to import."""

    return {"status": "stub", "reason": _GAUNTLET_REASON}


def build_assets(request: BuildRequest) -> dict[str, Any]:
    if request.only_sfx and request.only_bookends:
        raise MotionServiceError("FLAGS", "only-sfx and only-bookends cannot be combined")
    manifest = _load_manifest(request.manifest_path)
    out = Path(request.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    bible = _case_bible(manifest)
    cache = AssetCache(out / "asset-cache")
    do_bookends = not request.only_sfx
    do_sfx = not request.only_bookends
    do_rest = not request.only_sfx and not request.only_bookends
    bookends: list[dict[str, Any]] = []
    if do_bookends:
        bookends = _bookends(manifest, out / "bookends", cache, bible)
    sfx = _sfx(manifest, out / "sfx", cache, bible) if do_sfx else []
    trajectories = _trajectories(manifest, out / "trajectories") if do_rest else []
    animatic = _animatic(manifest, out / "animatic") if request.animatic and do_rest else None
    ok = all(row["safety_passed"] for row in bookends)
    report = MotionAssetsReport(
        episode_id=_episode_id(manifest),
        bookends=bookends,
        sfx=sfx,
        trajectories=trajectories,
        animatic=animatic,
        ok=ok,
        spend_usd=0.0,
        remote_calls=0,
        gauntlet=gauntlet_status(),
    )
    payload = report.model_dump(mode="json")
    _write_report(out / "motion_assets_report.json", payload)
    if not ok:
        raise MotionServiceError("SAFETY", "a Flow start/end pair failed InputImageSafetyValidator")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python_motion")
    parser.add_argument("command", choices=["build"])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--only-sfx", action="store_true")
    parser.add_argument("--only-bookends", action="store_true")
    parser.add_argument("--animatic", action="store_true")
    args = parser.parse_args(argv)
    try:
        build_assets(
            BuildRequest(
                manifest_path=args.manifest,
                out_dir=args.out_dir,
                only_sfx=args.only_sfx,
                only_bookends=args.only_bookends,
                animatic=args.animatic,
            )
        )
    except MotionServiceError as exc:
        print(str(exc), file=sys.stderr)
        return 2 if exc.code == "FLAGS" else 1
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def _load_manifest(path: str) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise MotionServiceError("MANIFEST", "manifest must be a JSON object")
    document = ManifestDocument.model_validate(raw)
    return document.model_dump()


def _bookends(manifest: dict[str, Any], directory: Path, cache: AssetCache, bible: object) -> list[dict[str, Any]]:
    directory.mkdir(parents=True, exist_ok=True)
    generator = BookendGenerator()
    validator = InputImageSafetyValidator()
    rows: list[dict[str, Any]] = []
    for scene in _scenes(manifest):
        if str(scene.get("visual_engine") or scene.get("engine") or "") != "FLOW_HERO_VIDEO":
            continue
        try:
            rows.append(_one_bookend(scene, directory, cache, bible, generator, validator))
        except BookendSafetyError as exc:
            rows.append(_failed_bookend(scene, exc.violations))
    return rows


def _one_bookend(
    scene: dict[str, Any],
    directory: Path,
    cache: AssetCache,
    bible: object,
    generator: BookendGenerator,
    validator: InputImageSafetyValidator,
) -> dict[str, Any]:
    mode = str(scene.get("prompt_mode") or "")
    scene_id = str(scene["scene_id"])
    if mode == TEXT_TO_VIDEO:
        pair = generator.generate(BookendRequest.from_scene(scene, str(directory)))
        verdict = _empty_verdict()
        return _bookend_row(pair.scene_id, pair.prompt_mode, None, None, None, None, verdict, None, None)
    start_hit = _plate_hit(cache, scene, bible, "start")
    end_hit = _plate_hit(cache, scene, bible, "end") if mode == FIRST_AND_LAST_FRAME else None
    if start_hit is not None and (mode != FIRST_AND_LAST_FRAME or end_hit is not None):
        start_path = _write_bytes(directory / f"{scene_id}_start.png", start_hit.data)
        end_path = None if end_hit is None else _write_bytes(directory / f"{scene_id}_end.png", end_hit.data)
    else:
        pair = generator.generate(BookendRequest.from_scene(scene, str(directory)))
        start_path = _posix(pair.start_frame)
        end_path = _posix(pair.end_frame)
        if start_path is not None:
            _store_plate(cache, scene, bible, "start", Path(start_path).read_bytes(), scene_id)
        if end_path is not None:
            _store_plate(cache, scene, bible, "end", Path(end_path).read_bytes(), scene_id)
    start_verdict = _inspect(validator, start_path)
    end_verdict = _inspect(validator, end_path)
    verdict = _pair_verdict(start_verdict, end_verdict)
    return _bookend_row(
        scene_id,
        mode,
        start_path,
        end_path,
        _sha256_file(start_path),
        _sha256_file(end_path),
        verdict,
        start_verdict,
        end_verdict,
    )


def _sfx(manifest: dict[str, Any], directory: Path, cache: AssetCache, bible: object) -> list[dict[str, Any]]:
    directory.mkdir(parents=True, exist_ok=True)
    engine = SfxSynthesizer()
    rows: list[dict[str, Any]] = []
    cues = manifest.get("sfx_cues") or []
    if not isinstance(cues, list):
        raise MotionServiceError("MANIFEST", "sfx_cues must be a list")
    for index, cue in enumerate(cues):
        if not isinstance(cue, dict):
            raise MotionServiceError("MANIFEST", f"sfx cue {index} must be an object")
        requested = str(cue.get("cue_type") or "paper_slide")
        resolved, _warnings = resolve_cue(requested)
        duration = _cue_duration(resolved, cue.get("duration_ms"))
        seed = index if cue.get("seed") is None else int(cue["seed"])
        cue_id = cue.get("cue_id")
        spec = {
            "scene_id": str(cue_id or f"sfx_{index}_{resolved}"),
            "cue_type": resolved,
            "duration_ms": duration,
            "seed": seed,
            "channels": 1,
        }

        def produce(resolved: str = resolved, duration: int = duration, seed: int = seed) -> bytes:
            made = engine.synthesize(SfxRequest(resolved, duration_ms=duration, seed=seed, cache_dir=None))
            return made.wav_bytes

        try:
            stored = cache.get_or_create(spec, bible, kind="sfx", producer=produce, scene_id=spec["scene_id"])
        except (SfxSynthError, CacheStorageError, ValueError) as exc:
            raise MotionServiceError(getattr(exc, "code", "SFX"), str(exc)) from exc
        named = directory / f"{index:02d}_{resolved}.wav"
        named.write_bytes(stored.data)
        rows.append(
            {
                "cue_type": resolved,
                "requested": requested,
                "path": named.as_posix(),
                "sha256": hashlib.sha256(stored.data).hexdigest(),
                "sample_rate_hz": SAMPLE_RATE_HZ,
                "cue_id": None if cue_id is None else str(cue_id),
            }
        )
    return rows


def _trajectories(manifest: dict[str, Any], directory: Path) -> list[dict[str, Any]]:
    directory.mkdir(parents=True, exist_ok=True)
    renderer = TrajectoryRenderer()
    rows: list[dict[str, Any]] = []
    for scene in _scenes(manifest):
        points = scene.get("waypoints")
        if not points:
            continue
        scene_id = str(scene["scene_id"])
        path = directory / f"{scene_id}_trajectory.mp4"
        flow = str(scene.get("visual_engine") or "") == "FLOW_HERO_VIDEO"
        request = TrajectoryRequest(
            tuple((float(point[0]), float(point[1])) for point in points),
            _duration_sec(scene),
            path.as_posix(),
            for_flow_keyframe=flow,
            show_target=not flow,
        )
        try:
            made = renderer.render_mp4(request)
        except TrajectoryError as exc:
            raise MotionServiceError(exc.code, str(exc)) from exc
        rows.append(
            {
                "scene_id": scene_id,
                "path": _posix(str(made["path"])),
                "nb_frames": int(made["nb_frames"]),
            }
        )
    return rows


def _animatic(manifest: dict[str, Any], directory: Path) -> dict[str, Any]:
    try:
        result = build_animatic(manifest, str(directory))
    except AnimaticError as exc:
        raise MotionServiceError(exc.code, str(exc)) from exc
    return {
        "mp4": _posix(result.mp4_path),
        "pacing": _posix(result.telemetry_path),
        "total_duration_sec": result.total_duration_sec,
        "mux_skipped": result.mux_skipped,
    }


def _failed_bookend(scene: dict[str, Any], violations: list[str]) -> dict[str, Any]:
    verdict = {
        "passed": False,
        "violations": [str(item) for item in violations],
        "red_pixel_pct": 0.0,
        "skin_pixel_pct": 0.0,
    }
    return _bookend_row(
        str(scene.get("scene_id") or "scene"),
        str(scene.get("prompt_mode") or ""),
        None,
        None,
        None,
        None,
        verdict,
        None,
        None,
    )


def _bookend_row(
    scene_id: str,
    prompt_mode: str,
    start_frame: str | None,
    end_frame: str | None,
    start_sha256: str | None,
    end_sha256: str | None,
    verdict: dict[str, Any],
    start_verdict: dict[str, Any] | None,
    end_verdict: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "scene_id": scene_id,
        "prompt_mode": prompt_mode,
        "start_frame": start_frame,
        "end_frame": end_frame,
        "start_sha256": start_sha256,
        "end_sha256": end_sha256,
        "safety_passed": bool(verdict["passed"]),
        "verdict": verdict,
        "start_verdict": start_verdict,
        "end_verdict": end_verdict,
    }


def _inspect(validator: InputImageSafetyValidator, path: str | None) -> dict[str, Any] | None:
    if path is None:
        return None
    verdict: ImageSafetyVerdict = validator.validate(path)
    return {
        "passed": bool(verdict.passed),
        "violations": [str(item) for item in verdict.violations],
        "red_pixel_pct": float(verdict.red_pixel_pct),
        "skin_pixel_pct": float(verdict.skin_pixel_pct),
    }


def _pair_verdict(start: dict[str, Any] | None, end: dict[str, Any] | None) -> dict[str, Any]:
    frames = [item for item in (start, end) if item is not None]
    if not frames:
        return _empty_verdict()
    violations: list[str] = []
    for frame in frames:
        for code in frame["violations"]:
            if code not in violations:
                violations.append(code)
    return {
        "passed": not violations and all(frame["passed"] for frame in frames),
        "violations": violations,
        "red_pixel_pct": max(float(frame["red_pixel_pct"]) for frame in frames),
        "skin_pixel_pct": max(float(frame["skin_pixel_pct"]) for frame in frames),
    }


def _empty_verdict() -> dict[str, Any]:
    return {"passed": True, "violations": [], "red_pixel_pct": 0.0, "skin_pixel_pct": 0.0}


def _plate_hit(cache: AssetCache, scene: dict[str, Any], bible: object, role: str):
    try:
        return cache.get(cache.key_for(scene, bible, "bookend", role))
    except (TypeError, ValueError) as exc:
        raise MotionServiceError("CACHE", str(exc)) from exc


def _store_plate(cache: AssetCache, scene: dict[str, Any], bible: object, role: str, data: bytes, scene_id: str) -> None:
    try:
        cache.put(
            cache.key_for(scene, bible, "bookend", role),
            data,
            kind="bookend",
            scene_id=scene_id,
            role=role,
            case_bible_hash=palette_hash(bible),
        )
    except (CacheStorageError, TypeError, ValueError, OSError) as exc:
        raise MotionServiceError("CACHE", str(exc)) from exc


def _write_bytes(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path.as_posix()


def _scenes(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    scenes = manifest.get("scenes") or manifest.get("scene_plans") or []
    if not isinstance(scenes, list):
        raise MotionServiceError("MANIFEST", "scenes must be a list")
    rows: list[dict[str, Any]] = []
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise MotionServiceError("MANIFEST", f"scene {index} must be an object")
        if "scene_id" not in scene:
            raise MotionServiceError("MANIFEST", f"scene {index} needs scene_id")
        rows.append(scene)
    return rows


def _case_bible(manifest: dict[str, Any]) -> object:
    bible = manifest.get("case_bible")
    if bible is not None:
        return bible
    preset = manifest.get("case_bible_hash")
    if isinstance(preset, str) and len(preset) == 64 and all(char in "0123456789abcdefABCDEF" for char in preset):
        return preset
    return dict(_DEFAULT_BIBLE)


def _episode_id(manifest: dict[str, Any]) -> str:
    episode = manifest.get("episode_id")
    nested = manifest.get("episode")
    if not episode and isinstance(nested, dict):
        episode = nested.get("episode_id")
    return str(episode or "episode")


def _duration_sec(scene: dict[str, Any]) -> float:
    if scene.get("duration_sec") is not None:
        return float(scene["duration_sec"])
    if scene.get("duration_ms") is not None:
        return float(scene["duration_ms"]) / 1000.0
    raise MotionServiceError("DURATION", f"{scene.get('scene_id')} needs a duration")


def _cue_duration(resolved: str, requested: object) -> int:
    if requested is None:
        duration = DEFAULT_DURATION_MS[resolved]
    else:
        duration = int(requested)
    return min(8000, max(10, duration))


def _sha256_file(path: str | None) -> str | None:
    if path is None:
        return None
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _posix(path: str | None) -> str | None:
    if path is None:
        return None
    return Path(path).as_posix().replace("\\", "/")


def _write_report(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
