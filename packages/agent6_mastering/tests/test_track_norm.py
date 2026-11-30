"""Per-track pre-normalization. The module is loaded by path, not installed."""

from __future__ import annotations

import array
import importlib.util
import math
import subprocess
import sys
import wave
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "agent6_mastering" / "track_norm.py"
_SPEC = importlib.util.spec_from_file_location("tc165_track_norm", _PATH)
assert _SPEC and _SPEC.loader
norm = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = norm
_SPEC.loader.exec_module(norm)


def test_track1_gain_plan_is_narration_chain():
    plan = norm.gain_plan(1)
    filters = plan.shape_filters()
    assert plan.target_lufs == -16.0
    assert plan.true_peak_dbtp == -2.0
    assert plan.highpass_hz == 80
    assert plan.presence_hz == 3500
    assert plan.presence_gain_db > 0
    assert plan.deesser_low_hz == 6000
    assert plan.deesser_high_hz == 8000
    assert plan.compression_ratio == 3
    assert plan.silence_gate_dbfs == -50.0
    assert plan.tolerance_lu == 1.0
    assert "highpass=f=80" in filters
    assert "equalizer=f=3500" in filters
    assert "highpass=f=6000" in filters
    assert "lowpass=f=8000" in filters
    assert "acompressor=threshold=-20dB:ratio=3" in filters


def test_track2_bandpass_is_only_applied_when_telephony_is_flagged():
    plain = norm.gain_plan(2, telephony=False)
    phone = norm.gain_plan(2, telephony=True)
    assert plain.target_lufs == -18.0
    assert phone.target_lufs == -18.0
    assert plain.true_peak_dbtp == -2.0
    assert phone.true_peak_dbtp == -2.0
    assert plain.compression_ratio == 4
    assert phone.compression_ratio == 4
    assert phone.compression_threshold_db == -18.0
    assert plain.bandpass_low_hz is None
    assert phone.bandpass_low_hz == 250
    assert phone.bandpass_high_hz == 4500
    assert "highpass=f=250:poles=1" in phone.shape_filters()
    assert "lowpass=f=4500:poles=1" in phone.shape_filters()
    assert "acompressor=threshold=-18dB:ratio=4" in phone.shape_filters()
    assert "highpass=f=250" not in plain.shape_filters()
    assert "lowpass=f=4500" not in plain.shape_filters()


def test_track3_plan_ducks_fourteen_db_with_the_sidechain_times():
    plan = norm.gain_plan(3)
    assert plan.target_lufs == -22.0
    assert plan.ducked_lufs == -36.0
    assert plan.duck_reduction_db == -14.0
    assert plan.lowpass_hz == 10000
    assert plan.duck_attack_ms == 80
    assert plan.duck_release_ms == 450
    assert plan.true_peak_dbtp == -2.0
    assert "lowpass=f=10000:poles=1" in plan.shape_filters()


def test_unknown_track_is_rejected_without_ffmpeg():
    with pytest.raises(ValueError):
        norm.gain_plan(4)


