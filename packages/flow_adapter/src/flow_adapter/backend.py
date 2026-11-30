"""Flow asset backend protocol and the durable episode spend ledger.

Model ids, planning rates, and adapter contracts load from ``providers.yaml``.
A paid video call is refused unless ``budget_reservations`` already holds a
``RESERVED`` row. This module does not open a provider socket.
"""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Protocol, runtime_checkable

DEFAULT_HTTP_TIMEOUT_SEC = 600
OPEN_RESERVATION_STATUSES = ("RESERVED", "COMMITTED", "UNKNOWN_HOLD")
IN_FLIGHT_JOB_STATES = ("SUBMITTING", "RUNNING", "UNKNOWN_RECONCILE")

_CAP_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS trg_budget_cap_guard
BEFORE INSERT ON budget_reservations
WHEN NEW.status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD')
  AND (
    SELECT COALESCE(SUM(micro_usd), 0)
    FROM budget_reservations
    WHERE episode_id = NEW.episode_id
      AND status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD')
  ) + NEW.micro_usd > (
    SELECT CAST(value AS INTEGER)
    FROM budget_meta
    WHERE key = 'episode_cap_micro_usd'
  )
BEGIN
  SELECT RAISE(ABORT, 'BUDGET_CAP_EXCEEDED');
