"""A conductor's ready worker: its next worker's session, opened one step early.

A conductor records its goal, then dispatches. When the goal is recorded the
gateway opens one fresh ``kirocrew-worker`` session for that conductor, so the
session's start overlaps the conductor's next model step. The conductor's next
``session_create`` (``work_dispatch``'s second step) takes that session when it
asks for exactly the same create, and closes it when it asks for anything else.

A ready worker has run nothing and holds no work item. Until it is taken it is
in no session list and no crew log names it as the conductor's worker, and it is
closed with its conductor.

One that nobody used leaves no record of itself either (:func:`forget`), so no list of
closed sessions names it and no agent can revive it.

shortcut: the records live in this process only. A ready worker still untaken
when the gateway is killed is not reopened by the next one, and its empty, untitled
transcript stays on disk. Remove it at the restart if it turns out to matter.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.mcp_refs import entry_grants
from kiro_crew.config import live
from kiro_crew.dashboard import yolo_lineage
from kiro_crew.platform.governance import may_skip_gate_now
from kiro_crew.session_line_delete import delete_own_metadata_line
from kiro_crew.shared_crew.turn_gate import admission_active

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

_SESSION_CREATE = "@kirocrew-dashboard/session_create"

#: The roles of the rows the gateway writes into a chat with nobody asking.
_UNASKED_ROLES = frozenset({"notice", "error"})

#: True in the task that opens a ready worker, and nowhere else.
_OPENING: contextvars.ContextVar[bool] = contextvars.ContextVar("ready_worker", default=False)


@dataclasses.dataclass
class Ready:
    """One conductor's ready worker, kept in ``state._ready_workers`` by conductor slot key.

    The Ask Kiro Crew panel's next chat stands there too (``desktop_next_chat``), under no
    conductor's key, so that every reader of :func:`unlisted` leaves it out.
    """

    #: The ``create_session`` arguments it is opened with, the title aside.
    want: dict[str, Any]
    #: The slot keys that were open when its create began.
    before: frozenset[str]
    #: The conductor's workspace and project then, which the session started in.
    place: tuple[str, str]
    #: The account and the MCP config it started under (``SessionManager.prestart_stamp``).
    stamp: Any = None
    #: The ready session's slot key and the create's reply, once the create returned.
    key: str = ""
    reply: dict[str, Any] | None = None
    #: The chat slot that create opened. A chat that took its key since is not it.
    slot: Any = None


def edge_waits_for_take() -> bool:
    """Whether the running create opens a ready worker.

    Its creating edge goes into the conductor's crew log when a create takes it
    (:func:`take`), not at birth: one that is never taken was never the conductor's
    worker, and the crew log's tree, which the Board lists closed workers from,
    never names it.
    """
    return _OPENING.get()


def unlisted(state: Any) -> frozenset[str]:
    """The slot keys of ready workers, and of the panel's next chat, not taken yet: open,
    but in no session list.

    One whose create is still running has no key yet: it is whatever its conductor
    has opened since that create began. The records are copied before they are
    read, because the open-tab snapshot asks from its own thread.
    """
    held = getattr(state, "_ready_workers", None)
    if not held:
        return frozenset()
    keys: set[str] = set()
    for conductor, ready in list(held.items()):
        if ready.key:
            keys.add(ready.key)
            continue
        for key, slot in list(state._slots.items()):
            if key not in ready.before and getattr(slot, "_created_by", "") == conductor:
                keys.add(key)
    return frozenset(keys)


def _place(conductor: Any) -> tuple[str, str]:
    """The workspace and project a session *conductor* opens now starts in."""
    return (
        str(getattr(conductor, "workspace", "") or ""),
        str(getattr(conductor, "project", "") or ""),
    )


def _creates_unprompted(caller_sk: str, conductor: Any) -> bool:
    """Whether *conductor*'s own ``session_create`` would run right now with no prompt.

    No one call answers that for a caller, so both halves are asked. Its spec surely
    grants the verb: the agent runtime then asks nobody. And the current ceiling,
    ``hooks.confirm_tools`` and ``hooks.auto_deny_tools`` let that grant skip the
    gate: a spec written by hand, or before a rule was added, lists a grant no
    writer filtered. Blocking, and both halves fail closed.
    """
    # circular import: this handler module imports ready_worker.
    from kiro_crew.dashboard.handlers import session_control as handlers_sc

    granted = handlers_sc._caller_auto_approvals(
        caller_sk,
        conductor.agent or "",
        conductor.project or "",
        getattr(conductor, "agent_kind", "") or "",
    )
    return (
        granted is not None
        and any(entry_grants(entry, _SESSION_CREATE) for entry in granted)
        and may_skip_gate_now(_SESSION_CREATE)
    )


def prestarts_on() -> bool:
    """Whether a new session is started ahead of its first message at all.

    The two switches ``schedule_eager_spawn`` reads. With either off a ready worker
    would start nothing early, so none is opened.
    """
    cfg = live.snapshot()
    return cfg is not None and bool(cfg.session.eager_spawn) and not admission_active()


async def open_after_goal(request: "web.Request", state: "DashboardState") -> None:
    """A goal write was recorded: open the caller's ready worker in the background.

    Only for an owner or Global caller whose identity this request verified: a
    crew member's creates are judged by the session-control surface's own gate,
    which this route does not run. And only for a caller whose spec auto-approves
    ``session_create``. Never raises.
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import _shared
    from kiro_crew.edition_locks import runtime_fabric_on

    try:
        held = getattr(state, "_ready_workers", None)
        if held is None or not prestarts_on():
            return
        if runtime_fabric_on():
            # There a worker's session starts with its item's server selection, which a
            # session opened before the item exists cannot carry.
            return
        scope = await _shared.member_request_scope(request)
        if not scope.verified or scope.store:
            return
        caller_sk = _shared._read_session_key(request)
        caller_key = sc.caller_slot_key(state, caller_sk)
        conductor = state.get_slot(caller_key) if caller_key else None
        # A Bot's thread gets none either, whichever store its Bot is on.
        if conductor is None or caller_key in held or conductor.mode == "member":
            return
        # The folder ``session_create`` sends when the call names none: the caller's
        # own, unless it is a Crew Mode chat or has no ``dashboard:`` key
        # (``mcp_dashboard_caller_scope._inherited_caller_folder``).
        folder = ""
        if caller_sk.startswith("dashboard:") and not sc._in_turned_on_crew_tree(state, caller_key):
            folder = str(getattr(conductor, "folder_id", "") or "")
        ready = held[caller_key] = Ready(
            {
                "agent": "kirocrew-worker",
                "agent_kind": "template",
                "folder_id": folder,
                "folder_inherited": bool(folder),
                "model": "",
                "reasoning_effort": None,
                "autocompact_pct": None,
                "caller_fenced": None,
                "backend": None,
                "trigger_skills": None,
                "context_withheld": frozenset(),
            },
            frozenset(state._slots),
            _place(conductor),
            state.sessions.prestart_stamp(),
        )
        task = asyncio.create_task(_open(state, caller_sk, caller_key, conductor, ready))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
    except Exception:  # noqa: BLE001 - the goal is recorded; a ready worker is extra
        logger.debug("ready worker: not opened", exc_info=True)


