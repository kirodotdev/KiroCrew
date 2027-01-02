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
            log_slots = _crew_log_slots(slot)
        except Exception:
            logger.debug("usage fold unreadable for slot %s", slot, exc_info=True)
            continue
        for log_slot in log_slots:
            if log_slot in claimed:
                continue
            claimed.add(log_slot)
            try:
                value, priming = _read_usage(log_slot)
            except Exception:
                logger.debug("usage fold unreadable for slot %s", log_slot, exc_info=True)
                continue
            pending = pending or priming
            credits = _bucket_credits(value)
            if credits is not None:
                parts[slot] = (parts[slot] or 0.0) + credits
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
    if projection.slot_fold_over_ceiling(log_slot, "usage"):
        # Its last fold was too big to keep, so a prime would leave nothing warm to
        # read: asking again would refold every unit on each request, for no value.
        return None, False
    if slot_prime.schedule(log_slot, "usage", for_reader=True):
        return None, True
    if slot_prime.is_priming(log_slot, "usage"):
        return None, True
    try:
        return projection.read_slot_projection(log_slot, "usage", cold=False).value, False
    except projection.SlotFoldNotReady:
        return None, False


def cron_run_has_tab(key: str) -> bool:
    """Whether a per-run cron conversation has a live or persisted tab of its own."""
    from kiro_crew.history import ConversationLog
    from kiro_crew.session_surface import has_dashboard_surface

    return (
        key.startswith("cron:")
        and key.count(":") >= 2
        and (
            has_dashboard_surface(key)
            or ConversationLog().get_metadata(key).get("cron_run") == "tab"
        )
    )


def _crew_log_slots(slot: str) -> tuple[str, ...]:
    """Every name with units under which *slot*'s crew logs are filed.

    A usage row records the session key's own spelling (``cron:<job>``, a bare
    ``chat-<n>-<epoch>``), while a crew-log writer may file the same session under
    another name (``cron-<job>`` for a cron tab). ``crew_log_slots_for`` owns that
    list. Outside cron its names are spellings of one conversation (a workflow result
    tab published for a chat, then the chat's own name), so every one with units is
    read. A cron key's later names fall back to the job tab's log, another
    conversation when the run has a tab of its own, so a cron key reads only the
    first name with units, excluding the job's names when the run has its own tab.
    Existence uses the slot listing, without reading unit succession records.
    """
    from kiro_crew.crew_log import projection
    from kiro_crew.dashboard.chat_utils import crew_log_slots_for
    from kiro_crew.dashboard.handlers.usage import spend_key_for_slot

    key = spend_key_for_slot(slot)
    job_names = crew_log_slots_for(":".join(key.split(":")[:2])) if cron_run_has_tab(key) else ()
    names: list[str] = []
    for name in crew_log_slots_for(key):
        if name not in job_names and projection.session_units_for_slot(name):
            names.append(name)
            if key.startswith("cron:"):
                break
    return tuple(names)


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
