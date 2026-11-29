"""Optional human batch desk.

Each account unlocks at its own first spend plus 24h 5m (86_700_000 ms).
The desk keeps at most three episodes waiting, oldest first. Credits stay
reserved until a clip is confirmed or a safety check fails. A 14-day wave
above 3 aborts and refunds when under half the episode credits are spent.
Over half spent finishes the episode when that wave is at most 5.

The clock is injected. This module does not call a provider.
"""

from __future__ import annotations

from dataclasses import dataclass

DAILY_LOCK_MS = 86_400_000 + 300_000
EPISODE_QUEUE_LIMIT = 3
DAILY_CREDIT_CAP = 50
MONTHLY_RESERVE = 1_000
HALF_SPENT = 0.5
WAVE_ABORT_OVER = 3
WAVE_FINISH_AT_MOST = 5

AWAITING_FLOW_BATCH = "AWAITING_FLOW_BATCH"
PROVIDER_DESK = "HUMAN_BATCH_DESK"
PROVIDER_INTERACTIONS = "GEMINI_OMNI_INTERACTIONS"
CLIP_QA_PASSED = "CLIP_QA_PASSED"
PENDING = "PENDING"

TOS_NOTICE = (
    "human_batch_desk rotates consumer accounts and may conflict with the consumer terms; "
    "a billed API account is the commercial path"
)

_PENDING_QUEUE = frozenset({"QUEUED", AWAITING_FLOW_BATCH})
_DESK_ADAPTERS = frozenset({"human_batch_desk", "HUMAN_BATCH_DESK"})


class AccountLockedError(RuntimeError):
    def __init__(
        self,
        account_id: str,
        now_ms: int | None = None,
        next_reset_ms: int | None = None,
    ) -> None:
        self.account_id = account_id
        self.now_ms = now_ms
        self.next_reset_ms = next_reset_ms
        if now_ms is None or next_reset_ms is None:
            self.remaining_ms = None
        else:
            self.remaining_ms = next_reset_ms - now_ms
        super().__init__(account_id)


class InsufficientDailyCredits(RuntimeError):
    def __init__(self, account_id: str) -> None:
        self.account_id = account_id
        super().__init__(account_id)


@dataclass
class Account:
    account_id: str
    first_spend_ms: int | None = None
    reserved_credits: int = 0
    committed_credits: int = 0
    daily_credits_left: int = DAILY_CREDIT_CAP
    daily_credits_cap: int = DAILY_CREDIT_CAP
    monthly_credits_left: int = MONTHLY_RESERVE


@dataclass(frozen=True)
class EpisodeCard:
    episode_id: str
    created_ms: int
    status: str = AWAITING_FLOW_BATCH


@dataclass(frozen=True)
class TosAcknowledgement:
    adapter: str
    warning: str
    selected: bool
    recommend_billed_api: bool


@dataclass
class ConveyorEpisode:
    episode_id: str
    created_ms: int
    status: str = "QUEUED"
    scenes: tuple[str, ...] = ()
    credits_planned: int = 10
    credits_committed: int = 0
    shift_decision: str = ""

    def spent_fraction(self) -> float:
        if self.credits_planned <= 0:
            raise ValueError("credits_planned must be positive")
        return self.credits_committed / self.credits_planned


@dataclass(frozen=True)
class JobCard:
    episode_id: str
    scene_id: str
    created_ms: int


@dataclass
class Hold:
    hold_id: str
    account_id: str
    episode_id: str
    scene_id: str
    credits: int
    status: str
    outcome: str = ""


@dataclass
class FlowJob:
    episode_id: str
    scene_id: str
    state: str
    provider_route: str
    clip_path: str | None = None
    clip_qa_passed: bool = False


class SimulatedClock:
    """Monotonic stand-in for UTC milliseconds. Never reads the wall clock."""

    def __init__(self, now_ms: int) -> None:
        if now_ms < 0:
            raise ValueError("now_ms must be >= 0")
        self._now_ms = now_ms

    @property
    def now_ms(self) -> int:
        return self._now_ms

    def advance(self, delta_ms: int) -> int:
        if delta_ms < 0:
            raise ValueError("delta_ms must be >= 0")
        self._now_ms += delta_ms
        return self._now_ms


def tos_acknowledgement(adapter: str) -> TosAcknowledgement | None:
    if adapter not in _DESK_ADAPTERS:
        return None
    return TosAcknowledgement(
        adapter=adapter,
        warning=TOS_NOTICE,
        selected=True,
        recommend_billed_api=True,
    )


def tos_notice(adapter: str) -> str | None:
    flag = tos_acknowledgement(adapter)
    if flag is None:
        return None
    return flag.warning


def selected_adapter(providers_text: str) -> str | None:
    """Read an explicit `selected_adapter` line. A listed option is not a selection."""

    for raw in providers_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("selected_adapter:"):
            value = line.split(":", 1)[1].strip().strip("'\"")
            return value or None
    return None