END;
"""


class MissingProviderCredentialsError(RuntimeError):
    """Pre-flight failure: the selected adapter has no usable credentials."""


class BudgetCapError(RuntimeError):
    """The episode clip count, duration, or micro-USD cap rejected the reserve."""


class RegionRestrictedWorkflowError(ValueError):
    """Video-upload edits and extensions are outside the portable prompt modes."""


class RetryBlockedUntilReconcile(RuntimeError):
    """An in-flight or unknown job exists; do not send another paid call."""


class StrikeLimitError(RuntimeError):
    """Safety strikes are exhausted; the scene must take its fallback."""


class FileActivationError(RuntimeError):
    """A Files API upload did not reach ACTIVE, so video create was not called."""


class DisabledProviderError(RuntimeError):
    """providers.yaml marks this provider as not selectable."""


@dataclass(frozen=True)
class DispatchResult:
    state: str
    operation_id: str | None
    frames_required: int
    safety_strikes: int = 0
    next_action: str | None = None
    reservation_status: str | None = None


@dataclass(frozen=True)
class ProviderConfig:
    adapter: str
    model_id: str
    usd_per_sec: float
    max_hero_clips: int
    max_hero_duration_sec: int
    episode_cap_micro_usd: int
    prompt_modes: dict[str, dict[str, int]]
    micro_usd_per_usd: int
    resolution: str
    frame_size: tuple[int, int]
    aspect_ratio: str
    sdk: str
    provider_id: str
    api: str
    timeout_sec: int


@dataclass(frozen=True)
class AdapterContract:
    adapter_id: str
    interchangeable_with_primary: bool
    provider_id: str
    credentials: str | None
    output: str | None
    note: str
    default: bool


@dataclass(frozen=True)
class ProviderRegistry:
    default_adapter: str
    primary: ProviderConfig
    adapters: dict[str, AdapterContract]
    disabled: dict[str, dict]


@runtime_checkable
class FlowAssetBackend(Protocol):
    """Non-interchangeable video adapter selected from providers.yaml."""

    adapter_id: str

    def dispatch(
        self,
        episode_id: str,
        scene_id: str,
        prompt_mode: str,
        duration_sec: float,
        *args,
        **kwargs,
    ) -> DispatchResult:
        """Reserve budget, then ask the injected transport for a clip."""

    def reconcile(self) -> list[str]:
        """Poll UNKNOWN_RECONCILE jobs and settle their reservations."""


class VertexVeoEnterpriseBackend:
    """GCP IAM / Vertex AI / GCS URI contract.

    This stub is not an alias of the Gemini Developer API key. Task 153 does
    not call Vertex.
    """

    def __init__(
        self,
        contract: AdapterContract,
        *,
        gcp_credentials_path: str | None = None,
        gcs_output_uri: str | None = None,
        gemini_api_key: str | None = None,
    ) -> None:
        if contract.interchangeable_with_primary:
            raise DisabledProviderError(
                f"{contract.adapter_id} must stay separate from the primary adapter"
            )
        if gemini_api_key:
            detail = contract.note or "use GCP IAM credentials and a GCS output URI"
            raise MissingProviderCredentialsError(
                f"{contract.adapter_id} cannot use a Developer API key. {detail}"
            )
        self.adapter_id = contract.adapter_id
        self.contract = contract
        self.gcp_credentials_path = gcp_credentials_path
        self.gcs_output_uri = gcs_output_uri

    def dispatch(
        self,
        episode_id: str,
        scene_id: str,
        prompt_mode: str,
        duration_sec: float,
        *args,
        **kwargs,
    ) -> DispatchResult:
        credential = self.contract.credentials or "GCP IAM"
        output = self.contract.output or "GCS URI"
        note = self.contract.note or "separate enterprise adapter"
        raise NotImplementedError(
            f"{self.adapter_id} requires {credential} credentials and {output} output. {note}"
        )

    def reconcile(self) -> list[str]:
        return []


def load_primary(providers_path: str | Path) -> ProviderConfig:
    return load_registry(providers_path).primary


def load_registry(providers_path: str | Path) -> ProviderRegistry:
    path = Path(providers_path)
    root = parse_simple_yaml(path.read_text(encoding="utf-8"))
    video = _mapping(root.get("video"), "video")
    primary = _mapping(video.get("primary"), "video.primary")
    micro = int(_require(root, "micro_usd_per_usd", "providers.yaml"))
    if micro <= 0:
        raise ValueError("micro_usd_per_usd must be a positive integer")
    rate = float(_require(primary, "usd_per_sec", "video.primary"))
    if rate <= 0:
        raise ValueError("video.primary usd_per_sec must be a positive planning rate")
    frame_size = _require(primary, "frame_size", "video.primary")
    if not isinstance(frame_size, list) or len(frame_size) != 2:
        raise ValueError("video.primary frame_size must be [width, height]")
    width, height = int(frame_size[0]), int(frame_size[1])
    if width <= 0 or height <= 0:
        raise ValueError("video.primary frame_size must be positive")
    timeout_sec = int(primary.get("timeout_sec", DEFAULT_HTTP_TIMEOUT_SEC))
    if timeout_sec <= 0:
        raise ValueError("video.primary timeout_sec must be positive")
    disabled = _disabled(root.get("disabled_defaults"))
    model_id = str(_require(primary, "model_id", "video.primary"))
    _reject_disabled_model(model_id, disabled)
    config = ProviderConfig(
        adapter=str(_require(primary, "adapter", "video.primary")),
        model_id=model_id,
        usd_per_sec=rate,
        max_hero_clips=int(_require(primary, "max_hero_clips", "video.primary")),
        max_hero_duration_sec=int(_require(primary, "max_hero_duration_sec", "video.primary")),
        episode_cap_micro_usd=int(_require(primary, "episode_cap_micro_usd", "video.primary")),
        prompt_modes=_modes(_require(primary, "prompt_modes", "video.primary")),
        micro_usd_per_usd=micro,
        resolution=str(_require(primary, "resolution", "video.primary")),
        frame_size=(width, height),
        aspect_ratio=_aspect_ratio(width, height),
        sdk=str(_require(primary, "sdk", "video.primary")),
        provider_id=str(_require(primary, "provider_id", "video.primary")),
        api=str(_require(primary, "api", "video.primary")),
        timeout_sec=timeout_sec,
    )
    adapters = {
        str(name): _contract(str(name), _mapping(raw, f"video.adapters.{name}"))
        for name, raw in _mapping(video.get("adapters"), "video.adapters").items()
    }
    return ProviderRegistry(
        default_adapter=str(_require(video, "default_adapter", "video")),
        primary=config,
        adapters=adapters,
        disabled=disabled,
    )


def estimate_micro_usd(duration_sec: float, usd_per_sec: float, micro_usd_per_usd: int) -> int:
    amount = Decimal(str(duration_sec)) * Decimal(str(usd_per_sec)) * Decimal(int(micro_usd_per_usd))
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def make_idempotency_key(episode_id: str, scene_id: str, prompt: str, attempt: int) -> str:
    prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    raw = f"{episode_id}{scene_id}{prompt_hash}{attempt}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def open_ledger(path: str) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.isolation_level = "IMMEDIATE"
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS budget_meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS budget_reservations (
          id INTEGER PRIMARY KEY,
          episode_id TEXT NOT NULL,
          scene_id TEXT NOT NULL,
          micro_usd INTEGER NOT NULL,
          status TEXT NOT NULL,
          actual_micro_usd INTEGER
        );
        CREATE TABLE IF NOT EXISTS flow_jobs (
          episode_id TEXT NOT NULL,
          scene_id TEXT NOT NULL,
          state TEXT NOT NULL,
          provider_operation_id TEXT,
          idempotency_key TEXT NOT NULL,
          prompt_mode TEXT,
          duration_sec REAL,
          safety_strikes INTEGER NOT NULL DEFAULT 0,
          prompt_v2_safe TEXT,
          attempt_count INTEGER NOT NULL DEFAULT 0,
          UNIQUE(episode_id, scene_id)
        );
        """
    )
    _install_cap_trigger(connection)
    return connection


