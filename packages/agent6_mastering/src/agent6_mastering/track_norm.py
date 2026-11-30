"""Normalize each stem on its own, before any mix.

A later whole-mix loudnorm pass must not pump the bed during pauses.
Track 1 is the narration, track 2 is 911/FOIA audio, and track 3 is the
tension bed. Loudness is measured on active speech only: frames quieter
than -50 dBFS are left out of the meter and stay quiet in the file.
"""

from __future__ import annotations

import array
import json
import math
import shutil
import subprocess
import sys
import tempfile
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 48_000
TRUE_PEAK_DBTP = -2.0
SILENCE_GATE_DBFS = -50.0
TOLERANCE_LU = 1.0
FRAME_MS = 20.0
METER_SECONDS = 3.0
PCM_FULL_SCALE = 32_768.0

TRACK_TARGETS = {1: -16.0, 2: -18.0, 3: -22.0}
DUCK_TARGET_LUFS = -36.0
DUCK_ATTACK_MS = 80.0
DUCK_RELEASE_MS = 450.0

DEESSER_LOW_HZ = 6_000.0
DEESSER_HIGH_HZ = 8_000.0
PRESENCE_HZ = 3_500.0
PRESENCE_GAIN_DB = 2.5
PRESENCE_Q = 1.0

FFMPEG_MISSING = (
    "ffmpeg is required to render pre-normalized stems "
    "(track1_norm.wav, track2_norm.wav, track3_norm.wav). "
    "Inspect gain_plan() without ffmpeg; the render path cannot continue."
)


class FfmpegNotFoundError(RuntimeError):
    """The render path was asked to run and ffmpeg is not on PATH."""


@dataclass(frozen=True)
class GainPlan:
    """EQ, dynamics, and loudness targets for one stem. No subprocess."""

    track: int
    target_lufs: float
    ducked_lufs: float | None
    true_peak_dbtp: float
    sample_rate: int
    silence_gate_dbfs: float
    tolerance_lu: float
    highpass_hz: float | None = None
    lowpass_hz: float | None = None
    bandpass_low_hz: float | None = None
    bandpass_high_hz: float | None = None
    presence_hz: float | None = None
    presence_gain_db: float | None = None
    presence_q: float | None = None
    deesser_low_hz: float | None = None
    deesser_high_hz: float | None = None
    compression_ratio: float | None = None
    compression_threshold_db: float | None = None
    duck_attack_ms: float | None = None
    duck_release_ms: float | None = None
    telephony: bool = False

    def shape_filters(self) -> str:
        """FFmpeg chain for EQ and dynamics, before the static loudness gain."""
        filters: list[str] = []
        if self.highpass_hz is not None:
            filters.append(f"highpass=f={_hz(self.highpass_hz)}")
        if self.bandpass_low_hz is not None and self.bandpass_high_hz is not None:
            filters.append(f"highpass=f={_hz(self.bandpass_low_hz)}:poles=1")
            filters.append(f"lowpass=f={_hz(self.bandpass_high_hz)}:poles=1")
        if self.presence_hz is not None:
            filters.append(
                "equalizer="
                f"f={_hz(self.presence_hz)}:t=q:w={_num(self.presence_q or 1.0)}:"
                f"g={_num(self.presence_gain_db or 0.0)}"
            )
        if self.deesser_low_hz is not None and self.deesser_high_hz is not None:
            filters.append(_deesser_graph(self.deesser_low_hz, self.deesser_high_hz))
        if self.lowpass_hz is not None and self.bandpass_high_hz is None:
            filters.append(f"lowpass=f={_hz(self.lowpass_hz)}:poles=1")
        if self.compression_ratio is not None and self.compression_threshold_db is not None:
            filters.append(
                "acompressor="
                f"threshold={_db(self.compression_threshold_db)}:"
                f"ratio={_num(self.compression_ratio)}:"
                "attack=10:release=80:makeup=1:knee=2.5"
            )
        return ",".join(filters)

    @property
    def duck_reduction_db(self) -> float:
        if self.ducked_lufs is None:
            return 0.0
        return self.ducked_lufs - self.target_lufs


