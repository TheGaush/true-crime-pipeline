"""One grain-and-vignette pass on non-FOIA scenes.

Synthetic 1920x1080 CFR 30 clips are concatenated first, then a single
``noise`` + ``vignette`` filter runs across that span so every seam shares
one grain field. ``FOIA_REAL_FOOTAGE`` and ``AUDIO_EVIDENCE_CARD`` stay
outside that filter. They are spliced back at integer frame boundaries.
A 6-frame dissolve, when requested, mixes only on the graded side.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

WIDTH = 1920
HEIGHT = 1080
FPS = "30/1"
NOISE_ALLS = 4
GRAIN_SEED = 167
DISSOLVE_FRAMES = 6
EXEMPT_ENGINES = frozenset({"FOIA_REAL_FOOTAGE", "AUDIO_EVIDENCE_CARD"})
PREP_FILTER = "format=yuv420p,setsar=1,settb=1/30,setpts=N/30/TB"
NOISE_FILTER = f"noise=alls={NOISE_ALLS}:allf=t+u:all_seed={GRAIN_SEED}"
VIGNETTE_FILTER = "vignette=PI/6:dither=0"
GRAIN_FILTER = f"{NOISE_FILTER},{VIGNETTE_FILTER}"

if not 3 <= NOISE_ALLS <= 5:
    raise RuntimeError("noise alls must stay between 3 and 5")


class GradeError(RuntimeError):
    """The grade pass cannot run, or the master would break an invariant."""


def ffmpeg_bin() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe_bin() -> str | None:
    return shutil.which("ffprobe")


def is_exempt(segment: dict) -> bool:
    engine = str(segment.get("visual_engine") or segment.get("engine") or "")
    if engine in EXEMPT_ENGINES:
        return True
    if segment.get("is_foia") is True:
        return True
    if segment.get("exempt_from_grain") is True:
        return True
    if segment.get("apply_grade") is False:
        return True
    return False


def split_manifest(source) -> dict:
    """Classify segments without ffmpeg. Raises if Remotion already grained."""
    _manifest, _base, rows = _prepare(source)
    return _plan(rows)


def grade(source, out_dir: str, *, boundary: str = "cut") -> dict:
    """Render ``master_video_silent.mp4`` and write ``scene_grade_manifest.json``."""
    if boundary not in {"cut", "dissolve"}:
        raise GradeError("boundary must be cut or dissolve")
    _manifest, base, rows = _prepare(source)
    if ffmpeg_bin() is None or ffprobe_bin() is None:
        raise GradeError("ffmpeg is required to render master_video_silent.mp4")
    planned = _with_media(rows, base)
    graph = compile_filter(planned, boundary)
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)
    master = root / "master_video_silent.mp4"
    command = _encode_command(ffmpeg_bin(), planned, graph, master)
    _run(command)
    info = probe_video(str(master))
    expected = sum(item["frames"] for item in planned)
    if info["nb_frames"] != expected:
        raise GradeError(
            f"master frame count {info['nb_frames']} != input frame count {expected}"
        )
    if info["width"] != WIDTH or info["height"] != HEIGHT or info["pix_fmt"] != "yuv420p":
        raise GradeError("master_video_silent.mp4 is not 1920x1080 yuv420p")
    if info["r_frame_rate"] != FPS:
        raise GradeError(f"master_video_silent.mp4 is {info['r_frame_rate']}, not CFR 30/1")
    if info["has_audio"]:
        raise GradeError("master_video_silent.mp4 must be silent")
    faststart = _faststart(master)
    if not faststart:
        raise GradeError("master_video_silent.mp4 is missing faststart")
    body = _manifest_body(planned, boundary, graph, info, faststart)
    (root / "scene_grade_manifest.json").write_text(
        json.dumps(body, indent=2) + "\n",
        encoding="utf8",
    )
    body["command"] = command
    body["filter_complex"] = graph
    body["inputs"] = [item["path"] for item in planned]
    return body


def compile_filter(segments: list[dict], boundary: str = "cut") -> str:
    """One noise filter after the non-FOIA concat. Exempt inputs never enter it."""
    if boundary not in {"cut", "dissolve"}:
        raise GradeError("boundary must be cut or dissolve")
    if not segments:
        raise GradeError("no segments to grade")
    runs = _runs(segments)
    for run in runs:
        run["frames"] = sum(int(item["frames"]) for item in run["items"])
        if run["frames"] < 1:
            raise GradeError("a grade run has no frames")
    holds = _assign_holds(runs, boundary)
    lines: list[str] = []
    for seg in segments:
        index = int(seg["index"])
        pads = holds.get(index, [])
        if pads:
            taps = "".join(f"[{name}]" for name in pads)
            lines.append(
                f"[{index}:v]{PREP_FILTER},split={1 + len(pads)}[in{index}]{taps}"
            )
        else:
            lines.append(f"[{index}:v]{PREP_FILTER}[in{index}]")
    grade_segs = [seg for seg in segments if not seg["exempt"]]
    grade_runs = [run for run in runs if not run["exempt"]]
    if grade_segs:
        labels = [f"in{int(seg['index'])}" for seg in grade_segs]
        lines.append(continuous_grain_chain(len(labels), labels, "graded"))
        if len(grade_runs) == 1:
            grade_runs[0]["label"] = "graded"
        else:
            outs = "".join(f"[gs{i}]" for i in range(len(grade_runs)))
            lines.append(f"[graded]split={len(grade_runs)}{outs}")
            cursor = 0
            for i, run in enumerate(grade_runs):
                end = cursor + int(run["frames"])
                lines.append(
                    f"[gs{i}]trim=start_frame={cursor}:end_frame={end},setpts=PTS-STARTPTS[gr{i}]"
                )
                run["label"] = f"gr{i}"
                cursor = end
    for i, run in enumerate(runs):
        if not run["exempt"]:
            continue
        labels = [f"in{int(item['index'])}" for item in run["items"]]
        if len(labels) == 1:
            run["label"] = labels[0]
        else:
            head = "".join(f"[{label}]" for label in labels)
            lines.append(f"{head}concat=n={len(labels)}:v=1:a=0,setpts=PTS-STARTPTS[ex{i}]")
            run["label"] = f"ex{i}"
    if boundary == "dissolve" and grade_segs:
        for i, run in enumerate(runs):
            if run["exempt"]:
                continue
            label, extra = _dip(run, i)
            lines.extend(extra)
            run["label"] = label
    if len(runs) == 1:
        lines.append(f"[{runs[0]['label']}]format=yuv420p[out]")
    else:
        head = "".join(f"[{run['label']}]" for run in runs)
        lines.append(f"{head}concat=n={len(runs)}:v=1:a=0,format=yuv420p[out]")
    return ";".join(lines)


def continuous_grain_chain(count: int, labels: list[str], out: str = "graded") -> str:
    """Concat already-prepped labels, then apply the grain filter once."""
    if count < 1 or count != len(labels):
        raise GradeError("the grain chain needs one label per non-FOIA clip")
    if count == 1:
        return (
            f"[{labels[0]}]format=yuv420p,{GRAIN_FILTER},format=yuv420p,setpts=PTS-STARTPTS[{out}]"
        )
    head = "".join(f"[{label}]" for label in labels)
    return (
        f"{head}concat=n={count}:v=1:a=0,format=yuv420p,{GRAIN_FILTER},"
        f"format=yuv420p,setpts=PTS-STARTPTS[{out}]"
    )


def probe_video(path: str) -> dict:
    ffprobe = ffprobe_bin()
    if not ffprobe:
        raise GradeError("ffmpeg is required to render master_video_silent.mp4")
    result = subprocess.run(
        [
            ffprobe, "-v", "error", "-count_frames",
            "-show_entries",
            "stream=codec_type,width,height,pix_fmt,r_frame_rate,avg_frame_rate,nb_read_frames,nb_frames",
            "-of", "json", path,
        ],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise GradeError(f"ffprobe failed for {path}: {_tail(result.stderr)}")
    payload = json.loads(result.stdout or "{}")
    streams = payload.get("streams") or []
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    if video is None:
        raise GradeError(f"{path} has no video stream")
    raw_frames = video.get("nb_read_frames") or video.get("nb_frames")
    try:
        frames = int(raw_frames)
    except (TypeError, ValueError) as exc:
        raise GradeError(f"{path} has no frame count") from exc
    return {
        "width": int(video["width"]),
        "height": int(video["height"]),
        "pix_fmt": video.get("pix_fmt"),
        "r_frame_rate": video.get("r_frame_rate"),
        "avg_frame_rate": video.get("avg_frame_rate"),
        "nb_frames": frames,
        "has_audio": any(item.get("codec_type") == "audio" for item in streams),
    }


def _prepare(source) -> tuple[dict, Path | None, list[dict]]:
    manifest, base = _load(source)
    _reject_remotion_grain(manifest)
    rows = []
    for index, segment in enumerate(_rows(manifest)):
        scene_id = segment.get("scene_id")
        if not scene_id:
            raise GradeError("every segment needs a scene_id")
        rows.append(
            {
                "index": index,
                "scene_id": str(scene_id),
                "visual_engine": str(segment.get("visual_engine") or segment.get("engine") or ""),
                "exempt": is_exempt(segment),
                "raw_path": _raw_path(segment),
                "declared_frames": _declared_frames(segment),
                "segment": segment,
            }
        )
    if not rows:
        raise GradeError("no segments to grade")
    return manifest, base, rows


def _load(source) -> tuple[dict, Path | None]:
    base = None
    data = source
    if isinstance(source, (str, Path)):
        path = Path(source)
        try:
            data = json.loads(path.read_text(encoding="utf8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GradeError(f"could not read scene_grade_manifest: {path}") from exc
        base = path.parent
    if isinstance(data, list):
        data = {"segments": data, "remotion_grain_applied": False}
    if not isinstance(data, dict):
        raise GradeError("scene_grade_manifest must be an object or a segment list")
    return data, base


def _rows(manifest: dict) -> list:
    if "scenes" in manifest:
        rows = manifest["scenes"]
    elif "segments" in manifest:
        rows = manifest["segments"]
    else:
        raise GradeError("scene_grade_manifest has no scenes")
    if not isinstance(rows, list):
        raise GradeError("scene_grade_manifest scenes must be a list")
    return rows


def _reject_remotion_grain(manifest: dict) -> None:
    if _flag_true(manifest.get("remotion_grain_applied")):
        raise GradeError("scene_grade_manifest reports remotion_grain_applied")
    for segment in _rows(manifest):
        if isinstance(segment, dict) and _flag_true(segment.get("remotion_grain_applied")):
            scene = segment.get("scene_id", "segment")
            raise GradeError(f"scene_grade_manifest reports remotion_grain_applied on {scene}")


def _flag_true(value) -> bool:
    if value is True or value == 1:
        return True
    return isinstance(value, str) and value.strip().lower() == "true"


def _raw_path(segment: dict) -> str | None:
    raw = segment.get("path") or segment.get("mp4") or segment.get("mp4_path") or segment.get("mp4_relpath")
    return str(raw) if raw else None


def _declared_frames(segment: dict) -> int | None:
    for key in ("duration_frames", "nb_frames"):
        if segment.get(key) is not None:
            return int(segment[key])
    return None


def _plan(rows: list[dict]) -> dict:
    segments = [
        {
            "scene_id": row["scene_id"],
            "visual_engine": row["visual_engine"],
            "exempt": row["exempt"],
            "grained": not row["exempt"],
            "path": row["raw_path"],
        }
        for row in rows
    ]
    return {
        "remotion_grain_applied": False,
        "segments": segments,
        "grade": [item for item in segments if item["grained"]],
        "exempt": [item for item in segments if item["exempt"]],
    }


def _with_media(rows: list[dict], base: Path | None) -> list[dict]:
    planned = []
    for row in rows:
        path = _resolve(row, base)
        info = probe_video(path)
        if info["width"] != WIDTH or info["height"] != HEIGHT or info["pix_fmt"] != "yuv420p":
            raise GradeError(f"{row['scene_id']} must be 1920x1080 yuv420p before the grade pass")
        if info["r_frame_rate"] != FPS:
            raise GradeError(f"{row['scene_id']} must be CFR 30/1 before the grade pass")
        if row["declared_frames"] is not None and row["declared_frames"] != info["nb_frames"]:
            raise GradeError(
                f"{row['scene_id']} frame count {info['nb_frames']} does not match the manifest"
            )
        planned.append(
            {
                "index": row["index"],
                "scene_id": row["scene_id"],
                "visual_engine": row["visual_engine"],
                "exempt": row["exempt"],
                "frames": info["nb_frames"],
                "path": path,
            }
        )
    return planned


def _resolve(row: dict, base: Path | None) -> str:
    raw = row["raw_path"]
    if not raw:
        raise GradeError(f"{row['scene_id']} has no media path")
    path = Path(raw)
    if not path.is_file() and base is not None and not path.is_absolute():
        path = base / raw
    if not path.is_file():
        raise GradeError(f"{row['scene_id']} media is missing: {raw}")
    return str(path)


def _runs(segments: list[dict]) -> list[dict]:
    runs: list[dict] = []
    for seg in segments:
        if not runs or runs[-1]["exempt"] != bool(seg["exempt"]):
            runs.append({"exempt": bool(seg["exempt"]), "items": [seg]})
        else:
            runs[-1]["items"].append(seg)
    return runs


def _assign_holds(runs: list[dict], boundary: str) -> dict[int, list[str]]:
    holds: dict[int, list[str]] = {}
    if boundary != "dissolve":
        return holds
    for i, run in enumerate(runs):
        if run["exempt"]:
            continue
        frames = int(run["frames"])
        prev_run = runs[i - 1] if i > 0 and runs[i - 1]["exempt"] else None
        next_run = runs[i + 1] if i + 1 < len(runs) and runs[i + 1]["exempt"] else None
        dip_head = prev_run is not None and frames >= DISSOLVE_FRAMES
        dip_tail = next_run is not None and frames >= DISSOLVE_FRAMES
        if dip_head and dip_tail and frames < DISSOLVE_FRAMES * 2:
            dip_head = False
        if dip_head:
            run["head_hold"] = _alloc_hold(holds, prev_run["items"][-1])
            run["head_item"] = prev_run["items"][-1]
        if dip_tail:
            run["tail_hold"] = _alloc_hold(holds, next_run["items"][0])
            run["tail_item"] = next_run["items"][0]
    return holds


def _alloc_hold(holds: dict[int, list[str]], item: dict) -> str:
    index = int(item["index"])
    name = f"h{index}_{len(holds.get(index, []))}"
    holds.setdefault(index, []).append(name)
    return name


def _dip(run: dict, tag: int) -> tuple[str, list[str]]:
    if "head_hold" not in run and "tail_hold" not in run:
        return str(run["label"]), []
    frames = int(run["frames"])
    dip_head = "head_hold" in run
    dip_tail = "tail_hold" in run
    lines: list[str] = []
    parts: list[str] = []
    src = str(run["label"])
    if dip_head and dip_tail:
        mid_end = frames - DISSOLVE_FRAMES
        has_mid = mid_end > DISSOLVE_FRAMES
        if has_mid:
            lines.append(f"[{src}]split=3[dh{tag}][dm{tag}][dt{tag}]")
        else:
            lines.append(f"[{src}]split[dh{tag}][dt{tag}]")
        lines.append(f"[dh{tag}]trim=end_frame={DISSOLVE_FRAMES},setpts=PTS-STARTPTS[hw{tag}]")
        lines.append(_hold_line(run["head_hold"], run["head_item"], last=True, label=f"hh{tag}"))
        lines.append(f"[hh{tag}][hw{tag}]blend=all_expr=A*(1-N/5)+B*(N/5)[hd{tag}]")
        parts.append(f"[hd{tag}]")
        if has_mid:
            lines.append(
                f"[dm{tag}]trim=start_frame={DISSOLVE_FRAMES}:end_frame={mid_end},setpts=PTS-STARTPTS[mid{tag}]"
            )
            parts.append(f"[mid{tag}]")
        lines.append(
            f"[dt{tag}]trim=start_frame={frames - DISSOLVE_FRAMES}:end_frame={frames},setpts=PTS-STARTPTS[tw{tag}]"
        )
        lines.append(_hold_line(run["tail_hold"], run["tail_item"], last=False, label=f"ht{tag}"))
        lines.append(f"[tw{tag}][ht{tag}]blend=all_expr=A*(1-N/5)+B*(N/5)[td{tag}]")
        parts.append(f"[td{tag}]")
    elif dip_head:
        lines.append(f"[{src}]split[ha{tag}][hb{tag}]")
        lines.append(f"[ha{tag}]trim=end_frame={DISSOLVE_FRAMES},setpts=PTS-STARTPTS[hw{tag}]")
        lines.append(f"[hb{tag}]trim=start_frame={DISSOLVE_FRAMES},setpts=PTS-STARTPTS[rest{tag}]")
        lines.append(_hold_line(run["head_hold"], run["head_item"], last=True, label=f"hh{tag}"))
        lines.append(f"[hh{tag}][hw{tag}]blend=all_expr=A*(1-N/5)+B*(N/5)[hd{tag}]")
        parts = [f"[hd{tag}]", f"[rest{tag}]"]
    else:
        lines.append(f"[{src}]split[ta{tag}][tb{tag}]")
        keep = frames - DISSOLVE_FRAMES
        lines.append(f"[ta{tag}]trim=end_frame={keep},setpts=PTS-STARTPTS[rest{tag}]")
        lines.append(
            f"[tb{tag}]trim=start_frame={keep}:end_frame={frames},setpts=PTS-STARTPTS[tw{tag}]"
        )
        lines.append(_hold_line(run["tail_hold"], run["tail_item"], last=False, label=f"ht{tag}"))
        lines.append(f"[tw{tag}][ht{tag}]blend=all_expr=A*(1-N/5)+B*(N/5)[td{tag}]")
        parts = [f"[rest{tag}]", f"[td{tag}]"]
    out = f"dip{tag}"
    lines.append(f"{''.join(parts)}concat=n={len(parts)}:v=1:a=0,setpts=PTS-STARTPTS[{out}]")
    return out, lines


def _hold_line(pad: str, item: dict, *, last: bool, label: str) -> str:
    if last:
        start = int(item["frames"]) - 1
        trim = f"trim=start_frame={start}:end_frame={start + 1},setpts=PTS-STARTPTS,"
    else:
        trim = "trim=end_frame=1,"
    return f"[{pad}]{trim}loop=loop={DISSOLVE_FRAMES - 1}:size=1:start=0,setpts=N/30/TB[{label}]"


def _encode_command(ffmpeg: str, segments: list[dict], graph: str, out: Path) -> list[str]:
    command = [ffmpeg, "-y"]
    for seg in segments:
        command.extend(["-i", seg["path"]])
    command.extend(
        [
            "-filter_complex", graph,
            "-map", "[out]",
            "-an",
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-r", "30",
            "-fps_mode", "cfr",
            "-movflags", "+faststart",
            str(out),
        ]
    )
    return command


def _run(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise GradeError(f"ffmpeg failed to render master_video_silent.mp4: {_tail(result.stderr)}")


def _faststart(path: Path) -> bool:
    data = path.read_bytes()
    moov = data.find(b"moov")
    mdat = data.find(b"mdat")
    return moov != -1 and mdat != -1 and moov < mdat


def _manifest_body(planned: list[dict], boundary: str, graph: str, info: dict, faststart: bool) -> dict:
    segments = []
    cursor = 0
    for item in planned:
        segments.append(
            {
                "scene_id": item["scene_id"],
                "visual_engine": item["visual_engine"],
                "path": item["path"],
                "grained": not item["exempt"],
                "exempt": item["exempt"],
                "start_frame": cursor,
                "nb_frames": item["frames"],
            }
        )
        cursor += item["frames"]
    return {
        "filename": "scene_grade_manifest.json",
        "schema": "scene_grade_manifest.v1",
        "remotion_grain_applied": False,
        "remotion_vignette_applied": False,
        "single_grade_pass": True,
        "grade_owner": "agent6_single_pass",
        "noise_alls": NOISE_ALLS,
        "vignette": "PI/6",
        "grain_filter": GRAIN_FILTER,
        "boundary": boundary,
        "dissolve_frames": DISSOLVE_FRAMES if boundary == "dissolve" and "blend=" in graph else 0,
        "width": info["width"],
        "height": info["height"],
        "pix_fmt": info["pix_fmt"],
        "r_frame_rate": info["r_frame_rate"],
        "nb_frames": info["nb_frames"],
        "crf": 18,
        "preset": "medium",
        "faststart": faststart,
        "master": "master_video_silent.mp4",
        "segments": segments,
    }


def _tail(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return " | ".join(lines[-8:]) if lines else "no ffmpeg output"