def bind_episode_cap(connection: sqlite3.Connection, cap_micro_usd: int) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS budget_meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO budget_meta (key, value) VALUES ('episode_cap_micro_usd', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(int(cap_micro_usd)),),
    )
    connection.commit()
    if _table_exists(connection, "budget_reservations"):
        _install_cap_trigger(connection)


def reserve(
    connection: sqlite3.Connection,
    episode_id: str,
    scene_id: str,
    micro_usd: int,
    cap: int,
) -> int:
    bind_episode_cap(connection, cap)
    held = connection.execute(
        """
        SELECT COALESCE(SUM(micro_usd), 0)
        FROM budget_reservations
        WHERE episode_id = ? AND status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD')
        """,
        (episode_id,),
    ).fetchone()[0]
    if int(held) + int(micro_usd) > int(cap):
        raise BudgetCapError("episode cap would be exceeded")
    try:
        cursor = connection.execute(
            """
            INSERT INTO budget_reservations (episode_id, scene_id, micro_usd, status)
            VALUES (?, ?, ?, 'RESERVED')
            """,
            (episode_id, scene_id, int(micro_usd)),
        )
        connection.execute(
            """
            INSERT INTO flow_jobs (episode_id, scene_id, state, idempotency_key)
            VALUES (?, ?, 'SUBMITTING', ?)
            """,
            (episode_id, scene_id, f"{episode_id}:{scene_id}"),
        )
        connection.commit()
    except sqlite3.DatabaseError as exc:
        connection.rollback()
        if "BUDGET_CAP_EXCEEDED" in str(exc):
            raise BudgetCapError("episode cap would be exceeded") from exc
        raise
    return int(cursor.lastrowid)


def mark_unknown(
    connection: sqlite3.Connection,
    episode_id: str,
    scene_id: str,
    operation_id: str,
) -> None:
    connection.execute(
        """
        UPDATE flow_jobs
        SET state = 'UNKNOWN_RECONCILE', provider_operation_id = ?
        WHERE episode_id = ? AND scene_id = ?
        """,
        (operation_id, episode_id, scene_id),
    )
    connection.execute(
        """
        UPDATE budget_reservations
        SET status = 'UNKNOWN_HOLD'
        WHERE episode_id = ? AND scene_id = ? AND status = 'RESERVED'
        """,
        (episode_id, scene_id),
    )
    connection.commit()


def release(connection: sqlite3.Connection, episode_id: str, scene_id: str) -> None:
    connection.execute(
        """
        UPDATE budget_reservations
        SET status = 'RELEASED', micro_usd = 0, actual_micro_usd = 0
        WHERE episode_id = ? AND scene_id = ? AND status != 'RELEASED'
        """,
        (episode_id, scene_id),
    )
    connection.commit()


def parse_simple_yaml(text: str) -> dict:
    """Parse the subset of YAML used by providers.yaml. No extra dependency."""

    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append((indent, stripped))
    if not lines:
        return {}
    mapping, index = _parse_block(lines, 0, lines[0][0])
    if index != len(lines):
        raise ValueError(f"yaml parser stopped early near {lines[index][1]!r}")
    return mapping


