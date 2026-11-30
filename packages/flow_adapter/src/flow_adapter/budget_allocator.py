"""Durable per-episode USD admission control.

Spend is admitted only by inserting a ``budget_reservations`` row.
``trg_budget_cap_guard`` rejects the insert when reserved, committed, and
unknown-hold micro-USD would pass the episode cap. Callers use
``BEGIN IMMEDIATE``, so concurrent reserves queue on the writer lock and the
trigger sees already committed holds.

The cap is the single-config hero plan: 10 clips, 80 seconds, ``$8.00`` at
``$0.10/sec``, plus ``$2.40`` retake escrow = ``$10.40`` (``10_400_000``
micro-USD). A crashed ``RESERVED`` row stays on the books as ``UNKNOWN_HOLD``
until reconciliation marks it ``RELEASED`` at ``$0``.

Optional batch-desk daily credits use the same ``24h+5m`` statements as
``schema/queries.sql``. This module does not import the desk or Gemini
backends. It never opens ``telemetry.db``.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

EPISODE_CAP_MICRO_USD = 10_400_000
BASE_PLAN_MICRO_USD = 8_000_000
RETAKE_ESCROW_MICRO_USD = 2_400_000
MAX_HERO_CLIPS = 10
MAX_HERO_DURATION_SEC = 80
USD_PER_SEC_MICRO = 100_000
DAILY_CREDIT_CAP = 50
DAILY_LOCK_MS = 86_400_000 + 300_000
_CAP_FALLBACK_MICRO_USD = EPISODE_CAP_MICRO_USD

# Copied from schema/queries.sql. Inlined so a missing desk package cannot
# change the lock, and so this module does not import that package.
REFILL_SQL = """\
UPDATE google_accounts
SET
  daily_credits_left = CASE
    WHEN next_daily_reset_utc_ms = 0 OR :now_ms >= next_daily_reset_utc_ms
      THEN daily_credits_cap - :credits
    ELSE daily_credits_left - :credits
  END,
  first_daily_spend_utc_ms = CASE
    WHEN next_daily_reset_utc_ms = 0 OR :now_ms >= next_daily_reset_utc_ms
      THEN :now_ms
    ELSE first_daily_spend_utc_ms
  END,
  next_daily_reset_utc_ms = CASE
    WHEN next_daily_reset_utc_ms = 0 OR :now_ms >= next_daily_reset_utc_ms
      THEN :now_ms + 86400000 + 300000
    ELSE next_daily_reset_utc_ms
  END
WHERE account_id = :account_id
  AND :credits > 0
  AND :credits <= daily_credits_cap
  AND (
    (next_daily_reset_utc_ms = 0 OR :now_ms >= next_daily_reset_utc_ms)
    OR (:now_ms < next_daily_reset_utc_ms AND daily_credits_left >= :credits)
  )
