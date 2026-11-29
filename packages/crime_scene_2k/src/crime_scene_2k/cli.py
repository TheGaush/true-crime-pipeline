"""Batch and single-scene 2K still renderer.

``crime-scene-2k render`` plans every ``STILL_2K_PANZOOM`` scene with the
tour sequencer, sizes the crop with ``crop_math``, projects callouts with
``callout_projector``, and encodes plates from the Lanczos renderer.
A missing still is reported before any worker starts. When ffmpeg is
absent the report is still written and mux is marked skipped.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .callout_projector import (
    CRIMSON,
    courier_font,
    place_label,
    project,
    safe_label_x,
    safe_label_y,
)
from .crop_math import ZOOM_MAX, ZOOM_MIN, crop_window
from .lanczos_renderer import SCREEN_H, SCREEN_W, CameraWaypoint, LanczosRenderError, ffmpeg_command, warp_frame
from .tour_sequencer import FPS, SpatialTourSequencer, TourError, TourPlan

ENGINE = "STILL_2K_PANZOOM"
WATERMARK = "ILLUSTRATIVE RECONSTRUCTION — NOT CRIME SCENE PHOTO"
_COLS = "ABCDEFGHIJ"
_POOL_STARTS = 0
_IMAGE_OPENS = 0
_LOCK = threading.Lock()


class CrimeSceneCliError(RuntimeError):
    def __init__(self, code: str, message: str, missing: list[dict[str, str]] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.missing = [] if missing is None else missing


def pool_start_count() -> int:
    return _POOL_STARTS


def image_open_count() -> int:
    return _IMAGE_OPENS


def ffmpeg_ready() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def render_manifest(manifest_path: str, stills_dir: str, out_dir: str, scene_id: str | None = None) -> dict:
    global _POOL_STARTS
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf8"))
    if not isinstance(manifest, dict):
        raise CrimeSceneCliError("MANIFEST", "manifest must be an object")
    scenes = [scene for scene in manifest.get("scenes") or [] if scene.get("visual_engine") == ENGINE]
    if scene_id is not None:
        scenes = [scene for scene in scenes if scene.get("scene_id") == scene_id]
        if not scenes:
            raise CrimeSceneCliError("UNKNOWN_SCENE", scene_id)
    root = Path(stills_dir)
    missing: list[dict[str, str]] = []
    located: list[tuple[dict, Path]] = []
    for scene in scenes:
        still_id = _still_id(scene)
        path = _find_still(root, still_id, manifest)
        if path is None:
            expected = root / f"{still_id or 'missing'}.png"
            missing.append(
                {
                    "scene_id": str(scene.get("scene_id") or ""),
                    "still_asset_id": still_id,
                    "path": expected.as_posix(),
                }
            )
        else:
            located.append((scene, path))
    if missing:
        raise CrimeSceneCliError("MISSING_STILL", json.dumps(missing), missing=missing)
    jobs, plans = _prepare(manifest, located)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for job in jobs:
        job["mp4"] = str(out / job["mp4_name"])
    courier_font(18)
    if not ffmpeg_ready():
        return _publish(out, jobs, plans, rendered=None, mux="skipped")
    if not jobs:
        return _publish(out, jobs, plans, rendered=[], mux="libx264")
    workers = max(1, min(4, os.cpu_count() or 1, len(jobs)))
    _POOL_STARTS += 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rendered = list(pool.map(_render_job, jobs))
    by_id = {row["scene_id"]: row for row in rendered}
    ordered = [by_id[job["scene_id"]] for job in jobs]
    return _publish(out, jobs, plans, rendered=ordered, mux="libx264")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crime-scene-2k")
    parser.add_argument("command", choices=["render"])
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--stills-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--scene", default=None)
    args = parser.parse_args(argv)
    try:
        render_manifest(args.manifest, args.stills_dir, args.out_dir, args.scene)
    except CrimeSceneCliError as exc:
        sys.stderr.write(f"{exc.code}: {exc}\n")
        return 2
    return 0


def probe_ok(path: str) -> bool:
    try:
        stream = _probe(path, expected_frames=None)
    except CrimeSceneCliError:
        return False
    return stream["r_frame_rate"] == f"{FPS}/1" and int(stream["width"]) == SCREEN_W and int(stream["height"]) == SCREEN_H


def _prepare(manifest: dict, located: list[tuple[dict, Path]]) -> tuple[list[dict], list[TourPlan]]:
    jobs: list[dict] = []
    plans: list[TourPlan] = []
    sequencer = SpatialTourSequencer()
    for scene, path in located:
        try:
            width, height = _png_size(path)
            payload, edge_clamped, callout = _scene_payload(scene, manifest, width, height)
            plan = sequencer.sequence(payload)
        except (TourError, OSError, ValueError) as exc:
            raise CrimeSceneCliError("PLAN", f"{scene.get('scene_id')}: {exc}") from exc
        edge_clamped = edge_clamped or _frames_clamped(width, height, plan)
        name = _clip_name(str(scene.get("scene_id") or plan.scene_id))
        frames = tuple((frame.index, frame.cx, frame.cy, frame.zoom) for frame in plan.frames)
        jobs.append(
            {
                "scene_id": plan.scene_id,
                "still_asset_id": plan.still_asset_id,
                "still": str(path),
                "mp4_name": name,
                "frames": frames,
                "nb_frames": plan.nb_frames,
                "peak_zoom": plan.peak_zoom,
                "edge_clamped": edge_clamped,
                "callout": callout,
            }
        )
        plans.append(plan)
    return jobs, plans


def _render_job(job: dict) -> dict:
    started = time.perf_counter()
    try:
        image = _open_bgr(job["still"])
        destination = Path(job["mp4"])
        _encode(image, job["frames"], destination)
        del image
        stream = _probe(str(destination), expected_frames=job["nb_frames"])
    except LanczosRenderError as exc:
        raise CrimeSceneCliError("MUX", str(exc)) from exc
    return {
        "scene_id": job["scene_id"],
        "still_asset_id": job["still_asset_id"],
        "mp4": destination.as_posix(),
        "nb_frames": job["nb_frames"],
        "peak_zoom": job["peak_zoom"],
        "edge_clamped": job["edge_clamped"],
        "wall_clock_sec": round(time.perf_counter() - started, 6),
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "r_frame_rate": stream["r_frame_rate"],
        "probed": True,
        "callout": job["callout"],
    }


def _publish(out: Path, jobs: list[dict], plans: list[TourPlan], rendered: list[dict] | None, mux: str) -> dict:
    for job in jobs:
        job["mp4"] = str(out / job["mp4_name"])
    grade_path = out / "scene_grade_manifest.json"
    document = SpatialTourSequencer().write_grade_manifest(grade_path, plans) if plans else _empty_grade()
    document["mux"] = mux
    if mux == "skipped":
        document["mux_skipped_reason"] = "ffmpeg not found"
    grade_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf8")
    if rendered is None:
        rows = [_skipped_row(job) for job in jobs]
        workers = 0
    else:
        rows = rendered
        workers = max(1, min(4, os.cpu_count() or 1, len(jobs))) if jobs else 0
    report = {
        "mux": mux,
        "mux_skipped_reason": None if mux != "skipped" else "ffmpeg not found",
        "workers": workers,
        "width": SCREEN_W,
        "height": SCREEN_H,
        "r_frame_rate": f"{FPS}/1",
        "scenes": rows,
        "scene_grade_manifest": document,
    }
    (out / "2k_render_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    return report


def _skipped_row(job: dict) -> dict:
    return {
        "scene_id": job["scene_id"],
        "still_asset_id": job["still_asset_id"],
        "mp4": None,
        "nb_frames": job["nb_frames"],
        "peak_zoom": job["peak_zoom"],
        "edge_clamped": job["edge_clamped"],
        "wall_clock_sec": None,
        "width": None,
        "height": None,
        "r_frame_rate": None,
        "probed": False,
        "callout": job["callout"],
    }


def _empty_grade() -> dict:
    return {
        "schema": "scene_grade_manifest.v1",
        "contract_version": "v4",
        "fps": FPS,
        "width": SCREEN_W,
        "height": SCREEN_H,
        "grade_owner": "agent6_single_pass",
        "scenes": [],
    }


def _scene_payload(scene: dict, manifest: dict, width: int, height: int) -> tuple[dict, bool, dict | None]:
    still_id = _still_id(scene)
    duration = _duration_sec(scene)
    anchors, edge_clamped, callout = _anchors(scene, manifest, still_id, width, height)
    payload = {
        "scene_id": str(scene.get("scene_id") or "still-tour"),
        "episode_id": str(scene.get("episode_id") or manifest.get("episode_id") or ""),
        "still_asset_id": still_id,
        "duration_sec": duration,
        "width": width,
        "height": height,
        "anchors": anchors,
        "words": list(scene.get("words") or []),
        "voice_segments": list(scene.get("voice_segments") or []),
    }
    return payload, edge_clamped, callout


def _anchors(
    scene: dict,
    manifest: dict,
    still_id: str,
    width: int,
    height: int,
) -> tuple[list[dict], bool, dict | None]:
    records = _anchor_records(scene, manifest, still_id)
    anchors: list[dict] = []
    edge_clamped = False
    callout = None
    for index, record in enumerate(records):
        col, row = _cell(record)
        x_px = None if record.get("x_px") is None else float(record["x_px"])
        y_px = None if record.get("y_px") is None else float(record["y_px"])
        if x_px is None and col in _COLS and 1 <= row <= 10:
            x_px = (_COLS.index(col) + 0.5) / 10.0 * width
            y_px = (row - 0.5) / 10.0 * height
        if x_px is None or y_px is None:
            raise CrimeSceneCliError("PLAN", f"anchor {index} is missing x_px/y_px")
        target = record.get("target_zoom", record.get("zoom", 2.4))
        zoom = float(target)
        if col in _COLS and 1 <= row <= 10:
            window = crop_window(
                width,
                height,
                col,
                row,
                record.get("span_cols", 1),
                record.get("span_rows", 1),
                x_px,
                y_px,
                zoom,
            )
            zoom = window.zoom
            edge_clamped = edge_clamped or window.clamped
            if callout is None:
                point = project(x_px, y_px, window.x0, window.y0, window.crop_w, window.crop_h)
                label = place_label(point)
                callout = {
                    "x": point.x,
                    "y": point.y,
                    "label_x": label.x,
                    "label_y": label.y,
                    "clamped": window.clamped,
                }
        anchors.append(
            {
                "anchor_id": str(record.get("anchor_id") or f"a{index}"),
                "x_px": x_px,
                "y_px": y_px,
                "zoom": zoom,
                "target_zoom": zoom,
                "cue_phrase": str(record.get("cue_phrase") or record.get("phrase") or ""),
                "col": col,
                "row": row,
            }
        )
    return anchors, edge_clamped, callout


def _frames_clamped(width: int, height: int, plan: TourPlan) -> bool:
    for frame in plan.frames:
        zoom = min(ZOOM_MAX, max(ZOOM_MIN, float(frame.zoom)))
        window = crop_window(width, height, "E", 5, 2, 2, frame.cx, frame.cy, zoom)
        if window.clamped:
            return True
    return False


def _anchor_records(scene: dict, manifest: dict, still_id: str) -> list[dict]:
    if scene.get("anchors"):
        return [dict(item) for item in scene["anchors"]]
    spec = scene.get("timeline_spec_json") or {}
    wanted = scene.get("anchor_id") or spec.get("anchor_id")
    records = []
    for record in manifest.get("spatial_anchors") or []:
        if wanted and record.get("anchor_id") != wanted:
            continue
        owner = record.get("still_2k_id") or record.get("still_asset_id")
        if not wanted and still_id and owner not in {None, "", still_id}:
            continue
        records.append(dict(record))
    return records


def _encode(image: np.ndarray, frames: tuple[tuple[int, float, float, float], ...], out_path: Path) -> None:
    command = ffmpeg_command(str(out_path))
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if process.stdin is None or process.stderr is None:
        raise CrimeSceneCliError("MUX", "ffmpeg pipe was not created")
    stderr_parts: list[bytes] = []
    reader = threading.Thread(target=_drain, args=(process.stderr, stderr_parts), daemon=True)
    reader.start()
    try:
        for index, cx, cy, zoom in frames:
            plate = warp_frame(image, CameraWaypoint(cx, cy, zoom), frame_index=index)
            _stamp_watermark(plate)
            process.stdin.write(np.ascontiguousarray(plate).tobytes())
        process.stdin.close()
    except BrokenPipeError as exc:
        _close_quietly(process.stdin)
        reader.join(timeout=5)
        process.wait()
        detail = b"".join(stderr_parts).decode("utf-8", "replace")
        raise CrimeSceneCliError("MUX", detail or str(exc)) from exc
    except Exception:
        _close_quietly(process.stdin)
        reader.join(timeout=5)
        process.wait()
        raise
    code = process.wait()
    reader.join(timeout=5)
    if code != 0:
        detail = b"".join(stderr_parts).decode("utf-8", "replace")
        raise CrimeSceneCliError("MUX", detail[-800:] or "ffmpeg failed")


def _stamp_watermark(plate: np.ndarray) -> None:
    left = safe_label_x(120.0, 980.0)
    top = safe_label_y(70.0, 28.0)
    rgb = np.ascontiguousarray(plate[:, :, ::-1])
    image = Image.fromarray(rgb)
    ImageDraw.Draw(image).text((left, top), WATERMARK, font=courier_font(18), fill=CRIMSON)
    plate[:] = np.asarray(image)[:, :, ::-1]


def _probe(path: str, expected_frames: int | None) -> dict:
    if shutil.which("ffprobe") is None:
        raise CrimeSceneCliError("PROBE", "ffprobe not found")
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate,width,height,nb_frames,nb_read_frames",
            "-of",
            "json",
            path,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise CrimeSceneCliError("PROBE", result.stderr.strip() or path)
    streams = json.loads(result.stdout).get("streams") or []
    if not streams:
        raise CrimeSceneCliError("PROBE", path)
    stream = streams[0]
    rate = stream.get("r_frame_rate")
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    if rate != f"{FPS}/1" or width != SCREEN_W or height != SCREEN_H:
        raise CrimeSceneCliError("PROBE", json.dumps({"r_frame_rate": rate, "width": width, "height": height}))
    counted = stream.get("nb_read_frames") or stream.get("nb_frames")
    if expected_frames is not None and str(counted) != str(expected_frames):
        raise CrimeSceneCliError("PROBE", f"nb_frames {counted} != {expected_frames}")
    return stream


def _open_bgr(path: str) -> np.ndarray:
    global _IMAGE_OPENS
    with Image.open(path) as handle:
        rgb = handle.convert("RGB")
        array = np.ascontiguousarray(np.asarray(rgb)[:, :, ::-1])
    with _LOCK:
        _IMAGE_OPENS += 1
    return array


def _png_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as handle:
        return int(handle.size[0]), int(handle.size[1])


def _find_still(stills_dir: Path, still_id: str, manifest: dict) -> Path | None:
    names: list[str] = []
    if still_id:
        for suffix in (".png", ".jpg", ".jpeg", ".webp"):
            names.append(f"{still_id}{suffix}")
    for asset in manifest.get("still_assets") or []:
        if still_id and asset.get("still_2k_id") != still_id and asset.get("still_asset_id") != still_id:
            continue
        asset_path = asset.get("asset_path")
        if asset_path:
            names.append(Path(str(asset_path)).name)
    seen: set[str] = set()
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        candidate = stills_dir / name
        if candidate.is_file():
            return candidate
    return None


def _still_id(scene: dict) -> str:
    if scene.get("still_asset_id"):
        return str(scene["still_asset_id"])
    if scene.get("still_2k_id"):
        return str(scene["still_2k_id"])
    spec = scene.get("timeline_spec_json") or {}
    if spec.get("still_2k_id"):
        return str(spec["still_2k_id"])
    return ""


def _duration_sec(scene: dict) -> float:
    if "duration_sec" in scene:
        return float(scene["duration_sec"])
    if "duration_ms" in scene:
        return float(scene["duration_ms"]) / 1000.0
    if "end_ms" in scene and "start_ms" in scene:
        return (float(scene["end_ms"]) - float(scene["start_ms"])) / 1000.0
    spec = scene.get("timeline_spec_json") or {}
    if spec.get("duration_frames"):
        return float(spec["duration_frames"]) / float(FPS)
    raise CrimeSceneCliError("DURATION", str(scene.get("scene_id") or ""))


def _cell(record: dict) -> tuple[str, int]:
    cell = str(record.get("grid_cell") or "")
    col = str(record.get("col") or (cell[:1] if cell else ""))
    if record.get("row") not in (None, ""):
        row = int(record["row"])
    elif len(cell) > 1 and cell[1:].isdigit():
        row = int(cell[1:])
    else:
        row = 0
    return col.upper(), row


def _clip_name(scene_id: str) -> str:
    name = Path(scene_id).name
    if not name or name in {".", ".."} or name != scene_id:
        raise CrimeSceneCliError("SCENE_ID", scene_id)
    return f"{name}.mp4"


def _drain(stream, sink: list[bytes]) -> None:
    while True:
        block = stream.read(65536)
        if not block:
            break
        sink.append(block)


def _close_quietly(stream) -> None:
    try:
        stream.close()
    except BrokenPipeError:
        return
