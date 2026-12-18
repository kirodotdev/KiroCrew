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

Then the worker's execution record gains the names (``mcp_granted``), then the item
gets a ``decide`` naming them; a failed ledger write puts the record back. Nothing
else changes: no ``allowedTools`` entry, no ``autoApprove``, so every call of a
granted server meets Crew's gate as it would on a worker dispatched with it.

The server reaches the running session at a turn boundary, never cutting a tool
call, by the two mechanisms main already has: on KAS the wire re-injection
(``mark_mcp_config_changed``, applied at the next turn by
``apply_pending_mcp_reinjection``), elsewhere the idle reload a Bot's worker uses
(``crewmate_worker_reload.reload_if_idle``). Either way the worker is told by a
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
from dataclasses import replace
from typing import Any

from aiohttp import web

# The work-ledger routes' facade, never one of its owners or the store: the caller
# gate, the refusals and the item read and decide all come through it.
from kiro_crew.dashboard.handlers import fabric_work_ledger_grant as grant_routes
from kiro_crew.dashboard.handlers import work_ledger as routes

logger = logging.getLogger("kiro_crew.dashboard.handlers.work_ledger")

OPERATION = "work_grant_mcp"
ROUTE = "/api/work-ledger/grant-mcp"
MAX_SERVERS = 16
MAX_REASON = 200

#: When the server reaches the worker.
NOW = "now"
AT_TURN_END = "at_turn_end"
AT_NEXT_START = "at_next_start"
NOT_DELIVERED = "not_delivered"
#: The refusal when the item changed between the grant's read and its ``decide``.
ITEM_CHANGED = "item_changed"
ASKED_TEXT = (
    "Nothing was granted: item {item_id!r} has an open ask; record its decision, then grant."
)
#: A clear's tries. Under a close's or bind's board lock a grant writes this record at
#: most twice: the put-back of the one that just left the lock, the write of the next.
#: Not with a grant cancelled (gateway stop) after its write: no put-back runs, so its
#: names stay until the revive drop (item closed) or the next close or bind (item open).
_CLEAR_TRIES = 3
#: One lock per (conductor, item); weak values, so an idle key keeps nothing.
_ITEM_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()
#: One per worker session, taken after its item's: always in that order, so no cycle.
_WORKER_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()

#: The attribute on the gateway state holding ``{slot key: [notices owed at the reload]}``.
_OWED_NOTICES = "_work_grant_owed_notices"

#: The row a reload host's session shows when a reload adds a grant, and when one
#: drops the grants (:func:`deliver`'s *reload_row*).
GRANTED_ROW = "Session reloaded to add MCP servers its conductor granted. The conversation is kept."
WITHDRAWN_ROW = (
    "Session reloaded to remove MCP servers its conductor had granted. The conversation is kept."
)


def granted_text(names: list[str]) -> str:
    """The fixed line the worker reads, in its notice and in its item's decision."""
    return (
        f"Granted MCP servers: {', '.join(names)}, on your question. Your item is "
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
    session_key: str, slot: Any, names: list[str], granter: str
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
    )
    return done.before, done.after, list(done.added), list(done.held), backend


def _restore_record(session_key: str, before: Any, after: Any) -> None:
    """Take back only this grant's names, on the record as it is now. Blocking."""
    from kiro_crew import mcp_grant_record
    from kiro_crew.execution_context import read_session_execution

    now = read_session_execution(session_key)
    assert now is not None  # a record gone mid-grant: the caller answers outcome_unknown
    mine = set(after.mcp_granted) - set(before.mcp_granted)
    back = replace(now, mcp_granted=tuple(n for n in now.mcp_granted if n not in mine))
    mcp_grant_record.restore(session_key, mcp_grant_record.Grant(back, now, (), ()))


