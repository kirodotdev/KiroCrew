"""The person closing a conductor closes the open sessions it still manages.

``api_chat_slot_delete`` reads :func:`_conductor_line` while the conductor is still
live, then, after its close commits, :func:`_close_managed` closes the sessions that
are both still managed by a closed manager and still in the conductor's tree.
:func:`_close_preview` answers, before any close, which sessions that would be, so
the dashboard can ask with the right count. Both pick each layer with
:func:`_managed_layer`, so the preview and the close cannot disagree on the rule.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Callable, Iterable

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        close_slot,
        deny_app_slot_access,
        logger,
        slot_not_found,
    )


def _conductor_line(
    state: DashboardState, key: str
) -> "tuple[frozenset[str], frozenset[str]] | None":
    """``(members, live)`` when live slot *key* is a conductor, else ``None``.

    A conductor is a conductor mode root or an un-nested Bot thread, by the same stamps
    the slot list writes, so a plain chat that opened a session of its own is not one
    and keeps that session on close. *members* are the live keys whose stamped row
    names *key* as its ``crew_root`` or ``mate_root``: a session released from the
    tree or adopted into another one is not. *live* is every live key at this read.
    One stamp pass, no I/O; ``None`` on a fault.
    """
    try:
        from kiro_crew import crew_mode
        from kiro_crew.dashboard import ready_worker
        from kiro_crew.dashboard.session_control_parts.crew_filing import _frame_parents

        rows = crew_mode.live_stamp_rows(
            state._slots, _frame_parents(state), settled=crew_mode.lineage_is_settled()
        )
        row = rows.get(key)
        if row is None:
            return None
        if not row.get(crew_mode.ROOT_FIELD):
            # A Bot thread another root dispatched is that root's member, not a root.
            nested = row.get(crew_mode.MATE_ROOT_FIELD) or row.get(crew_mode.WORKER_FIELD)
            if not crew_mode._row_is_mate_root(row) or nested:
                return None
        # An untaken ready worker is no member: the conductor's own close takes it
        # (``close_slot``), and the close prompt does not count it.
        ready = ready_worker.unlisted(state)
        members = frozenset(
            k
            for k, r in rows.items()
            if k != key
            and k not in ready
            and key in (r.get(crew_mode.WORKER_FIELD), r.get(crew_mode.MATE_ROOT_FIELD))
        )
        return members, frozenset(rows)
    except Exception:
        logger.debug("Could not tell whether %s is a conductor", key, exc_info=True)
        return None


async def _whole_conductor_line(
    state: DashboardState, key: str
) -> "tuple[frozenset[str], frozenset[str]] | None":
    """:func:`_conductor_line`, once every worker a restart cut off is back.

    A conductor closed before that would leave the later ones open with nobody to steer
    them. Only a conductor waits; ``owed_tabs.ChatStillLoading`` when it takes too long,
    before anything is closed.
    """
    from kiro_crew.dashboard import owed_tabs

    line = _conductor_line(state, key)
    if line is None or owed_tabs.over(state):
        return line
    if not await owed_tabs.wait_for_all(state, owed_tabs.CHANGE_WAIT_SECONDS):
        raise owed_tabs.ChatStillLoading()
    return _conductor_line(state, key)


def _managed_layer(
    slots: "Iterable[Any]",
    line: "tuple[frozenset[str], frozenset[str]]",
    managers: "set[str]",
    tried: "set[str]",
    holder: "Callable[[Any], str]",
) -> "list[Any]":
    """The one rule the close and the preview share; *line* is :func:`_conductor_line`'s."""
    members, live = line
    return [
        s
        for s in slots
        if s.key not in tried and (s.key in members or s.key not in live) and holder(s) in managers
    ]


def _close_preview(state: DashboardState, key: str, chain_on: bool) -> "list[str]":
    """The open sessions closing live slot *key* now would close with it, in close order.

    The same steps the close runs, with nothing written: the conductor test and
    tree read (:func:`_conductor_line`), the conductor's own hand-back when the
    manager chain switch is on (``hand_back_changes``, the computation
    ``hand_back_on_close`` writes), then :func:`_managed_layer` pass by pass, each
    taken session becoming a manager as a closed one does. Assumes every close
    succeeds. The caller loads the manager records and reads *chain_on* off the
    loop first; this does no I/O. ``[]`` for a slot that is not a conductor.
    """
    from kiro_crew.dashboard import session_managers
    from kiro_crew.dashboard.session_control_parts.session_handoff import hand_back_changes

    line = _conductor_line(state, key)
    root = state._slots.get(key)
    if line is None or root is None:
        return []
    slots = [s for k, s in list(state._slots.items()) if k != key]
    changes = (hand_back_changes(slots, root, session_managers.load()) if chain_on else None) or {}

    def holder_after_hand_back(slot: Any) -> str:
        if slot.key in changes:
            moved = changes[slot.key]
            return moved[0] if moved else str(getattr(slot, "_created_by", "") or "")
        return session_managers.holder(slot)

    managers = {key}
    tried: set[str] = set()
    order: list[str] = []
    while layer := _managed_layer(slots, line, managers, tried, holder_after_hand_back):
        for child in layer:
            tried.add(child.key)
            order.append(child.key)
            managers.add(child.key)
    return order