def test_render_without_ffmpeg_fails_clearly_and_the_plan_still_loads(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(norm.shutil, "which", lambda _name: None)
    plan = norm.gain_plan(1)
    assert plan.target_lufs == -16.0
    assert norm.ffmpeg_available() is False
    with pytest.raises(norm.FfmpegNotFoundError, match="ffmpeg"):
        norm.normalize_stem(str(tmp_path / "missing.wav"), 1, str(tmp_path / "out.wav"))


def test_silence_wav_is_deterministic_48k(tmp_path: Path):
    first = tmp_path / "a.wav"
    second = tmp_path / "b.wav"
    norm.write_silence(str(first), 0.5)
    norm.write_silence(str(second), 0.5)
    assert first.read_bytes() == second.read_bytes()
    with wave.open(str(first), "rb") as handle:
        assert handle.getframerate() == 48_000
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getnframes() == 24_000
        payload = handle.readframes(handle.getnframes())
    assert payload == b"\x00" * len(payload)


def test_active_ranges_drop_frames_below_minus_50_dbfs():
    rate = 48_000
    audible = array.array("h", _constant(104, 4_000))
    quiet = array.array("h", _constant(100, 4_000))
    assert norm.active_ranges(audible, rate)
    assert norm.active_ranges(quiet, rate) == []
    assert norm.active_ranges(array.array("h", [0] * rate), rate) == []
    tone = _sine(-20.0, 1.0, 440.0) + _sine(-70.0, 1.0, 330.0)
    ranges = norm.active_ranges(array.array("h", tone), rate)
    assert ranges
    assert ranges[0][0] == 0
    assert abs(ranges[-1][1] - rate) <= int(rate * 0.02)


def test_duck_envelope_follows_80ms_attack_and_450ms_release():
    env = norm.duck_envelope([0.0] * 5 + [1.0] * 80 + [0.0] * 100, attack_ms=80, release_ms=450, frame_ms=10)
    assert 0.55 < env[5 + 8] < 0.72
    assert env[5 + 40] > 0.98
    release_at = 5 + 80
    assert 0.28 < env[release_at + 45] < 0.46


def test_silent_track2_skips_the_loudness_meter(monkeypatch, tmp_path: Path):
    _need_ffmpeg()

    def _boom(*_args, **_kwargs):
        raise AssertionError("loudnorm must not meter a silent stem")

    monkeypatch.setattr(norm, "_meter_integrated", _boom)
    source = tmp_path / "empty.wav"
    norm.write_silence(str(source), 0.4)
    first = tmp_path / "track2_norm.wav"
    second = tmp_path / "again.wav"
    result = norm.normalize_stem(str(source), 2, str(first))
    again = norm.normalize_stem(str(source), 2, str(second))
    assert result["silent"] is True
    assert result["integrated_lufs"] == float("-inf")
    assert result["true_peak_dbtp"] == float("-inf")
    assert result["sample_rate"] == 48_000
    assert first.read_bytes() == second.read_bytes()
    assert again["silent"] is True
    _assert_digital_silence(first)


def test_track1_measures_minus_16_lufs(tmp_path: Path):
    _need_ffmpeg()
    source = tmp_path / "narration.wav"
    _write_samples(source, _sine(-8.0, 3.0, 440.0))
    out = tmp_path / "track1_norm.wav"
    result = norm.normalize_stem(str(source), 1, str(out))
    assert result["silent"] is False
    assert result["filters"].startswith("highpass=f=80")
    assert abs(result["integrated_lufs"] - (-16.0)) <= 1.0
    assert abs(norm.measure_active_lufs(str(out)) - (-16.0)) <= 1.0
    assert result["true_peak_dbtp"] <= -2.0
    _assert_wav_48k(out)


def test_track2_telephony_measures_minus_18_lufs(tmp_path: Path):
    _need_ffmpeg()
    source = tmp_path / "call.wav"
    _write_samples(source, _sine(-8.0, 3.0, 1000.0))
    out = tmp_path / "track2_norm.wav"
    result = norm.normalize_stem(str(source), 2, str(out), telephony=True)
    assert result["telephony"] is True
    assert "highpass=f=250" in result["filters"]
    assert "lowpass=f=4500" in result["filters"]
    assert abs(result["integrated_lufs"] - (-18.0)) <= 1.0
    assert abs(norm.measure_active_lufs(str(out)) - (-18.0)) <= 1.0
    assert result["true_peak_dbtp"] <= -2.0


def test_long_gap_stays_below_the_gate(tmp_path: Path):
    _need_ffmpeg()
    speech = _sine(-8.0, 3.0, 440.0)
    gap = _sine(-55.0, 4.0, 330.0)
    source = tmp_path / "gapped.wav"
    _write_samples(source, speech + gap)
    out = tmp_path / "track1_norm.wav"
    result = norm.normalize_stem(str(source), 1, str(out))
    assert abs(result["integrated_lufs"] - (-16.0)) <= 1.0
    samples = _read(out)
    rate = 48_000
    speech_rms = _rms_dbfs(samples[: int(2.5 * rate)])
    gap_rms = _rms_dbfs(samples[int(4.5 * rate) : int(6.5 * rate)])
    assert abs(speech_rms - (-16.0)) <= 2.5
    assert gap_rms < -50.0
    assert speech_rms - gap_rms > 30.0


def test_shape_chains_move_the_intended_bands(tmp_path: Path):
    _need_ffmpeg()
    narration = tmp_path / "dual-low.wav"
    _ffmpeg_dual(narration, 50, 1000)
    shaped = tmp_path / "shaped-low.wav"
    norm.render_shape(str(narration), 1, str(shaped))
    raw_ratio = _ratio_db(narration, 50, 1000)
    shaped_ratio = _ratio_db(shaped, 50, 1000)
    assert shaped_ratio - raw_ratio <= -6.0

    call = tmp_path / "dual-phone.wav"
    _ffmpeg_dual(call, 100, 1000)
    phoned = tmp_path / "shaped-phone.wav"
    norm.render_shape(str(call), 2, str(phoned), telephony=True)
    assert _ratio_db(phoned, 100, 1000) - _ratio_db(call, 100, 1000) <= -5.0

    bed = tmp_path / "dual-high.wav"
    _ffmpeg_dual(bed, 1000, 16000)
    rolled = tmp_path / "shaped-high.wav"
    norm.render_shape(str(bed), 3, str(rolled))
    assert _ratio_db(rolled, 16000, 1000) - _ratio_db(bed, 16000, 1000) <= -2.5


def test_empty_track2_and_ducked_bed(tmp_path: Path):
    _need_ffmpeg()
    narration = tmp_path / "track1.wav"
    bed = tmp_path / "track3.wav"
    _write_samples(narration, _sine(-80.0, 4.0, 440.0) + _sine(-8.0, 4.0, 440.0))
    _write_samples(bed, _sine(-12.0, 8.0, 220.0))
    rendered = norm.normalize_tracks(str(narration), None, str(bed), str(tmp_path / "stems"))
    track2 = Path(rendered["track2"]["path"])
    assert track2.name == "track2_norm.wav"
    assert rendered["track2"]["silent"] is True
    assert rendered["track2"]["integrated_lufs"] == float("-inf")
    _assert_digital_silence(track2)
    _assert_wav_48k(track2)
    with wave.open(str(track2), "rb") as handle, wave.open(rendered["track1"]["path"], "rb") as first:
        assert handle.getnframes() == first.getnframes()
    expected = tmp_path / "expected-silence.wav"
    norm.write_silence(str(expected), 0.0, sample_count=handle_frames(track2))
    assert track2.read_bytes() == expected.read_bytes()

    assert abs(rendered["track1"]["integrated_lufs"] - (-16.0)) <= 1.0
    assert abs(rendered["track3"]["integrated_lufs"] - (-22.0)) <= 1.0
    assert abs(rendered["track3"]["ducked_lufs"] - (-36.0)) <= 1.0
    assert rendered["track3"]["duck_attack_ms"] == 80
    assert rendered["track3"]["duck_release_ms"] == 450
    assert rendered["track1"]["true_peak_dbtp"] <= -2.0
    assert rendered["track3"]["true_peak_dbtp"] <= -2.0

    rate = 48_000
    stem = _read(Path(rendered["track3"]["path"]))
    sparse = tmp_path / "sparse.wav"
    keyed = tmp_path / "keyed.wav"
    _write_samples(sparse, stem[int(0.5 * rate) : int(3.5 * rate)])
    _write_samples(keyed, stem[int(5.0 * rate) : int(8.0 * rate)])
    assert abs(norm.measure_active_lufs(str(sparse)) - (-22.0)) <= 1.0
    assert abs(norm.measure_active_lufs(str(keyed)) - (-36.0)) <= 1.0
    assert abs((_rms_dbfs(_read(sparse)) - _rms_dbfs(_read(keyed))) - 14.0) <= 1.0


def _need_ffmpeg() -> None:
    if not norm.ffmpeg_available():
        pytest.skip("ffmpeg is not installed")


def _constant(value: int, count: int) -> list[int]:
    return [value] * count


def _sine(peak_dbfs: float, seconds: float, frequency: float, rate: int = 48_000) -> list[int]:
    count = int(round(seconds * rate))
    amplitude = PCM_SCALE * (10 ** (peak_dbfs / 20.0))
    return [int(round(amplitude * math.sin(2.0 * math.pi * frequency * index / rate))) for index in range(count)]


PCM_SCALE = 32_767.0


def _write_samples(path: Path, samples: list[int] | array.array, rate: int = 48_000) -> None:
    payload = array.array("h", samples)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(payload.tobytes())


def _read(path: Path) -> array.array:
    with wave.open(str(path), "rb") as handle:
        payload = array.array("h")
        payload.frombytes(handle.readframes(handle.getnframes()))
    return payload


def _rms_dbfs(samples) -> float:
    if len(samples) == 0:
        return float("-inf")
    total = 0.0
    for sample in samples:
        total += float(sample) * float(sample)
    rms = math.sqrt(total / len(samples))
    if rms <= 0.0:
        return float("-inf")
    return 20.0 * math.log10(rms / 32_768.0)


def _assert_digital_silence(path: Path) -> None:
    payload = path.read_bytes()
    with wave.open(str(path), "rb") as handle:
        frames = handle.readframes(handle.getnframes())
    assert frames == b"\x00" * len(frames)
    assert payload


def _assert_wav_48k(path: Path) -> None:
    with wave.open(str(path), "rb") as handle:
        assert handle.getframerate() == 48_000
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2


def handle_frames(path: Path) -> int:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes()


def _ffmpeg_dual(path: Path, low_hz: int, high_hz: int) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={low_hz}:sample_rate=48000:duration=2",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={high_hz}:sample_rate=48000:duration=2",
            "-filter_complex",
            "[0][1]amix=inputs=2:normalize=0",
            "-ar",
            "48000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )


def _magnitude(path: Path, frequency: float, rate: int = 48_000) -> float:
    samples = _read(path)
    start = rate // 10
    count = rate
    omega = 2.0 * math.pi * frequency / rate
    real = 0.0
    imag = 0.0
    for index, sample in enumerate(samples[start : start + count]):
        real += sample * math.cos(omega * index)
        imag -= sample * math.sin(omega * index)
    return math.hypot(real, imag) / count


def _ratio_db(path: Path, numerator_hz: float, denominator_hz: float) -> float:
    denom = _magnitude(path, denominator_hz)
    numer = _magnitude(path, numerator_hz)
    return 20.0 * math.log10((numer + 1e-12) / (denom + 1e-12))
