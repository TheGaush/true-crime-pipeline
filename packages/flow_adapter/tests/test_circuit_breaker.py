"""Strike machine, retake escrow, and neighbor-safe fallback selection."""

from __future__ import annotations

import pytest

from flow_adapter.circuit_breaker import (
    ANIMATED_MAP_PLATE,
    CODE_STICKMAN,
    FLOW_HERO_VIDEO,
    SAFETY_BLOCK,
    STILL_2K_PANZOOM,
    STRIKE_1_ALERT,
    VISION_QA_FAIL,
    CircuitBreaker,
    FallbackSpec,
    Neighbor,
    SceneTicket,
    TimelineSlot,
    retake_deduction,
    rewrite_law12_prompt,
)

_VIOLENT = "the figure runs down the hall and grabs the folder, then stabs and shoots"
_FORBIDDEN = ("runs", "grabs", "stabs", "shoots", "blood", "crimson", "face", "scream")


def _words(prompt: str) -> list[str]:
    return prompt.split()


def test_retake_deduction_ceils_forty_percent_of_base_to_the_cent():
    assert retake_deduction(1) == 0.4
    assert retake_deduction(1.0) == 0.4
    assert retake_deduction(2.5) == 1.0
    assert retake_deduction(0) == 0.0
    # 0.4 * 1.03 = 0.412, which ceilings to 0.42. 0.4 * 0.01 = 0.004 -> 0.01.
    assert retake_deduction(1.03) == 0.42
    assert retake_deduction(0.01) == 0.01


def test_law12_prompt_is_ultra_neutral_and_at_most_ten_words():
    prompt = rewrite_law12_prompt(_VIOLENT + " blood crimson face scream " + " hallway" * 20)
    words = _words(prompt)
    assert len(words) <= 10
    assert "charcoal" in words and "ink" in words
    for banned in _FORBIDDEN:
        assert banned not in words
        assert banned not in prompt
    assert rewrite_law12_prompt("runs, grabs!!!") == "slow charcoal ink documentary pan"


@pytest.mark.parametrize("kind", [SAFETY_BLOCK, VISION_QA_FAIL])
def test_strike_one_rewrites_alerts_and_draws_escrow(kind: str):
    scene = SceneTicket("hero", _VIOLENT, 8, base=1.03)
    machine = CircuitBreaker(5.0, base=1.0)
    assert machine.fail(scene, None, None, kind=kind) == "RETRY"
    assert scene.attempt_count == 1
    assert scene.status == "RETRY"
    assert scene.failure_kind == kind
    assert scene.alert == STRIKE_1_ALERT
    assert scene.flow_spend_halted is False
    assert machine.flow_spend_allowed("hero") is True
    assert len(_words(scene.prompt)) <= 10
    assert "charcoal" in _words(scene.prompt)
    assert "runs" not in scene.prompt
    assert scene.fallback_engine == CODE_STICKMAN
    assert machine.escrow_usd == pytest.approx(5.0 - 0.42)
    assert machine.max_contiguous_code_streak_sec <= 50.0


def test_default_pool_matches_one_dollar_base():
    scene = SceneTicket("sc", "the figure runs down the hall", 4.0)
    machine = CircuitBreaker(1.0)
    assert machine.fail(scene, None, None) == "RETRY"
    assert "runs" not in scene.prompt
    assert len(_words(scene.prompt)) <= 10
    assert scene.alert == STRIKE_1_ALERT
    assert machine.escrow_usd == 0.6
    assert machine.fail(scene, None, None) == "fallback_triggered"
    assert machine.fail(scene, None, None) == "fallback_triggered"
    assert scene.attempt_count == 2
    assert machine.escrow_usd == 0.6
    assert machine.flow_spend_allowed("sc") is False