def tos_acknowledgement_for_providers(providers_text: str) -> TosAcknowledgement | None:
    selected = selected_adapter(providers_text)
    if selected is None:
        return None
    return tos_acknowledgement(selected)


def tos_notice_for_providers(providers_text: str) -> str | None:
    flag = tos_acknowledgement_for_providers(providers_text)
    if flag is None:
        return None
    return flag.warning


def next_reset_ms(first_spend_ms: int) -> int:
    return first_spend_ms + DAILY_LOCK_MS


def countdown_ms(account: Account, now_ms: int) -> int:
    if account.first_spend_ms is None:
        return 0
    return max(0, next_reset_ms(account.first_spend_ms) - now_ms)


def _in_window(account: Account, now_ms: int) -> bool:
    return account.first_spend_ms is not None and now_ms < next_reset_ms(account.first_spend_ms)


def checkout(account: Account, now_ms: int) -> str:
    """Reject a job card until this account's own reset. Other accounts stay free."""

    first_spend_ms = account.first_spend_ms
    if first_spend_ms is not None and now_ms < next_reset_ms(first_spend_ms):
        raise AccountLockedError(account.account_id, now_ms, next_reset_ms(first_spend_ms))
    return account.account_id


def reserve_credit(account: Account, now_ms: int, credits: int = 1) -> None:
    """Hold credits. The daily balance drops later, on confirm or safety fail.

    A hold inside the open window draws today's pool and does not start a new
    reset. Job-card checkout stays locked until that reset.
    """

    if credits < 1:
        raise ValueError("credits must be positive")
    if _in_window(account, now_ms):
        available = account.daily_credits_left - account.reserved_credits
        if credits > available:
            raise InsufficientDailyCredits(account.account_id)
        account.reserved_credits += credits
        return
    if account.reserved_credits:
        raise RuntimeError("settle the open hold before the next daily window")
    if credits > account.daily_credits_cap:
        raise InsufficientDailyCredits(account.account_id)
    account.first_spend_ms = now_ms
    account.daily_credits_left = account.daily_credits_cap
    account.committed_credits = 0
    account.reserved_credits += credits


def commit_credit(account: Account, credits: int = 1) -> None:
    """Subtract credits after a confirmed clip or a safety failure."""

    if credits < 1 or account.reserved_credits < credits:
        raise RuntimeError("nothing is reserved")
    account.reserved_credits -= credits
    account.committed_credits += credits
    account.daily_credits_left -= credits


def confirm_clip(account: Account, credits: int = 1) -> None:
    commit_credit(account, credits)


def safety_fail(account: Account, credits: int = 1) -> None:
    commit_credit(account, credits)


def refund_credit(account: Account, credits: int = 1) -> None:
    if credits < 1 or account.reserved_credits < credits:
        raise RuntimeError("nothing is reserved")
    account.reserved_credits -= credits


def next_slots(cards: list[EpisodeCard], limit: int = EPISODE_QUEUE_LIMIT) -> list[EpisodeCard]:
    waiting = [card for card in cards if card.status == AWAITING_FLOW_BATCH]
    waiting.sort(key=lambda card: (card.created_ms, card.episode_id))
    return waiting[:limit]


def saturation_decision(spent_fraction: float, wave: int) -> str:
    """Return FINISH, ABORT, or CONTINUE. The desk refunds only on ABORT."""

    if spent_fraction > HALF_SPENT and wave <= WAVE_FINISH_AT_MOST:
        return "FINISH"
    if wave > WAVE_ABORT_OVER and spent_fraction < HALF_SPENT:
        return "ABORT"
    return "CONTINUE"


