"""Contextual tips: pick the curated tip that fits what the user just did.

Behind ``dashboard.tips_contextual`` (default off). With the setting off, or with
tips off or opted out, nothing here is called and tip selection is the weighted
random pick it was before.

The context is a handful of closed local signals, never text:

* ``first_use:<feature>``: an Explore feature was first used in the last 24 hours;
* ``not_used:<feature>``: usage data is on and the feature was never counted;
* ``rate_limited``: Kiro is rate-limiting this user right now;
* ``turn_draft``: the composer holds text while the agent runs (the Thinking row;
  the browser reads only whether the draft is empty).

``data/tips_context.json`` maps tip ids to those tokens. A matching tip wins over
the random pick; no match leaves the random pick as it was. Composer, chat and
memory text are never read or sent. With usage data on, a pick adds closed counts only
(``kirocrew.tips.context_pick`` and ``pick`` on ``kirocrew.tips.feedback``).

Kept free of aiohttp and dashboard state, like :mod:`kiro_crew.tips_exploratory`.
"""

from __future__ import annotations

import functools
import json
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import feature_days, milestones
from kiro_crew.agent_sdk.user_rate_limit_pause import user_rate_limit_pauses_background

logger = logging.getLogger(__name__)

_FILE = Path(__file__).resolve().parent / "data" / "tips_context.json"

#: A first use counts as "just now" for this long. The window milestones already
#: uses for a starter click.
FIRST_USE_WINDOW_S = 24 * 3600

#: The tokens with no feature part.
RATE_LIMITED = "rate_limited"
TURN_DRAFT = "turn_draft"

#: Which kind outranks which. The weights only order the kinds.
_SCORE: dict[str, int] = {"first_use": 3, RATE_LIMITED: 2, "not_used": 1}

#: The ``signal`` values of ``kirocrew.tips.context_pick`` (see ``metrics/feature_usage.py``).
SIGNAL_OF_SCORE: dict[int, str] = {3: "first_use", 2: RATE_LIMITED, 1: "not_used"}


def _kind(token: str) -> str:
    return token.partition(":")[0]


def _feature(token: str) -> str:
    return token.partition(":")[2]


def _token_ok(token: object) -> bool:
    if token in (RATE_LIMITED, TURN_DRAFT):
        return True
    return (
        isinstance(token, str)
        and _kind(token) in ("first_use", "not_used")
        and _feature(token) in feature_days.COUNTED_FEATURES
    )


@functools.lru_cache(maxsize=1)
def _load_map() -> dict[str, tuple[str, ...]]:
    """The shipped map, each entry validated. Empty when the file is unreadable."""
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.debug("tips context map unreadable", exc_info=True)
        return {}
    raw = data.get("tips") if isinstance(data, dict) else None
    out: dict[str, tuple[str, ...]] = {}
    for tip_id, entry in (raw.items() if isinstance(raw, dict) else ()):
        when = entry.get("when") if isinstance(entry, dict) else None
        if isinstance(when, list) and when and all(_token_ok(t) for t in when):
            out[str(tip_id)] = tuple(when)
        else:
            logger.warning("tips context map: entry %r dropped (bad trigger)", tip_id)
    return out


