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
from collections.abc import Awaitable
from typing import Any

from kiro_crew import session_ledger, work_ledger
from kiro_crew.work_ledger import MAX_SUMMARY_CHARS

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


def _report_of(item: Any) -> tuple[Any, ...]:
    """What tells one report on an item from the next, also within one second."""
    return item.last_report_at, item.status, item.summary


def owed_by(session_key: str) -> tuple[str, str, tuple[Any, ...]] | None:
    """The conductor, the item and the report on it that *session_key* is bound to now.

    ``None`` when it is bound to no item, or when that cannot be read: a later read may
    find another item. BLOCKING.
    """
    try:
        binding = work_ledger.read_binding(session_ledger.ledger_key(session_key), strict=True)
        item = binding and work_ledger.read_work_item(*binding, strict=True)
    except OSError as exc:
        logger.warning("setup failure: the item of %s cannot be read (%s)", session_key, exc)
        return None
    return (*binding, _report_of(item)) if binding and item else None


async def record_setup_failure(
    state: Any, session_key: str, error_text: str, owes: Awaitable[Any] | None = None
) -> str:
    """File the ``blocked`` report on *session_key*'s bound item; the item id or ``""``.

    *owes* is :func:`owed_by` as read at the failure (read now when absent), and the report
    goes to that item only. ``""`` when there is none, the item is closed, done, holds a
    reasoned report or a question nobody has answered (``worker_recovery.asks``: the
    report would replace it), took another report or another worker meanwhile, or the
    record did not land. An ``OSError``, and a report undone because the crew log did not
    take it, is tried again after each of :data:`_RETRY_WAITS`: a report lost to it leaves
    the conductor waiting on a silent worker. Never raises.
    """
    # Imported on use: the recorder reaches the work-ledger handlers and the crew log's
    # storage, which a gateway that never fails a worker's start does not load.
    from kiro_crew.dashboard import worker_recovery
    from kiro_crew.dashboard.memory_guard_report import record_gateway_report

    worker_key = session_ledger.ledger_key(session_key)
    undone = False  # the last write committed; "" then means its entry did not land

    async def file_once(conductor_key: str, item_id: str, seen: tuple[Any, ...]) -> str:
        def settled(conductor_key: str, item: Any) -> bool:
            return _report_of(item) != seen or worker_recovery.asks(conductor_key, item)

        def apply(conductor_key: str, item_id: str, *, summary: str) -> Any:
            nonlocal undone
            undone = False
            done = work_ledger.apply_setup_failure_report(
                conductor_key, item_id, summary=summary, worker_key=worker_key, asks=settled
            )
            undone = done is not None
            return done

        filed = await record_gateway_report(
            state,
            worker_key,
            conductor_key,
            item_id,
            summary_for(error_text),
            apply=apply,
            operation=_OPERATION,
            unread_raises=True,
        )
        if undone and not filed:
            raise OSError("the crew log did not take the report")
        return filed

    try:
        owed = await (owes or asyncio.to_thread(owed_by, session_key))
        if owed is None:
            return ""
        for wait in _RETRY_WAITS:
            try:
                return await file_once(*owed)
            except OSError as exc:
                logger.warning(
                    "setup failure: report on %s's item failed (%s); again in %.0fs",
                    worker_key,
                    exc,
                    wait,
                )
            await asyncio.sleep(wait)
        return await file_once(*owed)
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

    # The item is read once, from here: the worker can be bound to another one later.
    turn.start_owes = asyncio.ensure_future(asyncio.to_thread(owed_by, session_key))
    await worker_recovery.read_bound(turn)
    if worker_recovery.retries_start(turn, error_text):
        return
    try:
        task = asyncio.get_running_loop().create_task(
            record_setup_failure(state, session_key, error_text, turn.start_owes)
        )
    except RuntimeError:
        return
    _IN_FLIGHT.add(task)
    task.add_done_callback(_IN_FLIGHT.discard)