RETURNING account_id, daily_credits_left, first_daily_spend_utc_ms, next_daily_reset_utc_ms;\
"""

REFUND_SQL = """\
-- refund_id is the idempotency key. A second insert of the same id fails.
INSERT INTO credit_refunds (refund_id, account_id, reservation_id, credits, created_at)
VALUES (:refund_id, :account_id, :reservation_id, :credits, :now_ms)
RETURNING refund_id, account_id, credits;\
"""

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS episodes (
  episode_id TEXT PRIMARY KEY,
  video_budget_cap_micro_usd INTEGER NOT NULL CHECK (video_budget_cap_micro_usd >= 0)
);

CREATE TABLE IF NOT EXISTS budget_reservations (
  id INTEGER PRIMARY KEY,
  episode_id TEXT NOT NULL REFERENCES episodes(episode_id),
  scene_id TEXT NOT NULL,
  micro_usd INTEGER NOT NULL CHECK (micro_usd >= 0),
  status TEXT NOT NULL CHECK (status IN ('RESERVED', 'COMMITTED', 'RELEASED', 'UNKNOWN_HOLD')),
  CHECK (status != 'RELEASED' OR micro_usd = 0)
);

CREATE INDEX IF NOT EXISTS idx_budget_reservations_episode
ON budget_reservations (episode_id, status);

CREATE TRIGGER IF NOT EXISTS trg_budget_cap_guard
BEFORE INSERT ON budget_reservations
FOR EACH ROW
WHEN (
  SELECT COALESCE(SUM(
    CASE
      WHEN status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD') THEN micro_usd
      ELSE 0
    END
  ), 0)
  FROM budget_reservations
  WHERE episode_id = NEW.episode_id
) + CASE
      WHEN NEW.status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD') THEN NEW.micro_usd
      ELSE 0
    END
  > COALESCE(
      (SELECT video_budget_cap_micro_usd FROM episodes WHERE episode_id = NEW.episode_id),
      {_CAP_FALLBACK_MICRO_USD}
    )
BEGIN
  SELECT RAISE(ABORT, 'BUDGET_CAP_EXCEEDED: episode video cap');
END;

CREATE TRIGGER IF NOT EXISTS trg_budget_cap_guard_update
BEFORE UPDATE OF micro_usd, status, episode_id ON budget_reservations
FOR EACH ROW
WHEN (
  SELECT COALESCE(SUM(
    CASE
      WHEN status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD') THEN micro_usd
      ELSE 0
    END
  ), 0)
  FROM budget_reservations
  WHERE episode_id = NEW.episode_id
    AND id != OLD.id
) + CASE
      WHEN NEW.status IN ('RESERVED', 'COMMITTED', 'UNKNOWN_HOLD') THEN NEW.micro_usd
      ELSE 0
    END
  > COALESCE(
      (SELECT video_budget_cap_micro_usd FROM episodes WHERE episode_id = NEW.episode_id),
      {_CAP_FALLBACK_MICRO_USD}
    )
BEGIN
  SELECT RAISE(ABORT, 'BUDGET_CAP_EXCEEDED: episode video cap');
END;

CREATE TABLE IF NOT EXISTS google_accounts (
  account_id TEXT PRIMARY KEY,
  label TEXT NOT NULL DEFAULT '',
  monthly_credits_left INTEGER NOT NULL DEFAULT 1000 CHECK (monthly_credits_left >= 0),
  daily_credits_cap INTEGER NOT NULL DEFAULT 50 CHECK (daily_credits_cap > 0),
  daily_credits_left INTEGER NOT NULL DEFAULT 50 CHECK (daily_credits_left >= 0),
  first_daily_spend_utc_ms INTEGER NOT NULL DEFAULT 0,
  next_daily_reset_utc_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS credit_refunds (
  refund_id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES google_accounts(account_id),
  reservation_id TEXT,
  credits INTEGER NOT NULL CHECK (credits > 0),
  created_at INTEGER NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_credit_refund_apply
AFTER INSERT ON credit_refunds
FOR EACH ROW
BEGIN
  UPDATE google_accounts
  SET daily_credits_left = MIN(daily_credits_cap, daily_credits_left + NEW.credits)
  WHERE account_id = NEW.account_id
    AND NEW.created_at < next_daily_reset_utc_ms;
END;
"""

_PLAN_CACHE: dict[str, "HeroPlan"] = {}
_KEY_RE = re.compile(r"^[ \t]*([A-Za-z0-9_]+):[ \t]*([^#\n]*?)\s*$", re.M)


class BudgetCapError(RuntimeError):
    """The episode cap or the daily account lock rejected the write."""


class DuplicateRefundError(RuntimeError):
    """``credit_refunds.refund_id`` was already inserted."""


@dataclass(frozen=True)
class BudgetSnapshot:
    reserved_micro_usd: int
    committed_micro_usd: int
    unknown_hold_micro_usd: int
    remaining_cap_micro_usd: int


@dataclass(frozen=True)
class HeroPlan:
    max_hero_clips: int
    max_hero_duration_sec: int
    usd_per_sec_micro: int
    base_micro_usd: int
    retake_escrow_micro_usd: int
    episode_cap_micro_usd: int
    daily_credit_cap: int
    daily_lock_ms: int
    source: str


