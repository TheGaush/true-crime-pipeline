"""End-to-end motion asset report.

``fixtures/ep_golden_01.json`` is not in the repo. These tests use a tiny
local stand-in with two hero scenes, ten procedural cues, one trajectory,
and a 480p animatic.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from python_motion.safety_validator import ImageSafetyVerdict
from python_motion.service import BuildRequest, MotionAssetService, build_assets, main
from python_motion.sfx_synth import CUE_IDS

_FIXTURE_NOTE = "missing fixtures/ep_golden_01.json; tiny local fixture"


def _manifest(tmp_path: Path) -> Path:
    golden = Path(__file__).resolve().parents[3] / "fixtures" / "ep_golden_01.json"
    if golden.is_file():
        raise AssertionError("fixtures/ep_golden_01.json is present; this test still expects the tiny stand-in")
    path = tmp_path / "ep_golden_01.json"
    scenes = [
        {
            "scene_id": "hero_t2v",
            "visual_engine": "FLOW_HERO_VIDEO",
            "prompt_mode": "TEXT_TO_VIDEO",
            "duration_sec": 0.4,
            "waypoints": [[100, 200], [400, 300]],
        },
        {
            "scene_id": "hero_first",
            "visual_engine": "FLOW_HERO_VIDEO",
            "prompt_mode": "FIRST_FRAME",
            "duration_sec": 0.4,
        },
        {
            "scene_id": "map_1",
            "visual_engine": "CODE_STICKMAN",
            "duration_sec": 0.4,
        },
    ]
    cues = [{"cue_id": f"cue_{index}", "cue_type": cue, "duration_ms": 20} for index, cue in enumerate(CUE_IDS)]
    path.write_text(
        json.dumps({"episode_id": "ep_golden_01", "scenes": scenes, "sfx_cues": cues}),
        encoding="utf-8",
    )
    return path


def test_report_covers_bookends_sfx_trajectory_and_animatic(tmp_path: Path):
    manifest = _manifest(tmp_path)
    out = tmp_path / "out"
    report = build_assets(BuildRequest(str(manifest), str(out), animatic=True))
    written = json.loads((out / "motion_assets_report.json").read_text(encoding="utf-8"))
    assert written == report
    assert "\\" not in (out / "motion_assets_report.json").read_text(encoding="utf-8")
    assert report["ok"] is True
    assert report["spend_usd"] == 0.0
    assert report["remote_calls"] == 0
    assert report["gauntlet"]["status"] == "stub"
    assert "not on main" in report["gauntlet"]["reason"]
    text_to_video, first_frame = report["bookends"]
    assert text_to_video["scene_id"] == "hero_t2v"
    assert text_to_video["start_frame"] is None
    assert text_to_video["end_frame"] is None
    assert text_to_video["safety_passed"] is True
    assert text_to_video["verdict"]["passed"] is True
    assert text_to_video["verdict"]["violations"] == []
    plate = Path(first_frame["start_frame"])
    assert plate.is_file()
    assert first_frame["start_frame"] == plate.as_posix()
    assert first_frame["end_frame"] is None
    assert first_frame["start_sha256"] == hashlib.sha256(plate.read_bytes()).hexdigest()
    assert first_frame["safety_passed"] is True
    assert first_frame["start_verdict"]["passed"] is True
    assert first_frame["verdict"]["passed"] is True
    assert len(report["sfx"]) == 10
    assert [row["cue_type"] for row in report["sfx"]] == list(CUE_IDS)
    for row in report["sfx"]:
        wav = Path(row["path"])
        assert wav.is_file()
        assert row["path"] == wav.as_posix()
        assert row["sample_rate_hz"] == 48000
        assert row["sha256"] == hashlib.sha256(wav.read_bytes()).hexdigest()
    assert report["trajectories"][0]["nb_frames"] == 12
    assert report["trajectories"][0]["path"].endswith("hero_t2v_trajectory.mp4")
    assert Path(report["trajectories"][0]["path"]).is_file()
    assert report["animatic"]["total_duration_sec"] == 1.2
    assert report["animatic"]["mux_skipped"] is False
    assert Path(report["animatic"]["mp4"]).is_file()
    assert Path(report["animatic"]["pacing"]).is_file()


def test_selective_flags_skip_other_stages(tmp_path: Path):
    manifest = _manifest(tmp_path)
    service = MotionAssetService()
    only_sfx = service.build(str(manifest), str(tmp_path / "sfx-only"), only_sfx=True)
    assert only_sfx["bookends"] == []
    assert only_sfx["trajectories"] == []
    assert only_sfx["animatic"] is None
    assert len(only_sfx["sfx"]) == 10
    only_bookends = service.build(str(manifest), str(tmp_path / "bookends-only"), only_bookends=True)
    assert len(only_bookends["bookends"]) == 2
    assert only_bookends["sfx"] == []
    assert only_bookends["trajectories"] == []
    assert only_bookends["animatic"] is None
    assert main(["build", "--manifest", str(manifest), "--out-dir", str(tmp_path / "cli"), "--only-bookends"]) == 0


def test_python_module_cli(tmp_path: Path):
    manifest = _manifest(tmp_path)
    out = tmp_path / "module"
    src = Path(__file__).resolve().parents[1] / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(src) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-m", "python_motion", "build", "--manifest", str(manifest), "--out-dir", str(out), "--only-sfx"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads((out / "motion_assets_report.json").read_text(encoding="utf-8"))
    assert len(report["sfx"]) == 10
    assert report["bookends"] == []


def test_safety_failure_exits_nonzero(tmp_path, monkeypatch):
    import python_motion.service as service

    def reject(self, image):
        del self, image
        return ImageSafetyVerdict(False, ["CRIMSON_BLOOD_CLUSTER"], 1.5, 0.0)

    monkeypatch.setattr(service.InputImageSafetyValidator, "validate", reject)
    manifest = tmp_path / "unsafe.json"
    manifest.write_text(
        json.dumps(
            {
                "episode_id": "ep_unsafe",
                "scenes": [
                    {
                        "scene_id": "hero_bad",
                        "visual_engine": "FLOW_HERO_VIDEO",
                        "prompt_mode": "FIRST_FRAME",
                        "duration_sec": 4,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    code = service.main(["build", "--manifest", str(manifest), "--out-dir", str(tmp_path / "out"), "--only-bookends"])
    assert code == 1
    report = json.loads((tmp_path / "out" / "motion_assets_report.json").read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert report["spend_usd"] == 0.0
    assert report["bookends"][0]["safety_passed"] is False
    assert report["bookends"][0]["verdict"]["passed"] is False
    assert "CRIMSON_BLOOD_CLUSTER" in report["bookends"][0]["verdict"]["violations"]


def test_conflicting_stage_flags_are_rejected(tmp_path: Path):
    manifest = _manifest(tmp_path)
    code = main(
        [
            "build",
            "--manifest",
            str(manifest),
            "--out-dir",
            str(tmp_path / "both"),
            "--only-sfx",
            "--only-bookends",
        ]
    )
    assert code == 2

