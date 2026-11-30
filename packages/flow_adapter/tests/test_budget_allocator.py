"""Admission control for the per-episode USD ledger and optional daily credits."""

from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "flow_adapter" / "budget_allocator.py"
_SPEC = importlib.util.spec_from_file_location("tc159_budget", _PATH)
assert _SPEC and _SPEC.loader
budget = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = budget
_SPEC.loader.exec_module(budget)

_REPO = Path(__file__).resolve().parents[3]


def test_cap_unknown_hold_and_daily_lock(tmp_path: Path):
    connection = budget.open_ledger(str(tmp_path / "pipeline.db"))
    budget.reserve(connection, "ep", "a", 4_000_000)
    budget.mark_unknown(connection, "ep", "a")
    shot = budget.snapshot(connection, "ep")
    assert shot.unknown_hold_micro_usd == 4_000_000
    assert shot.reserved_micro_usd == 0
    assert shot.committed_micro_usd == 0
    assert shot.remaining_cap_micro_usd == 6_400_000
    with pytest.raises(budget.BudgetCapError):
        budget.reserve(connection, "ep", "b", 7_000_000)
    budget.release(connection, "ep", "a")
    released = connection.execute(
        "SELECT status, micro_usd FROM budget_reservations WHERE scene_id = 'a'"
    ).fetchone()
    assert released["status"] == "RELEASED"
    assert released["micro_usd"] == 0
    assert budget.snapshot(connection, "ep").remaining_cap_micro_usd == budget.EPISODE_CAP_MICRO_USD
    reset = budget.refill_account(connection, "tab-1", 1_000)
    assert reset - 1_000 == 86_700_000
    with pytest.raises(budget.BudgetCapError):
        budget.refill_account(connection, "tab-1", reset - 1)
    assert budget.refill_account(connection, "tab-1", reset) == reset + 86_700_000
    connection.close()


def test_base_plan_is_ten_clips_eighty_seconds_plus_escrow(tmp_path: Path):
    plan = budget.load_hero_plan()
    assert plan.source == "providers.yaml"
    assert plan.max_hero_clips == 10
    assert plan.max_hero_duration_sec == 80
    assert plan.usd_per_sec_micro == 100_000
    assert plan.base_micro_usd == 8_000_000
    assert plan.retake_escrow_micro_usd == 2_400_000
    assert plan.episode_cap_micro_usd == 10_400_000
    assert plan.base_micro_usd == plan.max_hero_duration_sec * plan.usd_per_sec_micro
    assert plan.base_micro_usd + plan.retake_escrow_micro_usd == plan.episode_cap_micro_usd
    assert plan.daily_credit_cap == 50
    assert plan.daily_lock_ms == 86_400_000 + 300_000 == budget.DAILY_LOCK_MS

    per_clip = plan.base_micro_usd // plan.max_hero_clips
    connection = budget.open_ledger(str(tmp_path / "pipeline.db"))
    for index in range(plan.max_hero_clips):
        budget.reserve(connection, "ep", f"hero-{index}", per_clip)
    held = budget.snapshot(connection, "ep")
    assert held.reserved_micro_usd == plan.base_micro_usd
    assert held.remaining_cap_micro_usd == plan.retake_escrow_micro_usd
    budget.reserve(connection, "ep", "retake", plan.retake_escrow_micro_usd)
    assert budget.snapshot(connection, "ep").remaining_cap_micro_usd == 0
    with pytest.raises(budget.BudgetCapError):
        budget.reserve(connection, "ep", "one-more", 1)

    assert budget.commit_spend(connection, "ep", "hero-0") == 1
    billed = budget.snapshot(connection, "ep")
    assert billed.committed_micro_usd == per_clip
    assert billed.reserved_micro_usd == plan.episode_cap_micro_usd - per_clip
    assert billed.remaining_cap_micro_usd == 0
    assert budget.release(connection, "ep", "hero-0") == 0
    assert budget.mark_unknown(connection, "ep", "hero-0") == 0
    assert budget.snapshot(connection, "ep").committed_micro_usd == per_clip
    connection.close()


