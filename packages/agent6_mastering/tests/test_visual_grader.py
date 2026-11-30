import importlib.util
import json
import math
import re
import subprocess
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "src" / "agent6_mastering" / "visual_grader.py"
_SPEC = importlib.util.spec_from_file_location("tc167_grade", _PATH)
assert _SPEC and _SPEC.loader
grade = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = grade
_SPEC.loader.exec_module(grade)


def test_split_exempts_foia_and_audio_cards():
    plan = grade.split_manifest(
        {
            "remotion_grain_applied": False,
            "scenes": [
                {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "apply_grade": True, "path": "code.mp4"},
                {"scene_id": "still", "visual_engine": "STILL_2K_PANZOOM", "apply_grade": True, "path": "still.mp4"},
                {"scene_id": "flow", "visual_engine": "FLOW_HERO_VIDEO", "apply_grade": True, "path": "flow.mp4"},
                {
                    "scene_id": "body",
                    "visual_engine": "FOIA_REAL_FOOTAGE",
                    "is_foia": True,
                    "exempt_from_grain": True,
                    "apply_grade": False,
                    "path": "foia.mp4",
                },
                {
                    "scene_id": "call",
                    "visual_engine": "AUDIO_EVIDENCE_CARD",
                    "apply_grade": True,
                    "path": "call.mp4",
                },
            ],
        }
    )
    assert [row["scene_id"] for row in plan["grade"]] == ["code", "still", "flow"]
    assert [row["scene_id"] for row in plan["exempt"]] == ["body", "call"]
    assert all(row["grained"] is False for row in plan["exempt"])
    assert 3 <= grade.NOISE_ALLS <= 5
    assert "PI/6" in grade.VIGNETTE_FILTER
    assert "allf=t+u" in grade.NOISE_FILTER


def test_flags_exempt_without_an_engine_name():
    plan = grade.split_manifest(
        [
            {"scene_id": "a", "is_foia": True, "path": "a.mp4"},
            {"scene_id": "b", "exempt_from_grain": True, "path": "b.mp4"},
            {"scene_id": "c", "apply_grade": False, "path": "c.mp4"},
            {"scene_id": "d", "visual_engine": "CODE_STICKMAN", "path": "d.mp4"},
        ]
    )
    assert [row["scene_id"] for row in plan["exempt"]] == ["a", "b", "c"]
    assert [row["scene_id"] for row in plan["grade"]] == ["d"]


def test_remotion_grain_applied_fails():
    with pytest_raises("remotion_grain_applied"):
        grade.split_manifest({"remotion_grain_applied": True, "scenes": []})
    with pytest_raises("remotion_grain_applied"):
        grade.split_manifest(
            {
                "remotion_grain_applied": False,
                "scenes": [{"scene_id": "code", "visual_engine": "CODE_STICKMAN", "remotion_grain_applied": True}],
            }
        )


def test_manifest_file_rejects_remotion_grain(tmp_path: Path):
    path = tmp_path / "scene_grade_manifest.json"
    path.write_text(
        json.dumps({"remotion_grain_applied": True, "scenes": [{"scene_id": "code"}]}),
        encoding="utf8",
    )
    with pytest_raises("remotion_grain_applied"):
        grade.grade(path, str(tmp_path / "out"))


