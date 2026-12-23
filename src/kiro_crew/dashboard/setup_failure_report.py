"""The gateway's report on a worker's item when the worker's session failed to start.

A session bound to a work item that fails at setup (``_claim_session`` raised, so no
agent ran) can report nothing itself, and its item would stay open with no reason
until the stale backstop (1000-worker run: 408 such items). The gateway files one
``blocked`` report carrying the error text (``work_ledger.apply_setup_failure_report``),
recorded exactly as the memory guard's report is
(:func:`kiro_crew.dashboard.memory_guard_report.record_gateway_report`), so the
conductor wakes through the existing report wake.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

from kiro_crew import session_ledger, work_ledger
from kiro_crew.work_ledger import MAX_SUMMARY_CHARS, _now_iso

logger = logging.getLogger(__name__)

_OPERATION = "setup_failure_report"
#: Waits before another try at a report the host had no room for (no descriptor, a full
#: disk): the shortage that failed the worker's start is often still on.
_RETRY_WAITS = (5.0, 15.0, 40.0, 90.0)
_PREFIX = "The worker's session failed to start: "


def summary_for(error_text: str) -> str:
    """The report's summary: the error text after a fixed lead, cut to the cap."""
    text = " ".join(str(error_text or "unknown error").split())
    full = _PREFIX + text
    return full if len(full) <= MAX_SUMMARY_CHARS else full[: MAX_SUMMARY_CHARS - 1] + "…"


async def record_setup_failure(state: Any, session_key: str, error_text: str) -> str:
    """File the ``blocked`` report on *session_key*'s bound item; the item id or ``""``.

    ``""`` when the session is bound to no item, the item is closed, done, holds a
    reasoned report or a question nobody has answered (``worker_recovery.asks``: the
    report would replace it), the item went to another worker meanwhile, or the record did
    not land. An ``OSError``, and a report undone because the crew log did not take it, is
    tried again after each of :data:`_RETRY_WAITS`, on the item first read: a report lost
    to it leaves the conductor waiting on a silent worker. A binding that reads only after
    such a wait is that item's only when it is older than the failure, and a report newer
    than the failure is never replaced. Never raises.
    """
    # Imported on use: the recorder reaches the work-ledger handlers and the crew log's
    # storage, which a gateway that never fails a worker's start does not load.
    from kiro_crew.dashboard import worker_recovery
    from kiro_crew.dashboard.memory_guard_report import record_gateway_report

    worker_key = session_ledger.ledger_key(session_key)

    owed: list[tuple[str, str]] = []  # the item the failed start was for, read once
    failed_ns, failed_at = time.time_ns(), work_ledger.parse_stamp(_now_iso())
    waited = False  # the first read of the binding failed
    undone = False  # the last write committed; "" then means its entry did not land

    def newer(stamp: str | None) -> bool:
        at = work_ledger.parse_stamp(stamp or "")
        return at is not None and failed_at is not None and at > failed_at

    def bound_before() -> bool:
        return os.stat(work_ledger.binding_path(worker_key)).st_mtime_ns < failed_ns

    def settled(conductor_key: str, item: Any) -> bool:
        return newer(item.last_report_at) or worker_recovery.asks(conductor_key, item)

    def apply(conductor_key: str, item_id: str, *, summary: str) -> Any:
        nonlocal undone
        undone = False
        done = work_ledger.apply_setup_failure_report(
            conductor_key,
            item_id,
            summary=summary,
            worker_key=worker_key,
            asks=settled,
        )
        undone = done is not None
        return done

    async def file_once() -> str:
        nonlocal waited
        if not owed:
            late, waited = waited, True
            binding = await asyncio.to_thread(work_ledger.read_binding, worker_key, strict=True)
            if binding is None:
                return ""
            if late and not await asyncio.to_thread(bound_before):
                logger.warning("setup failure: %s's item then is not known now", worker_key)
                return ""
            owed.append(binding)
        conductor_key, item_id = owed[0]
        # Strict: a file that does not read now is tried again, not taken for a gone item.
        await asyncio.to_thread(work_ledger.read_work_item, conductor_key, item_id, strict=True)
        filed = await record_gateway_report(
            state,
            worker_key,
            conductor_key,
            item_id,
            summary_for(error_text),
            apply=apply,
            operation=_OPERATION,
        )
        if undone and not filed:
            raise OSError("the crew log did not take the report")
        return filed

    try:
        for wait in _RETRY_WAITS:
            try:
                return await file_once()
            except OSError as exc:
                logger.warning(
                    "setup failure: report on %s's item failed (%s); again in %.0fs",
                    worker_key,
                    exc,
                    wait,
                )
            await asyncio.sleep(wait)
        return await file_once()
    except Exception:
        logger.exception("setup failure: report on %s's item failed", worker_key)
        return ""


#: Reports in flight, held so a spawned one is not collected before it lands.
_IN_FLIGHT: set[asyncio.Task[Any]] = set()


async def note_turn_failure(turn: Any, error_text: str) -> None:
    """Report a failed turn on its worker's item when its session never started.

    A turn whose session claim raised has no ``client``; any other failed turn had a
    running agent, which reports for itself. The report is spawned; the one wait is the
    binding's stat, off the loop (``worker_recovery.read_bound``). Never raises. Called after the arm decided ``turn.died_notice``,
    which tells a start a retry can cure from a deterministic refusal. Nothing with
    the runtime fabric off: main files no report, and the stale backstop tells.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return
    try:
        if getattr(turn, "client", None) is not None:
            return
        state, session_key = turn.state, turn.session_key
    except Exception:  # noqa: BLE001 - an unset turn local reads as "no session"
        return
    if not session_key:
        return
    # A bound worker's start that failed on something a retry can cure (the turn
    # rang the dead-turn bell) is retried by the worker recovery, which files this
    # same report once its tries are spent.
    from kiro_crew.dashboard import worker_recovery

    await worker_recovery.read_bound(turn)
    if worker_recovery.retries_start(turn, error_text):
        return
    try:
        task = asyncio.get_running_loop().create_task(
            record_setup_failure(state, session_key, error_text)
        )
    except RuntimeError:
        return
    _IN_FLIGHT.add(task)
    task.add_done_callback(_IN_FLIGHT.discard)
