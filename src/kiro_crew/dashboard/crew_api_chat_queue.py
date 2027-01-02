"""The messages that wait in one of the user's dashboard chats: list them, take one back,
run one now. For the machine owner only, with the checks of the chat's message route.

* ``GET /v1/crew/chats/{chat_id}/queue`` lists the waiting messages that were sent with
  ``POST /v1/crew/chats/{chat_id}/messages``, under the id that call answered. Everything
  else that waits (typed in the dashboard, another person's, a job's report) is only
  counted: it has no id of this API and is not the caller's to read here. A file attached
  to a message is given by its name, never by its path on this host.
* ``DELETE .../queue/{message_id}`` is the queue card's Cancel
  (``prompt_queue.api_chat_slot_queue_cancel``), called in this process on a clone of the
  request. That handler and the turn that takes a queue entry both run on the event loop
  with no wait between the look and the removal, so a message is taken back or run, never
  both. The ``200`` comes once the chat's file does not hold the message as waiting: a
  message that a restart starts by itself would else run after its removal. While this
  API runs the message it is ``409 chat_busy``: the run would answer for a message that
  never runs.
* ``POST .../queue/{message_id}/run`` is the queue card's Run now
  (``turn_stop.api_chat_slot_interrupt``). A running turn is stopped and the other messages
  stay. That handler stops the turn also when the named entry is gone, so this route looks
  for the entry in the same step that calls it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Final

from aiohttp import web
from aiohttp.web_urldispatcher import UrlMappingMatchInfo

from kiro_crew.dashboard import crew_api_chat_stream, crew_api_idempotency, tab_waits
from kiro_crew.dashboard.crew_api_app_chats import caller_grant, entry_grant, turn_runs
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_files import without_paths
from kiro_crew.dashboard.crew_api_chat_names import QUEUE_PATH, QUEUED_PATH, RUN_QUEUED_PATH
from kiro_crew.dashboard.crew_api_chat_send import (
    OPEN_WAIT_SECS,
    STORE_RETRY_SECS,
    STORE_WAIT_SECS,
    _answer,
    _bad,
    _became,
    _busy,
    _names,
    _not_found,
    _Outcome,
    _receipt,
    _refused,
    _Target,
    _unavailable,
    _waits,
)
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route

logger = logging.getLogger(__name__)

LIST_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[QUEUE_PATH]
DELETE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[QUEUED_PATH]
RUN_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[RUN_QUEUED_PATH]

OBJECT: Final = "chat.queued_message"
#: How often a run looks whether its message still waits. A number we chose, not measured.
_LOOK_SECS: Final = 0.25


def _not_waiting(request: web.Request) -> web.Response:
    return contract_error(
        404, "message_not_waiting", "no message with that id waits here", request_id_for(request)
    )


def _being_run(state: Any, message_id: str) -> bool:
    """Whether a run of this API still waits for the turn of *message_id*."""
    records = crew_api_chat_stream.book(state)
    return records is not None and message_id in records.takers


def _entry(slot: Any, message_id: str, grant: str = "") -> dict[str, Any] | None:
    """The waiting entry of the message *message_id*; for an app, one it sent only."""
    return next(
        (
            entry
            for entry in slot._queue
            if _names(entry, message_id) and (not grant or entry_grant(entry) == grant)
        ),
        None,
    )


async def _owner_refusal(request: web.Request, operation: str) -> web.Response | None:
    """The owner check of a queue route; an app on its own chats skips it."""
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal

    return None if caller_grant(request) else await _host_owner_refusal(request, operation)


def _row(state: Any, slot: Any, entry: dict[str, Any]) -> dict[str, Any] | None:
    """The public row of *entry*, or ``None`` when it was not sent with this API."""
    from kiro_crew.dashboard.chat_delivery import queue_entry_view
    from kiro_crew.dashboard.responsive_chat import PUT_BACK_KEY, row_already_written
    from kiro_crew.dashboard.slot_queue_repository import is_held_queue_entry

    ids = crew_api_chat_stream.meta_message_ids(entry.get("meta"))
    if len(ids) != 1 or entry.get("kind") or entry.get("payload"):
        return None
    return {
        "object": OBJECT,
        "id": ids[0],
        # The words the dashboard's queue card shows for it.
        "text": queue_entry_view(entry)["content"],
        "held": is_held_queue_entry(entry),
        # The rule of the card's Cancel, and of ``_delete`` for a message being run.
        "deletable": not _being_run(state, ids[0])
        and (bool(entry.get(PUT_BACK_KEY)) or not row_already_written(slot, entry)),
    }


async def _target(request: web.Request, operation: str) -> _Target | web.Response:
    """The listed chat the request names, or the answer that refuses it."""
    from kiro_crew.dashboard.crew_api_chat_stream_route import _find
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.state import load_window_off_loop

    state = request.app.get("state")
    try:
        if state is None:
            raise RuntimeError("no dashboard state")
        chat = request.match_info["chat_id"]
        # A chat that is still coming back after a restart is 503, never "no such chat".
        grant = caller_grant(request)
        found, loading = await tab_waits.crew_api_find(request, lambda: _find(state, chat, grant))
        if found is not None:
            # Whether the chat shows a waiting message is read from its rows, which a
            # restarted gateway may not hold yet.
            await load_window_off_loop(found[1])
    except Exception as exc:
        logger.warning("Crew API chat queue not read: %s", type(exc).__name__)
        return _unavailable(request)
    if loading is not None:
        return loading
    await audit(request, operation, f"found={'no' if found is None else 'yes'}")
    if found is None:
        return _not_found(request)
    row, slot, ctx = found
    target = _Target(state, slot, row["history_key"], ctx)
    return _not_found(request) if target.gone() else target


def _for_the_dashboard(
    template: web.Request, method: str, path: str, match: dict[str, str], body: Any = None
) -> web.Request:
    """A clone of the caller's request that names a dashboard queue route's own values."""
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload

    raw = b"" if body is None else json.dumps(body).encode()
    dropped = {"content-length", "content-type", crew_api_idempotency.HEADER.lower()}
    headers = {k: v for k, v in template.headers.items() if k.lower() not in dropped}
    headers["Content-Length"] = str(len(raw))
    if raw:
        headers["Content-Type"] = "application/json"
    # The peer address goes along, as in ``crew_api_chat_send._through_the_dashboard``.
    sub = template.clone(method=method, rel_url=path, headers=headers, remote=template.remote or "")
    info = UrlMappingMatchInfo(match, template.match_info.route)
    info.add_app(template.app)
    sub._match_info = info  # noqa: SLF001 - aiohttp keeps no public setter
    _replay_payload(sub, raw)
    return sub


# ── list ─────────────────────────────────────────────────────────────────────


async def _list(request: web.Request) -> web.StreamResponse:
    if (denied := await _owner_refusal(request, LIST_OPERATION)) is not None:
        return denied
    target = await _target(request, LIST_OPERATION)
    if isinstance(target, web.Response):
        return target
    grant = target.ctx.door_grant
    waiting = list(target.slot._queue)
    shown = [
        (row, entry.get("meta"))
        for entry in waiting
        if (not grant or entry_grant(entry) == grant)
        and (row := _row(target.state, target.slot, entry)) is not None
    ]
    rows = await asyncio.to_thread(
        lambda: [{**row, "text": without_paths(row["text"], meta)} for row, meta in shown]
    )
    return web.json_response(
        {"object": "list", "data": rows, "other_waiting": len(waiting) - len(rows)}
    )


# ── take one back ────────────────────────────────────────────────────────────


async def _removal_saved(target: _Target, message_id: str) -> bool:
    """Save the chat; whether its file does not hold the message as waiting."""

    def _save() -> bool:
        flushed = target.state.flush_slot_now(target.slot)
        # A file that cannot be read now says nothing about the message.
        saved, readable = target.state.conversation_log.get_metadata_status(target.history_key)
        waiting = saved.get("queued_prompts") or ()
        # A chat that closes saves itself, and its flush here answers False.
        settled = readable and (flushed or target.gone())
        return settled and not any(_names(e, message_id) for e in waiting)

    loop = asyncio.get_running_loop()
    deadline = time.monotonic() + STORE_WAIT_SECS
    # The message's first save may still run with the message in its copy. Removed again,
    # the queue looks as it did before the send, so this save would owe nothing and that
    # one would land after it.
    while target.slot._queue_persist_inflight:
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(STORE_RETRY_SECS)
    while True:
        save = loop.run_in_executor(None, _save)
        done, _late = await asyncio.wait({save}, timeout=max(0.0, deadline - time.monotonic()))
        if done and save.exception() is None and save.result():
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(STORE_RETRY_SECS)


async def _delete(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.chat_handlers import api_chat_slot_queue_cancel

    if (denied := await _owner_refusal(request, DELETE_OPERATION)) is not None:
        return denied
    message_id = request.match_info["message_id"]
    target = await _target(request, DELETE_OPERATION)
    if isinstance(target, web.Response):
        return target
    slot = target.slot
    entry = _entry(slot, message_id, target.ctx.door_grant)
    if entry is None:
        return _not_waiting(request)
    if _being_run(target.state, message_id):
        return _busy(request, "the message is being run now; it was not taken back")
    sub = _for_the_dashboard(
        request,
        "DELETE",
        "/api/chat/slots/queue",
        {"slot": slot.key, "queue_id": entry["id"]},
    )
    # Nothing waits between the look above and the removal in there.
    response = await api_chat_slot_queue_cancel(sub)
    if response.status >= 300:
        if _receipt(response).get("code") == "queue_item_already_sent":
            return contract_error(
                409,
                "message_already_in_chat",
                "the chat already shows this message, so it can no longer be taken back",
                request_id_for(request),
            )
        return _not_waiting(request) if response.status == 404 else response
    if not await _removal_saved(target, message_id):
        logger.warning("Crew API queued message removed, not confirmed as saved")
        return contract_error(
            503,
            "instance_unavailable",
            "the message no longer waits, but that is not confirmed as saved: a gateway that"
            " stops now can show it again after its restart",
            request_id_for(request),
        )
    return web.json_response({"object": OBJECT, "id": message_id, "deleted": True})


# ── run one now ──────────────────────────────────────────────────────────────


async def _came_of(
    target: _Target,
    message_id: str,
    before: crew_api_chat_stream._Turn | None,
    opened: asyncio.Future[crew_api_chat_stream._Turn],
) -> _Outcome:
    """What became of the message that was run, at the latest after ``OPEN_WAIT_SECS``.
    *before* is the record of the turn that ran at the request. The status is picked as a
    send picks it (``crew_api_chat_send._became``), with no wait between that look and the
    answer."""
    slot = target.slot
    loop = asyncio.get_running_loop()
    deadline = loop.time() + OPEN_WAIT_SECS
    idle_looks = 0
    while not opened.done() and loop.time() < deadline and not target.gone():
        await asyncio.wait({opened}, timeout=min(_LOOK_SECS, deadline - loop.time()))
        now = crew_api_chat_stream.running(target.state, slot.key)
        if now is not None and now is not before and _waits(slot, message_id):
            break  # another message goes first
        # One idle look can fall between the stopped turn's end and the next one's start.
        busy = slot.running or slot.linked_turn_running or slot._stop_state != "idle"
        idle_looks = 0 if busy else idle_looks + 1
        if idle_looks > 1:
            break
    return _became(slot, message_id, {}, None, opened)


async def _run_now(request: web.Request, template: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.chat_handlers import (
        _cancel_target,
        _compaction_in_flight,
        api_chat_slot_interrupt,
    )

    message_id = request.match_info["message_id"]
    target = await _target(request, RUN_OPERATION)
    if isinstance(target, web.Response):
        return target
    state, slot = target.state, target.slot
    grant = target.ctx.door_grant
    entry = _entry(slot, message_id, grant)
    if entry is None:
        return _not_waiting(request)
    running = crew_api_chat_stream.running(state, slot.key)
    if (
        grant
        and turn_runs(slot)
        and (running is None or running.starter != grant or running.steering)
    ):
        # Running it now would stop a turn the app did not start, or one an owner's steer
        # is being sent to.
        return _busy(request, "the owner's turn or steer runs; nothing was stopped")
    # Asked first: the dashboard's own refusal leaves a card in the chat, one per retry.
    # A typed /compact is no compaction of Kiro Crew's own, but its stop can outlast the
    # soft-stop budget, which resets the session (``crew_api_chat_cancel``).
    if _compaction_in_flight(state, _cancel_target(slot)) or (
        slot.running and slot._compact_command_turn
    ):
        return _busy(request, "the chat is compacting; nothing was stopped")
    before = crew_api_chat_stream.running(state, slot.key)
    opened = crew_api_chat_stream.expect_queued(state, message_id)
    try:
        sub = _for_the_dashboard(
            template,
            "POST",
            "/api/chat/slots/interrupt",
            {"slot": slot.key},
            {"queue_id": entry["id"]},
        )
        # Nothing waits between the look above and the entry's move to the front in there.
        response = await api_chat_slot_interrupt(sub)
        fields = _receipt(response)
        code = fields.get("code")
        if response.status >= 300:
            if code in ("slot_running", "slot_stopping") or (
                code == "queue_item_unavailable" and _waits(slot, message_id)
            ):
                return _busy(request, "the chat changed during the request; send it again")
            if code == "queue_item_unavailable":
                return _not_waiting(request)
            return _refused(request, response)
        if fields.get("queue_selected") is False or fields.get("compacting"):
            return _busy(request, "the chat is stopping a turn or compacting; send it again")
        outcome = await _came_of(target, message_id, before, opened)
    finally:
        crew_api_chat_stream.forget_queued(state, message_id, opened)
    return _answer(request.match_info["chat_id"], message_id, *outcome)


async def _run(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    if (denied := await _owner_refusal(request, RUN_OPERATION)) is not None:
        return denied
    # Made before the body is read: aiohttp clones only a request whose body is unread.
    template = request.clone(remote=request.remote or "")
    template._match_info = request.match_info  # noqa: SLF001 - no public setter
    body, error = await read_bounded_json(request, allow_absent=True)
    if body is None:
        if error is not None and error.status != 400:
            return error
        return _bad(request, "the body must be empty or {}")
    if body:
        return _bad(request, "the body must be empty or {}")
    # A keyed retry that finds no kept answer runs again, which is safe: a message that left
    # the queue is ``message_not_waiting`` and stops nothing.
    return await crew_api_idempotency.run_once(
        request, dict(request.match_info), lambda: _run_now(request, template)
    )


#: The machine owner, and an app on the messages it queued in its own chats.
api_chat_queue = owner_route(_list, LIST_OPERATION, app_route=("GET", QUEUE_PATH))
api_chat_queue_delete = owner_route(_delete, DELETE_OPERATION, app_route=("DELETE", QUEUED_PATH))
api_chat_queue_run = owner_route(_run, RUN_OPERATION, app_route=("POST", RUN_QUEUED_PATH))
