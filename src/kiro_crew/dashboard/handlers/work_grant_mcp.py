"""``work_grant_mcp``: a conductor adds MCP servers to a worker that asked for them.

``POST /api/work-ledger/grant-mcp`` names an ITEM, never a session: the worker is
the one the item is bound to on the caller's own ledger. The fence runs in this
order, and every refusal writes nothing:

1. the caller holds a ledger (``no_ledger``), and the item is on it
   (``item_not_found``), open (``item_not_open``) and bound to a live local session
   (``item_not_bound``);
2. each name is one the worker could have had at dispatch from THIS conductor: the
   names its agent's own spec gives (``worker_mcp_selection.offer``, read as
   ``worker_capabilities`` reads it), narrowed by the granting conductor's own
   selection as dispatch narrows them, so a grant gives back only what the person
   configured and the conductor holds, never a server switched off
   (``unknown_mcp_server``);
3. the worker runs on a backend that carries a per-session selection
   (``mcp_selection_unsupported``).

Then the worker's execution record gains the names (``mcp_granted``): that write is
the grant, the one place that says which servers were added. After it the worker is
told, and one best-effort ``decide`` answers its question on the item; a lost answer
leaves the grant and the question open for the conductor to answer. Nothing
else changes: no ``allowedTools`` entry, no ``autoApprove``, so every call of a
granted server meets Crew's gate as it would on a worker dispatched with it.

The server reaches the running session at a turn boundary, never cutting a tool
call, by the two mechanisms main already has: on KAS the wire re-injection
(``mark_mcp_config_changed``, applied at the next turn by
``apply_pending_mcp_reinjection``), elsewhere the idle reload a Bot's worker uses
(``crewmate_worker_reload.reload_if_idle``). The re-injection ends the session's
background commands, so on KAS a grant waits for them (``agent_sdk.grant_reinject_fabric``)
and the worker is told that it does. Either way the worker is told by a
fixed automation notice built from the names, and an idle worker is woken by it,
so the grant holds whether or not its conductor messages it. The conductor's
``reason`` is kept in the audit row and the reply, never in the worker's text.

Closing the item drops every grant (:func:`drop_grants`), and so does binding a new
item to the session, which covers a retire, a destroy, a revived slot and a failed
clear: a grant never outlives the item it was for. A child the worker opens, and a
fork of it, take its selection without the grants.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Coroutine
from dataclasses import replace
from typing import Any

from aiohttp import web

# The work-ledger routes' facade, never one of its owners or the store: the caller
# gate, the refusals and the item read and decide all come through it.
from kiro_crew.dashboard.handlers import fabric_work_ledger_grant as grant_routes
from kiro_crew.dashboard.handlers import fabric_work_ledger_read
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.work_board_summary import steer_pending

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")

OPERATION = "work_grant_mcp"
ROUTE = "/api/work-ledger/grant-mcp"
MAX_SERVERS = 16
MAX_REASON = 200
#: How long a grant's reply waits to learn which granted servers need a sign-in.
SIGN_IN_CHECK_SECS = 10.0

#: When the server reaches the worker.
NOW = "now"
AT_TURN_END = "at_turn_end"
AT_NEXT_START = "at_next_start"
NOT_DELIVERED = "not_delivered"
#: Why the answering ``decide`` was skipped: the item changed after the grant's read.
ITEM_CHANGED = "item_changed"
CHANGED = "the item closed or was rebound since it was read; read it and retry."
ASKED_TEXT = (
    "Nothing was granted: item {item_id!r} has an open ask; record its decision, then grant."
)
#: One lock per (conductor, item); weak values, so an idle key keeps nothing.
_ITEM_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()

#: The attribute on the gateway state holding ``{slot key: [notices not told yet]}``.
_OWED_NOTICES = "_work_grant_owed_notices"

#: The row a reload host's session shows when a reload adds a grant, and when one
#: drops the grants (:func:`deliver`'s *reload_row*).
GRANTED_ROW = "Session reloaded to add MCP servers its conductor granted. The conversation is kept."
WITHDRAWN_ROW = (
    "Session reloaded to remove MCP servers its conductor had granted. The conversation is kept."
)


#: The attribute holding ``{slot key: names}`` of a grant whose delivery failed.
_UNDELIVERED = "_work_grant_undelivered"


def _undelivered(state: Any) -> dict[str, list[str]]:
    """The failed deliveries of the slots still open on *state*."""
    kept = getattr(state, _UNDELIVERED, None)
    if not isinstance(kept, dict):
        kept = {}
        setattr(state, _UNDELIVERED, kept)
    slots = getattr(state, "_slots", None)
    for gone in [k for k in kept if isinstance(slots, dict) and k not in slots]:
        del kept[gone]
    return kept


#: How :func:`granted_text` starts, which is how :func:`_take_back` knows its notice.
_GRANTED_LEAD = "Granted MCP servers: "


def granted_text(names: list[str]) -> str:
    """The fixed line the worker reads, in its notice and in its item's decision."""
    return (
        f"{_GRANTED_LEAD}{', '.join(names)}, on your question. Your item is "
        f"unchanged; continue it with them."
    )


