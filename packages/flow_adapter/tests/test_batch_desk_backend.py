import importlib.util
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "src" / "flow_adapter" / "batch_desk_backend.py"
_SPEC = importlib.util.spec_from_file_location("tc155_desk", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
desk = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = desk
_SPEC.loader.exec_module(desk)

DAY_MS = 86_400_000


def test_independent_locks_fifo_and_sunk_cost():
    start = 1_700_000_000_000
    assert desk.DAILY_LOCK_MS == 86_700_000
    assert desk.next_reset_ms(start) - start == 86_700_000
    first = desk.Account("tab-1", first_spend_ms=start)
    second = desk.Account("tab-2", first_spend_ms=start + 11 * 60 * 1000)
    with pytest.raises(desk.AccountLockedError):
        desk.checkout(first, start + 86_700_000 - 1)
    assert desk.checkout(second, start + 11 * 60 * 1000 + 86_700_000) == "tab-2"
    fresh = desk.Account("tab-3")
    desk.reserve_credit(fresh, start)
    assert fresh.committed_credits == 0
    assert fresh.daily_credits_left == 50
    desk.commit_credit(fresh)
    assert fresh.committed_credits == 1
    assert fresh.daily_credits_left == 49
    cards = [
        desk.EpisodeCard("ep_c", 30),
        desk.EpisodeCard("ep_a", 10),
        desk.EpisodeCard("ep_b", 20),
        desk.EpisodeCard("ep_d", 40, status="READY"),
        desk.EpisodeCard("ep_e", 5),
    ]
    assert [card.episode_id for card in desk.next_slots(cards)] == ["ep_e", "ep_a", "ep_b"]
    assert desk.saturation_decision(0.40, 4) == "ABORT"
    assert desk.saturation_decision(0.60, 5) == "FINISH"
    assert desk.tos_notice("human_batch_desk")
    assert desk.tos_notice("primary") is None


def test_reset_is_first_spend_plus_24h_5m_not_midnight():
    first = 4 * DAY_MS + (19 * 3600 + 3 * 60) * 1000
    backend = desk.HumanBatchDeskBackend(now_ms=first)
    account = backend.open_account("acct-1")
    hold = backend.reserve_scene("acct-1", "ep", "open")
    backend.confirm_clip(hold.hold_id)
    next_midnight = 5 * DAY_MS
    assert next_midnight < first + desk.DAILY_LOCK_MS
    backend.clock.advance(next_midnight - first)
    with pytest.raises(desk.AccountLockedError):
        backend.checkout_job("acct-1")
    backend.clock.advance((first + DAY_MS) - next_midnight)
    with pytest.raises(desk.AccountLockedError):
        backend.checkout_job("acct-1")
    backend.clock.advance(desk.DAILY_LOCK_MS - DAY_MS - 1)
    with pytest.raises(desk.AccountLockedError) as blocked:
        backend.checkout_job("acct-1")
    assert blocked.value.remaining_ms == 1
    backend.clock.advance(1)
    assert backend.checkout_job("acct-1") == "acct-1"
    opened = backend.reserve_scene("acct-1", "ep", "next-window")
    assert account.first_spend_ms == first + desk.DAILY_LOCK_MS
    assert desk.next_reset_ms(account.first_spend_ms) - account.first_spend_ms == 86_700_000
    assert account.first_spend_ms % DAY_MS != 0
    assert account.daily_credits_left == 50
    backend.confirm_clip(opened.hold_id)
    assert account.daily_credits_left == 49
    with pytest.raises(ValueError):
        backend.clock.advance(-1)


def test_accounts_unlock_on_their_own_clocks():
    day_origin = 20 * DAY_MS
    reset_a = day_origin + (19 * 3600 + 3 * 60) * 1000
    reset_b = day_origin + (19 * 3600 + 14 * 60) * 1000 + 30_000
    first_a = reset_a - desk.DAILY_LOCK_MS
    first_b = reset_b - desk.DAILY_LOCK_MS
    backend = desk.HumanBatchDeskBackend(now_ms=first_a)
    backend.open_account("acct-1")
    backend.open_account("acct-2")
    backend.confirm_clip(backend.reserve_scene("acct-1", "ep-a", "open").hold_id)
    backend.clock.advance(first_b - first_a)
    backend.confirm_clip(backend.reserve_scene("acct-2", "ep-b", "open").hold_id)
    backend.clock.advance((reset_a - 1) - first_b)
    with pytest.raises(desk.AccountLockedError):
        backend.checkout_job("acct-1")
    with pytest.raises(desk.AccountLockedError):
        backend.checkout_job("acct-2")
    backend.clock.advance(1)
    assert backend.checkout_job("acct-1") == "acct-1"
    assert backend.lock_countdown_ms("acct-2") == 11 * 60 * 1000 + 30_000
    with pytest.raises(desk.AccountLockedError) as blocked:
        backend.checkout_job("acct-2")
    assert blocked.value.remaining_ms == 11 * 60 * 1000 + 30_000
    assert backend.accounts["acct-1"].monthly_credits_left == 1_000
    assert backend.accounts["acct-2"].monthly_credits_left == 1_000


def test_fourteen_day_windows_stay_on_the_rolling_anchor():
    day_origin = 20 * DAY_MS
    reset_a = day_origin + (19 * 3600 + 3 * 60) * 1000
    first_a = reset_a - desk.DAILY_LOCK_MS
    first_b = first_a + (11 * 60 + 30) * 1000
    backend = desk.HumanBatchDeskBackend(now_ms=first_a)
    account = backend.open_account("acct-1")
    backend.open_account("acct-2")
    backend.confirm_clip(backend.reserve_scene("acct-1", "ep-a", "open").hold_id)
    backend.clock.advance(first_b - first_a)
    backend.confirm_clip(backend.reserve_scene("acct-2", "ep-b", "open").hold_id)

    anchor = first_a
    for day_index in range(14):
        plain_24h = anchor + DAY_MS
        backend.clock.advance(plain_24h - backend.clock.now_ms)
        with pytest.raises(desk.AccountLockedError):
            backend.checkout_job("acct-1")
        two_minutes_after_24h = plain_24h + 120_000
        backend.clock.advance(120_000)
        before = account.first_spend_ms
        with pytest.raises(desk.AccountLockedError):
            backend.checkout_job("acct-1")
        assert account.first_spend_ms == before
        assert account.monthly_credits_left == 1_000
        backend.clock.advance((anchor + desk.DAILY_LOCK_MS) - two_minutes_after_24h)
        if day_index == 0:
            assert backend.lock_countdown_ms("acct-2") == (11 * 60 + 30) * 1000
        backend.checkout_job("acct-1")
        hold = backend.reserve_scene("acct-1", "ep-a", f"day-{day_index}")
        assert account.daily_credits_left == 50
        assert account.reserved_credits == 1
        backend.confirm_clip(hold.hold_id)
        assert account.daily_credits_left == 49
        anchor = account.first_spend_ms

    assert anchor == first_a + 14 * desk.DAILY_LOCK_MS
    assert anchor % DAY_MS != 0


def test_credits_move_only_after_clip_or_safety_fail():
    backend = desk.HumanBatchDeskBackend(now_ms=1_000)
    account = backend.open_account("tab")
    hold = backend.reserve_scene("tab", "ep", "s1")
    assert account.daily_credits_left == 50
    assert account.committed_credits == 0
    assert account.reserved_credits == 1
    assert account.monthly_credits_left == 1_000
    backend.confirm_clip(hold.hold_id)
    assert hold.outcome == "CLIP_CONFIRMED"
    assert account.daily_credits_left == 49
    assert account.committed_credits == 1
    assert account.reserved_credits == 0

    safety = backend.reserve_scene("tab", "ep", "s2")
    assert account.daily_credits_left == 49
    backend.safety_fail(safety.hold_id)
    assert safety.outcome == "SAFETY_FAIL"
    assert account.daily_credits_left == 48
    assert account.committed_credits == 2

    refunded = backend.reserve_scene("tab", "ep", "s3")
    backend.refund_hold(refunded.hold_id)
    assert refunded.status == "REFUNDED"
    assert account.daily_credits_left == 48
    assert account.committed_credits == 2
    assert account.reserved_credits == 0
    assert account.monthly_credits_left == 1_000
    with pytest.raises(RuntimeError):
        backend.confirm_clip(refunded.hold_id)
    assert account.daily_credits_left == 48


def test_daily_shortfall_does_not_touch_the_monthly_reserve():
    account = desk.Account("tab")
    desk.reserve_credit(account, 5_000, 50)
    assert account.daily_credits_left == 50
    assert account.reserved_credits == 50
    assert account.monthly_credits_left == 1_000
    with pytest.raises(desk.InsufficientDailyCredits):
        desk.reserve_credit(account, 5_000, 1)
    assert account.daily_credits_left == 50
    assert account.reserved_credits == 50
    assert account.monthly_credits_left == 1_000
    with pytest.raises(desk.AccountLockedError):
        desk.checkout(account, 5_000 + desk.DAILY_LOCK_MS - 1)
    assert account.monthly_credits_left == 1_000
    assert account.reserved_credits == 50


def test_locked_checkout_does_not_take_a_card():
    backend = desk.HumanBatchDeskBackend(now_ms=0)
    backend.open_account("tab")
    backend.admit("ep", 1, scenes=("scene-a",))
    backend.confirm_clip(backend.reserve_scene("tab", "ep", "seed").hold_id)
    backend.clock.advance(desk.DAILY_LOCK_MS - 1)
    with pytest.raises(desk.AccountLockedError):
        backend.checkout_next_card("tab")
    card = backend.stage_job_card()
    assert card is not None
    assert card.scene_id == "scene-a"
    assert card.episode_id == "ep"


def test_at_most_three_waiting_oldest_first():
    backend = desk.HumanBatchDeskBackend(now_ms=0)
    for episode_id, created in (
        ("ep-c", 30),
        ("ep-a", 10),
        ("ep-b", 20),
        ("ep-d", 40),
        ("ep-e", 5),
    ):
        backend.admit(episode_id, created, scenes=(f"{episode_id}-s",))
    assert [ep.episode_id for ep in backend.waiting()] == ["ep-e", "ep-a", "ep-b"]
    assert backend.episode("ep-c").status == "QUEUED"
    assert backend.episode("ep-d").status == "QUEUED"
    backend.release("ep-e")
    assert [ep.episode_id for ep in backend.waiting()] == ["ep-a", "ep-b", "ep-c"]
    assert len(backend.waiting()) == 3


def test_job_card_comes_from_the_oldest_episode():
    backend = desk.HumanBatchDeskBackend(now_ms=0)
    backend.admit("ep-new", 20, scenes=("c",))
    backend.admit("ep-old", 10, scenes=("a", "b"))
    assert backend.stage_job_card().scene_id == "a"
    assert backend.stage_job_card().scene_id == "b"
    assert backend.stage_job_card().scene_id == "c"
    assert backend.stage_job_card() is None


def test_finish_when_over_half_and_wave_at_most_five():
    backend = desk.HumanBatchDeskBackend(now_ms=0)
    account = backend.open_account("tab")
    backend.admit("ep", 1, credits_planned=10, scenes=("left",))
    for index in range(6):
        backend.confirm_clip(backend.reserve_scene("tab", "ep", f"c{index}").hold_id)
    rest = backend.reserve_scene("tab", "ep", "rest")
    assert backend.episode("ep").spent_fraction() == 0.6
    assert backend.before_shift("ep", wave=5) == "FINISH"
    assert backend.episode("ep").status == desk.AWAITING_FLOW_BATCH
    assert backend.episode("ep").shift_decision == "FINISH"
    assert rest.status == "RESERVED"
    assert account.reserved_credits == 1
    assert account.daily_credits_left == 44
    assert account.committed_credits == 6
    assert account.monthly_credits_left == 1_000


def test_abort_refunds_when_wave_over_three_and_under_half():
    backend = desk.HumanBatchDeskBackend(now_ms=0)
    account = backend.open_account("tab")
    backend.admit("old", 1, credits_planned=10)
    backend.admit("mid", 2, credits_planned=10)
    backend.admit("third", 3, credits_planned=10)
    backend.admit("fourth", 4, credits_planned=10)
    for scene_id in ("c1", "c2"):
        backend.confirm_clip(backend.reserve_scene("tab", "old", scene_id).hold_id)
    for scene_id in ("r1", "r2"):
        backend.reserve_scene("tab", "old", scene_id)
    assert backend.episode("old").spent_fraction() == 0.2
    assert account.daily_credits_left == 48
    assert account.reserved_credits == 2
    assert backend.before_shift("old", wave=4) == "ABORT"
    assert backend.episode("old").status == "ABORTED"
    assert account.daily_credits_left == 48
    assert account.reserved_credits == 0
    assert account.committed_credits == 2
    assert account.monthly_credits_left == 1_000
    assert [ep.episode_id for ep in backend.waiting()] == ["mid", "third", "fourth"]


def test_saturation_boundaries():
    assert desk.saturation_decision(0.5, 4) == "CONTINUE"
    assert desk.saturation_decision(0.5, 6) == "CONTINUE"
    assert desk.saturation_decision(0.2, 3) == "CONTINUE"
    assert desk.saturation_decision(0.9, 6) == "CONTINUE"
    assert desk.saturation_decision(0.9, 5) == "FINISH"
    assert desk.saturation_decision(0.1, 4) == "ABORT"

    half = desk.HumanBatchDeskBackend(now_ms=0)
    half.open_account("tab")
    half.admit("ep", 1, credits_planned=10)
    for index in range(5):
        half.confirm_clip(half.reserve_scene("tab", "ep", f"c{index}").hold_id)
    held = half.reserve_scene("tab", "ep", "rest")
    assert half.before_shift("ep", wave=4) == "CONTINUE"
    assert held.status == "RESERVED"
    assert half.accounts["tab"].daily_credits_left == 45

    long_wave = desk.HumanBatchDeskBackend(now_ms=0)
    long_wave.open_account("tab")
    long_wave.admit("ep", 1, credits_planned=10)
    for index in range(6):
        long_wave.confirm_clip(long_wave.reserve_scene("tab", "ep", f"c{index}").hold_id)
    assert long_wave.before_shift("ep", wave=6) == "CONTINUE"
    assert long_wave.episode("ep").status == desk.AWAITING_FLOW_BATCH
    assert long_wave.accounts["tab"].daily_credits_left == 44


def test_tos_warning_only_when_batch_desk_is_selected():
    listed = "provider_id: human_batch_desk\ndefault: false\n"
    assert desk.tos_notice_for_providers(listed) is None
    selected = listed + "selected_adapter: human_batch_desk\n"
    flag = desk.tos_acknowledgement_for_providers(selected)
    assert flag is not None
    assert flag.selected
    assert flag.recommend_billed_api
    assert flag.warning == desk.TOS_NOTICE
    assert desk.tos_notice("human_batch_desk") == desk.TOS_NOTICE
    assert desk.tos_notice("HUMAN_BATCH_DESK") == desk.TOS_NOTICE
    assert desk.tos_notice("GEMINI_OMNI_INTERACTIONS") is None
    other = listed + "selected_adapter: GEMINI_OMNI_INTERACTIONS\n"
    assert desk.tos_acknowledgement_for_providers(other) is None


def test_switch_keeps_passed_clips():
    backend = desk.HumanBatchDeskBackend(now_ms=0)
    passed = backend.note_job(
        "ep",
        "scene-a",
        state="CLIP_QA_PASSED",
        clip_path="workspace/flow_ingested/scene-a.mp4",
    )
    pending = backend.note_job("ep", "scene-b", state="PENDING")
    jobs = backend.switch_to_interactions("ep")
    assert jobs[0] is passed
    assert passed.clip_qa_passed
    assert passed.state == "CLIP_QA_PASSED"
    assert passed.provider_route == "HUMAN_BATCH_DESK"
    assert passed.clip_path == "workspace/flow_ingested/scene-a.mp4"
    assert jobs[1] is pending
    assert pending.state == "PENDING"
    assert pending.provider_route == "GEMINI_OMNI_INTERACTIONS"
    assert pending.clip_path is None


def test_source_uses_a_simulated_clock_only():
    source = _PATH.read_text(encoding="utf8")
    for banned in (
        "time.time",
        "datetime",
        "requests",
        "urllib",
        "http.client",
        "google.genai",
        "socket.",
    ):
        assert banned not in source
