"""Primary Gemini Omni Interactions adapter.

The transport is injected. Nothing in this module imports a provider SDK or
opens a socket. ``interactions.create`` runs only after a ``RESERVED``
budget row is committed, and a timeout becomes ``UNKNOWN_RECONCILE`` with no
retry until reconcile.
"""

from __future__ import annotations

import inspect
import sqlite3
from pathlib import Path

from .backend import (
    OPEN_RESERVATION_STATUSES,
    AdapterContract,
    BudgetCapError,
    DisabledProviderError,
    DispatchResult,
    FileActivationError,
    MissingProviderCredentialsError,
    ProviderConfig,
    RegionRestrictedWorkflowError,
    RetryBlockedUntilReconcile,
    StrikeLimitError,
    VertexVeoEnterpriseBackend,
    bind_episode_cap,
    estimate_micro_usd,
    load_registry,
    make_idempotency_key,
    mark_unknown,
    release,
)

FILE_POLL_ATTEMPTS = 5
_PAID_EXCEPTIONS = (TimeoutError, ConnectionError)
_SUCCESS_POLLS = {"SUCCEEDED", "SUCCESS", "COMMITTED"}
_FAILURE_POLLS = {"FAILED", "CANCELLED", "CANCELED"}


class DispatchInterrupted(RuntimeError):
    """The provider may have accepted the call, but no response came back."""

    def __init__(self, message: str, *, operation_id: str | None = None) -> None:
        super().__init__(message)
        self.operation_id = operation_id