async def _close_managed(
    state: DashboardState,
    root_key: str,
    line: "tuple[frozenset[str], frozenset[str]]",
    before_worker: "Callable[[Any], None] | None" = None,
) -> "tuple[list[str], list[str]]":
    """Close the open sessions a just-closed *root_key* still manages, down the line.

    Runs after *root_key*'s close committed, so its hand-back has already run: a
    session it handed up the manager line, or gave back to another creator, no
    longer names it and stays open. *line* is :func:`_conductor_line`'s read from
    before that close: a session closes only when it was in the conductor's tree
    then, or was not open yet (opened while the line is closing). One that left the
    tree (``session_release``, an adoption elsewhere) keeps its manager record but
    stays open. Each pass reads the live slots again, so a session opened while an
    earlier one was closing is found too. Only a manager that actually closed passes
    its line on. *before_worker* is called with each one while it is still live.
    Returns ``(closed, failed)`` keys.
    """
    from kiro_crew.dashboard import session_managers

    await asyncio.to_thread(session_managers.load)
    managers = {root_key}
    tried: set[str] = set()
    closed: list[str] = []
    failed: list[str] = []
    while True:
        layer = _managed_layer(
            list(state._slots.values()), line, managers, tried, session_managers.holder
        )
        if not layer:
            return closed, failed
        for child in layer:
            tried.add(child.key)
            async with session_managers.HANDOFF_LOCK:
                if state.get_slot(child.key) is not child:
                    continue
                if session_managers.holder(child) not in managers:
                    continue
                # A handoff can land after the layer read; keep it out across the
                # close awaits too. hand_back=False avoids taking this lock again.
                try:
                    if before_worker is not None:
                        before_worker(child)
                    await close_slot(state, child, child.key, hand_back=False)
                except Exception as exc:
                    logger.warning("Closing worker %s with its manager failed: %s", child.key, exc)
                    failed.append(child.key)
                else:
                    closed.append(child.key)
                    managers.add(child.key)


async def close_as_person(
    state: DashboardState,
    slot: Any,
    name: str,
    *,
    pre_pop_check: Callable[[], None] | None = None,
    before_worker: Callable[[Any], None] | None = None,
    by_agent: bool = False,
) -> "tuple[list[str], list[str]]":
    """Close live *slot* the way the person's tab ✕ does, and what it manages.

    Reads the conductor line while the slot is still live
    (:func:`_whole_conductor_line`), closes it with
    :func:`close_slot`, records the person's close for a cron tab set to start
    fresh and tells the conductor the slot worked for, then closes the sessions the slot
    still manages. Raises ``SlotCloseError`` when the slot itself stays open.
    *before_worker* is called with each worker just before it closes. *by_agent* is an
    agent's close of its own chat, which no conductor is told of as a person's. Returns the
    ``(closed, failed)`` worker keys. Shared by ``DELETE /api/chat/slots/{slot}``
    and the folder cleanup's root close, so the two cannot close differently.
    """
    from kiro_crew import worker_ended
    from kiro_crew.dashboard.cron_inject import note_cron_tab_closed_by_person
    from kiro_crew.dashboard.session_control import caller_slot_key
    from kiro_crew.undelivered_call_watch import tell_person_ended

    line = await _whole_conductor_line(state, name)
    await close_slot(state, slot, name, pre_pop_check=pre_pop_check)
    await note_cron_tab_closed_by_person(state, slot)
    if not by_agent and state._slots.get(name) is None:  # else a new session took the key
        ended = worker_ended.note(name, worker_ended.CLOSED)

        def conductors_chat(conductor: str) -> Any:
            # The key is a session's, which for a channel conductor is not its slot's.
            return state._slots.get(caller_slot_key(state, conductor))

        # This chat is gone: what could not be saved is said in the conductor's.
        await tell_person_ended(name, ended, chat=conductors_chat).wait()
    return await _close_managed(state, name, line, before_worker) if line else ([], [])