class HumanBatchDeskBackend:
    """Manual desk over a simulated clock and an in-memory job ledger."""

    def __init__(self, now_ms: int) -> None:
        self.clock = SimulatedClock(now_ms)
        self.accounts: dict[str, Account] = {}
        self.episodes: dict[str, ConveyorEpisode] = {}
        self.jobs: dict[tuple[str, str], FlowJob] = {}
        self._holds: dict[str, Hold] = {}
        self._staged: set[tuple[str, str]] = set()
        self._hold_seq = 0

    def open_account(self, account_id: str) -> Account:
        if account_id in self.accounts:
            raise ValueError(account_id)
        account = Account(account_id)
        self.accounts[account_id] = account
        return account

    def lock_countdown_ms(self, account_id: str) -> int:
        return countdown_ms(self.accounts[account_id], self.clock.now_ms)

    def checkout_job(self, account_id: str) -> str:
        return checkout(self.accounts[account_id], self.clock.now_ms)

    def admit(
        self,
        episode_id: str,
        created_ms: int,
        scenes: tuple[str, ...] = (),
        credits_planned: int = 10,
    ) -> str:
        if episode_id in self.episodes:
            raise ValueError(episode_id)
        if credits_planned <= 0:
            raise ValueError("credits_planned must be positive")
        self.episodes[episode_id] = ConveyorEpisode(
            episode_id=episode_id,
            created_ms=created_ms,
            scenes=tuple(scenes),
            credits_planned=credits_planned,
        )
        self._fill()
        return self.episodes[episode_id].status

    def episode(self, episode_id: str) -> ConveyorEpisode:
        return self.episodes[episode_id]

    def waiting(self) -> list[ConveyorEpisode]:
        rows = [ep for ep in self.episodes.values() if ep.status == AWAITING_FLOW_BATCH]
        rows.sort(key=lambda ep: (ep.created_ms, ep.episode_id))
        return rows

    def release(self, episode_id: str) -> None:
        episode = self.episode(episode_id)
        if episode.status != "ABORTED":
            episode.status = "DONE"
        self._fill()

    def stage_job_card(self) -> JobCard | None:
        """Hand out one card from the oldest waiting episode."""

        for episode in self.waiting():
            for scene_id in episode.scenes:
                key = (episode.episode_id, scene_id)
                if key in self._staged:
                    continue
                self._staged.add(key)
                return JobCard(episode.episode_id, scene_id, episode.created_ms)
        return None

    def checkout_next_card(self, account_id: str) -> JobCard:
        self.checkout_job(account_id)
        card = self.stage_job_card()
        if card is None:
            raise RuntimeError("no job card is waiting")
        return card

    def reserve_scene(
        self,
        account_id: str,
        episode_id: str,
        scene_id: str,
        credits: int = 1,
    ) -> Hold:
        reserve_credit(self.accounts[account_id], self.clock.now_ms, credits)
        self._hold_seq += 1
        hold = Hold(
            hold_id=f"hold-{self._hold_seq}",
            account_id=account_id,
            episode_id=episode_id,
            scene_id=scene_id,
            credits=credits,
            status="RESERVED",
        )
        self._holds[hold.hold_id] = hold
        return hold

    def confirm_clip(self, hold_id: str) -> None:
        self._settle(hold_id, "CLIP_CONFIRMED")

    def safety_fail(self, hold_id: str) -> None:
        self._settle(hold_id, "SAFETY_FAIL")

    def refund_hold(self, hold_id: str) -> None:
        hold = self._holds[hold_id]
        if hold.status != "RESERVED":
            raise RuntimeError("nothing is reserved")
        account = self.accounts[hold.account_id]
        refund_credit(account, hold.credits)
        hold.status = "REFUNDED"

    def before_shift(self, episode_id: str, wave: int) -> str:
        episode = self.episode(episode_id)
        decision = saturation_decision(episode.spent_fraction(), wave)
        episode.shift_decision = decision
        if decision == "ABORT":
            self._refund_episode(episode_id)
            episode.status = "ABORTED"
            self._fill()
        return decision

    def note_job(
        self,
        episode_id: str,
        scene_id: str,
        *,
        state: str,
        clip_path: str | None = None,
        provider_route: str = PROVIDER_DESK,
    ) -> FlowJob:
        passed = state == CLIP_QA_PASSED
        if passed and not clip_path:
            raise ValueError("a passed clip needs a path")
        job = FlowJob(
            episode_id=episode_id,
            scene_id=scene_id,
            state=state,
            provider_route=provider_route,
            clip_path=clip_path,
            clip_qa_passed=passed,
        )
        self.jobs[(episode_id, scene_id)] = job
        return job

    def switch_to_interactions(self, episode_id: str) -> list[FlowJob]:
        """Keep passed clips. Point only the still-pending jobs at the interactions route."""

        jobs = [job for job in self.jobs.values() if job.episode_id == episode_id]
        jobs.sort(key=lambda job: job.scene_id)
        for job in jobs:
            if job.clip_qa_passed:
                continue
            if job.state == PENDING:
                job.provider_route = PROVIDER_INTERACTIONS
        return jobs

    def _settle(self, hold_id: str, outcome: str) -> None:
        hold = self._holds[hold_id]
        if hold.status != "RESERVED":
            raise RuntimeError("nothing is reserved")
        commit_credit(self.accounts[hold.account_id], hold.credits)
        hold.status = "COMMITTED"
        hold.outcome = outcome
        episode = self.episodes.get(hold.episode_id)
        if episode is not None:
            episode.credits_committed += hold.credits

    def _refund_episode(self, episode_id: str) -> None:
        for hold in list(self._holds.values()):
            if hold.episode_id == episode_id and hold.status == "RESERVED":
                self.refund_hold(hold.hold_id)

    def _fill(self) -> None:
        pending = [ep for ep in self.episodes.values() if ep.status in _PENDING_QUEUE]
        pending.sort(key=lambda ep: (ep.created_ms, ep.episode_id))
        for index, episode in enumerate(pending):
            if index < EPISODE_QUEUE_LIMIT:
                episode.status = AWAITING_FLOW_BATCH
            else:
                episode.status = "QUEUED"