def _decision(names: list[str], prior: str) -> str:
    text = granted_text(names)
    if prior:
        text += f"\n\nEarlier decision: {prior}"
    return text


def _parse(body: dict[str, Any]) -> tuple[str, list[str], str] | web.Response:
    item_id = body.get("item_id")
    servers = body.get("servers")
    reason = body.get("reason", "")
    if not isinstance(item_id, str) or not item_id:
        return routes._refuse_400("invalid_value", "item_id is the item's id", "item_id")
    if (
        not isinstance(servers, list)
        or not 1 <= len(servers) <= MAX_SERVERS
        or not all(isinstance(s, str) and s.strip() and len(s) <= 128 for s in servers)
    ):
        return routes._refuse_400(
            "invalid_value", f"servers is a list of 1 to {MAX_SERVERS} server names", "servers"
        )
    if not isinstance(reason, str) or len(reason) > MAX_REASON:
        return routes._refuse_400(
            "invalid_value", f"reason is text of at most {MAX_REASON} characters", "reason"
        )
    return item_id, list(dict.fromkeys(servers)), reason


def _slot_backend(slot: Any, execution: Any) -> tuple[str, str | None]:
    """``(runtime backend, Bot)`` the worker on *slot* runs on. Blocking (config)."""
    from kiro_crew.agent_sdk.backends import backend_from_stored, resolve_selected_backend
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import crew_for_member_id
    from kiro_crew.mate_worker import crewmate_worker_backend, is_own_worker_execution

    cfg = KiroCrewConfig.load()
    crew = None
    if is_own_worker_execution(execution):
        crew = crew_for_member_id(cfg, str(execution.member_id or ""))
    stored = getattr(slot, "backend", "")
    if isinstance(stored, str) and stored:
        return resolve_selected_backend(backend_from_stored(stored)), crew
    if crew:
        return crewmate_worker_backend(cfg, crew), crew
    return str(cfg.agent.acp_backend or ""), crew


def _grant_record(
    session_key: str, slot: Any, names: list[str], granter: str, item: str
) -> tuple[Any, Any, list, list, str]:
    """``(before, after, added, held, backend)``: the record write. Blocking.

    The fence and the write are ``mcp_grant_record.grant``'s. Raises
    ``SelectionRefused`` for a name or a backend the fence refuses.
    """
    from kiro_crew import mcp_grant_record
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.fabric_worker_mcp_servers import _child_spec

    execution = read_session_execution(session_key)
    backend, crew = _slot_backend(slot, execution) if execution is not None else ("", None)
    project = str(getattr(slot, "project", "") or "") or None
    done = mcp_grant_record.grant(
        session_key,
        tuple(names),
        granter=granter,
        backend=backend,
        spec_of=lambda record: _child_spec(record, backend, project, crew),
        item=item,
    )
    return done.before, done.after, list(done.added), list(done.held), backend


def _tell(state: Any, slot: Any, notice: str) -> None:
    """Queue *notice* for the worker's next turn and wake it when idle."""
    from kiro_crew.dashboard.chat_utils import AUTOMATION_NOTICE_KIND
    from kiro_crew.dashboard.queue_edit_hold import drain_if_idle

    append = getattr(slot, "queue_append", None)
    if not callable(append):
        return
    append(f"[Automation notice] {notice}", kind=AUTOMATION_NOTICE_KIND)
    _spawn(state, drain_if_idle(state, slot))


