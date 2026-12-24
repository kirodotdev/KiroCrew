"""What a session's sub-agents spent, for the Telemetry panel's spend by session.

The usage rows a sub-agent writes name no parent session (a newer row names only the
top session of its run tree, which the Bot Usage card alone reads), so the spend
readers drop them (``usage_store.is_session_slot``). The session's own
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


def subagent_credit_parts(slots: Iterable[str]) -> tuple[dict[str, float | None], bool]:
    """Each slot's sub-agent credits from its ``usage`` fold, and whether any is pending.

    A part is ``None`` for "Not reported", never zero: no child billed a measured charge,
    the slot has no crew log, or its fold has no warm cell yet. A cold cell is never
    folded here, because the caller lists every session of a window on a polled request.
    One background prime is asked for it instead (:mod:`kiro_crew.crew_log.slot_prime`),
    and while one is queued or running the second value is ``True``, so the caller does
    not cache an answer the prime is about to change. A cell whose prime is backing off
    after failures is not pending, so it cannot keep the caller uncached for good.

    Several rows can resolve to one crew log (every run of a stateless cron job reads
    its job tab's log), so each log's part goes to the FIRST of its rows in *slots*
    order and the others read ``None``: a child is counted once. The caller passes its
    rows in the order it wants that tie settled.

    A part covers the whole session, not a time window: the fold keeps no time split.
    """
    parts: dict[str, float | None] = {}
    claimed: set[str] = set()
    pending = False
    for slot in slots:
        parts[slot] = None
        try:
            log_slot = _crew_log_slot(slot)
            if not log_slot or log_slot in claimed:
                continue
            claimed.add(log_slot)
            value, priming = _read_usage(log_slot)
        except Exception:
            logger.debug("usage fold unreadable for slot %s", slot, exc_info=True)
            continue
        pending = pending or priming
        if value is not None:
            parts[slot] = _bucket_credits(value)
    return parts, pending


def _read_usage(log_slot: str) -> tuple[object | None, bool]:
    """*log_slot*'s rendered ``usage`` fold, or ``None`` and whether a prime is in flight.

    ``schedule`` answers ``False`` for a prime that is already running, and that prime can
    finish before ``is_priming`` is asked. So when neither says a prime is in flight the
    warm read is tried once more: the cell may have warmed in between.
    """
    from kiro_crew.crew_log import projection, slot_prime

    try:
        return projection.read_slot_projection(log_slot, "usage", cold=False).value, False
    except projection.SlotFoldNotReady:
        pass
    if slot_prime.schedule(log_slot, "usage", for_reader=True):
        return None, True
    if slot_prime.is_priming(log_slot, "usage"):
        return None, True
    try:
        return projection.read_slot_projection(log_slot, "usage", cold=False).value, False
    except projection.SlotFoldNotReady:
        return None, False


def _crew_log_slot(slot: str) -> str:
    """The slot name *slot*'s crew log is filed under, or ``""`` when it has none.

    A usage row records the session key's own spelling (``cron:<job>``, a bare
    ``chat-<n>-<epoch>``), while a crew-log writer may file the same session under
    another name (``cron-<job>`` for a cron tab). ``crew_log_slots_for`` owns that
    list; the first name with a unit is the one the fold reads.
    """
    from kiro_crew.crew_log import projection
    from kiro_crew.dashboard.chat_utils import crew_log_slots_for
    from kiro_crew.dashboard.handlers.usage import spend_key_for_slot

    for name in crew_log_slots_for(spend_key_for_slot(slot)):
        if projection.units_in_succession(name):
            return name
    return ""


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