def test_strike_two_selects_fallback_and_halts_spend():
    spec = FallbackSpec("STILL_2K_PANZOOM", "Illustrative2KPanZoom", "preplanned", "still-a")
    scene = SceneTicket(
        "hero",
        _VIOLENT,
        8,
        fallback_engine=CODE_STICKMAN,
        fallback_spec=spec,
    )
    machine = CircuitBreaker(3.0)
    assert machine.fail(scene, kind=VISION_QA_FAIL) == "RETRY"
    escrow_after_retry = machine.escrow_usd
    assert machine.fail(scene, kind=SAFETY_BLOCK) == "fallback_triggered"
    assert scene.status == "fallback_triggered"
    assert scene.attempt_count == 2
    assert scene.flow_spend_halted is True
    assert machine.flow_spend_allowed("hero") is False
    assert machine.escrow_usd == escrow_after_retry
    assert scene.fallback_spec is spec
    assert spec.engine == STILL_2K_PANZOOM
    assert spec.reason == "preplanned"
    assert scene.fallback_engine == STILL_2K_PANZOOM
    assert machine.fail(scene) == "fallback_triggered"
    assert scene.attempt_count == 2
    assert machine.escrow_usd == escrow_after_retry
    assert machine.max_contiguous_code_streak_sec <= 50.0


def test_empty_escrow_skips_strike_one_on_unstarted_scenes():
    machine = CircuitBreaker(0.4, base=1.0)
    started = SceneTicket("started", "the figure runs down the hall", 8)
    waiting = SceneTicket("waiting", "quiet desk beside the window", 8)
    done = SceneTicket("done", "locked hero plate", 8)
    machine.accept(done)
    assert machine.fail(started, kind=SAFETY_BLOCK) == "RETRY"
    assert machine.escrow_usd == 0.0
    assert started.alert == STRIKE_1_ALERT
    original = waiting.prompt
    assert machine.fail(waiting, kind=VISION_QA_FAIL) == "fallback_triggered"
    assert waiting.prompt == original
    assert waiting.alert == ""
    assert waiting.attempt_count == 2
    assert waiting.flow_spend_halted is True
    assert machine.flow_spend_allowed("waiting") is False
    assert started.status == "RETRY"
    assert machine.fail(done) == "ACCEPTED"
    assert done.prompt == "locked hero plate"
    assert done.engine == FLOW_HERO_VIDEO
    assert machine.max_contiguous_code_streak_sec <= 50.0


def test_zero_escrow_trips_without_a_retry():
    scene = SceneTicket("next", "quiet room", 8, fallback_engine=CODE_STICKMAN)
    machine = CircuitBreaker(0)
    assert machine.fail(scene, None, None) == "fallback_triggered"
    assert scene.prompt == "quiet room"
    assert scene.attempt_count == 2
    assert scene.status == "fallback_triggered"
    assert machine.escrow_usd == 0


def test_code_fallback_at_fifty_seconds_stays_code():
    scene = SceneTicket("edge", "quiet room", 20, fallback_engine=CODE_STICKMAN)
    machine = CircuitBreaker(0)
    machine.fail(scene, Neighbor(CODE_STICKMAN, 30), None)
    assert scene.fallback_engine == CODE_STICKMAN
    assert scene.fallback_spec is not None
    assert scene.fallback_spec.engine == CODE_STICKMAN
    assert machine.max_contiguous_code_streak_sec == 50.0


def test_code_streak_over_fifty_promotes_to_locked_still():
    scene = SceneTicket("mid", "quiet room", 20.5, fallback_engine=CODE_STICKMAN)
    machine = CircuitBreaker(0, nearest_locked_still="plate-2k")
    machine.fail(scene, Neighbor(CODE_STICKMAN, 30), None)
    assert scene.status == "fallback_triggered"
    assert scene.fallback_engine == STILL_2K_PANZOOM
    assert scene.fallback_spec is not None
    assert scene.fallback_spec.engine == STILL_2K_PANZOOM
    assert scene.fallback_spec.locked_still_id == "plate-2k"
    assert scene.fallback_spec.reason == "RULE_05 code streak would exceed 50.0s"
    assert machine.max_contiguous_code_streak_sec == 30.0