def gain_plan(track: int, *, telephony: bool = False) -> GainPlan:
    """Return the offline gain plan for track 1, 2, or 3."""
    if track not in TRACK_TARGETS:
        raise ValueError(f"track must be 1, 2, or 3, got {track}")
    if track == 1:
        return GainPlan(
            track=1,
            target_lufs=TRACK_TARGETS[1],
            ducked_lufs=None,
            true_peak_dbtp=TRUE_PEAK_DBTP,
            sample_rate=SAMPLE_RATE,
            silence_gate_dbfs=SILENCE_GATE_DBFS,
            tolerance_lu=TOLERANCE_LU,
            highpass_hz=80.0,
            presence_hz=PRESENCE_HZ,
            presence_gain_db=PRESENCE_GAIN_DB,
            presence_q=PRESENCE_Q,
            deesser_low_hz=DEESSER_LOW_HZ,
            deesser_high_hz=DEESSER_HIGH_HZ,
            compression_ratio=3.0,
            compression_threshold_db=-20.0,
        )
    if track == 2:
        return GainPlan(
            track=2,
            target_lufs=TRACK_TARGETS[2],
            ducked_lufs=None,
            true_peak_dbtp=TRUE_PEAK_DBTP,
            sample_rate=SAMPLE_RATE,
            silence_gate_dbfs=SILENCE_GATE_DBFS,
            tolerance_lu=TOLERANCE_LU,
            bandpass_low_hz=250.0 if telephony else None,
            bandpass_high_hz=4_500.0 if telephony else None,
            compression_ratio=4.0,
            compression_threshold_db=-18.0,
            telephony=telephony,
        )
    return GainPlan(
        track=3,
        target_lufs=TRACK_TARGETS[3],
        ducked_lufs=DUCK_TARGET_LUFS,
        true_peak_dbtp=TRUE_PEAK_DBTP,
        sample_rate=SAMPLE_RATE,
        silence_gate_dbfs=SILENCE_GATE_DBFS,
        tolerance_lu=TOLERANCE_LU,
        lowpass_hz=10_000.0,
        duck_attack_ms=DUCK_ATTACK_MS,
        duck_release_ms=DUCK_RELEASE_MS,
    )


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def require_ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise FfmpegNotFoundError(FFMPEG_MISSING)
    return path


def write_silence(
    path: str,
    duration_sec: float,
    *,
    sample_rate: int = SAMPLE_RATE,
    sample_count: int | None = None,
) -> None:
    """Write a deterministic PCM silence file. Same inputs, same bytes."""
    if duration_sec < 0:
        raise ValueError("duration_sec must be >= 0")
    count = sample_count if sample_count is not None else int(round(duration_sec * sample_rate))
    if count < 0:
        raise ValueError("sample_count must be >= 0")
    _write_wav(path, array.array("h", [0] * count), sample_rate)


def active_ranges(
    samples: Sequence[int],
    sample_rate: int,
    gate_dbfs: float = SILENCE_GATE_DBFS,
    frame_ms: float = FRAME_MS,
) -> list[tuple[int, int]]:
    """Sample ranges whose frame RMS is at or above the silence gate."""
    frame = _frame_size(sample_rate, frame_ms)
    ranges: list[tuple[int, int]] = []
    start: int | None = None
    total = len(samples)
    for offset in range(0, total, frame):
        if _rms_dbfs(samples[offset : offset + frame]) >= gate_dbfs:
            if start is None:
                start = offset
        elif start is not None:
            ranges.append((start, offset))
            start = None
    if start is not None:
        ranges.append((start, total))
    return ranges


def duck_envelope(
    activity: Sequence[float],
    *,
    attack_ms: float = DUCK_ATTACK_MS,
    release_ms: float = DUCK_RELEASE_MS,
    frame_ms: float = FRAME_MS,
) -> list[float]:
    """One-pole envelope. 1 means fully ducked, 0 means the sparse bed.

    Attack and release match the sidechaincompress times: 80 ms and 450 ms.
    The render applies this envelope as automation so a fully keyed bed
    lands on the ducked LUFS target instead of a level-dependent ratio.
    """
    frame_sec = frame_ms / 1000.0
    attack = math.exp(-frame_sec / (attack_ms / 1000.0)) if attack_ms > 0 else 0.0
    release = math.exp(-frame_sec / (release_ms / 1000.0)) if release_ms > 0 else 0.0
    env = 0.0
    out: list[float] = []
    for target in activity:
        coef = attack if target > env else release
        env = coef * env + (1.0 - coef) * float(target)
        out.append(env)
    return out


def measure_active_lufs(path: str, *, gate_dbfs: float = SILENCE_GATE_DBFS) -> float:
    """Integrated LUFS of the samples at or above the silence gate."""
    require_ffmpeg()
    with tempfile.TemporaryDirectory(prefix="track-norm-meter-") as tmp:
        samples = _load_mono_48k(path, tmp)
        return _measure_concatenated(samples, gate_dbfs, tmp)


