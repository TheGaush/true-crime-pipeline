"""Offline checks for the script-file SFX bus and the linear -14 LUFS master."""

from __future__ import annotations

import importlib.util
import math
import struct
import sys
import wave
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "agent6_mastering" / "master_audio.py"
_SPEC = importlib.util.spec_from_file_location("tc166_master_audio", _PATH)
assert _SPEC and _SPEC.loader
audio = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = audio
_SPEC.loader.exec_module(audio)


def _argv_bytes(command: list[str]) -> int:
    return sum(len(part) + 1 for part in command)


def _amix_counts(script: str) -> list[int]:
    import re

    return [int(value) for value in re.findall(r"amix=inputs=(\d+)", script)]


def test_five_hundred_cues_stay_off_the_argv_and_under_32():
    cues = [{"path": f"cue_{index:03d}.wav", "start_ms": (index * 10) % 3000} for index in range(500)]
    plan = audio.plan_linear_mode(-18.0, -14.0, 9.0, -28.0)
    script = audio.build_filter_script(
        track1="track1_norm.wav",
        track2="track2_norm.wav",
        track3="track3_norm.wav",
        sfx_cues=cues,
        duration_sec=4.0,
        sfx_gain_db=-12.5,
        linear=plan,
    )
    assert script.count("adelay=") == 500
    assert _amix_counts(script) == [32] * 15 + [20, 16, 4]
    assert all(count <= 32 for count in _amix_counts(script))
    for index in range(16):
        assert f"[submix_{index}]" in script
    assert "[submix_16]" not in script
    assert "volume=-12.500dB" in script
    assert "normalize=0" in script
    assert "dropout_transition=0" in script
    assert "linear=true" in script
    assert "I=-14.0" in script
    assert "TP=-1.0" in script
    assert "LRA=11.00" in script
    assert "-filter_complex" not in script

    script_path = Path("audio_graph.ffscript")
    command = audio.render_command(str(script_path), "master_audio.wav")
    assert "-filter_complex_script" in command
    assert "-filter_complex" not in command
    assert command[command.index("-filter_complex_script") + 1] == "audio_graph.ffscript"
    assert _argv_bytes(command) < 32 * 1024
    assert all("amix=" not in part and "adelay=" not in part for part in command)
    assert len(script) > _argv_bytes(command)


def test_linear_plan_widens_lra_or_limits_before_dynamic_fallback():
    calm = audio.plan_linear_mode(-20.0, -12.0, 3.0, -30.0)
    assert calm.stays_linear is True
    assert calm.target_i == -14.0
    assert calm.target_tp == -1.0
    assert calm.target_lra == 7.0
    assert calm.pre_limit_db is None

    steady = audio.plan_linear_mode(-16.0, -13.0, 0.0, -26.0)
    assert steady.stays_linear is True
    assert steady.measured_lra > 0
    assert steady.target_lra == 7.0

    wide = audio.plan_linear_mode(-18.0, -14.0, 9.0, -28.0)
    assert wide.stays_linear is True
    assert wide.target_lra == 11.0
    assert wide.pre_limit_db is None

    wider = audio.plan_linear_mode(-18.0, -14.0, 14.2, -28.0)
    assert wider.stays_linear is True
    assert wider.target_lra == pytest.approx(14.2)

    hot = audio.plan_linear_mode(-22.0, -3.0, 5.0, -32.0)
    assert hot.stays_linear is False
    assert hot.pre_limit_db == pytest.approx(-9.0)
    assert hot.pre_limit_db <= -1.0
    capped = audio.plan_linear_mode(-22.0, hot.pre_limit_db, 5.0, -32.0)
    assert capped.stays_linear is True
    assert capped.target_lra == 7.0

    both = audio.plan_linear_mode(-20.0, -2.0, 9.0, -30.0)
    assert both.target_lra == 11.0
    assert both.pre_limit_db is not None
    assert both.pre_limit_db <= -1.0
    assert both.stays_linear is False

    limited = audio.build_filter_script(
        track1="track1_norm.wav",
        track2="track2_norm.wav",
        track3="track3_norm.wav",
        sfx_cues=[{"path": "hit.wav", "start_ms": 80}],
        duration_sec=4,
        pre_limit_db=-1.0,
        meter=True,
    )
    assert "alimiter=limit=-1.000dB" in limited
    assert "linear=true" not in limited

    wide_script = audio.build_filter_script(
        track1="track1_norm.wav",
        sfx_cues=[],
        duration_sec=4,
        linear=wide,
    )
    assert "LRA=11.00" in wide_script
    assert "linear=true" in wide_script
    assert "anullsrc=" in wide_script


