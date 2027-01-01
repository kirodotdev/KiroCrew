"""How a Bot recommendation that passed every check is ranked against the others.

The checks decide WHETHER a candidate is kept (:mod:`kiro_crew.member_recommendations`);
this module only decides WHICH of the kept ones come first when a Heartbeat wake
offers more than the per-wake cap. It is its own module so the ranking can be
replaced without touching the store, the checks, the tool or the routes: the one
contract is :func:`score`'s signature, a pure function of the candidate, the
resolved evidence and the Bot's recent history, returning a number where higher
ranks first.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

#: Seconds in which the newest evidence counts as fresh for the ranking.
FRESH_SECS = 48 * 3600

#: Seconds over which earlier dismissals of the same kind weigh the ranking down.
DISMISS_WINDOW_SECS = 30 * 24 * 3600


def score(
    candidate: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]],
    history: Sequence[Mapping[str, Any]],
    *,
    now: float,
) -> float:
    """The rank of one *candidate* that passed every check.

    *evidence* is the candidate's resolved pointers, each with ``kind`` and
    ``updated_at`` (epoch seconds, 0 when unknown); *history* is the Bot's stored
    recommendations. Anchored to a goal or key result +2, one per pointer past
    the second (at most +2), fresh evidence +1, small effort +1, minus one per
    dismissal of the same kind in the last 30 days.
    """
    value = 0.0
    if any(e.get("kind") in ("goal", "key_result") for e in evidence):
        value += 2
    value += min(2, max(0, len(evidence) - 2))
    newest = max((float(e.get("updated_at") or 0) for e in evidence), default=0.0)
    if newest and now - newest <= FRESH_SECS:
        value += 1
    if candidate.get("effort") == "small":
        value += 1
    kind = candidate.get("kind")
    value -= sum(
        1
        for r in history
        if r.get("status") == "dismissed"
        and r.get("kind") == kind
        and now - float(r.get("status_at") or 0) <= DISMISS_WINDOW_SECS
    )
    return value