def render_shape(
    source: str,
    track: int,
    out_path: str,
    *,
    telephony: bool = False,
) -> dict:
    """Apply only the EQ and dynamics chain. No loudness gain."""
    plan = gain_plan(track, telephony=telephony)
    require_ffmpeg()
    _require_file(source)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="track-norm-shape-") as tmp:
        samples = _load_mono_48k(source, tmp)
        shaped = _shape_samples(samples, plan.shape_filters(), tmp)
        _write_wav(str(out), shaped, SAMPLE_RATE)
    return {
        "track": track,
        "path": str(out),
        "filters": plan.shape_filters(),
        "sample_rate": SAMPLE_RATE,
        "telephony": plan.telephony,
    }


def normalize_stem(
    source: str,
    track: int,
    out_path: str,
    *,
    telephony: bool = False,
    sidechains: Sequence[str] | None = None,
) -> dict:
    """Shape, then hit this track's LUFS target. Silence never reaches loudnorm."""
    plan = gain_plan(track, telephony=telephony)
    require_ffmpeg()
    _require_file(source)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    chains = [path for path in (sidechains or ()) if path]
    with tempfile.TemporaryDirectory(prefix="track-norm-") as tmp:
        samples = _load_mono_48k(source, tmp)
        if _is_silent(samples):
            write_silence(str(out), 0.0, sample_count=len(samples))
            return _payload(plan, str(out), silent=True, integrated=float("-inf"), true_peak=float("-inf"))
        shaped = _shape_samples(samples, plan.shape_filters(), tmp)
        if _is_silent(shaped):
            write_silence(str(out), 0.0, sample_count=len(shaped))
            return _payload(plan, str(out), silent=True, integrated=float("-inf"), true_peak=float("-inf"))
        gained = _gain_to_target(shaped, plan.target_lufs, tmp)
        gained = _limit_true_peak(gained, plan.true_peak_dbtp, tmp)
        ducked_lufs: float | None = None
        integrated = plan.target_lufs
        if plan.track == 3 and chains:
            gained, integrated, ducked_lufs = _duck_bed(gained, chains, plan, tmp)
        elif plan.track == 3:
            integrated = _measure_concatenated(gained, plan.silence_gate_dbfs, tmp)
            _expect_lufs(integrated, plan.target_lufs, "track 3 sparse bed")
        else:
            integrated = _measure_concatenated(gained, plan.silence_gate_dbfs, tmp)
            _expect_lufs(integrated, plan.target_lufs, f"track {plan.track}")
        _write_wav(str(out), gained, SAMPLE_RATE)
    true_peak = _measure_true_peak(str(out))
    if true_peak > plan.true_peak_dbtp:
        raise RuntimeError(
            f"track {plan.track} true peak {true_peak:.2f} dBTP exceeds {plan.true_peak_dbtp:.1f} dBTP"
        )
    return _payload(
        plan,
        str(out),
        silent=False,
        integrated=integrated,
        true_peak=true_peak,
        ducked=ducked_lufs,
    )


def normalize_tracks(
    track1: str,
    track2: str | None,
    track3: str,
    out_dir: str,
    *,
    telephony: bool = False,
) -> dict[str, dict]:
    """Normalize all three stems. An empty track 2 becomes 48 kHz silence."""
    require_ffmpeg()
    destination = Path(out_dir)
    destination.mkdir(parents=True, exist_ok=True)
    first = normalize_stem(track1, 1, str(destination / "track1_norm.wav"))
    second_path = str(destination / "track2_norm.wav")
    if track2 is None or track2 == "":
        count = _wav_sample_count(first["path"])
        write_silence(second_path, 0.0, sample_count=count)
        second = _payload(
            gain_plan(2, telephony=telephony),
            second_path,
            silent=True,
            integrated=float("-inf"),
            true_peak=float("-inf"),
        )
    else:
        second = normalize_stem(track2, 2, second_path, telephony=telephony)
    third = normalize_stem(
        track3,
        3,
        str(destination / "track3_norm.wav"),
        sidechains=[first["path"], second["path"]],
    )
    return {"track1": first, "track2": second, "track3": third}