@dataclass(frozen=True)
class AccountCredits:
    account_id: str
    daily_credits_left: int
    first_daily_spend_utc_ms: int
    next_daily_reset_utc_ms: int


_DEFAULT_PLAN = HeroPlan(
    max_hero_clips=MAX_HERO_CLIPS,
    max_hero_duration_sec=MAX_HERO_DURATION_SEC,
    usd_per_sec_micro=USD_PER_SEC_MICRO,
    base_micro_usd=BASE_PLAN_MICRO_USD,
    retake_escrow_micro_usd=RETAKE_ESCROW_MICRO_USD,
    episode_cap_micro_usd=EPISODE_CAP_MICRO_USD,
    daily_credit_cap=DAILY_CREDIT_CAP,
    daily_lock_ms=DAILY_LOCK_MS,
    source="default",
)


def load_hero_plan(providers_yaml: Path | str | None = None) -> HeroPlan:
    """Read the hero cap from ``providers.yaml`` when that file is present."""
    if providers_yaml is None:
        root = _repo_root()
        path = (root / "providers.yaml") if root is not None else None
    else:
        path = Path(providers_yaml)
    if path is None or not path.is_file():
        return _DEFAULT_PLAN
    key = str(path.resolve())
    cached = _PLAN_CACHE.get(key)
    if cached is not None:
        return cached
    plan = _plan_from_yaml(path)
    _PLAN_CACHE[key] = plan
    return plan


def open_ledger(path: str) -> sqlite3.Connection:
    """Open a spend ledger. ``telemetry.db`` is refused."""
    location = os.fspath(path)
    if Path(location).name == "telemetry.db":
        raise ValueError("telemetry.db must never be used for budget admission")
    connection = sqlite3.connect(location, isolation_level=None, timeout=30.0)
    connection.row_factory = sqlite3.Row
    _pragma(connection, "PRAGMA foreign_keys = ON")
    _pragma(connection, "PRAGMA busy_timeout = 30000")
    _pragma(connection, "PRAGMA journal_mode = WAL")
    _pragma(connection, "PRAGMA synchronous = FULL")
    connection.executescript(_SCHEMA)
    return connection


def reserve(
    connection: sqlite3.Connection,
    episode_id: str,
    scene_id: str,
    micro_usd: int,
    cap_micro_usd: int | None = None,
) -> int:
    """Reserve micro-USD. The first reserve for an episode stores its cap."""
    amount = _require_int("micro_usd", micro_usd, minimum=0)
    episode = _require_text(episode_id, "episode_id")
    scene = _require_text(scene_id, "scene_id")
    if cap_micro_usd is None:
        cap = load_hero_plan().episode_cap_micro_usd
    else:
        cap = _require_int("cap_micro_usd", cap_micro_usd, minimum=0)

    def body(conn: sqlite3.Connection) -> int:
        conn.execute(
            """
            INSERT INTO episodes (episode_id, video_budget_cap_micro_usd)
            VALUES (?, ?)
            ON CONFLICT(episode_id) DO NOTHING
            """,
            (episode, cap),
        )
        cursor = conn.execute(
            """
            INSERT INTO budget_reservations (episode_id, scene_id, micro_usd, status)
            VALUES (?, ?, ?, 'RESERVED')
            """,
            (episode, scene, amount),
        )
        return int(cursor.lastrowid)

    return _immediate(connection, body)


def mark_unknown(connection: sqlite3.Connection, episode_id: str, scene_id: str) -> int:
    """A dispatch that died while ``RESERVED`` becomes ``UNKNOWN_HOLD``."""
    episode = _require_text(episode_id, "episode_id")
    scene = _require_text(scene_id, "scene_id")

    def body(conn: sqlite3.Connection) -> int:
        cursor = conn.execute(
            """
            UPDATE budget_reservations
            SET status = 'UNKNOWN_HOLD'
            WHERE episode_id = ? AND scene_id = ? AND status = 'RESERVED'
            """,
            (episode, scene),
        )
        return int(cursor.rowcount)

    return _immediate(connection, body)


