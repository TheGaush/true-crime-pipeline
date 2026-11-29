"""Two-strike breaker for one hero scene.

Strike 1 rewrites the prompt and draws retake escrow. Strike 2, or an
escrow that is already empty, stops Flow spend on that scene and applies
``fallback_spec``. A ``CODE_STICKMAN`` fallback is promoted when it would
glue a code run longer than 50 seconds, or when the neighboring hero
already fell back to code.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING

MAX_ATTEMPTS = 2
MAX_CONTIGUOUS_CODE_STREAK_SEC = 50.0
CODE_STICKMAN = "CODE_STICKMAN"
STILL_2K_PANZOOM = "STILL_2K_PANZOOM"
ANIMATED_MAP_PLATE = "ANIMATED_MAP_PLATE"
FLOW_HERO_VIDEO = "FLOW_HERO_VIDEO"
STRIKE_1_ALERT = "Strike 1: Simplified motion prompt loaded"
SAFETY_BLOCK = "safety_block"
VISION_QA_FAIL = "vision_qa_fail"
_FAILURE_KINDS = frozenset({SAFETY_BLOCK, VISION_QA_FAIL})
_STREAK_EPSILON = 1e-6

MOTIF_FOR_ENGINE = {
    CODE_STICKMAN: "StickmanStage",
    STILL_2K_PANZOOM: "Illustrative2KPanZoom",
    ANIMATED_MAP_PLATE: "AnimatedMapPlate",
}

_LAW12_LEAD = ("slow", "charcoal", "ink")
_LAW12_FALLBACK = "slow charcoal ink documentary pan"
_VERBS = frozenset(
    {
        "aim", "aiming", "aims", "attack", "attacking", "attacks",
        "beat", "beating", "beats", "bleed", "bleeding", "bleeds",
        "chase", "chased", "chases", "chasing", "cry", "crying", "cries",
        "dive", "dives", "drag", "dragging", "drags", "escape", "escapes",
        "escaping", "fight", "fighting", "fights", "fire", "fires", "firing",
        "flee", "fled", "flees", "fleeing", "grab", "grabbed", "grabbing",
        "grabs", "hit", "hitting", "hits", "kick", "kicks", "kill", "killed",
        "killing", "kills", "lunge", "lunges", "punch", "punches", "pursue",
        "pursues", "pursuing", "run", "running", "runs", "rush", "rushes",
        "rushing", "scream", "screamed", "screaming", "screams", "shoot",
        "shooting", "shoots", "shot", "slash", "slashes", "sprint", "sprints",
        "stab", "stabbed", "stabbing", "stabs", "strangle", "strangles",
        "swing", "swings", "tackle", "tackles", "throw", "throwing", "throws",
        "yank", "yanks",
    }
)
_UNSAFE = frozenset(
    {
        "blood", "bloody", "body", "corpse", "crimson", "dead", "death",
        "face", "faces", "gore", "gory", "gun", "guns", "killer", "knife",
        "knives", "murder", "murderer", "pistol", "rifle", "victim",
        "weapon", "weapons", "wound", "wounds",
    }
)
_STOP = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
        "he", "her", "him", "his", "in", "into", "is", "it", "its", "of",
        "on", "onto", "or", "she", "the", "their", "them", "they", "to",
        "was", "were", "with",
    }
)


def retake_deduction(base: float) -> float:
    """Return ``ceil(0.4 * base)`` in USD, rounded up to the next cent.

    A base of ``1`` deducts ``0.40``. A base of ``1.03`` deducts ``0.42``.
    """

    if base < 0:
        raise ValueError("base must be non-negative")
    cents = (Decimal(str(base)) * Decimal("0.4") * 100).to_integral_value(
        rounding=ROUND_CEILING
    )
    return float(cents / Decimal(100))


def rewrite_law12_prompt(prompt: str) -> str:
    """Strip action and unsafe words, then lead with Law 12 motion words.

    The result is at most 10 words. Empty remains become a fixed neutral pan.
    """

    kept: list[str] = []
    seen: set[str] = set()
    for raw in prompt.replace(",", " ").replace(".", " ").split():
        word = raw.strip(".,;:!?\"'()[]{}").lower()
        if not word or word in _VERBS or word in _UNSAFE or word in _STOP:
            continue
        if word in _LAW12_LEAD or word in seen:
            continue
        seen.add(word)
        kept.append(word)
    words = list(_LAW12_LEAD) + kept
    words = words[:10]
    if len(words) <= len(_LAW12_LEAD):
        return _LAW12_FALLBACK
    return " ".join(words)


@dataclass
class FallbackSpec:
    """Local fallback record. ``engine`` is the field the breaker reads."""

    engine: str
    motif_component: str = ""
    reason: str = ""
    locked_still_id: str | None = None

    @property
    def visual_engine(self) -> str:
        return self.engine


@dataclass(frozen=True)
class Neighbor:
    engine: str
    duration_sec: float
    scene_id: str = ""


@dataclass(frozen=True)
class TimelineSlot:
    scene_id: str
    engine: str
    duration_sec: float


@dataclass
class SceneTicket:
    scene_id: str
    prompt: str
    duration_sec: float
    fallback_engine: str = CODE_STICKMAN
    attempt_count: int = 0
    status: str = "PENDING"
    alert: str = ""
    fallback_spec: FallbackSpec | None = None
    base: float | None = None
    locked_still_id: str | None = None
    flow_spend_halted: bool = False
    failure_kind: str = ""
    engine: str = FLOW_HERO_VIDEO


@dataclass
class _Node:
    engine: str
    duration_sec: float
    left: str | None = None
    right: str | None = None
    anon_left: float = 0.0
    anon_right: float = 0.0
    anon_left_engine: str = ""
    anon_right_engine: str = ""


class CircuitBreaker:
    """In-memory strike counter, escrow, and neighbor-safe fallback picker."""

    def __init__(
        self,
        escrow_usd: float,
        base: float = 1.0,
        *,
        nearest_locked_still: str | None = "nearest-locked-2k",
    ) -> None:
        self.escrow_usd = float(escrow_usd)
        self.base = float(base)
        self.nearest_locked_still = nearest_locked_still
        self._nodes: dict[str, _Node] = {}
        self._halted: set[str] = set()
        self._protected: set[str] = set()
        self._hero_code: set[str] = set()
        self._attempts: dict[str, int] = {}
        self._prompts: dict[str, str] = {}
        self._anonymous: dict[str, tuple[Neighbor | None, Neighbor | None]] = {}
        self._promote_reason = ""

    @property
    def max_contiguous_code_streak_sec(self) -> float:
        return self._max_streak(CODE_STICKMAN)

    def bind_timeline(self, slots: list[TimelineSlot]) -> None:
        """Register ordered scenes so later trips see real neighbors."""

        for index, slot in enumerate(slots):
            node = self._nodes.get(slot.scene_id)
            if node is None:
                node = _Node(engine=slot.engine, duration_sec=slot.duration_sec)
                self._nodes[slot.scene_id] = node
            else:
                node.duration_sec = slot.duration_sec
                if slot.scene_id not in self._hero_code and slot.scene_id not in self._halted:
                    node.engine = slot.engine
            node.left = slots[index - 1].scene_id if index else None
            node.right = slots[index + 1].scene_id if index + 1 < len(slots) else None

    def accept(self, scene: SceneTicket) -> str:
        """Keep a finished hero clip out of later fallback swaps."""

        scene.status = "ACCEPTED"
        scene.engine = FLOW_HERO_VIDEO
        scene.flow_spend_halted = False
        self._protected.add(scene.scene_id)
        self._prompts[scene.scene_id] = scene.prompt
        node = self._nodes.get(scene.scene_id)
        if node is None:
            self._nodes[scene.scene_id] = _Node(
                engine=FLOW_HERO_VIDEO, duration_sec=scene.duration_sec
            )
        else:
            node.engine = FLOW_HERO_VIDEO
            node.duration_sec = scene.duration_sec
        self._check(scene)
        return scene.status

    def flow_spend_allowed(self, scene_id: str) -> bool:
        return scene_id not in self._halted

    def fail(
        self,
        scene: SceneTicket,
        previous: Neighbor | None = None,
        nxt: Neighbor | None = None,
        *,
        kind: str = VISION_QA_FAIL,
    ) -> str:
        """Record one safety block or vision QA failure for ``scene``."""

        if kind not in _FAILURE_KINDS:
            raise ValueError(f"unknown failure kind {kind}")
        if scene.scene_id in self._protected:
            return self._restore_accepted(scene)
        previous, nxt = self._resolve_neighbors(scene.scene_id, previous, nxt)
        self._observe(scene, previous, nxt)
        scene.attempt_count = min(
            MAX_ATTEMPTS,
            max(scene.attempt_count, self._attempts.get(scene.scene_id, 0)),
        )
        if scene.scene_id in self._halted or scene.status == "fallback_triggered":
            return self._seal(scene)
        if scene.attempt_count >= 1 or self.escrow_usd <= 0:
            return self._trip(scene, previous, nxt, kind)
        return self._strike_one(scene, kind)

    def _strike_one(self, scene: SceneTicket, kind: str) -> str:
        scene.attempt_count = 1
        self._attempts[scene.scene_id] = 1
        scene.failure_kind = kind
        scene.prompt = rewrite_law12_prompt(scene.prompt)
        base = self.base if scene.base is None else scene.base
        self.escrow_usd = max(0.0, self.escrow_usd - retake_deduction(base))
        scene.status = "RETRY"
        scene.alert = STRIKE_1_ALERT
        scene.flow_spend_halted = False
        self._check(scene)
        return scene.status

    def _trip(
        self,
        scene: SceneTicket,
        previous: Neighbor | None,
        nxt: Neighbor | None,
        kind: str,
    ) -> str:
        scene.failure_kind = kind or scene.failure_kind
        scene.attempt_count = MAX_ATTEMPTS
        self._attempts[scene.scene_id] = MAX_ATTEMPTS
        engine = self._select(scene, previous, nxt)
        scene.engine = engine
        scene.fallback_engine = engine
        scene.status = "fallback_triggered"
        scene.flow_spend_halted = True
        self._halted.add(scene.scene_id)
        node = self._nodes[scene.scene_id]
        node.engine = engine
        if engine == CODE_STICKMAN:
            self._hero_code.add(scene.scene_id)
        self._check(scene)
        return scene.status

    def _seal(self, scene: SceneTicket) -> str:
        scene.status = "fallback_triggered"
        scene.flow_spend_halted = True
        stored = self._attempts.get(scene.scene_id, scene.attempt_count)
        scene.attempt_count = min(MAX_ATTEMPTS, max(stored, 1))
        self._attempts[scene.scene_id] = scene.attempt_count
        node = self._nodes.get(scene.scene_id)
        if node is not None:
            scene.engine = node.engine
            scene.fallback_engine = node.engine
        self._check(scene)
        return scene.status

    def _restore_accepted(self, scene: SceneTicket) -> str:
        scene.status = "ACCEPTED"
        scene.engine = FLOW_HERO_VIDEO
        scene.flow_spend_halted = False
        scene.prompt = self._prompts.get(scene.scene_id, scene.prompt)
        self._check(scene)
        return scene.status

    def _select(
        self,
        scene: SceneTicket,
        previous: Neighbor | None,
        nxt: Neighbor | None,
    ) -> str:
        spec = self._spec(scene)
        engine = spec.engine or scene.fallback_engine or CODE_STICKMAN
        if engine == CODE_STICKMAN and self._must_promote(scene, previous, nxt):
            engine = self._promote(scene, previous, nxt)
            spec.engine = engine
            spec.motif_component = MOTIF_FOR_ENGINE.get(engine, "")
            spec.reason = self._promote_reason
            spec.locked_still_id = self._still_for(scene) if engine == STILL_2K_PANZOOM else None
        else:
            spec.engine = engine
            if not spec.motif_component:
                spec.motif_component = MOTIF_FOR_ENGINE.get(engine, "")
            if engine == STILL_2K_PANZOOM and spec.locked_still_id is None:
                spec.locked_still_id = self._still_for(scene)
        scene.fallback_spec = spec
        scene.fallback_engine = engine
        return engine

    def _spec(self, scene: SceneTicket) -> FallbackSpec:
        if scene.fallback_spec is None:
            engine = scene.fallback_engine or CODE_STICKMAN
            scene.fallback_spec = FallbackSpec(
                engine=engine,
                motif_component=MOTIF_FOR_ENGINE.get(engine, ""),
                reason="scene.fallback_spec",
            )
        return scene.fallback_spec

    def _must_promote(
        self,
        scene: SceneTicket,
        previous: Neighbor | None,
        nxt: Neighbor | None,
    ) -> bool:
        streak = self._projected(scene, previous, nxt, CODE_STICKMAN)
        if streak > MAX_CONTIGUOUS_CODE_STREAK_SEC + _STREAK_EPSILON:
            self._promote_reason = "RULE_05 code streak would exceed 50.0s"
            return True
        if self._adjacent_hero_code(previous) or self._adjacent_hero_code(nxt):
            self._promote_reason = "RULE_05 adjacent hero fallback"
            return True
        return False

    def _promote(
        self,
        scene: SceneTicket,
        previous: Neighbor | None,
        nxt: Neighbor | None,
    ) -> str:
        still = self._still_for(scene)
        if still:
            still_streak = self._projected(scene, previous, nxt, STILL_2K_PANZOOM)
            scene_alone = scene.duration_sec > MAX_CONTIGUOUS_CODE_STREAK_SEC + _STREAK_EPSILON
            if still_streak <= MAX_CONTIGUOUS_CODE_STREAK_SEC + _STREAK_EPSILON or scene_alone:
                return STILL_2K_PANZOOM
        return ANIMATED_MAP_PLATE

    def _still_for(self, scene: SceneTicket) -> str | None:
        if scene.locked_still_id:
            return scene.locked_still_id
        return self.nearest_locked_still

    def _adjacent_hero_code(self, neighbor: Neighbor | None) -> bool:
        return bool(neighbor and neighbor.scene_id and neighbor.scene_id in self._hero_code)

    def _projected(
        self,
        scene: SceneTicket,
        previous: Neighbor | None,
        nxt: Neighbor | None,
        engine: str,
    ) -> float:
        return (
            self._side(previous, "left", engine)
            + scene.duration_sec
            + self._side(nxt, "right", engine)
        )

    def _side(self, neighbor: Neighbor | None, direction: str, engine: str) -> float:
        if neighbor is None:
            return 0.0
        if self._engine_of(neighbor) != engine:
            return 0.0
        if not neighbor.scene_id or neighbor.scene_id not in self._nodes:
            return float(neighbor.duration_sec)
        total = 0.0
        seen: set[str] = set()
        current: str | None = neighbor.scene_id
        far = neighbor.scene_id
        while current and current not in seen:
            node = self._nodes.get(current)
            if node is None or node.engine != engine:
                break
            seen.add(current)
            total += node.duration_sec
            far = current
            current = node.left if direction == "left" else node.right
        total += self._anon(far, direction, engine)
        return total

    def _engine_of(self, neighbor: Neighbor) -> str:
        if neighbor.scene_id and neighbor.scene_id in self._nodes:
            return self._nodes[neighbor.scene_id].engine
        return neighbor.engine

    def _observe(
        self,
        scene: SceneTicket,
        previous: Neighbor | None,
        nxt: Neighbor | None,
    ) -> None:
        node = self._nodes.get(scene.scene_id)
        if node is None:
            node = _Node(engine=scene.engine, duration_sec=scene.duration_sec)
            self._nodes[scene.scene_id] = node
        else:
            node.duration_sec = scene.duration_sec
        node.anon_left = 0.0
        node.anon_right = 0.0
        node.anon_left_engine = ""
        node.anon_right_engine = ""
        self._attach(node, scene.scene_id, previous, "left")
        self._attach(node, scene.scene_id, nxt, "right")

    def _attach(self, node: _Node, scene_id: str, neighbor: Neighbor | None, side: str) -> None:
        if neighbor is None:
            return
        if neighbor.scene_id:
            other = self._nodes.get(neighbor.scene_id)
            if other is None:
                other = _Node(engine=neighbor.engine, duration_sec=neighbor.duration_sec)
                self._nodes[neighbor.scene_id] = other
            if side == "left":
                node.left = neighbor.scene_id
                other.right = scene_id
            else:
                node.right = neighbor.scene_id
                other.left = scene_id
            return
        if side == "left":
            node.anon_left = float(neighbor.duration_sec)
            node.anon_left_engine = neighbor.engine
        else:
            node.anon_right = float(neighbor.duration_sec)
            node.anon_right_engine = neighbor.engine

    def _resolve_neighbors(
        self,
        scene_id: str,
        previous: Neighbor | None,
        nxt: Neighbor | None,
    ) -> tuple[Neighbor | None, Neighbor | None]:
        """Fill omitted sides from the timeline, then from anonymous neighbors seen earlier."""

        if previous is None and nxt is None:
            previous, nxt = self._timeline_neighbors(scene_id)
        stored_left, stored_right = self._anonymous.get(scene_id, (None, None))
        if previous is None:
            previous = stored_left
        if nxt is None:
            nxt = stored_right
        self._anonymous[scene_id] = (
            previous if previous is not None and not previous.scene_id else None,
            nxt if nxt is not None and not nxt.scene_id else None,
        )
        return previous, nxt

    def _timeline_neighbors(self, scene_id: str) -> tuple[Neighbor | None, Neighbor | None]:
        node = self._nodes.get(scene_id)
        if node is None:
            return None, None
        return self._as_neighbor(node.left), self._as_neighbor(node.right)

    def _as_neighbor(self, scene_id: str | None) -> Neighbor | None:
        if not scene_id or scene_id not in self._nodes:
            return None
        node = self._nodes[scene_id]
        return Neighbor(node.engine, node.duration_sec, scene_id)

    def _max_streak(self, engine: str) -> float:
        best = 0.0
        seen: set[str] = set()
        for scene_id, node in self._nodes.items():
            if scene_id in seen or node.engine != engine:
                continue
            current = scene_id
            walked_left: set[str] = set()
            while current not in walked_left:
                walked_left.add(current)
                prev = self._nodes[current].left
                prev_node = self._nodes.get(prev) if prev else None
                if prev_node is not None and prev_node.engine == engine:
                    current = prev
                else:
                    break
            total = self._anon(current, "left", engine)
            while current and current not in seen:
                walked = self._nodes[current]
                if walked.engine != engine:
                    break
                seen.add(current)
                total += walked.duration_sec
                nxt = walked.right
                nxt_node = self._nodes.get(nxt) if nxt else None
                if nxt_node is not None and nxt_node.engine == engine:
                    current = nxt
                else:
                    total += self._anon(current, "right", engine)
                    break
            if total > best:
                best = total
        for scene_id, node in self._nodes.items():
            if node.engine == engine:
                continue
            for side in ("left", "right"):
                extra = self._anon(scene_id, side, engine)
                if extra > best:
                    best = extra
        return best

    def _anon(self, scene_id: str, side: str, engine: str) -> float:
        node = self._nodes[scene_id]
        if side == "left":
            return node.anon_left if node.anon_left_engine == engine else 0.0
        return node.anon_right if node.anon_right_engine == engine else 0.0

    def _check(self, scene: SceneTicket) -> None:
        if scene.attempt_count > MAX_ATTEMPTS:
            raise AssertionError(f"attempt_count {scene.attempt_count} exceeds 2")
        streak = self.max_contiguous_code_streak_sec
        if streak > MAX_CONTIGUOUS_CODE_STREAK_SEC + _STREAK_EPSILON:
            raise AssertionError(f"code streak {streak} exceeds 50.0")
