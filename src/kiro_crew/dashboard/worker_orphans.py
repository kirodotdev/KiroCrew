"""The items a gateway start found with no worker to resume them.

:mod:`kiro_crew.dashboard.worker_recovery` resumes a worker whose session came back. An
open item whose worker session did not come back, or came back without its seed, has no
turn to resume: a batch item is started again (``work_dispatch_batch.carry_on``), and
every other one is reported ``blocked``, which wakes its conductor.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew import work_ledger
from kiro_crew.dashboard import worker_recovery as wr

logger = logging.getLogger(__name__)

#: How long after the start an open item's worker must still have no session before
#: the item is told: a dispatch in flight at the start binds before its slot exists.
ORPHAN_GRACE_SECS = 60.0
ORPHAN_SUMMARY = (
    "The worker's session was not open after the Kiro Crew gateway restarted, so "
    "nothing can resume its turn. The item stays bound (retry_unbound does not start a "
    "bound item): close this item and dispatch a new one."
)


#: How long an orphan report waits for the loop to say who is live; past it, a miss.
LIVE_READ_SECS = 30.0
#: The summary for a worker whose session is open but never got its seed.
UNSEEDED_SUMMARY = (
    "The worker's session was open after the Kiro Crew gateway restarted, but its "
    "seed was never delivered, so it has nothing to do. Send it the seed (session_send), "
    "or close this item and dispatch a new one (retry_unbound does not start a bound item)."
)


def _never_seeded(slot: Any) -> bool:
    """Whether *slot* holds no turn at all: no row of one, none running, none queued. Reads
    the sidebar's rows (``summary_rows``): nothing is read from disk on the loop. Rows
    older than the window (``_disk_older_count``) mean it held a turn once."""
    from kiro_crew.dashboard.slot_projection import summary_rows
    from kiro_crew.dashboard.transient_resume import _turn_row

    rows = summary_rows(slot) or []
    older = getattr(slot, "_disk_older_count", 0)
    return (
        not (isinstance(older, int) and older > 0)
        and not getattr(slot, "turn_running", False)
        and not getattr(slot, "running", False)
        and not getattr(slot, "_queue", None)
        and not any(isinstance(r, dict) and _turn_row(r) for r in rows)
    )


def _unseeded_keys(state: Any) -> set[str]:
    return {
        wr._worker_key(wr._session_key(slot))
        for slot in list(getattr(state, "_slots", {}).values())
        if _never_seeded(slot)
    }


def _live_keys(state: Any) -> set[str]:
    keys: set[str] = set()
    for slot in list(getattr(state, "_slots", {}).values()):
        if _never_seeded(slot):
            # Open but never seeded: as good as gone to the item (UNSEEDED_SUMMARY).
            continue
        keys.add(wr._worker_key(slot.key))
        keys.add(wr._worker_key(wr._session_key(slot)))
    for key in getattr(state, "_slots_under_construction", None) or ():
        keys.add(wr._worker_key(key))
    return keys


def _orphan(worker: str, live: set[str]) -> tuple[str, str] | None:
    """``(conductor_key, item_id)`` of the open item *worker* owes while its session is
    gone, or ``None``. BLOCKING.

    The item still names that worker, is open, neither ``done`` nor already ``blocked``,
    holds no reason, and the worker's key is not in *live* while its conductor's is: a
    conductor that is gone too has nobody to tell, and a ``blocked`` item already says why.
    """
    if wr._worker_key(worker) in live:
        return None
    binding = work_ledger.read_binding(worker)
    if binding is None or wr._worker_key(binding[0]) not in live:
        return None
    item = work_ledger.read_work_item(*binding)
    if (
        item is None
        or item.is_terminal
        or item.status == "blocked"
        or wr._accepting(item)
        or wr.asks(binding[0], item)
        or item.reason is not None
        or item.worker_instance_id
        or wr._worker_key(item.worker_session_key or "") != wr._worker_key(worker)
    ):
        return None
    return binding


def orphaned_items(live: set[str]) -> list[tuple[str, str, str]]:
    """``(worker_key, conductor_key, item_id)`` of every :func:`_orphan` a binding file
    names. BLOCKING."""
    import json

    from kiro_crew.atomic_write import read_bytes_with_retry

    found: list[tuple[str, str, str]] = []
    try:
        files = sorted(work_ledger.bindings_dir().glob("*.json"))
    except OSError:
        return found
    for path in files:
        try:
            worker = json.loads(read_bytes_with_retry(path)).get("worker_slot_key")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(worker, str) and worker and (owes := _orphan(worker, live)):
            found.append((worker, *owes))
    return found


async def _tell_orphan(state: Any, worker: str, owes: tuple[str, str], summary: str) -> bool | None:
    """File *summary* on the item *worker* owes; ``None`` once it owes it no more, else
    whether it landed. Judged again under the board lock a worker's report takes, so a
    worker that came back meanwhile keeps its own report."""
    from kiro_crew.dashboard.memory_guard_report import record_gateway_report

    loop = asyncio.get_running_loop()
    moved = []

    async def live_now() -> set[str]:
        return _live_keys(state)

    def apply(conductor_key: str, item_id: str, *, summary: str) -> Any:
        # In a thread, under the lock: the slots are read now, on the loop that owns them.
        live = asyncio.run_coroutine_threadsafe(live_now(), loop).result(LIVE_READ_SECS)
        if _orphan(worker, live) != owes:
            moved.append(item_id)
            return None
        return work_ledger.apply_setup_failure_report(
            conductor_key, item_id, summary=summary, worker_key=worker, asks=wr.asks
        )

    try:
        filed = await record_gateway_report(
            state,
            wr._worker_key(worker),
            *owes,
            summary,
            apply=apply,
            operation="worker_recovery_report",
        )
    except Exception:  # noqa: BLE001 - one item's fault must not end the sweep
        logger.warning("worker recovery: the orphan report on %s failed", owes[1], exc_info=True)
        return False
    return None if moved else bool(filed)


async def _tell_orphan_later(state: Any, worker: str, owes: tuple[str, str], summary: str) -> None:
    """The report that did not land, tried again as a miss is (:func:`worker_recovery.backoff_secs`)."""
    for misses in range(1, wr.max_tries()):
        await asyncio.sleep(wr.backoff_secs(misses))
        if await _tell_orphan(state, worker, owes, summary) is not False:
            return
    logger.warning("worker recovery: item %s has no worker and could not be told", owes[1])


async def report_orphans(state: Any) -> int:
    """After a start, carry on or tell every open item whose worker session did not come back.

    Checked twice, ``ORPHAN_GRACE_SECS`` apart: a slot may still be under creation. With
    ``work_ledger.auto_resume`` on, a batch item goes on first (``work_dispatch_batch.carry_on``).
    Every other one gets a ``blocked`` report (it wakes the conductor), naming why a batch
    item was not started again; one that does not land is tried again beside the sweep.
    Returns how many were told.
    """
    from kiro_crew.dashboard import work_dispatch_batch
    from kiro_crew.work_ledger import MAX_SUMMARY_CHARS

    first = await asyncio.to_thread(orphaned_items, _live_keys(state))
    if not first:
        return 0
    await asyncio.sleep(ORPHAN_GRACE_SECS)
    again = set(await asyncio.to_thread(orphaned_items, _live_keys(state)))
    unseeded = _unseeded_keys(state)
    told = carried = 0
    for worker, conductor_key, item_id in first:
        if (worker, conductor_key, item_id) not in again:
            continue
        summary = UNSEEDED_SUMMARY if wr._worker_key(worker) in unseeded else ORPHAN_SUMMARY
        try:
            why = work_dispatch_batch.NOT_BATCH
            if wr.auto_resume_on():
                why = await work_dispatch_batch.carry_on(state, worker, conductor_key, item_id)
            if not why:
                carried += 1
                continue
            if why != work_dispatch_batch.NOT_BATCH:
                summary = f"{summary} Not started again: {why}."[:MAX_SUMMARY_CHARS]
        except Exception:  # noqa: BLE001 - one item's fault must not end the sweep
            logger.warning("worker recovery: item %s was not swept", item_id, exc_info=True)
            continue
        owes = (conductor_key, item_id)
        got = await _tell_orphan(state, worker, owes, summary)
        if got is False:  # its own task: the sweep and the start pass go on
            later = _tell_orphan_later(state, worker, owes, summary)
            wr._track(state, asyncio.get_running_loop().create_task(later))
        told += bool(got)
    logger.info(
        "worker recovery: %d item(s) whose worker session did not come back, %d carried on",
        told,
        carried,
    )
    return told