def recover_crashed_reservations(
    connection: sqlite3.Connection,
    episode_id: str | None = None,
) -> int:
    """Startup recovery. Every leftover ``RESERVED`` row still counts."""
    episode = None if episode_id is None else _require_text(episode_id, "episode_id")

    def body(conn: sqlite3.Connection) -> int:
        cursor = conn.execute(
            """
            UPDATE budget_reservations
            SET status = 'UNKNOWN_HOLD'
            WHERE status = 'RESERVED'
              AND (? IS NULL OR episode_id = ?)
            """,
            (episode, episode),
        )
        return int(cursor.rowcount)

    return _immediate(connection, body)


def release(connection: sqlite3.Connection, episode_id: str, scene_id: str) -> int:
    """Reconciliation proved the hold was not billed. The row stays at ``$0``."""
    episode = _require_text(episode_id, "episode_id")
    scene = _require_text(scene_id, "scene_id")

    def body(conn: sqlite3.Connection) -> int:
        cursor = conn.execute(
            """
            UPDATE budget_reservations
            SET status = 'RELEASED', micro_usd = 0
            WHERE episode_id = ?
              AND scene_id = ?
              AND status IN ('RESERVED', 'UNKNOWN_HOLD')
            """,
            (episode, scene),
        )
        return int(cursor.rowcount)

    return _immediate(connection, body)


def commit_spend(connection: sqlite3.Connection, episode_id: str, scene_id: str) -> int:
    """The provider billed the hold. The same micro-USD stays against the cap."""
    episode = _require_text(episode_id, "episode_id")
    scene = _require_text(scene_id, "scene_id")

    def body(conn: sqlite3.Connection) -> int:
        cursor = conn.execute(
            """
            UPDATE budget_reservations
            SET status = 'COMMITTED'
            WHERE episode_id = ?
              AND scene_id = ?
              AND status IN ('RESERVED', 'UNKNOWN_HOLD')
            """,
            (episode, scene),
        )
        return int(cursor.rowcount)

    return _immediate(connection, body)


def snapshot(connection: sqlite3.Connection, episode_id: str) -> BudgetSnapshot:
    episode = _require_text(episode_id, "episode_id")
    row = connection.execute(
        """
        SELECT
          COALESCE(SUM(CASE WHEN status = 'RESERVED' THEN micro_usd ELSE 0 END), 0) AS reserved_micro_usd,
          COALESCE(SUM(CASE WHEN status = 'COMMITTED' THEN micro_usd ELSE 0 END), 0) AS committed_micro_usd,
          COALESCE(SUM(CASE WHEN status = 'UNKNOWN_HOLD' THEN micro_usd ELSE 0 END), 0) AS unknown_hold_micro_usd
        FROM budget_reservations
        WHERE episode_id = ?
        """,
        (episode,),
    ).fetchone()
    reserved = int(row["reserved_micro_usd"])
    committed = int(row["committed_micro_usd"])
    unknown = int(row["unknown_hold_micro_usd"])
    cap_row = connection.execute(
        "SELECT video_budget_cap_micro_usd FROM episodes WHERE episode_id = ?",
        (episode,),
    ).fetchone()
    cap = int(cap_row["video_budget_cap_micro_usd"]) if cap_row else load_hero_plan().episode_cap_micro_usd
    return BudgetSnapshot(
        reserved_micro_usd=reserved,
        committed_micro_usd=committed,
        unknown_hold_micro_usd=unknown,
        remaining_cap_micro_usd=cap - reserved - committed - unknown,
    )


