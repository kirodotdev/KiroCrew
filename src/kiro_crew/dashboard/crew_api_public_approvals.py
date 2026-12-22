"""``GET /v1/crew/approvals`` and ``GET /v1/crew/approvals/{approval_id}``: the tool
approvals of the turns ``POST /v1/responses`` runs, read only.

Both read the records the Owner approval routes keep (``crew_api_approvals``) and
answer no approval. Like the Owner list, a call brings those records up to date
and writes them: a request that waits now gets its ``apr_`` id, a request that
stopped waiting gets its ending, and the oldest ended records past the cap are
dropped. Reading a turn's record to find its conversation removes a
record whose retention is over and moves a damaged file aside, as a read of the
turn does.

What these routes serve:

* The machine owner, and a local app credential that holds ``conversations:read``.
  Each reads the approvals of its own turns: the owner the owner's, an app those of
  the turns its own grant started. Any other approval is not listed and reads
  ``404 not_found``, a grant's to the owner included: the owner reads and answers
  those on the Owner routes. A Shared Crew teammate and an internal caller get
  ``403 owner_only`` before anything is read.
* Only the tool prompt a turn itself raised, for a turn that runs, or ran, in a
  Crew API conversation. Its ``conversation`` is that conversation's ``conv_`` id
  and its ``response`` the turn's ``resp_`` id. The turn is found from the session
  the prompt was raised in, which the turn route names after the turn; the
  conversation is read from the running turn, else from the turn's kept record. A
  chat an app opened with ``crew.chat`` runs every turn in one session named after
  its conversation, so an approval announced by the app's running turn is listed
  while that turn runs, and one of an earlier turn or the owner's is not. An
  approval raised anywhere else (a dashboard chat, a cron job, a subagent, also one
  a turn started) is not listed and reads ``404 not_found`` here; the owner reads
  those from ``GET /v1/crew/owner/approvals``.
* An approval whose turn has no kept record is not listed either and reads ``404``:
  the turn is not kept.
* An approval from before a gateway restart is not listed and reads ``404``: the
  record on disk does not say what kind of request it was. The Owner routes still
  read it, and one that was pending at the restart reads ``expired`` with reason
  ``gateway_restart`` there.
* An app credential is not given ``reason``, which the model writes and which can
  repeat the call's arguments, and is given ``tool`` only when the engine named the
  tool itself: never the call's title, which the model can write too. The owner
  reads both as before.
* ``answerable_by_you`` is true for the owner while the approval is pending: the
  owner can answer it, through ``POST /v1/crew/owner/approvals/{approval_id}/decision``.
  For an app credential it is always false. No route of this pair answers one.
* ``decided_by`` carries ``kind`` alone. ``expires_at`` and ``approval_url`` are not
  given, and there is no approval page.
* An approval nobody answers is refused after the approval window, at most
  ``agent.tool_approval_timeout_secs`` (600 seconds unless set), and then reads
  ``expired`` with reason ``timeout``.

A query value outside what the contract allows is ``400 invalid_request``, and so is
an ``after`` that names no approval of the list.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_app_turn import GRANT_SLOT_PREFIX
from kiro_crew.dashboard.crew_api_approvals import (
    _STATES,
    LIMIT_DEFAULT,
    LIMIT_MAX,
    _file_step,
    _records,
    gateway_approval_index,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_conversations import (
    CONVERSATIONS_KEY,
    Caller,
    ConversationStore,
    caller_of,
    refused,
)
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_records import (
    STORE_KEY,
    ResponseStore,
    belongs_to,
    entry_task,
    is_conversation_id,
    is_response_id,
)
from kiro_crew.dashboard.crew_api_work_chat_terms import SLOT_PREFIX as CHAT_SLOT_PREFIX

logger = logging.getLogger(__name__)

LIST_PATH: Final = "/v1/crew/approvals"
READ_PATH: Final = "/v1/crew/approvals/{approval_id}"

#: What the turn route names a turn's session: a local grant's turn ``resp-g-`` and
#: the hex of its ``resp_`` id, every other turn ``resp-`` and that hex. The longer
#: prefix is first: the shorter one starts it.
_SESSION_PREFIXES: Final = (GRANT_SLOT_PREFIX, "resp-")


def _unavailable(request: web.Request) -> web.Response:
    return contract_error(
        503,
        "instance_unavailable",
        "the approval records cannot be read right now",
        request_id_for(request),
    )


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def running_chat_turns(store: ResponseStore) -> dict[str, tuple[str, frozenset[str]]]:
    """Session name -> ``(resp_ id, announced approval ids)`` of each running app
    chat turn with a stream, the map :func:`_turn_of` reads.

    Only a turn that still holds its chat (``entry_task``): one that ended and is
    being kept stays live, while the owner's next turn there raises its own prompts.
    """
    return {
        str(turn["slot"].key): (response_id, frozenset(stream._announced))
        for response_id, turn in store.live.items()
        if "turn" in turn
        and (task := entry_task(turn)) is not None
        and not task.done()
        and (stream := turn.get("stream")) is not None
    }


def _turn_of(
    record: dict[str, Any], chat_turns: dict[str, tuple[str, frozenset[str]]]
) -> str | None:
    """The ``resp_`` id of the turn that raised *record* as its own tool prompt, or
    ``None``.

    A chat an app opened (``crew_api_chat_conversations``) runs all its turns in one
    session, whose name is the conversation's: its turn is the one *chat_turns*
    (session name -> running ``resp_`` id and its announced approval ids) says runs
    there now, and only when that turn announced the record's id. The stream matches
    the turn's permission frames by exact request id and instance. An earlier turn's
    or owner's prompt that it did not announce is not listed, regardless of time.

    The session name alone does not say so: a background request (a subagent's)
    is shown in its parent's session and carries that session's name. Only a
    request the session's own turn raised counts, and what kind a request was is
    known for this gateway process's requests alone.
    """
    slot = record["slot"]
    if record["origin"] != "native":
        return None
    if slot.startswith(CHAT_SLOT_PREFIX):
        # shortcut: only a running turn's announced approvals are listed; persist the
        # exact turn association if apps need to read approvals after a chat turn ends.
        running = chat_turns.get(slot)
        if running is None or record["id"] not in running[1]:
            return None
        return running[0]
    prefix = next((p for p in _SESSION_PREFIXES if slot.startswith(p)), None)
    if prefix is None:
        return None
    response_id = "resp_" + slot.removeprefix(prefix)
    return response_id if is_response_id(response_id) else None


def _approval(
    record: dict[str, Any], response_id: str, conversation_id: str, caller: Caller
) -> dict[str, Any]:
    """A stored record in the contract's ``Approval`` shape, as *caller* reads it."""
    if caller.grant is None:
        named = {"tool": record["tool"], "reason": record["reason"]}
    else:
        # Model-written text can carry the call's arguments, which only the owner reads.
        named = {"tool": record["tool_name"]} if record["tool_name"] else {}
    return {
        "id": record["id"],
        "object": "approval",
        "conversation": conversation_id,
        "response": response_id,
        **named,
        "state": record["state"],
        "created_at": record["created_at"],
        "decided_at": record["decided_at"],
        "expired_reason": record["expired_reason"],
        # Who answered is the Owner routes' to say; here only that a person did.
        "decided_by": {"kind": "owner"} if record["decided_by"] else None,
        # An app credential answers no approval, on any route.
        "answerable_by_you": record["state"] == "pending" and caller.grant is None,
    }


async def _approvals(
    request: web.Request, wanted: Any, caller: Caller
) -> list[dict[str, Any]] | web.Response:
    """The approvals of *caller*'s own turns among the records *wanted* accepts,
    oldest first, or the response that says the records cannot be read."""
    state = request.app["state"]
    index = gateway_approval_index(state)
    if not await _file_step(index.load, "read"):
        return _unavailable(request)
    _, records = _records(state)
    store: ResponseStore = request.app[STORE_KEY]
    chat_turns = running_chat_turns(store)
    # Copied in this step, with the running turns: both change while the disk is read.
    turns = [
        (dict(record), response_id)
        for record in records.values()
        if wanted(record) and (response_id := _turn_of(record, chat_turns)) is not None
    ]
    # Another caller's running turn is left out here and its kept record is refused
    # below, so its approval reads as one of no conversation.
    running = {
        response_id: turn["response"].get("conversation")
        for response_id, turn in store.live.items()
        if belongs_to(turn, caller.grant)
    }
    if not await _file_step(index.store, "write"):
        return _unavailable(request)
    conversations: ConversationStore = request.app[CONVERSATIONS_KEY]

    def found() -> list[dict[str, Any]]:
        approvals = []
        for record, response_id in turns:
            named = running.get(response_id)
            if named is None:
                kept = conversations.kept_turn(store, response_id, caller)
                named = kept["response"].get("conversation") if kept is not None else None
            if named is not None and is_conversation_id(named.get("id")):
                approvals.append(_approval(record, response_id, named["id"], caller))
        return approvals

    try:
        # Off the loop: one read of a turn's record and its conversation's per approval.
        return await asyncio.to_thread(found)
    except OSError as exc:
        logger.warning(
            "Crew API approvals: a turn's record could not be read: %s", type(exc).__name__
        )
        return _unavailable(request)


async def _list(request: web.Request) -> web.Response:
    denied = await refused(request, OWNER_ONLY_PUBLIC_ROUTES[LIST_PATH])
    if denied is not None:
        return denied
    caller = caller_of(request)
    query = request.query
    state = query.get("state", "pending")
    raw_limit = query.get("limit", str(LIMIT_DEFAULT))
    if state not in _STATES:
        return _bad(request, "state must be pending, allowed, denied or expired")
    if len(raw_limit) > len(str(LIMIT_MAX)) or not (
        raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= LIMIT_MAX
    ):
        return _bad(request, f"limit must be 1 to {LIMIT_MAX}")
    rows = await _approvals(request, lambda record: record["state"] == state, caller)
    if isinstance(rows, web.Response):
        return rows
    if "conversation" in query:
        rows = [row for row in rows if row["conversation"] == query["conversation"]]
    if "after" in query:
        ids = [row["id"] for row in rows]
        if query["after"] not in ids:
            return _bad(request, "after names no approval in this list")
        rows = rows[ids.index(query["after"]) + 1 :]
    data = rows[: int(raw_limit)]
    return web.json_response(
        {
            "object": "list",
            "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": len(rows) > len(data),
        }
    )


async def _read(request: web.Request) -> web.Response:
    denied = await refused(request, OWNER_ONLY_PUBLIC_ROUTES[READ_PATH])
    if denied is not None:
        return denied
    approval_id = request.match_info["approval_id"]
    rows = await _approvals(request, lambda record: record["id"] == approval_id, caller_of(request))
    if isinstance(rows, web.Response):
        return rows
    if not rows:
        # One answer for an id nobody was given, an approval that is not a
        # conversation's and one of another caller's turn.
        return contract_error(404, "not_found", "no such approval", request_id_for(request))
    return web.json_response(rows[0])


#: GET /v1/crew/approvals. Served by the owner gate, which lets an app credential in
#: by this route's row, then by the handler's own caller check.
api_approval_list = owner_route(
    _list, OWNER_ONLY_PUBLIC_ROUTES[LIST_PATH], app_route=("GET", LIST_PATH)
)

#: GET /v1/crew/approvals/{approval_id}. The same two checks.
api_approval_read = owner_route(
    _read, OWNER_ONLY_PUBLIC_ROUTES[READ_PATH], app_route=("GET", READ_PATH)
)