def test_sixteen_concurrent_reserves_cannot_overspend(tmp_path: Path):
    path = str(tmp_path / "pipeline.db")
    budget.open_ledger(path).close()
    barrier = threading.Barrier(16)
    results: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        connection = budget.open_ledger(path)
        try:
            barrier.wait(20)
            try:
                budget.reserve(connection, "ep", f"scene-{index}", 1_000_000)
                outcome = "ok"
            except budget.BudgetCapError:
                outcome = "cap"
            with lock:
                results.append(outcome)
        except BaseException as exc:
            with lock:
                errors.append(repr(exc))
            try:
                barrier.abort()
            except Exception:
                pass
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not errors, errors
    assert not any(thread.is_alive() for thread in threads)
    assert sorted(results) == ["cap"] * 6 + ["ok"] * 10

    audit = budget.open_ledger(path)
    shot = budget.snapshot(audit, "ep")
    assert shot.reserved_micro_usd == 10_000_000
    assert shot.committed_micro_usd == 0
    assert shot.unknown_hold_micro_usd == 0
    assert shot.remaining_cap_micro_usd == 400_000
    assert (
        shot.reserved_micro_usd + shot.committed_micro_usd + shot.unknown_hold_micro_usd
        <= budget.EPISODE_CAP_MICRO_USD
    )
    budget.reserve(audit, "ep", "tail", 400_000)
    assert budget.snapshot(audit, "ep").remaining_cap_micro_usd == 0
    with pytest.raises(budget.BudgetCapError):
        budget.reserve(audit, "ep", "overflow", 1)
    audit.close()

    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "\n".join(
                [
                    "import importlib.util, sys",
                    f"spec = importlib.util.spec_from_file_location('tc159_child', {str(_PATH)!r})",
                    "module = importlib.util.module_from_spec(spec)",
                    "sys.modules[spec.name] = module",
                    "spec.loader.exec_module(module)",
                    f"connection = module.open_ledger({path!r})",
                    "try:",
                    "    module.reserve(connection, 'ep', 'from-other-process', 1)",
                    "except module.BudgetCapError:",
                    "    sys.exit(0)",
                    "sys.exit(2)",
                ]
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert child.returncode == 0, child.stderr


def test_crash_restart_keeps_unknown_hold_until_zero_release(tmp_path: Path):
    path = str(tmp_path / "pipeline.db")
    first = budget.open_ledger(path)
    budget.reserve(first, "ep", "hero", 8_000_000)
    first.close()

    restarted = budget.open_ledger(path)
    assert budget.recover_crashed_reservations(restarted, "ep") == 1
    assert budget.recover_crashed_reservations(restarted, "ep") == 0
    shot = budget.snapshot(restarted, "ep")
    assert shot.reserved_micro_usd == 0
    assert shot.unknown_hold_micro_usd == 8_000_000
    assert shot.remaining_cap_micro_usd == 2_400_000
    with pytest.raises(budget.BudgetCapError):
        budget.reserve(restarted, "ep", "too-big", 2_400_001)
    budget.reserve(restarted, "ep", "retake", 2_400_000)
    budget.release(restarted, "ep", "hero")
    row = restarted.execute(
        "SELECT status, micro_usd FROM budget_reservations WHERE scene_id = 'hero'"
    ).fetchone()
    assert row["status"] == "RELEASED"
    assert row["micro_usd"] == 0
    after = budget.snapshot(restarted, "ep")
    assert after.unknown_hold_micro_usd == 0
    assert after.reserved_micro_usd == 2_400_000
    assert after.remaining_cap_micro_usd == 8_000_000
    restarted.close()


def test_trigger_rejects_raw_overspend_and_episodes_are_independent(tmp_path: Path):
    connection = budget.open_ledger(str(tmp_path / "pipeline.db"))
    trigger = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'trg_budget_cap_guard'"
    ).fetchone()
    assert trigger is not None
    assert "BUDGET_CAP_EXCEEDED" in trigger["sql"]
    assert "UNKNOWN_HOLD" in trigger["sql"]

    connection.execute(
        "INSERT INTO episodes (episode_id, video_budget_cap_micro_usd) VALUES ('tiny', 500)"
    )
    budget.reserve(connection, "tiny", "a", 500)
    with pytest.raises(sqlite3.IntegrityError, match="BUDGET_CAP_EXCEEDED"):
        connection.execute(
            """
            INSERT INTO budget_reservations (episode_id, scene_id, micro_usd, status)
            VALUES ('tiny', 'raw', 1, 'RESERVED')
            """
        )
    with pytest.raises(sqlite3.IntegrityError, match="BUDGET_CAP_EXCEEDED"):
        connection.execute(
            "UPDATE budget_reservations SET micro_usd = micro_usd + 1 WHERE episode_id = 'tiny'"
        )
    budget.reserve(connection, "other", "a", budget.EPISODE_CAP_MICRO_USD)
    assert budget.snapshot(connection, "other").remaining_cap_micro_usd == 0
    assert budget.snapshot(connection, "tiny").remaining_cap_micro_usd == 0
    connection.close()