def test_code_streak_over_fifty_promotes_to_map_without_a_still():
    scene = SceneTicket("mid", "quiet", 20, fallback_engine=CODE_STICKMAN)
    machine = CircuitBreaker(0, nearest_locked_still=None)
    left = Neighbor(CODE_STICKMAN, 20)
    right = Neighbor(CODE_STICKMAN, 20)
    machine.fail(scene, left, right)
    assert scene.fallback_engine == ANIMATED_MAP_PLATE
    assert scene.fallback_spec is not None
    assert scene.fallback_spec.engine == ANIMATED_MAP_PLATE
    assert machine.max_contiguous_code_streak_sec == 20.0


def test_second_strike_keeps_anonymous_neighbors():
    scene = SceneTicket("mid", "quiet", 20, fallback_engine=CODE_STICKMAN)
    machine = CircuitBreaker(1.0)
    assert machine.fail(scene, Neighbor(CODE_STICKMAN, 20), Neighbor(CODE_STICKMAN, 20)) == "RETRY"
    assert machine.fail(scene) == "fallback_triggered"
    assert scene.attempt_count == 2
    assert scene.fallback_engine == STILL_2K_PANZOOM
    assert machine.max_contiguous_code_streak_sec <= 50.0


def test_sandwiched_code_neighbors_promote_to_still():
    scene = SceneTicket("mid", "quiet", 20, fallback_engine=CODE_STICKMAN)
    machine = CircuitBreaker(1.0)
    assert machine.fail(scene, Neighbor(CODE_STICKMAN, 20), Neighbor(CODE_STICKMAN, 20)) == "RETRY"
    assert machine.fail(scene, Neighbor(CODE_STICKMAN, 20), Neighbor(CODE_STICKMAN, 20)) == "fallback_triggered"
    assert scene.attempt_count == 2
    assert scene.fallback_engine == STILL_2K_PANZOOM
    assert machine.max_contiguous_code_streak_sec <= 50.0


def test_still_run_over_fifty_promotes_to_map_plate():
    scene = SceneTicket("mid", "quiet", 20, fallback_engine=CODE_STICKMAN, locked_still_id="plate-9")
    machine = CircuitBreaker(0)
    machine.fail(
        scene,
        Neighbor(CODE_STICKMAN, 40, "code-left"),
        Neighbor(STILL_2K_PANZOOM, 40, "still-right"),
    )
    assert scene.fallback_engine == ANIMATED_MAP_PLATE
    assert scene.fallback_spec is not None
    assert scene.fallback_spec.locked_still_id is None
    assert machine.max_contiguous_code_streak_sec <= 50.0


def test_adjacent_hero_failures_do_not_both_resolve_to_code():
    machine = CircuitBreaker(0)
    left = SceneTicket("left-hero", "quiet room", 10, fallback_engine=CODE_STICKMAN)
    right = SceneTicket("right-hero", "quiet room", 10, fallback_engine=CODE_STICKMAN)
    machine.fail(left, None, Neighbor(FLOW_HERO_VIDEO, 10, "right-hero"))
    machine.fail(right, Neighbor(FLOW_HERO_VIDEO, 10, "left-hero"), None)
    assert left.fallback_engine == CODE_STICKMAN
    assert right.fallback_engine != CODE_STICKMAN
    assert right.fallback_engine == STILL_2K_PANZOOM
    assert right.fallback_spec is not None
    assert right.fallback_spec.reason == "RULE_05 adjacent hero fallback"
    assert {left.fallback_engine, right.fallback_engine} != {CODE_STICKMAN}
    assert machine.max_contiguous_code_streak_sec <= 50.0
    assert left.attempt_count <= 2 and right.attempt_count <= 2


