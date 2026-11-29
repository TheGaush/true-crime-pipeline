"""Batch and single-scene 2K renders."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

_SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(_SRC))

import crime_scene_2k.cli as cli  # noqa: E402

_REPO = Path(__file__).resolve().parents[3]
_GOLDEN = _REPO / "fixtures" / "ep_golden_01.json"
_DURATION = 0.2


def test_batch_and_single_scene_probe_1920x1080(tmp_path: Path):
    if not cli.ffmpeg_ready():
        return
    manifest, stills, source = _fixture(tmp_path)
    assert not _GOLDEN.is_file()
    assert source == "local_tiny"
    opens = cli.image_open_count()
    pools = cli.pool_start_count()
    out = tmp_path / "out"
    report = cli.render_manifest(str(manifest), str(stills), str(out))
    assert report["mux"] == "libx264"
    assert report["r_frame_rate"] == "30/1"
    assert report["width"] == 1920
    assert report["height"] == 1080
    assert [row["scene_id"] for row in report["scenes"]] == ["wide", "desk"]
    assert cli.image_open_count() - opens == 2
    assert cli.pool_start_count() == pools + 1
    assert 1 <= report["workers"] <= 4
    saved = json.loads((out / "2k_render_report.json").read_text(encoding="utf8"))
    assert [row["scene_id"] for row in saved["scenes"]] == ["wide", "desk"]
    grade = json.loads((out / "scene_grade_manifest.json").read_text(encoding="utf8"))
    assert grade["schema"] == "scene_grade_manifest.v1"
    assert [row["scene_id"] for row in grade["scenes"]] == ["wide", "desk"]
    assert all(row["apply_grain"] is True and row["remotion_grain_applied"] is False for row in grade["scenes"])
    expected_frames = round(_DURATION * 30)
    for row in report["scenes"]:
        assert row["nb_frames"] == expected_frames
        assert row["peak_zoom"] <= 3.8
        assert row["width"] == 1920
        assert row["height"] == 1080
        assert row["r_frame_rate"] == "30/1"
        assert row["probed"] is True
        assert cli.probe_ok(row["mp4"])
        _assert_watermark(row["mp4"], tmp_path / f"{row['scene_id']}.rgb")
    assert report["scenes"][0]["edge_clamped"] is True
    callout = report["scenes"][0]["callout"]
    assert 0 <= callout["x"] <= 1920
    assert 0 <= callout["y"] <= 1080
    one = cli.render_manifest(str(manifest), str(stills), str(tmp_path / "one"), "desk")
    assert [row["scene_id"] for row in one["scenes"]] == ["desk"]
    assert one["scenes"][0]["width"] == 1920
    assert one["scenes"][0]["r_frame_rate"] == "30/1"
    assert cli.main(
        ["render", "--manifest", str(manifest), "--stills-dir", str(stills), "--out-dir", str(tmp_path / "cli"), "--scene", "desk"]
    ) == 0
    cli_report = json.loads((tmp_path / "cli" / "2k_render_report.json").read_text(encoding="utf8"))
    assert [row["scene_id"] for row in cli_report["scenes"]] == ["desk"]
    assert cli.main(
        ["render", "--manifest", str(manifest), "--stills-dir", str(stills), "--out-dir", str(tmp_path / "missing-scene"), "--scene", "missing"]
    ) == 2


def test_missing_still_fails_before_the_pool(tmp_path: Path, monkeypatch):
    manifest, stills, _source = _fixture(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf8"))
    payload["scenes"][0]["still_asset_id"] = "gone"
    manifest.write_text(json.dumps(payload), encoding="utf8")
    pools = cli.pool_start_count()

    def _boom(*_args, **_kwargs):
        raise AssertionError("worker pool started")

    monkeypatch.setattr(cli, "ThreadPoolExecutor", _boom)
    out = tmp_path / "blocked"
    try:
        cli.render_manifest(str(manifest), str(stills), str(out))
    except cli.CrimeSceneCliError as exc:
        error = exc
    else:
        raise AssertionError("expected a missing-still error")
    assert error.code == "MISSING_STILL"
    assert error.missing[0]["scene_id"] == "wide"
    assert error.missing[0]["still_asset_id"] == "gone"
    assert error.missing[0]["path"].endswith("gone.png")
    assert cli.pool_start_count() == pools
    assert not out.exists()
    assert cli.main(
        ["render", "--manifest", str(manifest), "--stills-dir", str(stills), "--out-dir", str(tmp_path / "cli-missing")]
    ) == 2


def test_missing_ffmpeg_writes_the_report_and_skips_mux(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
    pools = cli.pool_start_count()

    def _boom(*_args, **_kwargs):
        raise AssertionError("worker pool started")

    monkeypatch.setattr(cli, "ThreadPoolExecutor", _boom)
    manifest, stills, source = _fixture(tmp_path)
    assert not _GOLDEN.is_file()
    assert source == "local_tiny"
    out = tmp_path / "skipped"
    report = cli.render_manifest(str(manifest), str(stills), str(out))
    assert report["mux"] == "skipped"
    assert report["mux_skipped_reason"] == "ffmpeg not found"
    assert report["workers"] == 0
    assert [row["scene_id"] for row in report["scenes"]] == ["wide", "desk"]
    assert all(row["mp4"] is None and row["probed"] is False and row["nb_frames"] == round(_DURATION * 30) for row in report["scenes"])
    assert report["scenes"][0]["edge_clamped"] is True
    assert report["scenes"][0]["peak_zoom"] <= 3.8
    saved = json.loads((out / "2k_render_report.json").read_text(encoding="utf8"))
    assert saved["mux"] == "skipped"
    grade = json.loads((out / "scene_grade_manifest.json").read_text(encoding="utf8"))
    assert grade["mux"] == "skipped"
    assert grade["scenes"][0]["nb_frames"] == round(_DURATION * 30)
    assert not any(out.glob("*.mp4"))
    assert cli.pool_start_count() == pools
    payload = json.loads(manifest.read_text(encoding="utf8"))
    payload["scenes"][1]["still_asset_id"] = "gone"
    missing_manifest = tmp_path / "missing.json"
    missing_manifest.write_text(json.dumps(payload), encoding="utf8")
    try:
        cli.render_manifest(str(missing_manifest), str(stills), str(tmp_path / "skipped-missing"))
    except cli.CrimeSceneCliError as exc:
        error = exc
    else:
        raise AssertionError("expected a missing-still error")
    assert error.code == "MISSING_STILL"
    assert [item["still_asset_id"] for item in error.missing] == ["gone"]
    assert cli.pool_start_count() == pools


def _fixture(tmp_path: Path) -> tuple[Path, Path, str]:
    stills = tmp_path / "stills"
    stills.mkdir()
    if _GOLDEN.is_file():
        return _GOLDEN, stills, "golden"
    Image.new("RGB", (2560, 1440), (32, 36, 40)).save(stills / "room.png")
    manifest = tmp_path / "local_tiny.json"
    manifest.write_text(
        json.dumps(
            {
                "episode_id": "local_tiny",
                "scenes": [
                    {
                        "scene_id": "wide",
                        "visual_engine": "STILL_2K_PANZOOM",
                        "still_asset_id": "room",
                        "duration_sec": _DURATION,
                        "anchors": [
                            {
                                "anchor_id": "door",
                                "col": "A",
                                "row": 1,
                                "span_cols": 1,
                                "span_rows": 1,
                                "x_px": 128,
                                "y_px": 72,
                                "target_zoom": 2.6,
                            },
                            {
                                "anchor_id": "window",
                                "col": "J",
                                "row": 10,
                                "span_cols": 1,
                                "span_rows": 1,
                                "x_px": 2432,
                                "y_px": 1368,
                                "target_zoom": 2.4,
                            },
                        ],
                    },
                    {
                        "scene_id": "desk",
                        "visual_engine": "STILL_2K_PANZOOM",
                        "still_asset_id": "room",
                        "duration_sec": _DURATION,
                        "anchors": [
                            {
                                "anchor_id": "desk",
                                "col": "F",
                                "row": 4,
                                "span_cols": 2,
                                "span_rows": 2,
                                "x_px": 1408,
                                "y_px": 504,
                                "target_zoom": 2.2,
                            }
                        ],
                    },
                    {"scene_id": "hero", "visual_engine": "FLOW_HERO_VIDEO"},
                ],
            }
        ),
        encoding="utf8",
    )
    return manifest, stills, "local_tiny"


def _assert_watermark(mp4: str, raw: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", mp4, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", str(raw)],
        check=True,
        capture_output=True,
    )
    frame = np.frombuffer(raw.read_bytes(), dtype=np.uint8).reshape(1080, 1920, 3)
    band = frame[54:120, 96:1200]
    crimson = (band[..., 0] > 150) & (band[..., 1] < 90) & (band[..., 2] < 90)
    assert int(crimson.sum()) > 20