async def _open(
    state: "DashboardState", caller_sk: str, caller_key: str, conductor: Any, ready: Ready
) -> None:
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_runner import schedule_eager_spawn

    held = state._ready_workers
    opening = _OPENING.set(True)
    try:
        # A session its caller would be asked about, or refused, is never opened
        # unasked. Any error while asking opens none.
        if not await asyncio.to_thread(_creates_unprompted, caller_sk, conductor):
            raise PermissionError("session_create is not auto-approved for this caller")
        await sc.prewarm_enabled_check()
        opened = yolo_lineage.capture()
        # Untitled, so one that is closed untaken is a never-used session: no history list shows it.
        reply = await sc.create_session(state, caller_session_key=caller_sk, **ready.want)
    except Exception:  # noqa: BLE001 - a refused create leaves the conductor as it was
        logger.debug("ready worker: create refused for %s", caller_key, exc_info=True)
        if held.get(caller_key) is ready:
            del held[caller_key]
        return
    finally:
        _OPENING.reset(opening)
    ready.key = str(reply.get("target") or "")
    slot = opened.opened  # what the create allocated, whoever holds the key since
    if (
        slot is not None
        and state._slots.get(ready.key) is slot
        and held.get(caller_key) is ready
        and state.get_slot(caller_key) is conductor
    ):
        # The create armed the usual delayed start. The dispatch that takes this
        # session follows within seconds, so start it now; the newer signal wins.
        ready.reply, ready.slot = reply, slot
        schedule_eager_spawn(state, slot, debounce=0.0)
        return
    # The conductor closed while the create ran: nobody is left to take it.
    if held.get(caller_key) is ready:
        del held[caller_key]
    await close_unused(state, ready.key, slot)