def _deesser_graph(low_hz: float, high_hz: float) -> str:
    """Gentle split-band de-esser. Only the 6–8 kHz band is compressed."""
    low = _hz(low_hz)
    high = _hz(high_hz)
    return (
        "asplit=3[low][ess][high],"
        f"[low]lowpass=f={low}[l],"
        f"[ess]highpass=f={low},lowpass=f={high},"
        "acompressor=threshold=-24dB:ratio=2.5:attack=1:release=25:makeup=1[e],"
        f"[high]highpass=f={high}[h],"
        "[l][e][h]amix=inputs=3:duration=longest:dropout_transition=0:normalize=0"
    )


def _payload(
    plan: GainPlan,
    path: str,
    *,
    silent: bool,
    integrated: float,
    true_peak: float,
    ducked: float | None = None,
) -> dict:
    return {
        "track": plan.track,
        "path": path,
        "silent": silent,
        "sample_rate": plan.sample_rate,
        "target_lufs": plan.target_lufs,
        "ducked_lufs": ducked,
        "integrated_lufs": integrated,
        "true_peak_dbtp": true_peak,
        "true_peak_ceiling_dbtp": plan.true_peak_dbtp,
        "telephony": plan.telephony,
        "filters": plan.shape_filters(),
        "silence_gate_dbfs": plan.silence_gate_dbfs,
        "duck_attack_ms": plan.duck_attack_ms,
        "duck_release_ms": plan.duck_release_ms,
    }


def _expect_lufs(measured: float, target: float, label: str) -> None:
    if math.isinf(measured) or abs(measured - target) > TOLERANCE_LU:
        raise RuntimeError(
            f"{label} measured {measured:.2f} LUFS, outside {target:.1f} +/- {TOLERANCE_LU:.1f} LU"
        )


def _is_silent(samples: Sequence[int]) -> bool:
    return len(samples) == 0 or not active_ranges(samples, SAMPLE_RATE, SILENCE_GATE_DBFS)


def _frame_size(sample_rate: int, frame_ms: float) -> int:
    return max(1, int(round(sample_rate * frame_ms / 1000.0)))


def _rms_dbfs(samples: Sequence[int]) -> float:
    count = len(samples)
    if count == 0:
        return float("-inf")
    total = 0.0
    for sample in samples:
        total += float(sample) * float(sample)
    rms = math.sqrt(total / count)
    if rms <= 0.0:
        return float("-inf")
    return 20.0 * math.log10(rms / PCM_FULL_SCALE)


def _require_file(path: str) -> None:
    if not Path(path).is_file():
        raise FileNotFoundError(f"missing stem: {path}")


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
    except FileNotFoundError as exc:
        raise FfmpegNotFoundError(FFMPEG_MISSING) from exc
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-20:])
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {tail}")
    return proc


def _decode(src: str, dest: str) -> None:
    ffmpeg = require_ffmpeg()
    _run([ffmpeg, "-hide_banner", "-y", "-i", src, "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", dest])


def _apply_filters(src: str, dest: str, filters: str) -> None:
    ffmpeg = require_ffmpeg()
    _run(
        [
            ffmpeg,
            "-hide_banner",
            "-y",
            "-i",
            src,
            "-af",
            filters,
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            dest,
        ]
    )


def _shape_samples(samples: array.array, filters: str, tmp: str) -> array.array:
    source = str(Path(tmp) / "shape-in.wav")
    dest = str(Path(tmp) / "shape-out.wav")
    _write_wav(source, samples, SAMPLE_RATE)
    _apply_filters(source, dest, filters)
    shaped, rate = _read_wav(dest)
    if rate != SAMPLE_RATE:
        raise RuntimeError(f"shaped sample rate {rate} is not {SAMPLE_RATE}")
    return shaped


def _load_mono_48k(path: str, tmp: str) -> array.array:
    info = _wav_info(path)
    if info is not None and info[0] in (1, 2) and info[1] == 2 and info[2] == SAMPLE_RATE:
        samples, _rate = _read_wav(path)
        return samples
    dest = str(Path(tmp) / "decoded.wav")
    _decode(path, dest)
    samples, rate = _read_wav(dest)
    if rate != SAMPLE_RATE:
        raise RuntimeError(f"decoded sample rate {rate} is not {SAMPLE_RATE}")
    return samples


def _wav_info(path: str) -> tuple[int, int, int, int] | None:
    try:
        with wave.open(path, "rb") as handle:
            return (handle.getnchannels(), handle.getsampwidth(), handle.getframerate(), handle.getnframes())
    except (wave.Error, EOFError, FileNotFoundError):
        return None


