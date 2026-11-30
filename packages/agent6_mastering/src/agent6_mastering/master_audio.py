"""Sum pre-normalized stems and SFX cues, then lock a linear -14 LUFS master.

The mix graph is always written to ``audio_graph.ffscript`` and passed with
``-filter_complex_script``. Cue buses are groups of 32 so a 500-cue graph never
becomes one giant ``amix`` and never lands on the process argv.

FFmpeg ``loudnorm`` stays in linear mode only when every measured value is set
(the defaults 0 / -70 / 99 mean "unset") and both of these hold:

* ``measured_LRA <= target LRA``
* ``measured_TP + (target_I - measured_I) <= target_TP``

A steady tone often measures LRA 0, which the filter treats as unset, so that
reading is passed as a tiny positive value. When LRA is wider than 7 the target
opens to 11, or to the measured range when that is wider still. When the linear
gain would push the true peak past -1.0 dBTP, peaks are limited first and the
bus is measured again before the linear pass.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

BUS_SIZE = 32
TARGET_I = -14.0
TARGET_TP = -1.0
TARGET_LRA = 7.0
WIDE_LRA = 11.0
LUFS_TOLERANCE = 0.4
SFX_BUS_CAP = -18.0
SFX_BUS_AIM = -18.5
SCRIPT_NAME = "audio_graph.ffscript"
ARGV_LIMIT = 32 * 1024
_LIMITER_MIN_DB = -24.0  # alimiter's lowest legal amplitude is about -24 dB


class FfmpegNotFoundError(RuntimeError):
    """The render path needs ffmpeg and it is not on PATH."""


@dataclass(frozen=True)
class LinearPlan:
    """Loudnorm parameters that keep ``normalization_type`` linear."""

    target_i: float
    target_tp: float
    target_lra: float
    measured_i: float
    measured_tp: float
    measured_lra: float
    measured_thresh: float
    pre_limit_db: float | None
    stays_linear: bool


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def require_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if not found:
        raise FfmpegNotFoundError(
            "ffmpeg is required to render the master but was not found on PATH"
        )
    return found


def plan_linear_mode(
    measured_i: float,
    measured_tp: float,
    measured_lra: float,
    measured_thresh: float = -24.0,
) -> LinearPlan:
    """Choose LRA and a pre-limit so the two-pass filter can stay linear.

    The peak check matches ``af_loudnorm.c``: the gain is ``target_I -
    measured_I`` (the ``offset`` option is replaced once linear mode is
    selected) and the projected peak must be ``<= target_TP``.
    """

    target_lra = TARGET_LRA
    if measured_lra > target_lra:
        target_lra = WIDE_LRA if measured_lra <= WIDE_LRA else float(measured_lra)

    pass_i = -0.01 if measured_i == 0 else float(measured_i)
    pass_tp = 98.99 if measured_tp == 99 else float(measured_tp)
    pass_lra = float(measured_lra)
    if pass_lra <= 0:
        # measured_LRA == 0 is the unset sentinel and forces dynamic mode.
        pass_lra = 0.01
    if pass_lra > target_lra:
        target_lra = pass_lra
    pass_thresh = -69.99 if measured_thresh == -70 else float(measured_thresh)

    gain = TARGET_I - pass_i
    projected = pass_tp + gain
    pre_limit = None
    if projected > TARGET_TP:
        # -1.0 dB is the mandated ceiling. A positive gain needs a lower
        # threshold so the peak still fits after that gain.
        pre_limit = min(-1.0, TARGET_TP - gain)

    stays = (
        pass_tp != 99
        and pass_thresh != -70
        and pass_lra != 0
        and pass_i != 0
        and projected <= TARGET_TP
        and pass_lra <= target_lra
    )
    return LinearPlan(
        target_i=TARGET_I,
        target_tp=TARGET_TP,
        target_lra=target_lra,
        measured_i=pass_i,
        measured_tp=pass_tp,
        measured_lra=pass_lra,
        measured_thresh=pass_thresh,
        pre_limit_db=pre_limit,
        stays_linear=stays,
    )


def render_command(script_path: str, out_path: str, ffmpeg: str = "ffmpeg") -> list[str]:
    """Argv for a script-file render. The graph itself is never an argument."""

    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-filter_complex_script",
        str(script_path),
        "-map",
        "[out]",
        "-ar",
        "48000",
        "-c:a",
        _codec_for(out_path),
        str(out_path),
    ]
    _reject_inline_graph(command)
    return command


def build_filter_script(
    *,
    track1: str | None = None,
    track2: str | None = None,
    track3: str | None = None,
    sfx_cues: list | None = None,
    duration_sec: float = 4.0,
    sfx_gain_db: float = 0.0,
    pre_limit_db: float | None = None,
    linear: LinearPlan | None = None,
    meter: bool = False,
) -> str:
    """Filtergraph text for stems plus up to 500 delayed SFX cues."""

    duration = _duration(duration_sec)
    cues = [_cue(item) for item in (sfx_cues or [])]
    lines: list[str] = []
    lines.append(_stem_source(track1, "t1", duration))
    lines.append(_stem_source(track2, "t2", duration))
    lines.append(_stem_source(track3, "t3", duration))

    if not cues:
        lines.append(
            f"anullsrc=channel_layout=stereo:sample_rate=48000,"
            f"atrim=0:{duration},asetpts=PTS-STARTPTS[sfx]"
        )
    else:
        labels: list[str] = []
        for index, (path, start_ms) in enumerate(cues):
            label = f"s{index}"
            lines.append(
                f"amovie=filename={_escape(path)},"
                f"aformat=sample_rates=48000:channel_layouts=stereo,"
                f"adelay={start_ms}:all=1,apad=whole_dur={duration},"
                f"atrim=0:{duration},asetpts=PTS-STARTPTS[{label}]"
            )
            labels.append(label)
        bus_labels = _submix(lines, labels, "submix_")
        joined = "".join(f"[{label}]" for label in bus_labels)
        lines.append(
            f"{joined}amix=inputs={len(bus_labels)}:duration=longest:"
            f"dropout_transition=0:normalize=0,volume={sfx_gain_db:.3f}dB[sfx]"
        )

    lines.append(
        "[t1][t2][t3][sfx]amix=inputs=4:duration=longest:"
        "dropout_transition=0:normalize=0[mix]"
    )
    tail = "[mix]"
    if pre_limit_db is not None:
        lines.append(_peak_cap(tail, pre_limit_db, "limited"))
        tail = "[limited]"
    if meter:
        lines.append(f"{tail}ebur128=peak=true[out]")
    elif linear is not None:
        lines.append(f"{tail}{_loudnorm(linear)}[out]")
    else:
        lines.append(f"{tail}anull[out]")
    return ";\n".join(lines)


def master_audio(
    out_path: str,
    *,
    track1: str | None = None,
    track2: str | None = None,
    track3: str | None = None,
    sfx_cues: list | None = None,
    duration_sec: float = 4.0,
    work_dir: str | None = None,
) -> dict:
    """Render ``out_path`` at -14.0 LUFS / true peak <= -1.0 dBTP.

    Raises ``FfmpegNotFoundError`` before touching inputs when ffmpeg is missing.
    """

    ffmpeg = require_ffmpeg()
    destination = Path(out_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    work = Path(work_dir) if work_dir else destination.parent
    work.mkdir(parents=True, exist_ok=True)
    cues = [_cue(item) for item in (sfx_cues or [])]
    duration = _duration(duration_sec)

    sfx_gain, sfx_lufs = _cap_sfx_bus(
        ffmpeg, work, cues, duration,
    )
    common = {
        "track1": track1,
        "track2": track2,
        "track3": track3,
        "sfx_cues": sfx_cues,
        "duration_sec": duration,
        "sfx_gain_db": sfx_gain,
    }
    limit_db: float | None = None
    stats = _measure_mix(ffmpeg, work, common, limit_db, "audio_graph.measure.ffscript")
    _reject_silence(stats, "mix")
    plan = plan_linear_mode(stats["i"], stats["tp"], stats["lra"], stats["th"])
    for _ in range(4):
        if plan.stays_linear:
            break
        if plan.pre_limit_db is None:
            raise RuntimeError(
                "loudnorm would leave linear mode and no peak limit repairs it "
                f"(I={stats['i']}, TP={stats['tp']}, LRA={stats['lra']})"
            )
        limit_db = plan.pre_limit_db
        stats = _measure_mix(
            ffmpeg, work, common, limit_db, "audio_graph.limited.ffscript",
        )
        _reject_silence(stats, "limited mix")
        plan = plan_linear_mode(stats["i"], stats["tp"], stats["lra"], stats["th"])
    if not plan.stays_linear:
        raise RuntimeError(
            "loudnorm would fall back to dynamic mode after peak limiting; "
            f"I={stats['i']} LUFS, TP={stats['tp']} dBTP, LRA={stats['lra']}"
        )

    script = build_filter_script(**common, pre_limit_db=limit_db, linear=plan)
    script_path = work / SCRIPT_NAME
    command, rendered = _write_and_run(ffmpeg, script_path, script, destination)
    norm = _parse_loudnorm(rendered)
    if norm.get("normalization_type") != "linear":
        raise RuntimeError(
            "loudnorm left linear mode "
            f"(normalization_type={norm.get('normalization_type')!r}); "
            "refusing a dynamic master"
        )
    mastered = _measure_file(ffmpeg, work, destination)
    mastered = _trim_if_needed(ffmpeg, work, destination, mastered)
    if abs(mastered["i"] - TARGET_I) > LUFS_TOLERANCE or mastered["tp"] > TARGET_TP:
        raise RuntimeError(
            "master missed YouTube loudness: "
            f"{mastered['i']} LUFS (target {TARGET_I} +/- {LUFS_TOLERANCE}), "
            f"true peak {mastered['tp']} dBTP (ceiling {TARGET_TP})"
        )
    submixes = 0 if not cues else (len(cues) + BUS_SIZE - 1) // BUS_SIZE
    return {
        "path": str(destination),
        "script": str(script_path),
        "command": command,
        "integrated_lufs": mastered["i"],
        "true_peak_dbtp": mastered["tp"],
        "normalization_type": norm["normalization_type"],
        "sfx_bus_lufs": sfx_lufs,
        "cue_count": len(cues),
        "submix_count": submixes,
        "target_lra": plan.target_lra,
        "pre_limit_db": limit_db,
        "sfx_gain_db": sfx_gain,
    }


def _cap_sfx_bus(ffmpeg: str, work: Path, cues: list[tuple[str, int]], duration: float) -> tuple[float, float | None]:
    if not cues:
        return 0.0, None
    gain = 0.0
    loudness = None
    for _ in range(3):
        script = _sfx_only_script(cues, duration, gain, meter=True)
        stats = _measure_script(ffmpeg, work, script, "audio_graph.sfx.ffscript")
        if not _finite(stats["i"]):
            return 0.0, None
        loudness = stats["i"]
        if loudness <= SFX_BUS_CAP:
            return gain, loudness
        gain += SFX_BUS_AIM - loudness
    raise RuntimeError(
        f"SFX bus stayed above {SFX_BUS_CAP} LUFS after gain ({loudness} LUFS)"
    )


def _sfx_only_script(cues: list[tuple[str, int]], duration: float, gain: float, meter: bool) -> str:
    lines: list[str] = []
    labels: list[str] = []
    for index, (path, start_ms) in enumerate(cues):
        label = f"s{index}"
        lines.append(
            f"amovie=filename={_escape(path)},"
            f"aformat=sample_rates=48000:channel_layouts=stereo,"
            f"adelay={start_ms}:all=1,apad=whole_dur={duration},"
            f"atrim=0:{duration},asetpts=PTS-STARTPTS[{label}]"
        )
        labels.append(label)
    bus_labels = _submix(lines, labels, "submix_")
    joined = "".join(f"[{label}]" for label in bus_labels)
    lines.append(
        f"{joined}amix=inputs={len(bus_labels)}:duration=longest:"
        f"dropout_transition=0:normalize=0,volume={gain:.3f}dB[sfx]"
    )
    if meter:
        lines.append("[sfx]ebur128=peak=true[out]")
    else:
        lines.append("[sfx]anull[out]")
    return ";\n".join(lines)


def _measure_mix(ffmpeg: str, work: Path, common: dict, limit_db: float | None, name: str) -> dict:
    script = build_filter_script(**common, pre_limit_db=limit_db, meter=True)
    return _measure_script(ffmpeg, work, script, name)


def _measure_file(ffmpeg: str, work: Path, path: Path) -> dict:
    script = f"amovie=filename={_escape(path)},ebur128=peak=true[out]"
    return _measure_script(ffmpeg, work, script, "audio_graph.meter.ffscript")


def _measure_script(ffmpeg: str, work: Path, script: str, name: str) -> dict:
    _command, stderr = _write_and_run(ffmpeg, work / name, script, None)
    return _parse_ebur128(stderr)


def _trim_if_needed(ffmpeg: str, work: Path, destination: Path, stats: dict) -> dict:
    """One constant-gain nudge. This does not run a second dynamic loudnorm."""

    delta = TARGET_I - stats["i"]
    if abs(delta) <= 0.15 and stats["tp"] <= TARGET_TP:
        return stats
    if abs(delta) > 1.5 or stats["tp"] + delta > TARGET_TP:
        return stats
    trimmed = destination.with_name(destination.name + ".trim" + destination.suffix)
    script = f"amovie=filename={_escape(destination)},volume={delta:.3f}dB[out]"
    _write_and_run(ffmpeg, work / "audio_graph.trim.ffscript", script, trimmed)
    trimmed.replace(destination)
    return _measure_file(ffmpeg, work, destination)


def _write_and_run(
    ffmpeg: str,
    script_path: Path,
    script: str,
    out_path: Path | None,
) -> tuple[list[str], str]:
    text = script if script.endswith("\n") else script + "\n"
    script_path.write_text(text, encoding="utf-8")
    if out_path is None:
        command = [
            ffmpeg, "-y", "-hide_banner",
            "-filter_complex_script", str(script_path),
            "-map", "[out]", "-ar", "48000", "-f", "null", "-",
        ]
    else:
        command = render_command(str(script_path), str(out_path), ffmpeg=ffmpeg)
    _reject_inline_graph(command)
    if _argv_length(command) > ARGV_LIMIT:
        raise RuntimeError(
            f"ffmpeg argv is {_argv_length(command)} bytes, over the {ARGV_LIMIT}-byte Windows limit"
        )
    if any("amix=" in part or "loudnorm=" in part or "adelay=" in part for part in command):
        raise RuntimeError("the filter graph leaked onto the ffmpeg argv")
    proc = subprocess.run(command, capture_output=True, text=True)
    stderr = proc.stderr or ""
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {stderr[-2000:]}")
    return command, stderr


def _loudnorm(plan: LinearPlan) -> str:
    measured_lra = f"{plan.measured_lra:.2f}"
    target_lra = f"{plan.target_lra:.2f}"
    # Rounding the target below the measured range drops loudnorm into dynamic mode.
    if float(measured_lra) > float(target_lra):
        target_lra = measured_lra
    return (
        f"loudnorm=I={plan.target_i:.1f}:TP={plan.target_tp:.1f}:LRA={target_lra}:"
        f"measured_I={plan.measured_i:.2f}:measured_TP={plan.measured_tp:.2f}:"
        f"measured_LRA={measured_lra}:measured_thresh={plan.measured_thresh:.2f}:"
        f"linear=true:print_format=json"
    )


def _peak_cap(src: str, limit_db: float, dst: str) -> str:
    if limit_db < _LIMITER_MIN_DB:
        return f"{src}volume={limit_db:.3f}dB[{dst}]"
    return (
        f"{src}alimiter=limit={limit_db:.3f}dB:level=false:latency=true[{dst}]"
    )


def _submix(lines: list[str], labels: list[str], prefix: str) -> list[str]:
    """Group labels into buses of ``BUS_SIZE``. Recurse if that still exceeds 32."""

    if len(labels) <= BUS_SIZE:
        return labels
    buses: list[str] = []
    for offset in range(0, len(labels), BUS_SIZE):
        chunk = labels[offset : offset + BUS_SIZE]
        name = f"{prefix}{offset // BUS_SIZE}"
        joined = "".join(f"[{label}]" for label in chunk)
        lines.append(
            f"{joined}amix=inputs={len(chunk)}:duration=longest:"
            f"dropout_transition=0:normalize=0[{name}]"
        )
        buses.append(name)
    if len(buses) > BUS_SIZE:
        return _submix(lines, buses, prefix + "b")
    return buses


def _stem_source(path: str | None, label: str, duration: str) -> str:
    if not path:
        return (
            f"anullsrc=channel_layout=stereo:sample_rate=48000,"
            f"atrim=0:{duration},asetpts=PTS-STARTPTS[{label}]"
        )
    return (
        f"amovie=filename={_escape(path)},"
        f"aformat=sample_rates=48000:channel_layouts=stereo,"
        f"atrim=0:{duration},apad=whole_dur={duration},asetpts=PTS-STARTPTS[{label}]"
    )


def _cue(item: object) -> tuple[str, int]:
    if isinstance(item, str):
        return item, 0
    if isinstance(item, (tuple, list)):
        if not item:
            raise ValueError("an SFX cue needs a path")
        start = int(item[1]) if len(item) > 1 else 0
        return str(item[0]), start
    if isinstance(item, dict):
        path = item.get("path") or item.get("file") or item.get("wav")
        if not path:
            raise ValueError("an SFX cue needs a path")
        start = item.get("start_ms", item.get("delay_ms", item.get("offset_ms", 0)))
        return str(path), int(start)
    raise TypeError(f"unsupported SFX cue: {type(item).__name__}")


def _duration(duration_sec: float) -> str:
    value = float(duration_sec)
    if value <= 0:
        raise ValueError("duration_sec must be positive")
    return f"{value:.3f}"


def _codec_for(out_path: str) -> str:
    suffix = Path(out_path).suffix.lower()
    if suffix == ".flac":
        return "flac"
    if suffix in {".wav", ".wave"}:
        return "pcm_s16le"
    raise ValueError(f"master output must be .wav or .flac, got {suffix or out_path!r}")


def _escape(path: str) -> str:
    text = Path(path).expanduser().resolve().as_posix()
    escaped: list[str] = []
    for char in text:
        if char in "\\':,;[] ":
            escaped.append("\\")
        escaped.append(char)
    return "".join(escaped)


def _reject_inline_graph(command: list[str]) -> None:
    if "-filter_complex" in command:
        raise RuntimeError(
            "the graph must be passed via -filter_complex_script, not -filter_complex"
        )


def _argv_length(command: list[str]) -> int:
    return sum(len(part) + 1 for part in command)


def _parse_loudnorm(stderr: str) -> dict:
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("loudnorm did not print JSON stats")
    try:
        return json.loads(stderr[start : end + 1])
    except json.JSONDecodeError as exc:
        raise RuntimeError("loudnorm JSON could not be parsed") from exc


def _parse_ebur128(stderr: str) -> dict:
    if "Summary:" not in stderr:
        raise RuntimeError("ebur128 produced no summary")
    summary = stderr.rsplit("Summary:", 1)[-1]
    try:
        integrated, rest = summary.split("Loudness range:", 1)
        lra_section, peak_section = rest.split("True peak:", 1)
    except ValueError as exc:
        raise RuntimeError("ebur128 summary was incomplete") from exc
    return {
        "i": _number(r"I:\s*([+-]?(?:\d+(?:\.\d+)?|inf))", integrated, "integrated loudness"),
        "th": _number(r"Threshold:\s*([+-]?(?:\d+(?:\.\d+)?|inf))", integrated, "threshold"),
        "lra": _number(r"LRA:\s*([+-]?(?:\d+(?:\.\d+)?|inf))", lra_section, "LRA"),
        "tp": _number(r"Peak:\s*([+-]?(?:\d+(?:\.\d+)?|inf))", peak_section, "true peak"),
    }


def _number(pattern: str, text: str, label: str) -> float:
    match = re.search(pattern, text)
    if not match:
        raise RuntimeError(f"ebur128 produced no {label}")
    return float(match.group(1))


def _finite(value: float) -> bool:
    return value == value and value not in {float("inf"), float("-inf")}


def _reject_silence(stats: dict, label: str) -> None:
    if not _finite(stats["i"]) or not _finite(stats["tp"]):
        raise RuntimeError(f"the {label} is silent; refusing to loudnorm -inf LUFS")