async def api_chat_slot_close_preview(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/close-preview: how many sessions a close would take.

    A read with no side effect, for the dashboard's close prompt:
    ``{"workers": N, "worker_keys": [...], "workers_busy": B}``, the
    number and keys of the open sessions ``DELETE`` on the same slot would close
    with it now (:func:`_close_preview`, the selection that close runs), so the
    prompt can tell whether any of them still has live work. The keys are the ones that ``DELETE``
    names to the same caller in ``closed_workers``. ``workers_busy`` says whether
    any of those sessions still owns work their close stops (:func:`_workers_busy`);
    it is left out when that cannot be read.
    Its gates: the dashboard's request authentication and the slot-ownership
    checkpoint before the handler, the App Kit ownership check here, and the uniform
    404 for a slot that is not live. It closes nothing, so it runs none of the
    ``DELETE``'s close-only checks: the script cron's creator admission, the
    ``?incarnation=`` match and the sandboxed caller's own-session re-check. An app
    caller is answered 0 and no keys, because its close never takes workers. An
    internal caller is answered the count only: none of those close-only checks
    held it, and the keys and ``workers_busy`` are for the person's prompt.
    """
    from kiro_crew.dashboard import session_managers
    from kiro_crew.dashboard.session_control_parts.caller_access import manager_chain_enabled

    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    request_app = request.get("app", "")
    denied = deny_app_slot_access(request_app, slot, name, "slot_close_preview")
    if denied is not None:
        return denied
    if request_app:
        return web.json_response({"workers": 0, "worker_keys": [], "workers_busy": False})
    await asyncio.to_thread(session_managers.load)
    chain_on = await asyncio.to_thread(manager_chain_enabled)
    await _whole_conductor_line(state, name)
    # A close during those reads leaves no slot, answered as 0. A slot that took
    # the key since is not the one checked above: the uniform 404, not its workers.
    current = state._slots.get(name)
    if current is not None and current is not slot:
        return slot_not_found()
    order = _close_preview(state, name, chain_on)
    if request.get("internal_auth") is True:
        return web.json_response({"workers": len(order)})
    body: dict[str, Any] = {"workers": len(order), "worker_keys": order}
    busy = _workers_busy(state, order)
    if busy is not None:
        body["workers_busy"] = busy
    return web.json_response(body)


def _workers_busy(state: DashboardState, keys: "list[str]") -> "bool | None":
    """Whether any live slot *keys* names still owns work its close stops, by the
    sessions' own activity snapshot (``session_activity``): work in progress or
    queued (``session_work_pending``), or an armed goal loop or monitor, which the
    close retires too; a queued prompt that will start (``holds_sendable_entry``);
    an approval the close would reject (``has_pending_approval``); or a Kiro
    Workflows run that is working or waits on a person (``kas_run_held``). ``True`` on the
    first such session; else ``None`` when a probe of that snapshot could not be read
    for one of them, or one holds a background task that snapshot does not count
    (:func:`_live_task_keys`)."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.session_activity import session_activity, session_work_pending
    from kiro_crew.dashboard.slot_queue_repository import holds_sendable_entry
    from kiro_crew.dashboard.slot_retention import has_pending_approval, kas_run_held
    from kiro_crew.session_ledger_layout import ledger_key

    untold = False
    tasks: "frozenset[str] | None" = None
    tasks_read = False
    for key in keys:
        slot = state._slots.get(key)
        if slot is None:
            continue
        activity = session_activity(state, slot)
        if (
            session_work_pending(activity)
            or "automation" in activity
            or holds_sendable_entry(slot._queue)
            or has_pending_approval(state, slot, count_deferred=True)
            or kas_run_held(state, slot)
        ):
            return True
        if "unknown" in activity:
            untold = True
            continue
        # Read once per preview: the record can hold many other sessions' tasks.
        if not tasks_read:
            tasks, tasks_read = _live_task_keys(), True
        if tasks is None or ledger_key(effective_session_key(slot)) in tasks:
            untold = True
    return None if untold else False


def _live_task_keys() -> "frozenset[str] | None":
    """The sessions, folded as ``ledger_key`` folds them, that the background-task
    record holds a task of that is not ended, on any harness, or that a job's wake
    turn runs in or may still reach (``live_session_keys``).
    ``session_activity`` counts only running KAS jobs; another harness's task may be
    one that harness reports only as launched, never as ended, and a job that just
    ended may still start a wake turn, so whether it still works cannot be told.
    ``None`` when the record cannot be read."""
    from kiro_crew.agent_sdk.background_tasks import STORE
    from kiro_crew.session_ledger_layout import ledger_key

    try:
        return frozenset(ledger_key(key) for key in STORE.live_session_keys() if key)
    except Exception:
        return None