def test_adjacent_heroes_use_map_when_no_still_is_locked():
    machine = CircuitBreaker(0, nearest_locked_still=None)
    left = SceneTicket("a", "quiet room", 10, fallback_engine=CODE_STICKMAN)
    right = SceneTicket("b", "quiet room", 10, fallback_engine=CODE_STICKMAN)
    machine.bind_timeline(
        [
            TimelineSlot("a", FLOW_HERO_VIDEO, 10),
            TimelineSlot("b", FLOW_HERO_VIDEO, 10),
        ]
    )
    machine.fail(left)
    machine.fail(right)
    assert left.fallback_engine == CODE_STICKMAN
    assert right.fallback_engine == ANIMATED_MAP_PLATE
    assert machine.max_contiguous_code_streak_sec == 10.0


def test_non_adjacent_heroes_may_both_use_code():
    machine = CircuitBreaker(0)
    left = SceneTicket("a", "quiet room", 10, fallback_engine=CODE_STICKMAN)
    right = SceneTicket("c", "quiet room", 10, fallback_engine=CODE_STICKMAN)
    machine.bind_timeline(
        [
            TimelineSlot("a", FLOW_HERO_VIDEO, 10),
            TimelineSlot("b", STILL_2K_PANZOOM, 10),
            TimelineSlot("c", FLOW_HERO_VIDEO, 10),
        ]
    )
    machine.fail(left)
    machine.fail(right)
    assert left.fallback_engine == CODE_STICKMAN
    assert right.fallback_engine == CODE_STICKMAN
    assert machine.max_contiguous_code_streak_sec == 10.0


def test_planned_code_neighbor_under_fifty_keeps_code_fallback():
    scene = SceneTicket("hero", "quiet room", 20, fallback_engine=CODE_STICKMAN)
    machine = CircuitBreaker(0)
    machine.fail(scene, Neighbor(CODE_STICKMAN, 20, "planned"), None)
    assert scene.fallback_engine == CODE_STICKMAN
    assert machine.max_contiguous_code_streak_sec == 40.0


def test_every_swap_keeps_attempt_cap_and_code_streak():
    machine = CircuitBreaker(0.4, base=1.0)
    slots = [
        TimelineSlot("c0", CODE_STICKMAN, 20),
        TimelineSlot("h1", FLOW_HERO_VIDEO, 16),
        TimelineSlot("h2", FLOW_HERO_VIDEO, 16),
        TimelineSlot("c3", CODE_STICKMAN, 20),
        TimelineSlot("h4", FLOW_HERO_VIDEO, 10),
        TimelineSlot("gap", STILL_2K_PANZOOM, 8),
        TimelineSlot("h5", FLOW_HERO_VIDEO, 10),
    ]
    machine.bind_timeline(slots)
    heroes = [
        SceneTicket(slot.scene_id, "quiet room", slot.duration_sec, fallback_engine=CODE_STICKMAN)
        for slot in slots
        if slot.engine == FLOW_HERO_VIDEO
    ]
    assert machine.fail(heroes[0], kind=VISION_QA_FAIL) == "RETRY"
    assert machine.escrow_usd == 0.0
    for hero in heroes[1:]:
        assert machine.fail(hero, kind=SAFETY_BLOCK) == "fallback_triggered"
        assert hero.attempt_count <= 2
        assert machine.max_contiguous_code_streak_sec <= 50.0
    assert machine.fail(heroes[0]) == "fallback_triggered"
    engines = [hero.fallback_engine for hero in heroes]
    assert engines[0] != CODE_STICKMAN or engines[1] != CODE_STICKMAN
    assert not (engines[0] == CODE_STICKMAN and engines[1] == CODE_STICKMAN)
    assert machine.max_contiguous_code_streak_sec <= 50.0
    for _ in range(3):
        for hero in heroes:
            assert machine.fail(hero) == "fallback_triggered"
            assert hero.attempt_count <= 2
            assert machine.max_contiguous_code_streak_sec <= 50.0