def test_missing_ffmpeg_fails_the_render_with_a_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(audio.shutil, "which", lambda *_args, **_kwargs: None)
    assert audio.ffmpeg_available() is False
    with pytest.raises(audio.FfmpegNotFoundError, match="ffmpeg"):
        audio.master_audio(
            str(tmp_path / "master_audio.wav"),
            track1="track1_norm.wav",
            track2="track2_norm.wav",
            track3="track3_norm.wav",
            sfx_cues=[{"path": "hit.wav", "start_ms": 0}],
            duration_sec=4,
        )


def _tone(path: Path, frequency: float, amplitude: float, duration: float, sample_rate: int = 48000) -> None:
    frames = int(duration * sample_rate)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        buffer = bytearray()
        for index in range(frames):
            sample = int(max(-1.0, min(1.0, amplitude * math.sin(2 * math.pi * frequency * index / sample_rate))) * 32767)
            buffer += struct.pack("<hh", sample, sample)
        handle.writeframes(buffer)


def test_master_hits_broadcast_loudness_or_reports_missing_ffmpeg(tmp_path: Path):
    if not audio.ffmpeg_available():
        with pytest.raises(audio.FfmpegNotFoundError, match="ffmpeg"):
            audio.master_audio(str(tmp_path / "master_audio.wav"), duration_sec=4)
        return

    duration = 4.0
    track1 = tmp_path / "track1_norm.wav"
    track2 = tmp_path / "track2_norm.wav"
    track3 = tmp_path / "track3_norm.wav"
    _tone(track1, 220, 0.22, duration)
    _tone(track2, 330, 0.18, duration)
    _tone(track3, 110, 0.11, duration)
    cues = []
    for index in range(33):
        path = tmp_path / f"cue_{index:02d}.wav"
        _tone(path, 700 + index * 30, 0.5, 1.0)
        cues.append({"path": str(path), "start_ms": (index * 40) % 2500})

    made = audio.master_audio(
        str(tmp_path / "master_audio.wav"),
        track1=str(track1),
        track2=str(track2),
        track3=str(track3),
        sfx_cues=cues,
        duration_sec=duration,
    )
    assert Path(made["script"]).name == "audio_graph.ffscript"
    assert made["cue_count"] == 33
    assert made["submix_count"] == 2
    assert made["normalization_type"] == "linear"
    assert made["target_lra"] >= 7.0
    assert abs(made["integrated_lufs"] - (-14.0)) <= 0.4
    assert made["true_peak_dbtp"] <= -1.0
    assert made["sfx_bus_lufs"] is not None
    assert made["sfx_bus_lufs"] <= -18.0
    script = Path(made["script"]).read_text(encoding="utf-8")
    assert _amix_counts(script) == [32, 1, 2, 4]
    assert "linear=true" in script
    assert "-filter_complex" not in script
    assert "-filter_complex_script" in made["command"]
    assert "-filter_complex" not in made["command"]
    assert _argv_bytes(made["command"]) < 32 * 1024
    with wave.open(made["path"]) as handle:
        assert handle.getframerate() == 48000
        assert handle.getnchannels() == 2
        assert handle.getnframes() >= 48000 * 3

    flac = audio.master_audio(
        str(tmp_path / "master_audio.flac"),
        track1=str(track1),
        track2=str(track2),
        track3=str(track3),
        sfx_cues=cues[:8],
        duration_sec=duration,
    )
    assert Path(flac["path"]).read_bytes()[:4] == b"fLaC"
    assert flac["normalization_type"] == "linear"
    assert abs(flac["integrated_lufs"] - (-14.0)) <= 0.4
    assert flac["true_peak_dbtp"] <= -1.0