class GeminiOmniInteractionsBackend:
    """Default ``FlowAssetBackend``. Adapter id and rates come from config."""

    def __init__(
        self,
        config: ProviderConfig,
        connection,
        transport,
        api_key: str | None = None,
    ) -> None:
        self.config = config
        self.connection = connection
        self.transport = transport
        self.api_key = api_key
        self.adapter_id = config.adapter
        bind_episode_cap(connection, config.episode_cap_micro_usd)

    def dispatch(
        self,
        episode_id: str,
        scene_id: str,
        prompt_mode: str,
        duration_sec: float,
        start_frame: str | None = None,
        end_frame: str | None = None,
        prompt: str = "",
        prompt_v2_safe: str | None = None,
        video_reference: bool = False,
    ) -> DispatchResult:
        self._require_credentials()
        mode = self._portable_mode(prompt_mode, video_reference=video_reference)
        duration = float(duration_sec)
        self._check_duration(mode, duration)
        paths = self._frame_paths(mode, start_frame, end_frame)
        self._reject_if_blocked(episode_id, scene_id)
        micro = estimate_micro_usd(duration, self.config.usd_per_sec, self.config.micro_usd_per_usd)
        self._check_quota(episode_id, duration, micro)
        attempt = self._next_attempt(episode_id, scene_id)
        idempotency_key = make_idempotency_key(episode_id, scene_id, prompt, attempt)
        self._admit(
            episode_id,
            scene_id,
            micro,
            idempotency_key,
            prompt_mode,
            duration,
            prompt_v2_safe,
            attempt,
        )
        try:
            file_names = self._activate_files(paths)
        except Exception:
            self._abort_before_paid(episode_id, scene_id)
            raise
        payload_files = None if mode["frames"] == 0 else file_names
        payload = build_interactions_payload(
            self.config,
            prompt=prompt,
            prompt_mode=prompt_mode,
            duration_sec=duration,
            file_names=payload_files,
            timeout_sec=self.config.timeout_sec,
        )
        try:
            operation = self._paid_create(
                episode_id,
                scene_id,
                prompt_mode,
                duration,
                payload,
                file_names,
            )
        except _PAID_EXCEPTIONS as exc:
            return self._unknown_after_dispatch(episode_id, scene_id, mode, exc)
        except DispatchInterrupted as exc:
            return self._unknown_after_dispatch(episode_id, scene_id, mode, exc)
        operation_id = str(operation["id"])
        self._mark_running(episode_id, scene_id, operation_id)
        if _output_tokens(operation) == 0:
            return self._settle_safety(
                episode_id,
                scene_id,
                operation_id,
                mode["frames"],
                prompt_v2_safe,
            )
        return DispatchResult(
            "RUNNING",
            operation_id,
            mode["frames"],
            reservation_status="RESERVED",
        )

    def reconcile(self) -> list[str]:
        rows = self.connection.execute(
            """
            SELECT episode_id, scene_id, provider_operation_id
            FROM flow_jobs
            WHERE state = 'UNKNOWN_RECONCILE'
            ORDER BY scene_id
            """
        ).fetchall()
        settled: list[str] = []
        for episode_id, scene_id, operation_id in rows:
            if not operation_id:
                continue
            try:
                status = str(self.transport.poll(operation_id)).upper()
            except _PAID_EXCEPTIONS:
                continue
            if status in _SUCCESS_POLLS:
                self.connection.execute(
                    """
                    UPDATE flow_jobs SET state = 'SUCCEEDED'
                    WHERE episode_id = ? AND scene_id = ?
                    """,
                    (episode_id, scene_id),
                )
                self.connection.execute(
                    """
                    UPDATE budget_reservations SET status = 'COMMITTED'
                    WHERE episode_id = ? AND scene_id = ? AND status = 'UNKNOWN_HOLD'
                    """,
                    (episode_id, scene_id),
                )
                self.connection.commit()
                settled.append(scene_id)
            elif status in _FAILURE_POLLS:
                self.connection.execute(
                    """
                    UPDATE flow_jobs SET state = 'FAILED'
                    WHERE episode_id = ? AND scene_id = ?
                    """,
                    (episode_id, scene_id),
                )
                release(self.connection, episode_id, scene_id)
                settled.append(scene_id)
        return settled

    def recover_on_startup(self) -> list[str]:
        """Park leftover SUBMITTING / RUNNING rows so they cannot be retried."""

        rows = self.connection.execute(
            """
            SELECT episode_id, scene_id, provider_operation_id
            FROM flow_jobs
            WHERE state IN ('SUBMITTING', 'RUNNING')
            ORDER BY scene_id
            """
        ).fetchall()
        recovered: list[str] = []
        for episode_id, scene_id, operation_id in rows:
            op_id = operation_id or f"pending-{episode_id}-{scene_id}"
            mark_unknown(self.connection, episode_id, scene_id, op_id)
            recovered.append(scene_id)
        return recovered

    def startup(self) -> list[str]:
        """Reconcile in-flight work before any new paid call is allowed."""

        self.recover_on_startup()
        return self.reconcile()

    def _require_credentials(self) -> None:
        if not self.api_key or not str(self.api_key).strip():
            raise MissingProviderCredentialsError("GEMINI_API_KEY is missing")

    def _portable_mode(self, prompt_mode: str, *, video_reference: bool) -> dict[str, int]:
        if video_reference or prompt_mode not in self.config.prompt_modes:
            portable = ", ".join(sorted(self.config.prompt_modes))
            raise RegionRestrictedWorkflowError(
                "video-upload edits and extensions are region-restricted "
                "(EEA, Switzerland, UK, and some US states); "
                f"portable modes are {portable}"
            )
        return self.config.prompt_modes[prompt_mode]

    def _check_duration(self, mode: dict[str, int], duration_sec: float) -> None:
        if not mode["min_sec"] <= duration_sec <= mode["max_sec"]:
            raise ValueError("duration is outside the mode window")

    def _frame_paths(
        self,
        mode: dict[str, int],
        start_frame: str | None,
        end_frame: str | None,
    ) -> list[str]:
        needed = mode["frames"]
        paths = [path for path in (start_frame, end_frame) if path]
        if needed == 0 and paths:
            raise ValueError("null-frame mode does not accept image files")
        if end_frame and needed < 2:
            raise ValueError("this mode does not accept an end frame")
        if paths and len(paths) != needed:
            raise ValueError("frame count does not match the prompt mode")
        return paths

    def _reject_if_blocked(self, episode_id: str, scene_id: str) -> None:
        job = self._job(episode_id, scene_id)
        if job is None:
            return
        state, strikes = str(job[0]), int(job[1])
        if state in {"SUBMITTING", "RUNNING", "UNKNOWN_RECONCILE"}:
            raise RetryBlockedUntilReconcile(
                f"{episode_id}/{scene_id} is {state}; reconcile before another paid call"
            )
        if strikes >= 2 or state == "STRIKE_2_FALLBACK":
            raise StrikeLimitError(
                f"{episode_id}/{scene_id} reached the safety strike fallback"
            )
        if self._open_reservation(episode_id, scene_id) is not None:
            raise RetryBlockedUntilReconcile(
                f"{episode_id}/{scene_id} still has an open budget reservation"
            )

    def _check_quota(self, episode_id: str, duration_sec: float, micro: int) -> None:
        clips, held_micro, held_sec = self._held(episode_id)
        if clips >= self.config.max_hero_clips:
            raise BudgetCapError("hero clip count would be exceeded")
        if held_sec + duration_sec > float(self.config.max_hero_duration_sec):
            raise BudgetCapError("hero duration would be exceeded")
        if held_micro + micro > self.config.episode_cap_micro_usd:
            raise BudgetCapError("episode cap would be exceeded")

    def _next_attempt(self, episode_id: str, scene_id: str) -> int:
        job = self._job(episode_id, scene_id)
        if job is None:
            return 1
        return int(job[2]) + 1

    def _admit(
        self,
        episode_id: str,
        scene_id: str,
        micro: int,
        idempotency_key: str,
        prompt_mode: str,
        duration_sec: float,
        prompt_v2_safe: str | None,
        attempt: int,
    ) -> None:
        exists = self._job(episode_id, scene_id) is not None
        try:
            self.connection.execute(
                """
                INSERT INTO budget_reservations (episode_id, scene_id, micro_usd, status)
                VALUES (?, ?, ?, 'RESERVED')
                """,
                (episode_id, scene_id, micro),
            )
            if exists:
                self.connection.execute(
                    """
                    UPDATE flow_jobs
                    SET state = 'SUBMITTING',
                        provider_operation_id = NULL,
                        idempotency_key = ?,
                        prompt_mode = ?,
                        duration_sec = ?,
                        prompt_v2_safe = COALESCE(?, prompt_v2_safe),
                        attempt_count = ?
                    WHERE episode_id = ? AND scene_id = ?
                    """,
                    (
                        idempotency_key,
                        prompt_mode,
                        duration_sec,
                        prompt_v2_safe,
                        attempt,
                        episode_id,
                        scene_id,
                    ),
                )
            else:
                self.connection.execute(
                    """
                    INSERT INTO flow_jobs (
                      episode_id, scene_id, state, idempotency_key, prompt_mode,
                      duration_sec, prompt_v2_safe, attempt_count
                    ) VALUES (?, ?, 'SUBMITTING', ?, ?, ?, ?, ?)
                    """,
                    (
                        episode_id,
                        scene_id,
                        idempotency_key,
                        prompt_mode,
                        duration_sec,
                        prompt_v2_safe,
                        attempt,
                    ),
                )
            self.connection.commit()
        except sqlite3.DatabaseError as exc:
            self.connection.rollback()
            if "BUDGET_CAP_EXCEEDED" in str(exc):
                raise BudgetCapError("episode cap would be exceeded") from exc
            raise
        except Exception:
            self.connection.rollback()
            raise

    def _activate_files(self, paths: list[str]) -> list[str]:
        if not paths:
            return []
        upload = getattr(self.transport, "upload_file", None)
        poll_file = getattr(self.transport, "poll_file", None)
        if upload is None or poll_file is None:
            raise FileActivationError("transport has no Files API upload")
        names: list[str] = []
        for path in paths:
            uploaded = upload(path)
            name = str(uploaded["name"] if isinstance(uploaded, dict) else uploaded)
            state = None
            for _ in range(FILE_POLL_ATTEMPTS):
                state = poll_file(name)
                if state == "ACTIVE":
                    break
            if state != "ACTIVE":
                raise FileActivationError(f"file {name} did not become ACTIVE (state={state})")
            names.append(name)
        return names

    def _abort_before_paid(self, episode_id: str, scene_id: str) -> None:
        self.connection.execute(
            """
            UPDATE flow_jobs SET state = 'FAILED'
            WHERE episode_id = ? AND scene_id = ?
            """,
            (episode_id, scene_id),
        )
        release(self.connection, episode_id, scene_id)

    def _paid_create(self, episode_id, scene_id, prompt_mode, duration_sec, payload, files):
        row = self.connection.execute(
            """
            SELECT status FROM budget_reservations
            WHERE episode_id = ? AND scene_id = ? AND status = 'RESERVED'
            ORDER BY id DESC LIMIT 1
            """,
            (episode_id, scene_id),
        ).fetchone()
        if row is None:
            raise BudgetCapError("refusing paid dispatch without a budget reservation")
        create = self.transport.create
        kwargs = {}
        if _accepts(create, "files"):
            kwargs["files"] = files
        if _accepts(create, "payload"):
            kwargs["payload"] = payload
        if _accepts(create, "timeout_sec"):
            kwargs["timeout_sec"] = payload["timeout_sec"]
        return create(scene_id, prompt_mode, duration_sec, self.config.model_id, **kwargs)

    def _unknown_after_dispatch(self, episode_id, scene_id, mode, exc) -> DispatchResult:
        operation_id = getattr(exc, "operation_id", None) or f"pending-{episode_id}-{scene_id}"
        mark_unknown(self.connection, episode_id, scene_id, operation_id)
        return DispatchResult(
            "UNKNOWN_RECONCILE",
            operation_id,
            mode["frames"],
            reservation_status="UNKNOWN_HOLD",
        )

    def _mark_running(self, episode_id: str, scene_id: str, operation_id: str) -> None:
        self.connection.execute(
            """
            UPDATE flow_jobs
            SET state = 'RUNNING', provider_operation_id = ?
            WHERE episode_id = ? AND scene_id = ?
            """,
            (operation_id, episode_id, scene_id),
        )
        self.connection.commit()

    def _settle_safety(
        self,
        episode_id: str,
        scene_id: str,
        operation_id: str,
        frames: int,
        prompt_v2_safe: str | None,
    ) -> DispatchResult:
        job = self._job(episode_id, scene_id)
        strikes = 1 if job is None else int(job[1]) + 1
        fallback = strikes >= 2
        state = "STRIKE_2_FALLBACK" if fallback else "SAFETY_BLOCK"
        self.connection.execute(
            """
            UPDATE flow_jobs
            SET state = ?,
                safety_strikes = ?,
                prompt_v2_safe = COALESCE(?, prompt_v2_safe),
                provider_operation_id = ?
            WHERE episode_id = ? AND scene_id = ?
            """,
            (state, strikes, prompt_v2_safe, operation_id, episode_id, scene_id),
        )
        release(self.connection, episode_id, scene_id)
        return DispatchResult(
            state,
            operation_id,
            frames,
            safety_strikes=strikes,
            next_action="strike_2_fallback" if fallback else "prompt_v2_safe",
            reservation_status="RELEASED",
        )

    def _job(self, episode_id: str, scene_id: str):
        return self.connection.execute(
            """
            SELECT state, safety_strikes, attempt_count
            FROM flow_jobs
            WHERE episode_id = ? AND scene_id = ?
            """,
            (episode_id, scene_id),
        ).fetchone()

    def _open_reservation(self, episode_id: str, scene_id: str):
        placeholders = ", ".join("?" for _ in OPEN_RESERVATION_STATUSES)
        return self.connection.execute(
            f"""
            SELECT id, status FROM budget_reservations
            WHERE episode_id = ? AND scene_id = ? AND status IN ({placeholders})
            ORDER BY id DESC LIMIT 1
            """,
            (episode_id, scene_id, *OPEN_RESERVATION_STATUSES),
        ).fetchone()

    def _held(self, episode_id: str) -> tuple[int, int, float]:
        row = self.connection.execute(
            """
            SELECT
              COUNT(*) AS clips,
              COALESCE(SUM(br.micro_usd), 0) AS micro,
              COALESCE(SUM(fj.duration_sec), 0) AS seconds
            FROM budget_reservations AS br
            LEFT JOIN flow_jobs AS fj
              ON fj.episode_id = br.episode_id AND fj.scene_id = br.scene_id
            WHERE br.episode_id = ?
              AND br.status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD')
            """,
            (episode_id,),
        ).fetchone()
        return int(row[0]), int(row[1]), float(row[2])