def load_rules(tip_ids: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """The map's entries for tips in *tip_ids*; an entry naming any other tip is dropped."""
    known = set(tip_ids)
    rules = {i: when for i, when in _load_map().items() if i in known}
    for dropped in sorted(set(_load_map()) - set(rules)):
        logger.warning("tips context map: entry %r names no tip in the pool; dropped", dropped)
    return rules


@dataclass(frozen=True)
class Signals:
    """What the user just did, as closed values."""

    first_use: frozenset[str] = frozenset()
    not_used: frozenset[str] = frozenset()
    #: Features whose Explore row is still open: not done and not skipped.
    open_rows: frozenset[str] = frozenset()
    rate_limited: bool = False


def read_signals(explore_visible: bool, sessions: object = None) -> Signals | None:
    """The signals as of now, or ``None`` when they cannot be read. Blocking: reads
    ``milestones.json``. *explore_visible* is whether the requesting browser shows the
    Explore panel (its preview flag on and ``dashboard.milestones_enabled``): with it
    hidden, no row is held open for it. *sessions* tells which harness the background
    runtime runs on, because the rate limit is Kiro's."""
    try:
        now = time.time()
        st = milestones.load()
        use = milestones.explore_use(st)
        return Signals(
            first_use=frozenset(
                f
                for f, (_, at) in use.items()
                if at is not None and 0 <= now - at <= FIRST_USE_WINDOW_S
            ),
            not_used=feature_days.known_unused(st)
            - {f for f, (state, _) in use.items() if state == "done"},
            open_rows=(
                frozenset(f for f, (state, _) in use.items() if state == "open")
                if explore_visible
                else frozenset()
            ),
            rate_limited=user_rate_limit_pauses_background(sessions),
        )
    except Exception:
        logger.debug("tips context signals unreadable", exc_info=True)
        return None


def held_ids(rules: dict[str, tuple[str, ...]], signals: Signals) -> frozenset[str]:
    """Tips that introduce a feature whose Explore row is open: the row is their home."""
    return frozenset(
        tip_id
        for tip_id, when in rules.items()
        if any(_kind(t) == "not_used" and _feature(t) in signals.open_rows for t in when)
    )


def _score(when: tuple[str, ...], signals: Signals) -> int:
    best = 0
    for token in when:
        kind = _kind(token)
        if kind == "first_use" and _feature(token) in signals.first_use:
            best = max(best, _SCORE[kind])
        elif kind == "not_used" and _feature(token) in signals.not_used:
            best = max(best, _SCORE[kind])
        elif token == RATE_LIMITED and signals.rate_limited:
            best = max(best, _SCORE[RATE_LIMITED])
    return best


def best_match(
    candidates: list[dict],  # type: ignore[type-arg]
    rules: dict[str, tuple[str, ...]],
    signals: Signals,
) -> tuple[list[dict], str] | None:  # type: ignore[type-arg]
    """The tips tied for the highest-scoring match, and the signal that matched, or ``None``.

    A held tip never matches. The caller picks among the tied tips.
    """
    held = held_ids(rules, signals)
    top: list[dict] = []  # type: ignore[type-arg]
    top_score = 0
    for tip in candidates:
        tip_id = tip.get("id")
        if tip_id in held or tip_id not in rules:
            continue
        score = _score(rules[tip_id], signals)
        if score > top_score:
            top, top_score = [tip], score
        elif score and score == top_score:
            top.append(tip)
    return (top, SIGNAL_OF_SCORE[top_score]) if top else None


def thinking_when(rules: dict[str, tuple[str, ...]], tip_id: str) -> list[str]:
    """The tokens the Thinking row reads for *tip_id*: only ``turn_draft``, which the browser checks."""
    return [t for t in rules.get(tip_id, ()) if t == TURN_DRAFT]


def note_recommendation(rules: dict[str, tuple[str, ...]], tip_id: str) -> None:
    """A mapped tip about a feature with an Explore row recommends that row."""
    for token in rules.get(tip_id, ()):
        if _kind(token) in ("first_use", "not_used"):
            milestones.record_recommended_feature("tip", _feature(token))


def note_feedback(
    rules: dict[str, tuple[str, ...]], action: str, source: str, tip_id: str, pick: str
) -> None:
    """After a saved reaction to a tip chosen with contextual tips on. Never raises.

    A Thinking-row tip counts as a pick when it is shown (the browser chooses it,
    so this is the gateway's first sight of it). A card tip that is shown or
    acknowledged recommends the Explore row of its feature.
    """
    try:
        if source == "exploratory":
            if action == "shown":
                from kiro_crew.metrics.feature_usage import record_tip_context_pick

                matched = pick == "context"
                record_tip_context_pick(
                    "thinking",
                    TURN_DRAFT if matched else "none",
                    "matched" if matched else "no_match",
                )
        elif action in ("shown", "ack"):
            note_recommendation(rules, tip_id)
    except Exception:
        logger.debug("tips context feedback note failed", exc_info=True)