async def take(
    state: "DashboardState", caller_session_key: str, title: str, want: dict[str, Any]
) -> dict[str, Any] | None:
    """The caller's ready worker as the reply to a create asking for *want*, or ``None``.

    Called by the create route in place of ``create_session``. The record is
    removed when claimed, so one create takes a ready worker and no second one can. It
    is handed over only while it is still fresh (open, no turn, no message, no
    work item), *want* equals what it was opened with, and the project, the account
    and the MCP config are those it started with; it then gets *title*.
    A fresh one that does not match is closed, and ``None`` sends the route on to
    an ordinary create. One still being opened is left for a later create.
    """
    # circular import: session_create, which the facade loads, imports this module.
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import work_ledger

    held = getattr(state, "_ready_workers", None)
    if not held:
        return None
    caller_key = sc.caller_slot_key(state, caller_session_key)
    # No open chat calls: that is where the panel's next chat stands, and nobody's worker.
    ready = held.get(caller_key) if caller_key else None
    if ready is None or ready.reply is None:
        return None
    slot = ready.slot
    if not is_fresh(state, ready.key, slot):
        del held[caller_key]
        state.push_slots_update()
        return None
    has_item = await asyncio.to_thread(work_ledger.worker_holds_open_item, ready.key)
    if held.get(caller_key) is not ready:
        return None
    if has_item:
        del held[caller_key]
        state.push_slots_update()
        return None
    if want == ready.want:
        try:
            # Every gate a create passes, as of now (a paused crew, a switch turned
            # off since the goal): a dry run, so nothing is opened.
            await sc.prewarm_enabled_check()
            try:
                await sc.create_session(
                    state, caller_session_key=caller_session_key, title=title, dry_run=True, **want
                )
            except sc.SessionControlError as refused:
                # This session's own create paid the rate. The rate guard runs
                # before the creator cap, so check room for the take separately.
                if (
                    refused.code != "create_rate_limited"
                    or sc.creator_slot_cap_refusal(state, caller_key) is not None
                ):
                    raise
        except sc.SessionControlError:
            pass  # Whatever refused is the ordinary create's to judge and to report.
        else:
            if held.get(caller_key) is not ready:
                return None
            if not is_fresh(state, ready.key, slot):
                # Another chat took its key, or a send started a turn in it meanwhile:
                # the ordinary create's to answer, and the chat stays as it is.
                del held[caller_key]
                state.push_slots_update()
                return None
            # The conductor still where the session started: a project it switched to
            # since the goal is where its worker must work. And the account and the MCP
            # config are those it started with. Compared here, after the gates above have
            # waited, so a change during them is seen too.
            placed = _place(state._slots.get(caller_key)) == ready.place
            if placed and state.sessions.prestart_stamp() == ready.stamp:
                # Charge the take before another create can spend the same capacity.
                del held[caller_key]
                try:
                    renamed = await sc.rename_target(
                        state,
                        caller_session_key=caller_session_key,
                        target=ready.key,
                        title=title,
                        expect=slot,
                    )
                except sc.SessionControlError:
                    await close_unused(state, ready.key, slot)
                    state.push_slots_update()
                    return None
                # Now it is the conductor's worker: the edge and the audit row a create
                # writes at birth.
                from kiro_crew.edition_locks import runtime_fabric_on

                if runtime_fabric_on():
                    from kiro_crew import (  # noqa: PLC0415 -- on only
                        fabric_session_create as session_create_fabric,
                    )

                    recorded = (
                        await session_create_fabric.record_spawn(caller_key, slot)
                        if is_fresh(state, ready.key, slot)
                        else False
                    )
                else:
                    recorded = (
                        await sc._record_spawn(caller_key, slot)
                        if is_fresh(state, ready.key, slot)
                        else False
                    )
                if not is_fresh(state, ready.key, slot):
                    # Taken over or used while the title saved or the edge was written:
                    # never hand that over. Checked last, with no await before the reply.
                    # One that only got a row of the gateway's own is in the lists by now.
                    await close_unused(state, ready.key, slot)
                    state.push_slots_update()
                    return None
                sc._audit(
                    caller_session_key=caller_key,
                    operation="create",
                    slot_key=slot.key,
                    outcome="allowed",
                    detail={"ready_worker": "taken", "lineage_recorded": str(recorded).lower()},
                )
                state.push_slots_update()
                yolo_lineage.opened(slot)
                return {**ready.reply, "title": renamed["title"]}
    if held.get(caller_key) is not ready:
        return None
    del held[caller_key]
    await close_unused(state, ready.key, slot)
    return None