def refill_account(connection: sqlite3.Connection, account_id: str, now_ms: int) -> int:
    """Open or roll the ``24h+5m`` window. A second call before the boundary is locked."""
    account = _require_text(account_id, "account_id")
    now = _require_int("now_ms", now_ms, minimum=0)
    plan = load_hero_plan()

    def body(conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT next_daily_reset_utc_ms FROM google_accounts WHERE account_id = ?",
            (account,),
        ).fetchone()
        if row is not None and int(row["next_daily_reset_utc_ms"]) > now:
            raise BudgetCapError("account locked")
        reset = now + plan.daily_lock_ms
        if row is None:
            conn.execute(
                """
                INSERT INTO google_accounts (
                  account_id, label, monthly_credits_left, daily_credits_cap,
                  daily_credits_left, first_daily_spend_utc_ms, next_daily_reset_utc_ms
                ) VALUES (?, ?, 1000, ?, ?, ?, ?)
                """,
                (account, account, plan.daily_credit_cap, plan.daily_credit_cap, now, reset),
            )
        else:
            conn.execute(
                """
                UPDATE google_accounts
                SET first_daily_spend_utc_ms = ?, next_daily_reset_utc_ms = ?
                WHERE account_id = ?
                """,
                (now, reset, account),
            )
        return reset

    return _immediate(connection, body)


