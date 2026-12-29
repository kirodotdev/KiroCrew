"""Finish a one-item ``work_dispatch`` whose caller died between its steps.

``work_dispatch`` opens a worker for one item in four calls, made by the
``kirocrew-dashboard`` MCP server: create the item, open the session, bind, seed. With
the runtime fabric on that server runs under the shared MCP daemon, so a daemon that
dies between two calls cuts the dispatches of every conductor. The item then named a
worker that never got its task, and the conductor only heard "may or may not have
executed". The session create therefore carries the seed, and the gateway looks once,
:data:`HANDOVER_SECS` later: a worker that still holds no message is bound (when it was
not) and sent its seed here, as a batch start sends it.

The dispatch is also kept as a batch of one (``work_dispatch_batch.store_specs``), so
when the gateway dies in that window the restart's passes carry it on as they do a batch
item's start: a bound worker is seeded, an unbound item starts on the session it made.
No ledger field is added.

A dispatch may also be late rather than dead: its own seed then arrives after this one.
The two are told to be one task by the item they name, not by when they come or what they
say (:func:`send_own_seed`). Fabric-only.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew import session_ledger

logger = logging.getLogger(__name__)

#: How long after the session opened its dispatch may still be going through its own
#: steps. Each call of a live one takes seconds, under load up to about half a minute.
HANDOVER_SECS = 120.0

#: A worker's open chat -> the conductor and item whose seed the gateway sent it last, and
#: what that send answered. It goes with the chat.
_SEEDED: weakref.WeakKeyDictionary[Any, tuple[str, str, dict[str, Any]]] = (
    weakref.WeakKeyDictionary()
)


def _open_chat(state: Any, worker: str) -> Any:
    return (getattr(state, "_slots", None) or {}).get(session_ledger.ledger_key(worker))


def note_seeded(state: Any, caller: str, item_id: str, worker: str, answer: dict[str, Any]) -> None:
    """The gateway sent *worker* the seed of *caller*'s *item_id*. Under ``worker_act``."""
    slot = _open_chat(state, worker)
    if slot is not None:
        _SEEDED[slot] = (session_ledger.ledger_key(caller), item_id, answer)