def test_missing_ffmpeg_keeps_the_split_and_fails_the_render(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(grade, "ffmpeg_bin", lambda: None)
    monkeypatch.setattr(grade, "ffprobe_bin", lambda: None)
    plan = grade.split_manifest(
        [
            {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "path": "code.mp4"},
            {"scene_id": "body", "visual_engine": "FOIA_REAL_FOOTAGE", "path": "body.mp4"},
        ]
    )
    assert [row["scene_id"] for row in plan["grade"]] == ["code"]
    assert [row["scene_id"] for row in plan["exempt"]] == ["body"]
    with pytest_raises("ffmpeg"):
        grade.grade(
            [
                {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "path": "code.mp4"},
                {"scene_id": "body", "visual_engine": "FOIA_REAL_FOOTAGE", "path": "body.mp4"},
            ],
            str(tmp_path / "out"),
        )


def test_one_noise_filter_covers_every_non_foia_clip():
    segments = [
        {"index": 0, "frames": 10, "exempt": False, "scene_id": "code"},
        {"index": 1, "frames": 10, "exempt": False, "scene_id": "still"},
        {"index": 2, "frames": 10, "exempt": True, "scene_id": "body"},
        {"index": 3, "frames": 10, "exempt": False, "scene_id": "flow"},
        {"index": 4, "frames": 8, "exempt": True, "scene_id": "call"},
    ]
    graph = grade.compile_filter(segments, "cut")
    chain = grade.continuous_grain_chain(3, ["in0", "in1", "in3"], "graded")
    assert graph.count("noise=") == 1
    assert chain in graph
    assert "noise=" not in graph.replace(chain, "", 1)
    assert f"noise=alls={grade.NOISE_ALLS}:allf=t+u" in graph
    assert "vignette=PI/6" in graph


def test_short_dissolve_falls_back_to_a_hard_cut():
    graph = grade.compile_filter(
        [
            {"index": 0, "frames": 4, "exempt": False, "scene_id": "code"},
            {"index": 1, "frames": 8, "exempt": True, "scene_id": "body"},
        ],
        "dissolve",
    )
    assert "blend=" not in graph
    assert graph.count("noise=") == 1


def test_single_pass_master_preserves_foia_and_shares_grain(tmp_path: Path):
    if not _tools():
        with pytest_raises("ffmpeg"):
            grade.grade(
                [
                    {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "path": "missing.mp4"},
                    {"scene_id": "body", "visual_engine": "FOIA_REAL_FOOTAGE", "path": "missing.mp4"},
                ],
                str(tmp_path / "out"),
            )
        return
    plate = tmp_path / "plate.mp4"
    foia = tmp_path / "foia.mp4"
    audio = tmp_path / "audio.mp4"
    _plate(plate, "0xE9E2D2", 10)
    _plate(foia, "0x3A4F66", 10, box=True)
    _plate(audio, "0x1B1B1D", 8, box=True)
    manifest_path = tmp_path / "scene_grade_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "filename": "scene_grade_manifest.json",
                "remotion_grain_applied": False,
                "remotion_vignette_applied": False,
                "scenes": [
                    {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "apply_grade": True, "mp4_relpath": "plate.mp4", "duration_frames": 10},
                    {"scene_id": "still", "visual_engine": "STILL_2K_PANZOOM", "apply_grade": True, "mp4_relpath": "plate.mp4", "duration_frames": 10},
                    {"scene_id": "body", "visual_engine": "FOIA_REAL_FOOTAGE", "is_foia": True, "exempt_from_grain": True, "apply_grade": False, "mp4_relpath": "foia.mp4", "duration_frames": 10},
                    {"scene_id": "flow", "visual_engine": "FLOW_HERO_VIDEO", "apply_grade": True, "mp4_relpath": "plate.mp4", "duration_frames": 10},
                    {"scene_id": "call", "visual_engine": "AUDIO_EVIDENCE_CARD", "apply_grade": True, "mp4_relpath": "audio.mp4", "duration_frames": 8},
                ],
            }
        ),
        encoding="utf8",
    )
    out = tmp_path / "master"
    result = grade.grade(manifest_path, str(out))
    master = out / "master_video_silent.mp4"
    assert master.is_file()
    assert result["remotion_grain_applied"] is False
    assert result["nb_frames"] == 48
    assert result["width"] == 1920 and result["height"] == 1080
    assert result["pix_fmt"] == "yuv420p"
    assert result["r_frame_rate"] == "30/1"
    assert result["crf"] == 18 and result["preset"] == "medium" and result["faststart"] is True
    assert result["command"][result["command"].index("-crf") + 1] == "18"
    assert result["command"][result["command"].index("-preset") + 1] == "medium"
    assert "+faststart" in result["command"]
    saved = json.loads((out / "scene_grade_manifest.json").read_text(encoding="utf8"))
    assert saved["remotion_grain_applied"] is False
    by_id = {row["scene_id"]: row for row in result["segments"]}
    assert by_id["body"]["grained"] is False and by_id["call"]["grained"] is False
    assert by_id["code"]["grained"] and by_id["still"]["grained"] and by_id["flow"]["grained"]
    assert by_id["body"]["start_frame"] == 20
    assert by_id["flow"]["start_frame"] == 30
    assert all(isinstance(row["start_frame"], int) for row in result["segments"])
    blob = master.read_bytes()
    assert blob.find(b"moov") < blob.find(b"mdat")
    probed = grade.probe_video(str(master))
    assert probed["nb_frames"] == 48 and probed["has_audio"] is False
    assert probed["r_frame_rate"] == "30/1" and probed["pix_fmt"] == "yuv420p"
    assert _psnr(master, foia, 20, 30, 0, 10) >= 48
    assert _psnr(master, audio, 40, 48, 0, 8) >= 48
    assert _psnr(master, plate, 0, 10, 0, 10) < 30
    lossless = tmp_path / "graph_lossless.mp4"
    _render_graph(result["inputs"], result["filter_complex"], lossless)
    reference = tmp_path / "one_pass.mp4"
    _one_pass([plate, plate, plate], reference)
    assert _psnr(lossless, reference, 10, 20, 10, 20) >= 70
    assert _psnr(lossless, reference, 30, 40, 20, 30) >= 70
    assert _psnr(master, lossless, 0, 10, 0, 10) >= 40