def ensure_google_account(
    connection: sqlite3.Connection,
    account_id: str,
    *,
    label: str | None = None,
    monthly_credits_left: int = 1000,
    daily_credits_cap: int = DAILY_CREDIT_CAP,
    daily_credits_left: int | None = None,
) -> None:
    """Insert an account if it is missing. An existing row is left unchanged."""
    account = _require_text(account_id, "account_id")
    monthly = _require_int("monthly_credits_left", monthly_credits_left, minimum=0)
    cap = _require_int("daily_credits_cap", daily_credits_cap, minimum=1)
    left = cap if daily_credits_left is None else _require_int("daily_credits_left", daily_credits_left, minimum=0)
    shown = account if label is None else _require_text(label, "label")

    def body(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            INSERT INTO google_accounts (
              account_id, label, monthly_credits_left, daily_credits_cap,
              daily_credits_left, first_daily_spend_utc_ms, next_daily_reset_utc_ms
            ) VALUES (?, ?, ?, ?, ?, 0, 0)
            ON CONFLICT(account_id) DO NOTHING
            """,
            (account, shown, monthly, cap, left),
        )

    _immediate(connection, body)


def atomic_refill_and_reserve_daily_account_credits(
    connection: sqlite3.Connection,
    account_id: str,
    credits: int,
    now_ms: int,
) -> AccountCredits | None:
    """Reserve daily credits inside ``BEGIN IMMEDIATE``. ``None`` means locked."""
    account = _require_text(account_id, "account_id")
    amount = _require_int("credits", credits, minimum=0)
    now = _require_int("now_ms", now_ms, minimum=0)

    def body(conn: sqlite3.Connection) -> AccountCredits | None:
        row = conn.execute(
            REFILL_SQL,
            {"account_id": account, "credits": amount, "now_ms": now},
        ).fetchone()
        if row is None:
            return None
        return AccountCredits(
            account_id=str(row["account_id"]),
            daily_credits_left=int(row["daily_credits_left"]),
            first_daily_spend_utc_ms=int(row["first_daily_spend_utc_ms"]),
            next_daily_reset_utc_ms=int(row["next_daily_reset_utc_ms"]),
        )

    return _immediate(connection, body)


def refund_daily_account_credits(
    connection: sqlite3.Connection,
    refund_id: str,
    account_id: str,
    credits: int,
    now_ms: int,
    reservation_id: str | None = None,
) -> str:
    """Apply one daily-credit refund. Repeating ``refund_id`` does not add credits."""
    refund = _require_text(refund_id, "refund_id")
    account = _require_text(account_id, "account_id")
    amount = _require_int("credits", credits, minimum=1)
    now = _require_int("now_ms", now_ms, minimum=0)
    reservation = None if reservation_id is None else _require_text(reservation_id, "reservation_id")

    def body(conn: sqlite3.Connection) -> str:
        try:
            conn.execute(
                REFUND_SQL,
                {
                    "refund_id": refund,
                    "account_id": account,
                    "reservation_id": reservation,
                    "credits": amount,
                    "now_ms": now,
                },
            )
        except sqlite3.IntegrityError as exc:
            if "credit_refunds.refund_id" in str(exc):
                raise DuplicateRefundError(refund) from exc
            raise
        return refund

    return _immediate(connection, body)


def _immediate(connection: sqlite3.Connection, body):
    connection.execute("BEGIN IMMEDIATE")
    try:
        result = body(connection)
        connection.execute("COMMIT")
        return result
    except BudgetCapError:
        _rollback(connection)
        raise
    except sqlite3.Error as exc:
        _rollback(connection)
        if "BUDGET_CAP_EXCEEDED" in str(exc):
            raise BudgetCapError(str(exc)) from exc
        raise
    except Exception:
        _rollback(connection)
        raise


def _rollback(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _pragma(connection: sqlite3.Connection, statement: str) -> None:
    connection.execute(statement).fetchall()


def _repo_root() -> Path | None:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "providers.yaml").is_file() and (parent / "schema" / "queries.sql").is_file():
            return parent
    return None


def _plan_from_yaml(path: Path) -> HeroPlan:
    text = path.read_text(encoding="utf-8")
    values = _yaml_scalars(text)
    cap = _required_int(values, "per_episode_video_cap_micro_usd")
    episode_cap = _required_int(values, "episode_cap_micro_usd")
    if cap != episode_cap:
        raise ValueError(f"{path} episode cap keys disagree: {cap} vs {episode_cap}")
    clips = _required_int(values, "max_hero_clips")
    duration = _required_int(values, "max_hero_duration_sec")
    usd_per_sec = _required_micro(values, "usd_per_sec")
    base = duration * usd_per_sec
    if "episode_base_usd" in values:
        declared = _required_micro(values, "episode_base_usd")
        if declared != base:
            raise ValueError(f"{path} episode_base_usd does not match duration * usd_per_sec")
    if base > cap:
        raise ValueError(f"{path} base plan {base} exceeds episode cap {cap}")
    scale = values.get("micro_usd_per_usd")
    if scale is not None and int(scale) != 1_000_000:
        raise ValueError(f"{path} micro_usd_per_usd must be 1000000")
    daily_cap = int(values["daily_credit_cap"]) if "daily_credit_cap" in values else DAILY_CREDIT_CAP
    if daily_cap < 1:
        raise ValueError(f"{path} daily_credit_cap must be positive")
    return HeroPlan(
        max_hero_clips=clips,
        max_hero_duration_sec=duration,
        usd_per_sec_micro=usd_per_sec,
        base_micro_usd=base,
        retake_escrow_micro_usd=cap - base,
        episode_cap_micro_usd=cap,
        daily_credit_cap=daily_cap,
        daily_lock_ms=_reset_window_ms(values),
        source="providers.yaml",
    )


def _yaml_scalars(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for key, raw in _KEY_RE.findall(text):
        value = raw.strip().strip("'\"")
        if value == "" or value in {">", "|", ">", "|"}:
            continue
        found.setdefault(key, value)
    return found


def _required_int(values: dict[str, str], key: str) -> int:
    if key not in values:
        raise ValueError(f"providers.yaml is missing {key}")
    try:
        return int(values[key])
    except ValueError as exc:
        raise ValueError(f"providers.yaml {key} is not an integer") from exc


def _required_micro(values: dict[str, str], key: str) -> int:
    if key not in values:
        raise ValueError(f"providers.yaml is missing {key}")
    return _parse_micro_usd(values[key])


def _parse_micro_usd(literal: str) -> int:
    text = literal.strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?", text):
        raise ValueError(f"not a USD literal: {literal}")
    if "." not in text:
        return int(text) * 1_000_000
    whole, frac = text.split(".", 1)
    if len(frac) > 6:
        raise ValueError(f"USD literal has more than 6 decimal places: {literal}")
    return int(whole) * 1_000_000 + int(frac.ljust(6, "0"))


def _reset_window_ms(values: dict[str, str]) -> int:
    window = values.get("reset_window")
    if window is None:
        return DAILY_LOCK_MS
    match = re.fullmatch(r"(\d+)h\+(\d+)m", window)
    if match is None:
        raise ValueError(f"reset_window must look like 24h+5m, got {window}")
    return int(match.group(1)) * 3_600_000 + int(match.group(2)) * 60_000


def _require_text(value: str, name: str) -> str:
    if not isinstance(value, str) or value == "":
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_int(name: str, value: int, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value