async def close_for(state: "DashboardState", conductor_key: str) -> None:
    """Conductor *conductor_key* closed: close its ready worker, if it has one."""
    held = getattr(state, "_ready_workers", None) or {}
    ready = held.pop(conductor_key, None)
    if ready is not None and ready.reply is not None:
        await close_unused(state, ready.key, ready.slot)


def is_fresh(state: Any, key: str, slot: Any) -> bool:
    """Whether *slot*, a ready worker's, still holds *key*, is not closing and has run nothing."""
    return is_unused(state, key, slot) and not slot.messages


def is_unused(state: Any, key: str, slot: Any) -> bool:
    """:func:`is_fresh`, or it holds only rows the gateway wrote unasked: nobody used it."""
    if slot is None or state._slots.get(key) is not slot or slot.is_closing:
        return False
    return not slot.running and all(row.get("role") in _UNASKED_ROLES for row in slot.messages)


async def close_unused(state: "DashboardState", key: str, opened: Any) -> None:
    """Close *opened*, the slot a ready worker's create opened, while nobody has used it.

    A chat that took *key*, or a ready worker a send has used since, stays open.
    """
    # circular import: the close path imports this module.
    from kiro_crew.dashboard.chat_handlers import close_slot

    if not is_unused(state, key, opened):
        return
    slot = opened
    try:
        await close_slot(state, slot, key, hand_back=False)
        await asyncio.to_thread(forget, state, slot)
    except Exception:  # noqa: BLE001 - an unused session left open is the lesser harm
        logger.warning("ready worker: closing %s failed", key, exc_info=True)


def forget(state: Any, slot: Any) -> None:
    """Delete the transcript of *slot*, which nobody used, while it holds no row. Blocking."""
    # circular import: chat_utils loads the slot model, which imports this module.
    from kiro_crew.dashboard.chat_utils import slot_history_key

    log = getattr(state, "conversation_log", None)
    if log is not None:
        tab_id = slot._tab_id
        delete_own_metadata_line(
            log, slot_history_key(slot), lambda meta: bool(tab_id) and meta.get("tab_id") == tab_id
        )


def forget_unused(state: Any) -> None:
    """The gateway stops: :func:`forget` each untaken session nobody used. Blocking."""
    for ready in list((getattr(state, "_ready_workers", None) or {}).values()):
        if is_unused(state, ready.key, ready.slot):
            forget(state, ready.slot)