def test_dissolve_does_not_grade_foia_pixels(tmp_path: Path):
    if not _tools():
        with pytest_raises("ffmpeg"):
            grade.grade(
                [
                    {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "path": "missing.mp4"},
                    {"scene_id": "body", "visual_engine": "FOIA_REAL_FOOTAGE", "path": "missing.mp4"},
                ],
                str(tmp_path / "out"),
            )
        return
    plate = tmp_path / "plate.mp4"
    foia = tmp_path / "foia.mp4"
    _plate(plate, "0xE9E2D2", 12)
    _plate(foia, "0x3A4F66", 10, box=True)
    segments = [
        {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "apply_grade": True, "path": str(plate)},
        {"scene_id": "body", "visual_engine": "FOIA_REAL_FOOTAGE", "is_foia": True, "exempt_from_grain": True, "path": str(foia)},
    ]
    cut = grade.grade(segments, str(tmp_path / "cut"), boundary="cut")
    dissolved = grade.grade(segments, str(tmp_path / "dissolve"), boundary="dissolve")
    assert cut["nb_frames"] == dissolved["nb_frames"] == 22
    assert dissolved["dissolve_frames"] == 6
    assert dissolved["filter_complex"].count("noise=") == 1
    assert "blend=" in dissolved["filter_complex"]
    master = tmp_path / "dissolve" / "master_video_silent.mp4"
    cut_master = tmp_path / "cut" / "master_video_silent.mp4"
    assert _psnr(master, foia, 12, 22, 0, 10) >= 48
    assert _psnr(master, cut_master, 6, 12, 6, 12) < 30
    body = next(row for row in dissolved["segments"] if row["scene_id"] == "body")
    assert body["start_frame"] == 12 and body["grained"] is False
    sandwiched = grade.grade(
        [
            {"scene_id": "open", "visual_engine": "FOIA_REAL_FOOTAGE", "is_foia": True, "path": str(foia)},
            {"scene_id": "code", "visual_engine": "CODE_STICKMAN", "path": str(plate)},
            {"scene_id": "close", "visual_engine": "AUDIO_EVIDENCE_CARD", "path": str(foia)},
        ],
        str(tmp_path / "both"),
        boundary="dissolve",
    )
    assert sandwiched["nb_frames"] == 32
    assert sandwiched["filter_complex"].count("noise=") == 1
    both = tmp_path / "both" / "master_video_silent.mp4"
    assert _psnr(both, foia, 0, 10, 0, 10) >= 48
    assert _psnr(both, foia, 22, 32, 0, 10) >= 48


def _tools() -> bool:
    return grade.ffmpeg_bin() is not None and grade.ffprobe_bin() is not None


def _plate(path: Path, color: str, frames: int, box: bool = False) -> None:
    source = f"color=c={color}:s=1920x1080:r=30"
    if box:
        source += ",drawbox=x=1600:y=40:w=280:h=48:color=white:t=fill"
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "lavfi", "-i", source,
            "-frames:v", str(frames),
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an",
            str(path),
        ],
        check=True, capture_output=True,
    )


def _render_graph(inputs: list[str], graph: str, dest: Path) -> None:
    command = [grade.ffmpeg_bin(), "-y"]
    for path in inputs:
        command.extend(["-i", path])
    command.extend(
        [
            "-filter_complex", graph, "-map", "[out]", "-an",
            "-c:v", "libx264", "-qp", "0", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            str(dest),
        ]
    )
    subprocess.run(command, check=True, capture_output=True)


def _one_pass(paths: list[Path], dest: Path) -> None:
    lines = [f"[{i}:v]{grade.PREP_FILTER}[g{i}]" for i in range(len(paths))]
    labels = [f"g{i}" for i in range(len(paths))]
    lines.append(grade.continuous_grain_chain(len(labels), labels, "graded"))
    lines.append("[graded]format=yuv420p[out]")
    _render_graph([str(path) for path in paths], ";".join(lines), dest)


def _psnr(left, right, left_start: int, left_end: int, right_start: int, right_end: int) -> float:
    filt = (
        f"[0:v]trim=start_frame={left_start}:end_frame={left_end},setpts=PTS-STARTPTS[a];"
        f"[1:v]trim=start_frame={right_start}:end_frame={right_end},setpts=PTS-STARTPTS[b];"
        "[a][b]psnr"
    )
    result = subprocess.run(
        [grade.ffmpeg_bin(), "-i", str(left), "-i", str(right), "-lavfi", filt, "-f", "null", "-"],
        capture_output=True, text=True,
    )
    match = re.search(r"average:([0-9.]+|inf)", result.stderr)
    assert match, result.stderr[-500:]
    if match.group(1) == "inf":
        return math.inf
    return float(match.group(1))


def pytest_raises(match: str):
    import pytest

    return pytest.raises(grade.GradeError, match=match)