def _take_back(state: Any, slot: Any) -> None:
    """Take back the grant notices *slot* was not told yet, owed or queued: their grant is
    gone."""
    from kiro_crew.dashboard.chat_utils import AUTOMATION_NOTICE_KIND

    _owed_notices(state).pop(getattr(slot, "key", ""), None)
    head = f"[Automation notice] {_GRANTED_LEAD}"
    for entry in list(getattr(slot, "_queue", None) or ()):
        told = str(entry.get("content") or "").startswith(head)
        if told and entry.get("kind") == AUTOMATION_NOTICE_KIND:
            slot.queue_remove_by_id(entry["id"])


def _spawn(state: Any, step: Coroutine[Any, Any, Any]) -> None:
    """Run *step* as the gateway's own background task."""
    try:
        task = asyncio.get_running_loop().create_task(step)
    except RuntimeError:  # no loop: nothing here to reload or wake
        step.close()
        return
    tasks = getattr(state, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


async def deliver(
    state: Any, slot: Any, session_key: str, backend: str, notice: str, *, reload_row: str
) -> str:
    """Bring the worker's running session onto its record at a turn boundary.

    *notice* (``""`` for none) is told once the session runs on the new set, or with
    the turn that applies it on KAS (:func:`_tell_when_free` while the worker is busy).
    *reload_row* is the row a reload host's session shows for the reload
    (:data:`GRANTED_ROW` or :data:`WITHDRAWN_ROW`). Returns when it lands: :data:`NOW`,
    :data:`AT_TURN_END`, :data:`AT_NEXT_START` or :data:`NOT_DELIVERED`.
    """
    from kiro_crew.agent_sdk import grant_reinject_fabric
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MCP_WIRE_REINJECT
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

    key = getattr(slot, "key", "")
    if backend in ACP_BACKENDS_MCP_WIRE_REINJECT:
        provider = state.sessions.get_provider(session_key)
        if provider is None:
            delivery = AT_NEXT_START
            _spawn(state, _mark_once_started(state.sessions, session_key))
        elif provider.has_active_turn() or grant_reinject_fabric.held(provider):
            # The running turn may leave a command behind it, so it is asked again then.
            grant_reinject_fabric.owe(provider)
            if notice:
                waiting = _owed_notices(state).setdefault(key, [])
                waiting.append(notice)
                if len(waiting) == 1:  # else the first one's follower tells this one too
                    _spawn(state, _tell_when_free(state, slot, session_key, waiting))
            return AT_TURN_END
        else:
            provider.mark_mcp_config_changed()
            delivery = NOW
        if notice:
            _tell(state, slot, notice)
        return delivery

    # Owed notices live here (the reload holder keeps one callback per slot), told once.
    pending = _owed_notices(state)
    owed = pending.pop(key, []) if not notice else pending.setdefault(key, [])
    added = bool(notice) and notice not in owed
    if added:
        owed.append(notice)

    def on_reloaded() -> None:
        for text in pending.pop(key, []):
            _tell(state, slot, text)

    outcome = await reload_mod.reload_if_idle(
        state, slot, notice=reload_row, on_reloaded=on_reloaded
    )
    # GONE drops only this call's notice, unless the slot itself is gone or replaced.
    if outcome == reload_mod.GONE and getattr(state, "_slots", {}).get(key) is not slot:
        pending.pop(key, None)
    elif outcome == reload_mod.GONE and added and notice in owed:
        owed.remove(notice)
    return {
        reload_mod.RELOADED: NOW,
        reload_mod.BUSY: AT_TURN_END,
        reload_mod.NOT_RUNNING: AT_NEXT_START,
    }.get(outcome, NOT_DELIVERED)


#: How often a busy worker is looked at until it can take its grant, and what it is told
#: while only a background command keeps the grant from it, and after that wait.
_FREE_LOOK_SECS = 0.5
WAITS_TEXT = (
    " They are not loaded yet: they load once your background command has ended and "
    "reported, and a message then tells you. Do not look for them before that; stop the "
    "command if you no longer need it."
)
LOADED_TEXT = " They are loaded now."


async def _tell_when_free(state: Any, slot: Any, session_key: str, owed: list[str]) -> None:
    """Tell the worker on *slot* the notices *owed* once its next turn loads the servers.

    Told sooner, a turn would look for servers it does not have. A worker left with only a
    background command is told once that they wait for it: the command may be a server the
    worker runs for as long as it works, and only the worker knows. Ends when the notices
    are taken back (:func:`_take_back`) or the slot is gone.
    """
    from kiro_crew.agent_sdk import grant_reinject_fabric

    key = getattr(slot, "key", "")
    told_to_wait: set[str] = set()
    try:
        while _owed_notices(state).get(key) is owed and state._slots.get(key) is slot:
            provider = state.sessions.get_provider(session_key)
            in_turn = provider is not None and (
                provider.has_active_turn() or grant_reinject_fabric.loading(provider)
            )
            # A turn since may have loaded them, and left a command of its own behind it.
            if provider is None or not (
                in_turn
                or (grant_reinject_fabric.behind(provider) and grant_reinject_fabric.held(provider))
            ):
                for text in owed:
                    _tell(state, slot, text + (LOADED_TEXT if text in told_to_wait else ""))
                return
            if not in_turn and grant_reinject_fabric.runs_command(provider):
                for text in [t for t in owed if t not in told_to_wait]:
                    told_to_wait.add(text)
                    _tell(state, slot, text + WAITS_TEXT)
            await asyncio.sleep(_FREE_LOOK_SECS)
    finally:  # the next grant starts a follower of its own
        if _owed_notices(state).get(key) is owed:
            del _owed_notices(state)[key]


def _owed_notices(state: Any) -> dict[str, list[str]]:
    """``{slot key: [notices]}`` not told yet, for the slots still open on *state*."""
    pending = getattr(state, _OWED_NOTICES, None)
    if not isinstance(pending, dict):
        pending = {}
        setattr(state, _OWED_NOTICES, pending)
    slots = getattr(state, "_slots", None)
    for gone in [k for k in pending if isinstance(slots, dict) and k not in slots]:
        del pending[gone]
    return pending


#: How long a start under way is followed to its session, and how often it is looked at.
START_FOLLOW_SECS = 600.0
_START_LOOK_SECS = 0.2


async def _mark_once_started(sessions: Any, session_key: str) -> None:
    """Mark the session a start under way registers: that start may have read the record
    before it changed. A start is over in the step that shows its session, so each look
    asks for the session after the start: none then means the start left none."""
    from kiro_crew.agent_sdk import grant_reinject_fabric

    loop = asyncio.get_running_loop()
    end = loop.time() + START_FOLLOW_SECS
    starting = True
    while starting:
        starting = sessions._has_allocation_reservation(session_key) is True and loop.time() < end
        provider = sessions.get_provider(session_key)
        if provider is not None:
            grant_reinject_fabric.owe(provider)
            return
        if starting:
            await asyncio.sleep(_START_LOOK_SECS)


def _live_worker(state: Any, worker_key: str) -> tuple[Any, str]:
    from kiro_crew.dashboard.chat_utils import slot_history_key

    slot = routes._worker_slot(state, worker_key)
    return (slot, slot_history_key(slot)) if slot is not None else (None, "")


async def api_work_grant_mcp(request: web.Request) -> web.Response:
    """POST /api/work-ledger/grant-mcp: add servers to the worker an open item is bound to."""
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.dashboard.card_send import card_turn_queue_refusal

    # The caller as ``_caller_key`` authenticated it: the history key its MCP process
    # presents, which is the spelling its execution record is stored under. *key* is
    # that same identity folded for the ledger only (``session_ledger.ledger_key``
    # strips the dashboard prefix), so it can name a record file that does not exist.
    granter = request.headers.get("X-Session-Key", "")
    key, refusal = await routes._caller_key(request, OPERATION)
    if refusal is None:
        # The notice starts a turn on an idle worker, so whom main refuses every such
        # route (``card_send.is_delegation_route``) is refused here too.
        refusal = card_turn_queue_refusal(request, granter, "grant-mcp")
    if refusal is not None:
        return refusal
    assert key is not None
    if routes._code_channel_caller(request):  # its replies are published fields only
        return routes._refuse_403("code_channel", "a code channel's conductor cannot grant")
    body, bad = await routes._json_object(request)
    if bad is not None:
        return bad
    assert body is not None
    parsed = _parse(body)
    if isinstance(parsed, web.Response):
        return parsed
    item_id, names, reason = parsed
    _record, refusal = await routes._own_ledger(key, OPERATION)
    if refusal is not None:
        return refusal
    # Grants on one item (so on its one worker) run one at a time, so the second of two
    # never loses the record's compare-and-set and each notice is told once.
    ref = grant_routes.item_ref(key, item_id)
    async with _ITEM_LOCKS.setdefault(ref, asyncio.Lock()):
        try:
            item = await asyncio.to_thread(grant_routes.read_own_item, key, item_id)
        except OSError:
            return routes._refuse_503(
                "ledger_unreadable", "The item could not be read right now; retry."
            )
        if item is None:
            return routes._refuse_404("item_not_found", f"No item {item_id!r} on your ledger.")
        if item.is_terminal:
            return routes._refuse_409("item_not_open", f"Item {item_id!r} is {item.state}.")
        state = request.app["state"]
        slot, session_key = (None, "")
        if item.worker_session_key and not getattr(item, "worker_instance_id", None):
            slot, session_key = _live_worker(state, item.worker_session_key)
        if slot is None:
            return routes._refuse_409(
                "item_not_bound", f"Item {item_id!r} is bound to no open session on this gateway."
            )
        session_owner = item.worker_session_key
        if item.ask:  # a decide would clear the person's ask: refused, nothing written
            routes._audit(key, OPERATION, "denied", resources=item_id, error="item_asked")
            return routes._refuse_409("item_asked", ASKED_TEXT.format(item_id=item_id))
        try:  # check and write in one step under the board lock a close or a bind holds
            async with routes._board_lock(key):
                if (dirty := await routes._refuse_if_dirty(key, key, OPERATION)) is not None:
                    return dirty  # as main refuses every write on a dirty board
                now = await asyncio.to_thread(grant_routes.read_own_item, key, item_id)
                if now is None or now.is_terminal or now.worker_session_key != session_owner:
                    routes._audit(key, OPERATION, "denied", resources=item_id, error=ITEM_CHANGED)
                    return routes._refuse_409(ITEM_CHANGED, f"Nothing was granted: {CHANGED}")
                if now.ask:  # asked since the read above: the person answers first
                    routes._audit(key, OPERATION, "denied", resources=item_id, error="item_asked")
                    return routes._refuse_409("item_asked", ASKED_TEXT.format(item_id=item_id))

                async def write() -> Any:  # the ``ok`` row lands with the names it audits
                    out = await asyncio.to_thread(
                        _grant_record, session_key, slot, names, granter, ref
                    )
                    granted = f"{item_id} {','.join(out[2])} {reason}".strip()
                    if out[2]:
                        routes._audit(key, OPERATION, "ok", resources=granted)
                    return out

                # Drained as main drains a board-lock write: a cancel waits for it to land.
                _before, _after, added, held, backend = await routes._drain_before_cancelling(
                    write()
                )
        except sel.SelectionUnreadable as exc:  # a record that may read again: retry
            routes._audit(key, OPERATION, "denied", resources=item_id, error=exc.code)
            return routes._refuse_503(exc.code, f"{exc}; nothing was granted")
        except sel.SelectionRefused as exc:
            routes._audit(key, OPERATION, "denied", resources=item_id, error=exc.code)
            return routes._refuse_409(exc.code, str(exc))
        except DerivedSpecStale:
            # As spawn, continue and create answer it: the worker's servers are unknown.
            routes._audit(key, OPERATION, "denied", resources=item_id, error=sel.STALE_CODE)
            return routes._refuse_409(sel.STALE_CODE, f"{sel.STALE_TEXT}; nothing was granted")
        except (OSError, ValueError) as exc:
            routes._audit(
                key, OPERATION, "denied", resources=item_id, error="worker_record_unavailable"
            )
            return routes._refuse_503("worker_record_unavailable", f"The worker's record: {exc}")
        # A grant whose reload failed is on the record and not in the running worker: asked
        # for again, it is delivered again.
        failed = _undelivered(state)
        names = list(dict.fromkeys([*failed.get(getattr(slot, "key", ""), []), *added]))
        if not names:
            return web.json_response(
                {"ok": True, "item_id": item_id, "servers_added": [], "already_granted": held}
            )
        note = ""
        try:
            delivery = await deliver(
                state, slot, session_key, backend, granted_text(names), reload_row=GRANTED_ROW
            )
        except Exception:  # noqa: BLE001 - the grant is committed; say so, never a 500
            logger.warning("grant on %s committed but not delivered", item_id, exc_info=True)
            delivery = NOT_DELIVERED
            note = (
                "the grant stands and reaches the worker at its next start; the notice was "
                "not delivered, so tell the worker yourself if it is waiting"
            )
        if delivery == NOT_DELIVERED:
            failed[slot.key] = names
        else:
            failed.pop(getattr(slot, "key", ""), None)
        answered = ""
        unsigned: list[str] = []
        if added:  # a delivery made again answers nothing: the grant's own call did
            answered = await _answer(state, key, item, added)
            unsigned = await _unsigned(state, session_key, backend, added)
        note = "; ".join(n for n in (note, answered, _sign_in_note(unsigned)) if n)
        return web.json_response(
            {
                "ok": True,
                "item_id": item_id,
                "servers_added": added,
                "already_granted": held,
                "delivery": delivery,
                **({} if added else {"delivered_again": names}),
                **({"needs_sign_in": unsigned} if unsigned else {}),
                **({"note": note} if note else {}),
                **({"reason": reason} if reason else {}),
            }
        )


async def _unsigned(state: Any, session_key: str, backend: str, names: list[str]) -> list[str]:
    """The servers of *names* the worker cannot use until a person signs in to them.

    Best-effort and bounded (:data:`SIGN_IN_CHECK_SECS`): a server that cannot be asked
    in time is not named. One a chat on the worker's engine already reports connected is
    signed in there, whatever the vault holds. Only on a backend whose sign-in Crew
    starts, so the reply's advice works.
    """
    from kiro_crew.agent_sdk import mcp_sign_in_fabric as engine
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_OPEN_EXTERNAL_URL

    if backend not in ACP_BACKENDS_OPEN_EXTERNAL_URL:
        return []
    provider = state.sessions.get_provider(session_key)
    asked = [name for name in names if not engine.ready_on_engine(provider, name)]
    checks = {name: asyncio.ensure_future(engine.wants_sign_in(name)) for name in asked}
    if not checks:
        return []
    _done, late = await asyncio.wait(checks.values(), timeout=SIGN_IN_CHECK_SECS)
    for check in late:
        check.cancel()
    return [
        name
        for name, check in checks.items()
        if check not in late and check.exception() is None and check.result()
    ]


def _sign_in_note(names: list[str]) -> str:
    if not names:
        return ""
    listed = ", ".join(names)
    return (
        f"not signed in yet: {listed}; the worker has no tools of "
        f"{'it' if len(names) == 1 else 'them'} until a person signs in, so ask your user to "
        f'open the worker\'s chat and send "Sign in to {names[0]}"'
    )


async def _answer(state: Any, key: str, item: Any, names: list[str]) -> str:
    """The one ``decide`` that answers the worker's question, written after the grant.

    Best-effort: ``""`` when written, else why not; the grant stands either way. Skipped
    when, under the board lock, the item is closed or bound to another worker, holds an
    ask or a person's steer the conductor has not decided on, or was decided or reported on
    since the grant read it: no answer replaces another.
    """

    async def same() -> web.Response | None:
        now = await asyncio.to_thread(grant_routes.read_own_item, key, item.item_id)
        marks = ("decision", "decided_at", "worker_session_key", *routes._WORKER_REPORT_FIELDS)
        marks += ("verdict", "received_at")  # apply_worker_report writes these too
        if now is None or now.is_terminal or now.ask:
            return routes._refuse_409(ITEM_CHANGED, "the item closed or holds an ask")
        if [getattr(now, m) for m in marks] != [getattr(item, m) for m in marks]:
            return routes._refuse_409(ITEM_CHANGED, "the item was decided, reported on or rebound")
        # A steer moves no field, and a decide would mark it as read.
        tails = await asyncio.to_thread(fabric_work_ledger_read.open_tails, key, [now])
        if steer_pending(tails[now.item_id]):
            return routes._refuse_409(ITEM_CHANGED, "a person's steer waits for your own decide")
        return None

    try:
        r = await grant_routes.record_decision(
            state,
            key,
            item.item_id,
            _decision(names, item.decision or ""),
            operation=OPERATION,
            before_write=same,
        )
    except Exception as exc:  # noqa: BLE001 - the grant is committed; say so, never a 500
        return f"the servers were granted, but the answer on the item was not recorded ({exc})"
    if r.status == 200:
        return ""
    return f"the servers were granted, but the answer on the item was not recorded ({r.text})"


async def drop_grants(state: Any, worker_key: str) -> None:
    """Drop the grants on *worker_key*'s record, back to its dispatch set.

    Called when its item closes and when a new item binds to it. Best-effort: the
    ledger write already committed, and a record that cannot be read or written keeps
    the names until a new item binds to this worker or a History resume or revive. They
    give nothing then (``worker_mcp_selection._grant_stands``).
    The caller holds the board lock, so only the record is awaited: the reload runs as
    its own task, because it takes the worker's slot lock, and a resume of that worker
    holds the slot lock while it waits for the board (``worker_recovery``'s trace).
    """
    try:
        slot, session_key = _live_worker(state, worker_key)
        if slot is not None:  # a failed delivery was of this item's grant
            _undelivered(state).pop(slot.key, None)
            _take_back(state, slot)
        if slot is None:
            # Archived before its item closed: its record keeps the grant for a revive
            # to restore, so it is cleared all the same; there is no slot to tell.
            from kiro_crew import session_ledger
            from kiro_crew.dashboard.chat_utils import slot_transcript_key

            session_key = slot_transcript_key(session_ledger.ledger_key(worker_key))
        for last in (False, True):  # another write on the record first: read it again, once
            try:
                cleared = await asyncio.to_thread(_clear, session_key, slot, last)
                break
            except Exception:  # noqa: BLE001 - raised to the arm below the second time
                if last:
                    raise
        if cleared is not None and slot is not None:
            _spawn(state, _withdraw(state, slot, session_key, cleared))
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("grants of %s were not dropped at close", worker_key, exc_info=True)


async def _withdraw(state: Any, slot: Any, session_key: str, backend: str) -> None:
    try:
        await deliver(state, slot, session_key, backend, "", reload_row=WITHDRAWN_ROW)
    except Exception:  # noqa: BLE001 - the record is cleared: the next start reads it
        logger.warning("dropped grants of %s not applied yet", session_key, exc_info=True)


def drop_closed_grant(slot_key: str, record_key: str) -> bool:
    """At a revive, drop the grant on *record_key* unless *slot_key* holds an open item.

    Only this route grants on a chat's record, for an item bound to it, so no binding,
    a closed or missing item, or an unreadable one (read as absent) drops it, and so does
    a check that raises. Off, nothing is read. Whether it was dropped. Blocking; never
    raises: a drop whose write fails twice is logged and the resume goes on.
    """
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.execution_context import read_session_execution

    if not runtime_fabric_on():
        return False
    try:
        execution = read_session_execution(record_key)
        if execution is None or not execution.mcp_granted:
            return False
        if grant_routes.holds_open_item(slot_key, execution.mcp_granted_for):
            return False
    except Exception as exc:  # noqa: BLE001 - a check that cannot finish drops the grant
        logger.warning("grant on %s: check failed (%s)", record_key, type(exc).__name__)
    for _attempt in range(2):  # another write on the record first: read it again, once
        try:
            _clear(record_key, None)
            logger.warning("grant on %s dropped at revive", record_key)
            return True
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("grant on %s not dropped (%s)", record_key, type(exc).__name__)
    return False


def _clear(session_key: str, slot: Any, audit: bool = True) -> str | None:
    """The worker's backend when grants were dropped, else ``None``; a failure is audited
    unless its caller tries again. Blocking."""
    from kiro_crew.execution_context import bind_session_execution, read_session_execution
    from kiro_crew.worker_mcp_selection import selection_of

    try:
        execution = read_session_execution(session_key)
        # ``selection_of`` is None off: an on run's grant is carried as found, never dropped.
        if execution is None or not execution.mcp_granted or selection_of(execution) is None:
            return None
        bind_session_execution(
            session_key,
            replace(execution, mcp_granted=()),
            replace_existing=True,
            expected=execution,
            vouch=False,
        )
    except Exception:  # unreadable, or another writer won: the next bind or revive drops it
        if audit:
            routes._audit(session_key, OPERATION, "error", f"grants_not_dropped {session_key}")
        raise
    return _slot_backend(slot, execution)[0] if slot is not None else None
