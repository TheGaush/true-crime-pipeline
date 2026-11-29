"""Offline Interactions backend: modes, crash recovery, and the episode cap."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import flow_adapter.backend as backend
import flow_adapter.omni_interactions as omni

REPO = Path(__file__).resolve().parents[3]
PACKAGE = Path(__file__).resolve().parents[1]
PROVIDERS = REPO / "providers.yaml"


class Transport:
    def __init__(self, fail: bool = False, empty: bool = False, poll: str = "SUCCEEDED") -> None:
        self.fail = fail
        self.empty = empty
        self.poll_status = poll
        self.created = 0
        self.payloads: list[dict] = []

    def create(self, scene_id, prompt_mode, duration_sec, model_id, files=None, payload=None, timeout_sec=None):
        self.created += 1
        if payload is not None:
            self.payloads.append(payload)
        if self.fail:
            raise TimeoutError(scene_id)
        tokens = 0 if self.empty else 10
        return {
            "id": f"op-{scene_id}",
            "output_tokens": tokens,
            "total_output_tokens": tokens,
            "mode": prompt_mode,
            "model": model_id,
            "duration": duration_sec,
            "files": files,
            "timeout_sec": timeout_sec,
        }

    def poll(self, operation_id: str) -> str:
        return self.poll_status


def test_registry_loads_rates_and_modes_from_providers_yaml():
    text = PROVIDERS.read_text(encoding="utf-8")
    config = backend.load_primary(PROVIDERS)
    assert f"model_id: {config.model_id}" in text
    assert f"usd_per_sec: {config.usd_per_sec:.2f}" in text
    assert f"episode_cap_micro_usd: {config.episode_cap_micro_usd}" in text
    assert config.episode_cap_micro_usd == 10_400_000
    assert config.max_hero_clips == 10
    assert config.max_hero_duration_sec == 80
    assert config.prompt_modes["TEXT_TO_VIDEO"] == {"min_sec": 3, "max_sec": 15, "frames": 0}
    assert config.prompt_modes["FIRST_FRAME"]["frames"] == 1
    assert config.prompt_modes["FIRST_FRAME"]["max_sec"] == 15
    assert config.prompt_modes["FIRST_AND_LAST_FRAME"]["max_sec"] == 10
    assert config.prompt_modes["FIRST_AND_LAST_FRAME"]["frames"] == 2
    width, height = config.frame_size
    assert width * 9 == height * 16
    assert config.timeout_sec == backend.DEFAULT_HTTP_TIMEOUT_SEC
    assert config.sdk
    assert "veo" not in config.model_id.lower()


def test_source_does_not_hardcode_model_or_rates():
    text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            PACKAGE / "src/flow_adapter/backend.py",
            PACKAGE / "src/flow_adapter/omni_interactions.py",
            PACKAGE / "src/flow_adapter/__init__.py",
        )
    )
    for banned in (
        "gemini-omni-1.2-flash",
        "0.10",
        "0.07",
        "10400000",
        "10_400_000",
        "10.40",
        "720p",
        "veo-3.1",
        "live_sandbox",
        "google.genai",
        "generativelanguage",
    ):
        assert banned not in text
    assert "import socket" not in text


def test_modes_crash_and_cap(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    service = omni.InteractionsBackend(config, connection, Transport(), "test-key")
    assert isinstance(service, backend.FlowAssetBackend)
    text = service.dispatch("ep", "t2v", "TEXT_TO_VIDEO", 4)
    one = service.dispatch("ep", "one", "FIRST_FRAME", 5)
    two = service.dispatch("ep", "two", "FIRST_AND_LAST_FRAME", 8)
    assert text.frames_required == 0 and one.frames_required == 1 and two.frames_required == 2
    assert text.state == "RUNNING"
    stored = connection.execute(
        "SELECT state, provider_operation_id, idempotency_key FROM flow_jobs WHERE scene_id = 't2v'"
    ).fetchone()
    assert stored[0] == "RUNNING"
    assert stored[1] == text.operation_id
    assert stored[2] == backend.make_idempotency_key("ep", "t2v", "", 1)
    crashed = omni.InteractionsBackend(config, connection, Transport(fail=True), "test-key")
    unknown = crashed.dispatch("ep", "lost", "TEXT_TO_VIDEO", 4)
    assert unknown.state == "UNKNOWN_RECONCILE"
    assert unknown.reservation_status == "UNKNOWN_HOLD"
    assert crashed.reconcile() == ["lost"]
    blocked = omni.InteractionsBackend(config, connection, Transport(empty=True), "test-key")
    safety = blocked.dispatch("ep", "safe", "TEXT_TO_VIDEO", 4)
    assert safety.state == "SAFETY_BLOCK"
    try:
        service.dispatch("ep", "over", "TEXT_TO_VIDEO", 4)
        backend.reserve(connection, "ep", "huge", config.episode_cap_micro_usd, config.episode_cap_micro_usd)
        raised = False
    except backend.BudgetCapError:
        raised = True
    assert raised is True
    with pytest.raises(omni.MissingProviderCredentialsError):
        omni.InteractionsBackend(config, connection, Transport(), None).dispatch("ep", "x", "TEXT_TO_VIDEO", 4)


def test_timeout_does_not_retry_until_reconcile(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport(fail=True, poll="FAILED")
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    result = service.dispatch("ep", "lost", "TEXT_TO_VIDEO", 4)
    assert result.state == "UNKNOWN_RECONCILE"
    hold = connection.execute(
        "SELECT status FROM budget_reservations WHERE scene_id = 'lost'"
    ).fetchone()
    assert hold[0] == "UNKNOWN_HOLD"
    with pytest.raises(omni.RetryBlockedUntilReconcile):
        service.dispatch("ep", "lost", "TEXT_TO_VIDEO", 4)
    assert transport.created == 1
    assert service.reconcile() == ["lost"]
    released = connection.execute(
        "SELECT status, actual_micro_usd FROM budget_reservations WHERE scene_id = 'lost'"
    ).fetchone()
    assert released[0] == "RELEASED"
    assert released[1] == 0
    transport.fail = False
    retried = service.dispatch("ep", "lost", "TEXT_TO_VIDEO", 4)
    assert retried.state == "RUNNING"
    assert transport.created == 2


def test_startup_reconciles_inflight_before_retry(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport(poll="FAILED")
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    backend.reserve(connection, "ep", "crashed", 100, config.episode_cap_micro_usd)
    with pytest.raises(omni.RetryBlockedUntilReconcile):
        service.dispatch("ep", "crashed", "TEXT_TO_VIDEO", 4)
    assert transport.created == 0
    assert service.startup() == ["crashed"]
    assert connection.execute(
        "SELECT status FROM budget_reservations WHERE scene_id = 'crashed'"
    ).fetchone()[0] == "RELEASED"
    result = service.dispatch("ep", "crashed", "TEXT_TO_VIDEO", 4)
    assert result.state == "RUNNING"
    assert transport.created == 1


def test_paid_create_requires_a_reservation(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    with pytest.raises(backend.BudgetCapError, match="budget reservation"):
        service._paid_create("ep", "ghost", "TEXT_TO_VIDEO", 4, {"timeout_sec": config.timeout_sec}, [])
    assert transport.created == 0


def test_missing_credentials_are_preflight(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "   ")
    with pytest.raises(backend.MissingProviderCredentialsError, match="GEMINI_API_KEY"):
        service.dispatch("ep", "x", "TEXT_TO_VIDEO", 4)
    assert transport.created == 0
    assert connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone()[0] == 0


def test_dollar_cap_is_enforced_by_sqlite_trigger(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    backend.bind_episode_cap(connection, config.episode_cap_micro_usd)
    connection.execute(
        """
        INSERT INTO budget_reservations (episode_id, scene_id, micro_usd, status)
        VALUES ('ep', 'full', ?, 'RESERVED')
        """,
        (config.episode_cap_micro_usd,),
    )
    connection.commit()
    with pytest.raises(sqlite3.IntegrityError, match="BUDGET_CAP_EXCEEDED"):
        connection.execute(
            """
            INSERT INTO budget_reservations (episode_id, scene_id, micro_usd, status)
            VALUES ('ep', 'one-more', 1, 'RESERVED')
            """
        )
    connection.rollback()


def test_planning_rate_and_model_come_from_config(tmp_path):
    path = _write_providers(tmp_path, rate="0.25", cap=5_000_000, timeout=900, resolution="480p", model="model-from-yaml")
    config = backend.load_primary(path)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    seen: dict = {}

    class Recording(Transport):
        def create(self, scene_id, prompt_mode, duration_sec, model_id, files=None, payload=None, timeout_sec=None):
            seen["status"] = connection.execute(
                "SELECT status FROM budget_reservations WHERE scene_id = ?",
                (scene_id,),
            ).fetchone()[0]
            seen["state"] = connection.execute(
                "SELECT state FROM flow_jobs WHERE scene_id = ?",
                (scene_id,),
            ).fetchone()[0]
            return super().create(
                scene_id, prompt_mode, duration_sec, model_id, files, payload, timeout_sec
            )

    transport = Recording()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    result = service.dispatch("ep", "clip", "TEXT_TO_VIDEO", 4)
    assert result.state == "RUNNING"
    assert seen == {"status": "RESERVED", "state": "SUBMITTING"}
    assert transport.payloads[0]["model"] == "model-from-yaml"
    assert transport.payloads[0]["resolution"] == "480p"
    assert transport.payloads[0]["timeout_sec"] == 900
    assert transport.payloads[0]["aspect_ratio"] == "16:9"
    assert transport.payloads[0]["files"] is None
    reserved = connection.execute(
        "SELECT micro_usd FROM budget_reservations WHERE scene_id = 'clip'"
    ).fetchone()[0]
    assert reserved == 1_000_000
    with pytest.raises(omni.RetryBlockedUntilReconcile):
        service.dispatch("ep", "clip", "TEXT_TO_VIDEO", 4)
    assert transport.created == 1


def test_unknown_hold_counts_against_the_cap(tmp_path):
    path = _write_providers(tmp_path, rate="0.25", cap=1_500_000)
    config = backend.load_primary(path)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport(fail=True)
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    unknown = service.dispatch("ep", "held", "TEXT_TO_VIDEO", 4)
    assert unknown.state == "UNKNOWN_RECONCILE"
    with pytest.raises(backend.BudgetCapError):
        service.dispatch("ep", "other", "TEXT_TO_VIDEO", 4)
    assert transport.created == 1


def test_clip_count_and_duration_caps_follow_config(tmp_path):
    clips = _write_providers(tmp_path, rate="0.25", cap=9_000_000, clips=1, name="clips.yaml")
    config = backend.load_primary(clips)
    connection = backend.open_ledger(str(tmp_path / "clips.db"))
    transport = Transport()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    assert service.dispatch("ep", "a", "TEXT_TO_VIDEO", 4).state == "RUNNING"
    with pytest.raises(backend.BudgetCapError, match="clip count"):
        service.dispatch("ep", "b", "TEXT_TO_VIDEO", 4)
    assert transport.created == 1

    duration = _write_providers(tmp_path, rate="0.25", cap=9_000_000, duration=5, name="duration.yaml")
    duration_config = backend.load_primary(duration)
    duration_db = backend.open_ledger(str(tmp_path / "duration.db"))
    duration_transport = Transport()
    duration_service = omni.GeminiOmniInteractionsBackend(
        duration_config, duration_db, duration_transport, "test-key"
    )
    assert duration_service.dispatch("ep", "a", "TEXT_TO_VIDEO", 4).state == "RUNNING"
    with pytest.raises(backend.BudgetCapError, match="duration"):
        duration_service.dispatch("ep", "b", "TEXT_TO_VIDEO", 4)
    assert duration_transport.created == 1


def test_duration_windows_and_null_frames(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    with pytest.raises(ValueError):
        service.dispatch("ep", "short", "TEXT_TO_VIDEO", 2)
    with pytest.raises(ValueError):
        service.dispatch("ep", "long", "TEXT_TO_VIDEO", 16)
    with pytest.raises(ValueError):
        service.dispatch("ep", "pair", "FIRST_AND_LAST_FRAME", 11)
    with pytest.raises(ValueError):
        service.dispatch("ep", "framed", "TEXT_TO_VIDEO", 4, start_frame="start.png")
    assert transport.created == 0
    assert connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone()[0] == 0
    assert service.dispatch("ep", "max-text", "TEXT_TO_VIDEO", 15).frames_required == 0
    assert service.dispatch("ep", "max-pair", "FIRST_AND_LAST_FRAME", 10).frames_required == 2
    assert transport.created == 2


def test_files_api_waits_until_active(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    events: list[tuple] = []

    class Files(Transport):
        def upload_file(self, path: str) -> dict:
            events.append(("upload", path))
            return {"name": f"files/{Path(path).name}", "state": "PROCESSING"}

        def poll_file(self, name: str) -> str:
            events.append(("poll", name))
            return "ACTIVE"

        def create(self, scene_id, prompt_mode, duration_sec, model_id, files=None, payload=None, timeout_sec=None):
            assert connection.execute(
                "SELECT status FROM budget_reservations WHERE scene_id = ?",
                (scene_id,),
            ).fetchone()[0] == "RESERVED"
            events.append(("create", tuple(files or [])))
            return super().create(
                scene_id, prompt_mode, duration_sec, model_id, files, payload, timeout_sec
            )

    transport = Files()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    result = service.dispatch(
        "ep",
        "pair",
        "FIRST_AND_LAST_FRAME",
        8,
        start_frame="start.png",
        end_frame="end.png",
    )
    assert result.frames_required == 2
    assert result.state == "RUNNING"
    assert events == [
        ("upload", "start.png"),
        ("poll", "files/start.png"),
        ("upload", "end.png"),
        ("poll", "files/end.png"),
        ("create", ("files/start.png", "files/end.png")),
    ]
    assert transport.payloads[0]["files"] == ["files/start.png", "files/end.png"]


def test_files_that_never_activate_do_not_create(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))

    class Stuck(Transport):
        def upload_file(self, path: str) -> dict:
            return {"name": "files/start.png", "state": "PROCESSING"}

        def poll_file(self, name: str) -> str:
            return "PROCESSING"

    transport = Stuck()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    with pytest.raises(backend.FileActivationError):
        service.dispatch("ep", "one", "FIRST_FRAME", 5, start_frame="start.png")
    assert transport.created == 0
    row = connection.execute(
        "SELECT status, actual_micro_usd FROM budget_reservations WHERE scene_id = 'one'"
    ).fetchone()
    assert row[0] == "RELEASED"
    assert row[1] == 0


def test_safety_filter_releases_and_strikes(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport(empty=True)
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    safe_prompt = "flashlight beam across an empty table"
    first = service.dispatch("ep", "safe", "TEXT_TO_VIDEO", 4, prompt_v2_safe=safe_prompt)
    assert first.state == "SAFETY_BLOCK"
    assert first.safety_strikes == 1
    assert first.next_action == "prompt_v2_safe"
    row = connection.execute(
        """
        SELECT budget_reservations.status, budget_reservations.actual_micro_usd, flow_jobs.prompt_v2_safe
        FROM budget_reservations
        JOIN flow_jobs ON flow_jobs.scene_id = budget_reservations.scene_id
        WHERE budget_reservations.scene_id = 'safe'
        """
    ).fetchone()
    assert row[0] == "RELEASED"
    assert row[1] == 0
    assert row[2] == safe_prompt
    second = service.dispatch("ep", "safe", "TEXT_TO_VIDEO", 4, prompt_v2_safe=safe_prompt)
    assert second.state == "STRIKE_2_FALLBACK"
    assert second.safety_strikes == 2
    assert second.next_action == "strike_2_fallback"
    with pytest.raises(backend.StrikeLimitError):
        service.dispatch("ep", "safe", "TEXT_TO_VIDEO", 4)
    assert transport.created == 2


def test_region_guard_blocks_video_reference(tmp_path):
    config = backend.load_primary(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    transport = Transport()
    service = omni.GeminiOmniInteractionsBackend(config, connection, transport, "test-key")
    with pytest.raises(backend.RegionRestrictedWorkflowError, match="region-restricted"):
        service.dispatch("ep", "edit", "TEXT_TO_VIDEO", 4, video_reference=True)
    with pytest.raises(backend.RegionRestrictedWorkflowError):
        service.dispatch("ep", "extend", "VIDEO_EXTENSION", 4)
    assert transport.created == 0
    assert connection.execute("SELECT COUNT(*) FROM budget_reservations").fetchone()[0] == 0


def test_vertex_contract_is_not_the_developer_key():
    registry = backend.load_registry(PROVIDERS)
    contract = next(
        item
        for item in registry.adapters.values()
        if item.credentials and item.output and not item.interchangeable_with_primary
    )
    with pytest.raises(backend.MissingProviderCredentialsError, match="Developer API key"):
        backend.VertexVeoEnterpriseBackend(contract, gemini_api_key="dev-key")
    stub = backend.VertexVeoEnterpriseBackend(
        contract,
        gcp_credentials_path="iam.json",
        gcs_output_uri="gs://bucket/out",
    )
    assert isinstance(stub, backend.FlowAssetBackend)
    with pytest.raises(NotImplementedError) as caught:
        stub.dispatch("ep", "sc", "TEXT_TO_VIDEO", 4)
    message = str(caught.value)
    assert contract.credentials in message
    assert contract.output in message
    assert contract.note in message
    assert stub.reconcile() == []


def test_default_backend_is_the_primary_adapter(tmp_path):
    registry = backend.load_registry(PROVIDERS)
    connection = backend.open_ledger(str(tmp_path / "pipeline.db"))
    built = omni.build_flow_backend(PROVIDERS, connection, Transport(), "test-key")
    assert isinstance(built, omni.GeminiOmniInteractionsBackend)
    assert not isinstance(built, backend.VertexVeoEnterpriseBackend)
    assert built.adapter_id == registry.default_adapter == registry.primary.adapter
    assert built.config.model_id == registry.primary.model_id
    shut = next(
        key
        for key, spec in registry.disabled.items()
        if spec.get("selectable_as_default") is False
    )
    with pytest.raises(backend.DisabledProviderError):
        omni.build_flow_backend(PROVIDERS, connection, Transport(), "test-key", adapter_id=shut)


def _write_providers(
    tmp_path: Path,
    *,
    rate: str,
    cap: int,
    timeout: int = 600,
    resolution: str = "480p",
    model: str = "model-from-yaml",
    clips: int = 10,
    duration: int = 80,
    name: str = "providers.yaml",
) -> Path:
    path = tmp_path / name
    path.write_text(
        f"""
version: 4
micro_usd_per_usd: 1000000
video:
  default_adapter: PRIMARY_ADAPTER
  primary:
    adapter: PRIMARY_ADAPTER
    provider_id: example_video
    model_id: {model}
    api: example_interactions
    sdk: example-sdk>=1
    resolution: {resolution}
    frame_size: [640, 360]
    usd_per_sec: {rate}
    max_hero_clips: {clips}
    max_hero_duration_sec: {duration}
    episode_cap_micro_usd: {cap}
    timeout_sec: {timeout}
    prompt_modes:
      TEXT_TO_VIDEO:
        min_sec: 3
        max_sec: 15
        frames: 0
      FIRST_FRAME:
        min_sec: 3
        max_sec: 15
        frames: 1
      FIRST_AND_LAST_FRAME:
        min_sec: 3
        max_sec: 10
        frames: 2
  adapters:
    OTHER_ENTERPRISE:
      interchangeable_with_primary: false
      provider_id: other
      default: false
      credentials: other_iam
      output: other_uri
      note: Separate contract.
disabled_defaults: {{}}
""",
        encoding="utf-8",
    )
    return path