def _tell(state: Any, slot: Any, notice: str) -> None:
    """Queue *notice* for the worker's next turn and wake it when idle."""
    from kiro_crew.dashboard.chat_utils import AUTOMATION_NOTICE_KIND
    from kiro_crew.dashboard.queue_edit_hold import drain_if_idle

    append = getattr(slot, "queue_append", None)
    if not callable(append):
        return
    append(f"[Automation notice] {notice}", kind=AUTOMATION_NOTICE_KIND)
    try:
        task = asyncio.get_running_loop().create_task(drain_if_idle(state, slot))
    except RuntimeError:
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
    the turn that applies it on KAS. *reload_row* is the row a reload host's session
    shows for the reload (:data:`GRANTED_ROW` or :data:`WITHDRAWN_ROW`). Returns when
    it lands: :data:`NOW`,
    :data:`AT_TURN_END`, :data:`AT_NEXT_START` or :data:`NOT_DELIVERED`.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MCP_WIRE_REINJECT
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

    if backend in ACP_BACKENDS_MCP_WIRE_REINJECT:
        provider = state.sessions.get_provider(session_key)
        if provider is None:
            delivery = AT_NEXT_START
        else:
            provider.mark_mcp_config_changed()
            delivery = AT_TURN_END if provider.has_active_turn() else NOW
        if notice:
            _tell(state, slot, notice)
        return delivery

    # Owed notices live here (the reload holder keeps one callback per slot), told once.
    key = getattr(slot, "key", "")
    pending = getattr(state, _OWED_NOTICES, None)
    if not isinstance(pending, dict):
        pending = {}
        setattr(state, _OWED_NOTICES, pending)
    slots = getattr(state, "_slots", None)
    for gone in [k for k in pending if isinstance(slots, dict) and k not in slots]:
        del pending[gone]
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


def _live_worker(state: Any, worker_key: str) -> tuple[Any, str]:
    from kiro_crew.dashboard.chat_utils import slot_history_key

    slot = routes._worker_slot(state, worker_key)
    return (slot, slot_history_key(slot)) if slot is not None else (None, "")


def _premises(item: Any) -> tuple[Any, ...]:
    bound = (item.is_terminal, item.worker_session_key, getattr(item, "worker_instance_id", None))
    return (*bound, item.decision, item.decided_at, item.ask)


async def api_work_grant_mcp(request: web.Request) -> web.Response:
    """POST /api/work-ledger/grant-mcp: add servers to the worker an open item is bound to."""
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.agent import DerivedSpecStale

    key, refusal = await routes._caller_key(request, OPERATION)
    if refusal is not None:
        return refusal
    assert key is not None
    if routes._code_channel_caller(request):  # its replies are published fields only
        return routes._refuse_403("code_channel", "a code channel's conductor cannot grant")
    # The caller as ``_caller_key`` authenticated it: the history key its MCP process
    # presents, which is the spelling its execution record is stored under. *key* is
    # that same identity folded for the ledger only (``session_ledger.ledger_key``
    # strips the dashboard prefix), so it can name a record file that does not exist.
    granter = request.headers.get("X-Session-Key", "")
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
    # Grants on one item (so on its one worker) run one at a time, from the item read to
    # the notice or the rollback: no write or rollback of one lands inside another's.
    async with _ITEM_LOCKS.setdefault(f"{key}/{item_id}", asyncio.Lock()):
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
        if item.ask:  # before the record write; ``unchanged`` covers an ask filed after
            routes._audit(key, OPERATION, "denied", resources=item_id, error="item_asked")
            return routes._refuse_409("item_asked", ASKED_TEXT.format(item_id=item_id))
        ok, dec = web.Response(status=204), _decision(names, item.decision or "")
        r = await grant_routes.record_decision(
            state, key, item_id, dec, operation=OPERATION, before_write=lambda: asyncio.sleep(0, ok)
        )
        if r is not ok:  # a dry run of the decide: the write's own checks run, nothing is written
            return r
        # And on one worker, whose record a grant on its earlier item can still roll back.
        async with _WORKER_LOCKS.setdefault(session_key, asyncio.Lock()):
            try:
                before, after, added, held, backend = await asyncio.to_thread(
                    _grant_record, session_key, slot, names, granter
                )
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
                return routes._refuse_503(
                    "worker_record_unavailable", f"The worker's record: {exc}"
                )
            if not added:
                return web.json_response(
                    {"ok": True, "item_id": item_id, "servers_added": [], "already_granted": held}
                )
            failure: web.Response | None = None

            async def unchanged() -> web.Response | None:
                # Under the board lock: every premise read above still holds (open, the same
                # worker), and a decide or an ask written since the read is never replaced.
                now = await asyncio.to_thread(grant_routes.read_own_item, key, item_id)
                if now is not None and _premises(now) == _premises(item) and now.ask:
                    # A decide clears an ask (``work_ledger_writes``): the person's comes first.
                    return routes._refuse_409("item_asked", ASKED_TEXT.format(item_id=item_id))
                # And the commit point: a close's or bind's clear that ran since took them.
                from kiro_crew.execution_context import read_session_execution

                rec = await asyncio.to_thread(read_session_execution, session_key)
                kept = rec is not None and set(added) <= set(rec.mcp_granted)
                if now is not None and _premises(now) == _premises(item) and kept:
                    return None
                return routes._refuse_409(
                    ITEM_CHANGED,
                    f"Nothing was granted: item {item_id!r} changed while granting; read it and retry.",
                )

            try:
                recorded = await grant_routes.record_decision(
                    state,
                    key,
                    item_id,
                    _decision(added, item.decision or ""),
                    operation=OPERATION,
                    before_write=unchanged,
                )
                if recorded.status != 200:
                    failure = recorded
            except Exception as exc:  # noqa: BLE001 - every failure puts the record back
                code = getattr(exc, "code", "") or "ledger_write_failed"
                failure = routes._refuse_409(
                    code, f"Nothing was granted: the item could not be written ({exc})."
                )
            if failure is not None:
                try:
                    await asyncio.to_thread(_restore_record, session_key, before, after)
                except Exception:  # noqa: BLE001
                    logger.warning("grant on %s could not be put back", item_id, exc_info=True)
                    return routes._refuse_503(
                        "outcome_unknown",
                        "The ledger write failed and the worker's record could not be put back; "
                        "read the item before granting again.",
                    )
                return failure
            note = ""
            try:
                delivery = await deliver(
                    state, slot, session_key, backend, granted_text(added), reload_row=GRANTED_ROW
                )
            except Exception:  # noqa: BLE001 - the grant is committed; say so, never a 500
                logger.warning("grant on %s committed but not delivered", item_id, exc_info=True)
                delivery = NOT_DELIVERED
                note = (
                    "the grant stands and reaches the worker at its next start; the notice was "
                    "not delivered, so tell the worker yourself if it is waiting"
                )
            routes._audit(
                key, OPERATION, "ok", resources=f"{item_id} {','.join(added)} {reason}".strip()
            )
            return web.json_response(
                {
                    "ok": True,
                    "item_id": item_id,
                    "servers_added": added,
                    "already_granted": held,
                    "delivery": delivery,
                    **({"note": note} if note else {}),
                    **({"reason": reason} if reason else {}),
                }
            )