InteractionsBackend = GeminiOmniInteractionsBackend


def build_interactions_payload(
    config: ProviderConfig,
    *,
    prompt: str,
    prompt_mode: str,
    duration_sec: float,
    file_names: list[str] | None,
    timeout_sec: int,
) -> dict:
    width, height = config.frame_size
    return {
        "model": config.model_id,
        "api": config.api,
        "method": "interactions.create",
        "sdk": config.sdk,
        "resolution": config.resolution,
        "aspect_ratio": config.aspect_ratio,
        "frame_size": [width, height],
        "timeout_sec": timeout_sec,
        "duration_sec": duration_sec,
        "prompt_mode": prompt_mode,
        "prompt": prompt,
        "files": file_names,
    }


def build_flow_backend(
    providers_path: str | Path,
    connection,
    transport,
    api_key: str | None,
    *,
    adapter_id: str | None = None,
    gcp_credentials_path: str | None = None,
    gcs_output_uri: str | None = None,
):
    registry = load_registry(providers_path)
    chosen = adapter_id or registry.default_adapter
    blocked = registry.disabled.get(chosen)
    if isinstance(blocked, dict) and blocked.get("selectable_as_default") is False:
        status = blocked.get("status", "disabled")
        raise DisabledProviderError(f"{chosen} is not selectable ({status})")
    if chosen == registry.primary.adapter:
        return GeminiOmniInteractionsBackend(registry.primary, connection, transport, api_key)
    contract = registry.adapters.get(chosen)
    if contract is None:
        raise KeyError(f"unknown video adapter {chosen}")
    if _is_enterprise_stub(contract):
        return VertexVeoEnterpriseBackend(
            contract,
            gcp_credentials_path=gcp_credentials_path,
            gcs_output_uri=gcs_output_uri,
            gemini_api_key=api_key,
        )
    raise NotImplementedError(f"{chosen} is a separate adapter. {contract.note}")


def _is_enterprise_stub(contract: AdapterContract) -> bool:
    return (
        not contract.interchangeable_with_primary
        and bool(contract.credentials)
        and bool(contract.output)
    )


def _output_tokens(operation: dict) -> int:
    if "total_output_tokens" in operation:
        return int(operation["total_output_tokens"])
    return int(operation.get("output_tokens", 1))


def _accepts(fn, name: str) -> bool:
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    parameters = list(signature.parameters.values())
    if any(item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters):
        return True
    return name in signature.parameters