def test_daily_credits_follow_the_batch_desk_lock(tmp_path: Path):
    queries = (_REPO / "schema" / "queries.sql").read_text(encoding="utf-8")
    assert _named_query(queries, "atomic_refill_and_reserve_daily_account_credits") == budget.REFILL_SQL
    assert _named_query(queries, "refund_daily_account_credits") == budget.REFUND_SQL

    connection = budget.open_ledger(str(tmp_path / "pipeline.db"))
    budget.ensure_google_account(connection, "acct_1")
    budget.ensure_google_account(connection, "acct_2")
    t0 = 1_700_000_000_000
    expected_reset = t0 + 86_400_000 + 300_000

    opened = budget.atomic_refill_and_reserve_daily_account_credits(connection, "acct_1", 20, t0)
    assert opened is not None
    assert opened.daily_credits_left == 30
    assert opened.first_daily_spend_utc_ms == t0
    assert opened.next_daily_reset_utc_ms == expected_reset
    again = budget.atomic_refill_and_reserve_daily_account_credits(connection, "acct_1", 15, t0 + 1)
    assert again is not None
    assert again.daily_credits_left == 15
    assert again.first_daily_spend_utc_ms == t0
    assert again.next_daily_reset_utc_ms == expected_reset
    assert budget.atomic_refill_and_reserve_daily_account_credits(connection, "acct_1", 16, expected_reset - 1) is None
    assert connection.execute(
        "SELECT daily_credits_left FROM google_accounts WHERE account_id = 'acct_1'"
    ).fetchone()["daily_credits_left"] == 15

    other = budget.atomic_refill_and_reserve_daily_account_credits(connection, "acct_2", 1, t0)
    assert other is not None
    assert other.daily_credits_left == 49

    drained = budget.atomic_refill_and_reserve_daily_account_credits(connection, "acct_1", 50, expected_reset)
    assert drained is not None
    assert drained.daily_credits_left == 0
    assert drained.first_daily_spend_utc_ms == expected_reset
    assert drained.next_daily_reset_utc_ms == expected_reset + 86_400_000 + 300_000
    assert (
        budget.atomic_refill_and_reserve_daily_account_credits(
            connection, "acct_1", 1, drained.next_daily_reset_utc_ms - 1
        )
        is None
    )

    budget.refund_daily_account_credits(connection, "rf-1", "acct_1", 5, expected_reset + 1, "res-1")
    assert connection.execute(
        "SELECT daily_credits_left FROM google_accounts WHERE account_id = 'acct_1'"
    ).fetchone()["daily_credits_left"] == 5
    with pytest.raises(budget.DuplicateRefundError):
        budget.refund_daily_account_credits(connection, "rf-1", "acct_1", 5, expected_reset + 2, "res-1")
    assert connection.execute(
        "SELECT daily_credits_left FROM google_accounts WHERE account_id = 'acct_1'"
    ).fetchone()["daily_credits_left"] == 5

    connection.execute(
        """
        UPDATE google_accounts
        SET daily_credits_left = 48, daily_credits_cap = 50, next_daily_reset_utc_ms = ?
        WHERE account_id = 'acct_1'
        """,
        (expected_reset + 10_000,),
    )
    budget.refund_daily_account_credits(connection, "rf-clamp", "acct_1", 5, expected_reset + 3)
    assert connection.execute(
        "SELECT daily_credits_left FROM google_accounts WHERE account_id = 'acct_1'"
    ).fetchone()["daily_credits_left"] == 50
    connection.execute(
        "UPDATE google_accounts SET next_daily_reset_utc_ms = ? WHERE account_id = 'acct_1'",
        (expected_reset,),
    )
    budget.refund_daily_account_credits(connection, "rf-late", "acct_1", 5, expected_reset)
    assert connection.execute(
        "SELECT daily_credits_left FROM google_accounts WHERE account_id = 'acct_1'"
    ).fetchone()["daily_credits_left"] == 50
    connection.close()