def own_seed(item_id: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    """``send_to_target`` for the seed of *item_id* (:func:`send_own_seed`). A seed never
    steers: its worker runs nothing yet."""

    async def send(
        state: Any, *, caller_session_key: str, target: str, message: str, steer: bool, **sent: Any
    ) -> dict[str, Any]:
        return await send_own_seed(state, caller_session_key, item_id, target, message, **sent)

    return send


async def send_own_seed(
    state: Any,
    caller: str,
    item_id: str,
    worker: str,
    seed: str,
    caller_fenced: bool | None,
    sender_clean: bool = False,
) -> dict[str, Any]:
    """The dispatch's own last step: send *item_id*'s seed, unless the gateway did.

    Then nothing is sent and the answer is that send's, with ``already_sent``. Under the
    lock the gateway's send holds, so the two at once are one after the other.
    """
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    async with fabric.worker_act(worker):
        slot = _open_chat(state, worker)
        had = None if slot is None else _SEEDED.get(slot)
        if had is not None and had[:2] == (session_ledger.ledger_key(caller), item_id):
            logger.info("work_dispatch: item %r's late seed was sent already", item_id)
            return {**had[2], "already_sent": True}
        return await sc.send_to_target(
            state,
            caller_session_key=caller,
            target=worker,
            message=seed,
            caller_fenced=caller_fenced,
            sender_clean=sender_clean,
        )


def before_create(state: Any, caller: str, body: dict[str, Any]) -> bool | None:
    """Refuse a create that names MCP servers this gateway cannot give, then answer
    :func:`outside_of`, asked while the dispatching turn runs: the hand-over sends after it."""
    from kiro_crew import fabric_session_create
    from kiro_crew.dashboard.handlers import remote_dispatch_routes

    fabric_session_create.refuse_mcp_servers_elsewhere(body, remote_dispatch_routes.has_crew)
    return outside_of(state, caller, body)


def create_asks(body: dict[str, Any]) -> dict[str, Any]:
    """What a create asks for besides main's fields; its wait is a tool call's."""
    from kiro_crew import fabric_session_create

    asks = fabric_session_create.create_asks(body)
    fabric_session_create.wait_as_a_tool_call()
    return asks


def give_back(request: Any, state: Any) -> None:
    """The create of *request* opened no session: return what it took of the rate window
    (``release_ledger_exempt``). One refused before ``create_session`` took nothing."""
    from kiro_crew import fabric_session_create
    from kiro_crew.dashboard.handlers._shared import _read_session_key

    fabric_session_create.release_ledger_exempt(state, _read_session_key(request), "")


async def noted(
    request: Any,
    state: Any,
    body: dict[str, Any],
    result: dict[str, Any],
    outside_text: bool | None,
    backend: str | None,
) -> dict[str, Any]:
    """*result*, with what :func:`watch` has its caller hear in ``dispatch_note``."""
    from kiro_crew import conductor_patrol
    from kiro_crew.dashboard.handlers import session_control as route

    attested = ""
    if body.get("ledger_item_id") and body.get("dispatch_seed"):
        attested = await conductor_patrol.attested_caller_slot(request, state)
    note = await watch(
        state,
        route._read_session_key(request),
        body,
        result,
        fence=route._carried_fence(request),
        attested=attested,
        outside_text=outside_text,
        sender_clean=route._carried_clean(request),
        backend=backend,
    )
    return {**result, "dispatch_note": note} if note else result


async def watch(
    state: Any,
    caller: str,
    body: dict[str, Any],
    result: dict[str, Any],
    *,
    fence: bool | None,
    attested: str,
    outside_text: bool | None = None,
    sender_clean: bool = False,
    backend: str | None = None,
) -> str:
    """Look after the dispatch *body* opened a session for, when it is one. What its
    caller must hear about a restart, ``""`` for nothing.

    *outside_text* is the dispatching turn's own answer (:func:`outside_of`), *backend*
    the harness the create judged for it. *sender_clean* stays in memory with the look
    (``send_to_target``); a restart's passes have none. The item counts as queued until the look ends,
    so a ``retry_unbound`` meanwhile leaves it to its own dispatch.
    """
    item_id, seed = str(body.get("ledger_item_id") or ""), body.get("dispatch_seed")
    worker = str(result.get("target") or "")
    if not (item_id and worker and isinstance(seed, str) and seed):
        return ""
    from kiro_crew.dashboard import work_dispatch_batch as batch

    key = session_ledger.ledger_key(caller)
    note = ""
    batch.STARTS.add(key, [item_id])  # before the stored plan a retry finds it by
    try:
        picks = {batch.OUTSIDE_FIELD: outside_text, "backend": backend}
        await asyncio.to_thread(_keep, caller, item_id, worker, seed, body, picks)
    except Exception:  # noqa: BLE001 - only a gateway death inside the window needs it
        note = (
            f"The seed of item {item_id} could not be saved. If the gateway restarts before "
            f"{worker} has it, bind that session to the item and send it the seed yourself."
        )
        logger.warning("work_dispatch: item %r was not kept for a restart", item_id, exc_info=True)
    except BaseException:
        batch.STARTS.done(key, item_id)
        raise
    batch.spawn(
        _look(state, caller, item_id, worker, seed, fence, attested, outside_text), sender_clean
    )
    return note


def outside_of(state: Any, caller: str, body: dict[str, Any]) -> bool | None:
    """Whether the turn dispatching *body* sends text the owner's crew did not write; ``None``
    for a create that is no dispatch. Asked while that turn waits on the create."""
    if not (body.get("ledger_item_id") and body.get("dispatch_seed")):
        return None
    from kiro_crew.dashboard.outside_text import sender_is_outside

    return sender_is_outside(state, caller)


def _keep(
    caller: str,
    item_id: str,
    worker: str,
    seed: str,
    body: dict[str, Any],
    picks: dict[str, Any] | None = None,
) -> None:
    """Store the dispatch as a batch of one, with the session it opened. BLOCKING.

    Only for an item the caller's board holds: that read also checks the id, which names
    the file. *picks* are the session fields the create judged rather than *body*'s.
    """
    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    key = session_ledger.ledger_key(caller)
    item = fabric.work_ledger.read_work_item(key, item_id, strict=True)
    if item is None or item.is_terminal:
        return
    spec = {"title": item.title, "session_title": str(body.get("title") or ""), "seed": seed}
    spec[batch.MADE_FIELD] = worker
    template = {k: body[k] for k in batch.SESSION_FIELDS if body.get(k) not in (None, "")}
    if body.get("folder_id") and body.get("folder_inherited") is not True:
        template["folder_id"] = str(body["folder_id"])
    template.update({k: v for k, v in (picks or {}).items() if v is not None})
    (kept,) = batch.redacted([spec])
    assert isinstance(kept, dict)
    board = fabric.work_ledger.conductor_dir(key)
    batch.store_specs(board, f"one-{item_id}", template, {item_id: kept})


async def _look(
    state: Any,
    caller: str,
    item_id: str,
    worker: str,
    seed: str,
    fence: bool | None,
    attested: str,
    outside_text: bool | None,
) -> None:
    from kiro_crew.dashboard import work_dispatch_batch as batch

    try:
        await asyncio.sleep(HANDOVER_SECS)
        await finish(state, caller, item_id, worker, seed, fence, attested, outside_text)
    except Exception:  # noqa: BLE001 - the conductor was told to check, and still can
        logger.warning("work_dispatch: item %r could not be finished", item_id, exc_info=True)
    finally:
        batch.STARTS.done(session_ledger.ledger_key(caller), item_id)


async def finish(
    state: Any,
    caller: str,
    item_id: str,
    worker: str,
    seed: str,
    fence: bool | None,
    attested: str = "",
    outside_text: bool | None = None,
) -> bool:
    """Bind and seed *worker* for *item_id* when its dispatch stopped before that.

    ``False`` with nothing done when nothing is owed: the item closed, it has another
    worker, or this one holds a message already (its seed, or one its conductor sent).
    The bind and the send each check that again under the worker's own lock.
    """
    from kiro_crew.dashboard import work_dispatch_batch as batch
    from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as fabric

    ledger_key = session_ledger.ledger_key
    if batch._stopping() or not batch._unseeded_slot(state, ledger_key(worker)):
        return False
    key = ledger_key(caller)
    item = await asyncio.to_thread(fabric.work_ledger.read_work_item, key, item_id, strict=True)
    if item is None or item.is_terminal:
        return False
    if not item.worker_session_key:
        _write, bind = fabric._batch_writers(state, key, attested)
        refused = await bind(item_id, worker)
        if refused:
            logger.warning("work_dispatch: item %r not bound: %s", item_id, refused)
            return False
    elif ledger_key(item.worker_session_key) != ledger_key(worker):
        return False
    sent = await fabric.send_seed(
        state, caller, item_id, worker, seed, fence, again=True, outside_text=outside_text
    )
    if sent:
        logger.warning(
            "work_dispatch: item %r was opened but not seeded by its dispatch; seeded now", item_id
        )
    return sent