def _read_wav(path: str) -> tuple[array.array, int]:
    with wave.open(path, "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    if width != 2:
        raise RuntimeError(f"{path} is not 16-bit PCM")
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    if channels == 1:
        return samples, rate
    if channels != 2:
        raise RuntimeError(f"{path} has {channels} channels")
    mono: array.array = array.array("h")
    for index in range(0, len(samples), 2):
        mono.append(int((int(samples[index]) + int(samples[index + 1])) / 2))
    return mono, rate


def _write_wav(path: str, samples: array.array, sample_rate: int) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    payload = array.array("h", samples)
    if sys.byteorder != "little":
        payload.byteswap()
    with wave.open(path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(payload.tobytes())


def _wav_sample_count(path: str) -> int:
    with wave.open(path, "rb") as handle:
        return handle.getnframes()


def _concat(samples: array.array, ranges: Sequence[tuple[int, int]]) -> array.array:
    out: array.array = array.array("h")
    for start, end in ranges:
        out.extend(samples[start:end])
    return out


def _pad_for_meter(samples: array.array) -> array.array:
    need = int(METER_SECONDS * SAMPLE_RATE)
    if len(samples) >= need or len(samples) == 0:
        return samples
    out: array.array = array.array("h")
    while len(out) < need:
        out.extend(samples)
    del out[need:]
    return out


def _meter_integrated(samples: array.array, tmp: str) -> float:
    """Loudnorm input integrated loudness. This measures; it does not render."""
    if len(samples) == 0:
        return float("-inf")
    path = str(Path(tmp) / "meter.wav")
    _write_wav(path, _pad_for_meter(samples), SAMPLE_RATE)
    ffmpeg = require_ffmpeg()
    proc = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-i",
            path,
            "-af",
            "loudnorm=I=-24:TP=-2:LRA=20:print_format=json",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    stderr = proc.stderr or ""
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start < 0 or end < start:
        tail = "\n".join(stderr.strip().splitlines()[-12:])
        raise RuntimeError(f"ffmpeg loudnorm produced no JSON measurement: {tail}")
    payload = json.loads(stderr[start : end + 1])
    if "input_i" not in payload:
        raise RuntimeError("ffmpeg loudnorm JSON has no input_i")
    return float(payload["input_i"])


def _measure_concatenated(samples: array.array, gate_dbfs: float, tmp: str) -> float:
    ranges = active_ranges(samples, SAMPLE_RATE, gate_dbfs)
    if not ranges:
        return float("-inf")
    return _meter_integrated(_concat(samples, ranges), tmp)


def _apply_db(samples: array.array, gain_db: float, *, ceiling_db: float = TRUE_PEAK_DBTP) -> array.array:
    linear = 10 ** (gain_db / 20.0)
    ceiling = PCM_FULL_SCALE * (10 ** (ceiling_db / 20.0))
    peak = 0
    for sample in samples:
        magnitude = abs(int(sample))
        if magnitude > peak:
            peak = magnitude
    if peak and peak * linear > ceiling:
        linear = ceiling / peak
    out: array.array = array.array("h")
    for sample in samples:
        value = int(round(float(sample) * linear))
        if value > 32_767:
            value = 32_767
        elif value < -32_768:
            value = -32_768
        out.append(value)
    return out


def _gain_to_target(samples: array.array, target: float, tmp: str) -> array.array:
    ranges = active_ranges(samples, SAMPLE_RATE, SILENCE_GATE_DBFS)
    if not ranges:
        return samples
    measured = _meter_integrated(_concat(samples, ranges), tmp)
    if math.isinf(measured):
        return samples
    gained = _apply_db(samples, target - measured)
    ranges = active_ranges(gained, SAMPLE_RATE, SILENCE_GATE_DBFS)
    measured = _meter_integrated(_concat(gained, ranges), tmp) if ranges else float("-inf")
    if not math.isinf(measured) and abs(target - measured) > 0.25:
        gained = _apply_db(gained, target - measured)
    return gained


def _measure_true_peak(path: str) -> float:
    ffmpeg = require_ffmpeg()
    proc = _run([ffmpeg, "-hide_banner", "-i", path, "-af", "ebur128=peak=true", "-f", "null", "-"])
    stderr = proc.stderr or ""
    if "Summary:" not in stderr:
        raise RuntimeError("ffmpeg ebur128 produced no summary")
    for line in stderr.split("Summary:", 1)[1].splitlines():
        stripped = line.strip()
        if stripped.startswith("Peak:"):
            return float(stripped.split()[1])
    raise RuntimeError("ffmpeg ebur128 produced no true-peak reading")


def _limit_true_peak(samples: array.array, ceiling_db: float, tmp: str) -> array.array:
    path = str(Path(tmp) / "peak.wav")
    current = samples
    for _ in range(3):
        _write_wav(path, current, SAMPLE_RATE)
        peak = _measure_true_peak(path)
        if math.isinf(peak) or peak <= ceiling_db:
            return current
        current = _apply_db(current, ceiling_db - peak - 0.05, ceiling_db=ceiling_db)
    return current


def _activity(samples: array.array, frames: int) -> list[float]:
    frame = _frame_size(SAMPLE_RATE, FRAME_MS)
    flags = [0.0] * frames
    for index in range(frames):
        start = index * frame
        if start >= len(samples):
            break
        if _rms_dbfs(samples[start : start + frame]) >= SILENCE_GATE_DBFS:
            flags[index] = 1.0
    return flags


def _duck_bed(
    samples: array.array,
    sidechains: Sequence[str],
    plan: GainPlan,
    tmp: str,
) -> tuple[array.array, float, float | None]:
    frame = _frame_size(SAMPLE_RATE, FRAME_MS)
    frames = max(1, math.ceil(len(samples) / frame))
    activity = [0.0] * frames
    for path in sidechains:
        other = _load_mono_48k(path, tmp)
        for index, flag in enumerate(_activity(other, frames)):
            if flag:
                activity[index] = 1.0
    envelope = duck_envelope(
        activity,
        attack_ms=plan.duck_attack_ms or DUCK_ATTACK_MS,
        release_ms=plan.duck_release_ms or DUCK_RELEASE_MS,
        frame_ms=FRAME_MS,
    )
    ducked = _apply_envelope(samples, envelope, plan.duck_reduction_db, frame)
    sparse = _region_samples(ducked, envelope, frame, lambda value: value < 0.02)
    keyed = _region_samples(ducked, envelope, frame, lambda value: value > 0.99)
    if len(sparse) >= SAMPLE_RATE:
        integrated = _meter_integrated(sparse, tmp)
        _expect_lufs(integrated, plan.target_lufs, "track 3 sparse bed")
    else:
        integrated = _measure_concatenated(ducked, plan.silence_gate_dbfs, tmp)
    ducked_lufs: float | None = None
    if len(keyed) >= SAMPLE_RATE:
        ducked_lufs = _meter_integrated(keyed, tmp)
        _expect_lufs(ducked_lufs, plan.ducked_lufs if plan.ducked_lufs is not None else DUCK_TARGET_LUFS, "track 3 ducked bed")
    return ducked, integrated, ducked_lufs


def _region_samples(
    samples: array.array,
    envelope: Sequence[float],
    frame: int,
    predicate,
) -> array.array:
    run = _longest_run(envelope, predicate)
    if run is None:
        return array.array("h")
    start, end = run
    return array.array("h", samples[start * frame : min(len(samples), end * frame)])


def _longest_run(envelope: Sequence[float], predicate) -> tuple[int, int] | None:
    best: tuple[int, int] | None = None
    start: int | None = None
    for index, value in enumerate(envelope):
        if predicate(value):
            if start is None:
                start = index
            continue
        if start is not None:
            best = _prefer_run(best, start, index)
            start = None
    if start is not None:
        best = _prefer_run(best, start, len(envelope))
    return best


def _prefer_run(best: tuple[int, int] | None, start: int, end: int) -> tuple[int, int]:
    if best is None or end - start > best[1] - best[0]:
        return (start, end)
    return best


def _apply_envelope(samples: array.array, envelope: Sequence[float], reduction_db: float, frame: int) -> array.array:
    if not envelope:
        return array.array("h", samples)
    last = len(envelope) - 1
    out: array.array = array.array("h")
    for index, sample in enumerate(samples):
        slot = index // frame
        if slot > last:
            slot = last
        gain = 10 ** ((reduction_db * envelope[slot]) / 20.0)
        value = int(round(float(sample) * gain))
        if value > 32_767:
            value = 32_767
        elif value < -32_768:
            value = -32_768
        out.append(value)
    return out


def _hz(value: float) -> str:
    return str(int(round(value)))


def _db(value: float) -> str:
    return f"{int(round(value))}dB"


def _num(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}"