def test_sixteen_concurrent_credit_reserves_cannot_overspend(tmp_path: Path):
    path = str(tmp_path / "pipeline.db")
    primer = budget.open_ledger(path)
    budget.ensure_google_account(primer, "acct_1")
    primer.close()
    barrier = threading.Barrier(16)
    results: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()
    now_ms = 1_700_000_000_000

    def worker(index: int) -> None:
        connection = budget.open_ledger(path)
        try:
            barrier.wait(20)
            try:
                row = budget.atomic_refill_and_reserve_daily_account_credits(connection, "acct_1", 5, now_ms)
                outcome = "ok" if row is not None else "locked"
            except budget.BudgetCapError:
                outcome = "locked"
            with lock:
                results.append(outcome)
        except BaseException as exc:
            with lock:
                errors.append(repr(exc))
            try:
                barrier.abort()
            except Exception:
                pass
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not errors, errors
    assert sorted(results) == ["locked"] * 6 + ["ok"] * 10
    audit = budget.open_ledger(path)
    left = audit.execute(
        "SELECT daily_credits_left FROM google_accounts WHERE account_id = 'acct_1'"
    ).fetchone()["daily_credits_left"]
    assert left == 0
    audit.close()


def test_missing_yaml_uses_the_documented_plan(tmp_path: Path):
    plan = budget.load_hero_plan(tmp_path / "missing.yaml")
    assert plan.source == "default"
    assert plan.max_hero_clips == 10
    assert plan.max_hero_duration_sec == 80
    assert plan.base_micro_usd == 8_000_000
    assert plan.retake_escrow_micro_usd == 2_400_000
    assert plan.episode_cap_micro_usd == budget.EPISODE_CAP_MICRO_USD
    assert plan.daily_lock_ms == budget.DAILY_LOCK_MS


def test_telemetry_database_is_refused(tmp_path: Path):
    with pytest.raises(ValueError, match="telemetry.db"):
        budget.open_ledger(str(tmp_path / "telemetry.db"))


def test_ledger_does_not_import_desk_or_gemini():
    source = _PATH.read_text(encoding="utf-8")
    assert "batch_desk_backend" not in source
    assert "omni_interactions" not in source


def _named_query(text: str, name: str) -> str:
    marker = f"-- name: {name}\n"
    start = text.index(marker) + len(marker)
    rest = text[start:]
    end = rest.find("\n-- name:")
    body = rest if end < 0 else rest[:end]
    return body.strip()
