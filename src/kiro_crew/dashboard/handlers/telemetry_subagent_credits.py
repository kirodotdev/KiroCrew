"""What a session's sub-agents spent, for the Telemetry panel's spend by session.

The usage rows a sub-agent writes carry no field naming the session that started it,
so the spend readers drop them (``usage_store.is_session_slot``). The session's own
crew-log ``usage`` fold does attribute them: each ``subagent/*`` closer lands in its
``credits_by_source["subagent"]`` bucket, in the log of the session that dispatched
the child, so a child counts once, in that session.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable

# The usage facade's logger, as its owners use, so one log filter covers the readers.
logger = logging.getLogger("kiro_crew.dashboard.handlers.usage")


def subagent_credit_parts(
    slots: Iterable[str], *, prime: bool
) -> tuple[dict[str, float | None], bool]:
    """Each slot's sub-agent credits from its ``usage`` fold, and whether any is pending.

    A part is ``None`` for "Not reported", never zero: no child billed a measured charge,
    the slot has no crew log, or its fold has no warm cell yet. A cold cell is never
    folded here, because the callers list every session of a window on a polled request.
    With *prime* one background prime is asked for it instead
    (:mod:`kiro_crew.crew_log.slot_prime`) and the second value is ``True``, so the
    caller does not cache an answer the prime is about to change.

    A part covers the whole session, not a time window: the fold keeps no time split.
    """
    from kiro_crew.crew_log import projection, slot_prime

    parts: dict[str, float | None] = {}
    pending = False
    for slot in slots:
        try:
            value = projection.read_slot_projection(slot, "usage", cold=False).value
        except projection.SlotFoldNotReady:
            if prime:
                slot_prime.schedule(slot, "usage", for_reader=True)
                pending = True
            parts[slot] = None
            continue
        except Exception:
            logger.debug("usage fold unreadable for slot %s", slot, exc_info=True)
            parts[slot] = None
            continue
        parts[slot] = _bucket_credits(value)
    return parts, pending


def _bucket_credits(value: object) -> float | None:
    """The ``subagent`` bucket's credits from a rendered ``usage`` fold, or ``None``."""
    by_source = value.get("credits_by_source") if isinstance(value, dict) else None
    bucket = by_source.get("subagent") if isinstance(by_source, dict) else None
    if not isinstance(bucket, dict):
        return None
    credits = bucket.get("credits")
    reported = bucket.get("reported")
    if isinstance(reported, bool) or not isinstance(reported, int) or reported <= 0:
        return None
    if isinstance(credits, bool) or not isinstance(credits, (int, float)):
        return None
    amount = float(credits)
    return amount if math.isfinite(amount) and amount >= 0 else None