async def drop_grants(state: Any, worker_key: str) -> None:
    """Drop the grants on *worker_key*'s record, back to its dispatch set.

    Called when its item closes and when a new item binds to it. Best-effort: the
    ledger write already committed, and a record that cannot be written keeps the
    grant only until the next close or bind.
    """
    try:
        slot, session_key = _live_worker(state, worker_key)
        if slot is None:
            # Archived before its item closed: its record keeps the grant for a revive
            # to restore, so it is cleared all the same; there is no slot to tell.
            from kiro_crew import session_ledger
            from kiro_crew.dashboard.chat_utils import slot_transcript_key

            session_key = slot_transcript_key(session_ledger.ledger_key(worker_key))
        cleared = await asyncio.to_thread(_clear, session_key, slot)
        if cleared is not None and slot is not None:
            await deliver(state, slot, session_key, cleared, "", reload_row=WITHDRAWN_ROW)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("grants of %s were not dropped at close", worker_key, exc_info=True)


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
        if grant_routes.holds_open_item(slot_key):
            return False
    except Exception as exc:  # noqa: BLE001 - a check that cannot finish drops the grant
        logger.warning("grant on %s: check failed (%s)", record_key, type(exc).__name__)
    try:
        _clear(record_key, None)
        logger.warning("grant on %s dropped at revive", record_key)
        return True
    except Exception as exc:  # noqa: BLE001 - see the docstring
        logger.warning("grant on %s not dropped (%s)", record_key, type(exc).__name__)
        return False


def _clear(session_key: str, slot: Any) -> str | None:
    """The worker's backend when grants were dropped, else ``None``. Blocking."""
    from kiro_crew.execution_context import bind_session_execution, read_session_execution
    from kiro_crew.worker_mcp_selection import selection_of

    for tries_left in reversed(range(_CLEAR_TRIES)):
        execution = read_session_execution(session_key)
        # ``selection_of`` is None off: an on run's grant is carried as found, never dropped.
        if execution is None or not execution.mcp_granted or selection_of(execution) is None:
            return None
        try:
            bind_session_execution(
                session_key,
                replace(execution, mcp_granted=()),
                replace_existing=True,
                expected=execution,
                vouch=False,
            )
            break
        except Exception:  # noqa: BLE001 - another writer won: again on a fresh read
            if not tries_left:  # never log-only: an audit row (it never raises)
                routes._audit(session_key, OPERATION, "error", f"grants_not_dropped {session_key}")
                raise
    return _slot_backend(slot, execution)[0] if slot is not None else None