def _install_cap_trigger(connection: sqlite3.Connection) -> None:
    connection.execute(_CAP_TRIGGER)
    connection.commit()


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _reject_disabled_model(model_id: str, disabled: dict[str, dict]) -> None:
    for spec in disabled.values():
        if spec.get("selectable_as_default") is not False:
            continue
        family = spec.get("model_family")
        if family and str(family) in model_id:
            raise DisabledProviderError(f"{model_id} matches disabled model family {family}")


def _modes(raw: object) -> dict[str, dict[str, int]]:
    mapping = _mapping(raw, "video.primary.prompt_modes")
    modes: dict[str, dict[str, int]] = {}
    for name, spec in mapping.items():
        fields = _mapping(spec, f"prompt mode {name}")
        modes[str(name)] = {
            "min_sec": int(fields["min_sec"]),
            "max_sec": int(fields["max_sec"]),
            "frames": int(fields["frames"]),
        }
    if not modes:
        raise ValueError("video.primary.prompt_modes is empty")
    return modes


def _contract(adapter_id: str, raw: dict) -> AdapterContract:
    credentials = raw.get("credentials")
    output = raw.get("output")
    return AdapterContract(
        adapter_id=adapter_id,
        interchangeable_with_primary=bool(raw.get("interchangeable_with_primary", False)),
        provider_id=str(raw.get("provider_id", "")),
        credentials=str(credentials) if isinstance(credentials, str) else None,
        output=str(output) if isinstance(output, str) else None,
        note=str(raw.get("note", "")),
        default=bool(raw.get("default", False)),
    )


def _disabled(raw: object) -> dict[str, dict]:
    if raw is None:
        return {}
    mapping = _mapping(raw, "disabled_defaults")
    disabled: dict[str, dict] = {}
    for key, value in mapping.items():
        disabled[str(key)] = value if isinstance(value, dict) else {"value": value}
    return disabled


def _mapping(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a mapping")
    return value


def _require(mapping: dict, key: str, where: str) -> object:
    if key not in mapping:
        raise ValueError(f"{where} is missing {key}")
    return mapping[key]


def _aspect_ratio(width: int, height: int) -> str:
    factor = math.gcd(width, height)
    return f"{width // factor}:{height // factor}"


def _parse_block(lines: list[tuple[int, str]], index: int, indent: int) -> tuple[dict, int]:
    mapping: dict = {}
    while index < len(lines):
        current, text = lines[index]
        if current < indent or text.startswith("- "):
            break
        if current > indent:
            raise ValueError(f"unexpected indent at {text!r}")
        key, separator, rest = text.partition(":")
        if not separator:
            raise ValueError(f"expected key: value near {text!r}")
        index += 1
        rest = rest.strip()
        if rest == "":
            if index < len(lines) and lines[index][0] > current:
                child_indent, child_text = lines[index]
                if child_text.startswith("- "):
                    value, index = _parse_list(lines, index, child_indent)
                else:
                    value, index = _parse_block(lines, index, child_indent)
            else:
                value = {}
        else:
            value = _scalar(rest)
        mapping[key.strip()] = value
    return mapping, index


def _parse_list(lines: list[tuple[int, str]], index: int, indent: int) -> tuple[list, int]:
    items: list = []
    while index < len(lines):
        current, text = lines[index]
        if current < indent or not text.startswith("- "):
            break
        if current > indent:
            raise ValueError(f"unexpected indent at {text!r}")
        item_text = text[2:].strip()
        index += 1
        if item_text == "":
            if index < len(lines) and lines[index][0] > current:
                value, index = _parse_block(lines, index, lines[index][0])
                items.append(value)
            else:
                items.append(None)
            continue
        if ":" in item_text and not item_text.startswith("["):
            key, _, rest = item_text.partition(":")
            rest = rest.strip()
            item: dict = {key.strip(): _scalar(rest) if rest else {}}
            if index < len(lines) and lines[index][0] > current:
                nested, index = _parse_block(lines, index, lines[index][0])
                if rest:
                    item.update(nested)
                else:
                    item[key.strip()] = nested
            items.append(item)
        else:
            items.append(_scalar(item_text))
    return items, index


def _scalar(text: str):
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1]
    if text in {"null", "~", "Null", "NULL"}:
        return None
    if text in {"true", "True", "TRUE"}:
        return True
    if text in {"false", "False", "FALSE"}:
        return False
    if text == "{}":
        return {}
    if text == "[]":
        return []
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_scalar(part.strip()) for part in inner.split(",")]
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text
