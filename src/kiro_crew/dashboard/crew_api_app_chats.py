"""An app's own chats on ``/v1/crew/chats``: the chats a local grant that holds
:data:`SCOPE` creates in the owner's dashboard, and what it may do with them.

Which chats. A chat of this door is a live slot whose owner is the grant's claim
(``crew_api_app_turn.grant_of``) and whose key starts with :data:`KEY_PREFIX`, which only
:func:`create` mints. The prefix holds ``_``, which no kebab-case app name has, so no App
Kit key (``<app>-<id>``, ``apps.chat_slot_sdk``) starts with it, and it is not ``resp-g-``,
the key of one ``POST /v1/responses`` turn or a wake. The chat belongs to the grant, not to
the app's name: a new grant of the same app reaches none of the old one's chats. Every
other chat id is answered as an unknown id, an App Kit chat's included.

Who started a turn. A message the app sends carries :data:`GRANT_META_KEY` with its grant
on its meta, set by ``crew_api_chat_send`` and dropped from every other send
(``crew_api_chat_send.sent_meta``). The row and the queue entry keep it, a restart too. A
turn has one starter: the queue drain never merges the app's entries with the owner's
(:func:`same_starter`), and a turn of the app's entries alone runs under the background
cap (:func:`capped_turn`). A turn is the app's to read, follow and stop
(:func:`turn_starter`, written once on the turn's record) only when every message it took
is the app's. A running turn's starter is read from that record alone
(:func:`running_starter`), and a turn with no record is no app's. From any steer the turn
is no app's (``crew_api_chat_stream.steer_sending``, called where every steer is written):
its stream, items and approvals stop being the app's. On disk a turn is the app's only when
the row that opened it is the app's message, up to the first steer, unmarked message or
row written after a steer joined it (:func:`app_rows`). A row or an entry with no mark is the owner's, so one saved before
the mark existed is never the app's.

Every turn in such a chat runs as a turn of the grant (``chat_runner._run_chat``), the one
the owner types included: the chat's approval mode and the owner's earlier approvals do not
answer it.

A revoke (:func:`settle_revoked`, before the grant's turns are stopped) takes back the
messages the app queued and holds the owner's in the queue, so no drain runs them. A grant
that runs out, is paused or whose App is turned off is settled the same way by the queue
drain, before it takes a message (:func:`settle_if_stopped`); while it is paused or off the
app's messages are held, not taken back. The chat
keeps its grant and runs no new turn; the owner's next message gets
:data:`REVOKED_TURN_REFUSAL`, and while the grant is paused or its App is off
:data:`PAUSED_TURN_REFUSAL` or :data:`OFF_TURN_REFUSAL` (:func:`refusal`).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX, grant_of
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY

logger = logging.getLogger(__name__)

__all__ = [
    "GRANT_META_KEY",
    "KEY_PREFIX",
    "OFF_TURN_REFUSAL",
    "PAUSED_TURN_REFUSAL",
    "REVOKED_TURN_REFUSAL",
    "SCOPE",
    "caller_grant",
    "capped_turn",
    "door_grant",
    "entry_grant",
    "grant_of",
    "own_chat",
    "same_starter",
    "settle_revoked",
    "stop_text",
    "turn_starter",
    "running_starter",
]

#: The scope of a grant that may create chats and use them. Only an installed App's grant
#: holds it, when the owner ticked it (``apps.crew_api_grant.TICKED_ONLY_SCOPES``).
SCOPE: Final = "chats:write"
#: What the slot key of every chat :func:`create` makes starts with.
KEY_PREFIX: Final = "grant_chat_"
#: The meta key of a message the app sent, holding its grant id.
GRANT_META_KEY: Final = "crewApiGrant"
#: The row the owner's turn ends on once the grant of the chat is revoked or gone.
REVOKED_TURN_REFUSAL: Final = (
    "This app's access was removed, so this chat can't run new turns. "
    "Copy it to a new chat of your own to keep going."
)
#: The row the owner's turn ends on while the grant is paused, as :func:`stop_text` fills it.
PAUSED_TURN_REFUSAL: Final = (
    "This app is paused, so this chat can't run turns now. "
    "Resume it with kirocrew grants resume {grant_id} to keep going."
)
#: The row the owner's turn ends on while the installed App, or its feature preview, is off.
OFF_TURN_REFUSAL: Final = (
    'This app is off. Turn on "Let installed Apps chat with your Bots" in Settings > '
    "Developer > Feature previews and try again. If it is still off, enable the App in Apps, "
    "turning it off first if it is on. Scheduled jobs of the App that you deleted will come back."
)
_STOP_TEXT: Final = {
    "ended": REVOKED_TURN_REFUSAL,
    "paused": PAUSED_TURN_REFUSAL,
    "off": OFF_TURN_REFUSAL,
}
#: A grant id as the gateway makes it: ``"grt_" + secrets.token_urlsafe(12)``.
_GRANT_ID: Final = re.compile(r"grt_[A-Za-z0-9_-]{16}")
#: The largest create body read. A number we chose; a title and a Bot name are short.
BODY_MAX: Final = 64 * 1024
#: The longest title kept, as the dashboard's create keeps it.
TITLE_MAX: Final = 200


def caller_grant(request: web.Request) -> str:
    """The grant of a verified app credential that holds :data:`SCOPE`, else ``""``."""
    credential = request.get(CREDENTIAL_KEY)
    if credential is None or SCOPE not in getattr(credential, "scopes", ()):
        return ""
    return str(getattr(credential, "grant_id", "") or "")


def door_grant(slot: Any) -> str:
    """The grant whose chat of this door *slot* is, else ``""``."""
    key = getattr(slot, "key", "")
    return grant_of(slot) if isinstance(key, str) and key.startswith(KEY_PREFIX) else ""


def own_chat(row: Mapping[str, Any], slot: Any, grant: str) -> bool:
    """Whether the sidebar *row* of live *slot* is a chat of this door that *grant* made."""
    history = row.get("history_key")
    return (
        bool(grant)
        and slot is not None
        and row.get("key") == getattr(slot, "key", None)
        and isinstance(history, str)
        and bool(history)
        and hmac.compare_digest(door_grant(slot).encode(), grant.encode())
    )


def mark_of(meta: Any) -> str:
    """The grant a message's *meta* says sent it, else ``""``."""
    value = meta.get(GRANT_META_KEY) if isinstance(meta, dict) else None
    return value if isinstance(value, str) else ""


def mark_meta(meta: Any) -> dict[str, str]:
    """The grant mark of a send's *meta*, as the meta of its queue entry carries it."""
    grant = mark_of(meta)
    return {GRANT_META_KEY: grant} if grant else {}


def entry_grant(entry: Any) -> str:
    """The grant that queued the queue *entry*, else ``""`` (the owner's)."""
    return mark_of(entry.get("meta")) if isinstance(entry, dict) else ""


def _turn_marks(turn: Any) -> list[str]:
    """The grant mark of each message *turn* (``turn_locals``) took: its queue entries and
    the row it started on."""
    entries = getattr(turn, "_queued_entries", None)
    sources = [*(entries if isinstance(entries, (list, tuple)) else [])]
    current = getattr(turn, "_current_message", None)
    if isinstance(current, dict):
        sources.append(current)
    return [mark_of(source.get("meta")) for source in sources if isinstance(source, dict)]


#: The ``meta`` key of every row an app's turn writes once the owner's steer joined it, or
#: once its stream record passed its bound (``_ChatSlot.append``): the app's items end
#: before it (:func:`app_rows`).
AFTER_STEER_META_KEY = "afterSteer"
#: The meta key of an app's call row whose output landed from that point on (an answer the
#: owner gave after a steer): the app's items keep the call and leave out its output.
OUTPUT_AFTER_STEER_META_KEY = "outputAfterSteer"


def running_starter(state: Any, slot: Any) -> str:
    """The grant whose turn runs in this door's chat *slot*, as the turn's record says
    (``crew_api_chat_stream._Turn.starter``), else ``""``: no record, the owner's turn, one
    a steer joined, or one a steer is being sent to (``crew_api_chat_stream.steer_sending``)."""
    from kiro_crew.dashboard.crew_api_chat_stream import running

    record = running(state, getattr(slot, "key", ""))
    if record is None or record.steering or not door_grant(slot):
        return ""
    return record.starter


def past_app_part(state: Any, slot: Any, calls: Iterable[str] = ()) -> bool:
    """Whether an output of the call *calls* name, landing in *slot*'s running turn now, is
    past the app's part of it: a steer joined the turn, one is being sent to a turn an app
    started, or the call was open, or opened, while one was (``_Turn.past_app``). Once a
    steer was sent (``_Turn.steered``), so is the output of a call the record does not hold
    (one it left out past ``MAX_PARTS``): it cannot say when that call opened.
    Such an output (an answer the owner gave) is no app's, even if that steer is refused:
    the app is given less, never the owner's words."""
    from kiro_crew.dashboard.crew_api_chat_stream import running

    if getattr(slot, "_app_rows_end", False):
        return True
    record = running(state, getattr(slot, "key", ""))
    if record is None or not record.starter:
        return False
    if record.steering > 0 or not record.past_app.isdisjoint(calls):
        return True
    return record.steered and not any(call in record.calls for call in calls if call)


def turn_starter(turn: Any) -> str:
    """The grant of *turn*'s chat when every message it took is that grant's, else ``""``."""
    grant = door_grant(getattr(turn, "slot", None))
    marks = _turn_marks(turn)
    return grant if grant and marks and all(mark == grant for mark in marks) else ""


def app_rows(rows: Iterable[dict[str, Any]], grant: str) -> list[dict[str, Any]]:
    """The rows of the turns in *rows* that *grant* started: each turn runs from the row
    that opened it to the next one, and is the grant's only when that row is a ``user``
    row marked as the grant's, up to its first steer, unmarked ``user`` row or row marked
    as past the app's part (``AFTER_STEER_META_KEY``). A turn a
    nudge, a subagent or an injected row opened is no one's, as are the rows before the
    first opener. A kept call row whose output landed past the app's part
    (:data:`OUTPUT_AFTER_STEER_META_KEY`) comes without that output."""
    from kiro_crew.crew_timeline import _opens_turn

    kept: list[dict[str, Any]] = []
    turn: list[dict[str, Any]] | None = None
    for row in rows:
        raw = row.get("meta")
        meta: dict[str, Any] = raw if isinstance(raw, dict) else {}
        role = str(row.get("role") or "")
        if _opens_turn(role, meta):
            kept.extend(turn or ())
            turn = [] if role == "user" and mark_of(meta) == grant else None
        elif turn is not None and (
            meta.get("steer") is True
            or meta.get(AFTER_STEER_META_KEY) is True
            or (role == "user" and mark_of(meta) != grant)
        ):
            kept.extend(turn)
            turn = None
        if turn is not None:
            if meta.get(OUTPUT_AFTER_STEER_META_KEY) is True:
                # The call is the app's; the output that landed after its part ended is not.
                row = {**row, "meta": {k: v for k, v in meta.items() if k != "output"}}
            turn.append(row)
    kept.extend(turn or ())
    return kept


def owner_waits(slot: Any, grant: str) -> bool:
    """Whether a message that is not *grant*'s waits in *slot*'s queue."""
    return any(entry_grant(entry) != grant for entry in getattr(slot, "_queue", ()))


def turn_runs(slot: Any) -> bool:
    """Whether a turn runs in *slot*, or is about to."""
    task = getattr(slot, "task", None)
    return bool(
        slot.running
        or getattr(slot, "linked_turn_running", False)
        or (task is not None and not task.done())
    )


def running_entries(state: Any) -> list[dict[str, Any]]:
    """The running turn of each chat of this door, as ``crew_api_response_cancel`` stops a
    grant's turns: its ``slot``, ``ended`` (the turn's task) and no ``stream``."""
    out = []
    for slot in list(getattr(state, "_slots", {}).values()):
        task = getattr(slot, "task", None)
        if door_grant(slot) and task is not None and not task.done():
            out.append({"slot": slot, "ended": task, "stream": None})
    return out


def _settle(slot: Any, grant_id: str, keep_apps: bool) -> None:
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_BOOT_ACCEPTED_KEY,
        RESTORED_QUEUE_KEY,
        RESTORED_SEND_CHOSEN_KEY,
        RUN_NOW_CHOSEN_KEY,
    )

    queue = slot._queue
    for index in range(len(queue) - 1, -1, -1):
        mine = entry_grant(queue[index]) == grant_id
        if mine and not keep_apps:
            slot.queue_pop(index)
            continue
        # Held: a card someone chose to send waits too, so no drain takes it.
        queue[index][RESTORED_QUEUE_KEY] = True
        queue[index].pop(RESTORED_BOOT_ACCEPTED_KEY, None)
        queue[index].pop(RESTORED_SEND_CHOSEN_KEY, None)
        queue[index].pop(RUN_NOW_CHOSEN_KEY, None)


def settle_revoked(state: Any, grant_id: str) -> None:
    """In every chat of revoked grant *grant_id*: take back what the app queued, and hold
    what the owner queued, so no drain runs it (``slot_queue_repository.is_held_queue_entry``).
    Awaits nothing, so no turn takes an entry in between."""
    for slot in list(getattr(state, "_slots", {}).values()):
        if door_grant(slot) == grant_id:
            _settle(slot, grant_id, keep_apps=False)
    push = getattr(state, "push_slots_update", None)
    if callable(push):
        push()


async def settle_if_stopped(state: Any, slot: Any) -> str:
    """Before the queue drain of this door's chat *slot* takes an entry: when its grant
    runs no turn now (:func:`grant_stop`), settle the chat first, so no waiting message is
    taken only to be refused. An ended grant, one that ran out included, is settled as a
    revoke settles it; while it is paused or its App is off, the app's messages are held
    too. The queue is shown once it is saved. Settling again changes nothing.

    ``""`` when it awaited nothing; ``"active"`` when the grant runs turns; else the drain
    takes nothing: ``"unread"`` when the record could not be read (the next drain asks
    again), or the stop. A held card someone chose to send gets the stop's row once."""
    grant = door_grant(slot)
    if not grant or not slot._queue:
        return ""
    try:
        stop = await asyncio.to_thread(grant_stop, grant)
    except Exception:  # noqa: BLE001 - nothing is taken until it reads
        logger.warning("an app chat's grant was not read; its queue waits")
        return "unread"
    if not stop:
        return "active"
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_SEND_CHOSEN_KEY

    chosen = any(entry.get(RESTORED_SEND_CHOSEN_KEY) for entry in slot._queue)
    _settle(slot, grant, keep_apps=stop != "ended")
    if chosen:
        from kiro_crew.dashboard.chat_utils_injected_rows import APP_AGENT_REFUSED_KIND

        said = stop_text(stop, grant)
        slot.append("error", said, "msg msg-err", meta={"kind": APP_AGENT_REFUSED_KIND})
    if await asyncio.to_thread(state.flush_slot_now, slot) is False:
        # Shown by the next save that lands.
        logger.warning("an app chat's settled queue is not saved yet")
        return stop
    state.push_slots_update()
    return stop


def grant_stop(grant_id: str) -> str:
    """Why grant *grant_id* runs no turn now, from its saved record: ``ended`` (revoked,
    run out or gone), ``off`` (an installed App's grant not paused by the owner, which a
    resume would not change), ``paused``, or ``""`` while active. Blocks: it reads the record."""
    from kiro_crew.dashboard import local_authorization as la

    store = la.gateway_local_authorization()
    if not store.works_now(grant_id):
        return "ended"
    if store.active_now(grant_id):
        return ""
    view = store.grant(grant_id) or {}
    by_owner = (view.get("pause") or {}).get("by") == la.PAUSED_BY_USER
    return "off" if view.get("kind") == la.KIND_INSTALLED and not by_owner else "paused"


def refusal(slot: Any) -> str:
    """The row the owner's turn in door chat *slot* ends on when its grant runs no turn,
    as the record said when that turn was admitted (``crew_api_app_turn.runs_listed_bot``
    sets ``slot._grant_stop`` on every admission); ``""`` for any other refusal."""
    if not (grant := door_grant(slot)):
        return ""
    return stop_text(str(getattr(slot, "_grant_stop", "") or ""), grant)


def stop_text(stop: str, grant_id: str) -> str:
    """The row for *stop* in a chat of grant *grant_id*. The paused row names the grant
    only when *grant_id* has the shape the gateway makes, and ``GRANT_ID`` otherwise."""
    named = grant_id if _GRANT_ID.fullmatch(grant_id or "") else "GRANT_ID"
    return _STOP_TEXT.get(stop, "").replace("{grant_id}", named)


def same_starter(entry: Any, first: Any) -> bool:
    """Whether queue *entry* may share a turn with *first*: both the owner's, or both
    the app's in its own chat. A turn has one starter."""
    return entry_grant(entry) == entry_grant(first)


def capped_turn(state: Any, slot: Any, consumed: list[dict[str, Any]], turn: Any) -> Any:
    """The drained *turn*, under ``dashboard.max_background_turns`` when the queue entries
    it took are the app's in its own chat; any other turn as it is."""
    grant = door_grant(slot)
    if grant and consumed and all(entry_grant(entry) == grant for entry in consumed):
        return state.run_background_turn(slot, turn, app_turn=True)
    return turn


def copy_folder(
    folders: list[dict[str, Any]], slot: Any, copy: Any, configured: Callable[[], str]
) -> str:
    """The folder of *copy*, a copy of *slot*. A copy that is not the grant's (the
    owner's) of a chat of this door still filed in the app's folder goes where the
    owner's new chat goes: the default folder *configured* names, else unfiled
    (``default_session_folder``). Any other copy keeps the folder it has."""
    from kiro_crew.dashboard.default_session_folder import resolve_default_session_folder

    claim = str(getattr(slot, "_app", "") or "")
    kept = str(getattr(copy, "folder_id", "") or "")
    folder = next((f for f in folders if f.get("id") == kept), None)
    if not door_grant(slot) or getattr(copy, "_app", "") == claim or folder is None:
        return kept
    if folder.get("owner_app") != claim:
        return kept
    return resolve_default_session_folder(folders, configured())[0]


def chat_closed(request: web.Request) -> web.Response:
    return contract_error(
        409, "chat_closed", "the chat is closed and takes no message", request_id_for(request)
    )


# ── create ───────────────────────────────────────────────────────────────────


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def _unavailable(request: web.Request, message: str) -> web.Response:
    return contract_error(503, "instance_unavailable", message, request_id_for(request))


def _allowed_bots(grant_id: str) -> list[str]:
    """The Bots *grant_id* may run a turn with now. Blocks: it reads the config and the
    grant record."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.dashboard import local_authorization as la

    store = la.gateway_local_authorization()
    return store.bots_a_turn_may_run(grant_id, la.bot_identities(KiroCrewConfig.load()))


def _grant_terms(grant_id: str) -> tuple[str, str]:
    """The grant's memory setting and the app's name. Blocks: it reads the grant record."""
    from kiro_crew.dashboard import local_authorization as la

    store = la.gateway_local_authorization()
    view = store.grant(grant_id) or {}
    return store.memory_setting(grant_id), str(view.get("client_name") or "App")


async def _folder_of(state: Any, claim: str, name: str) -> str:
    """The id of the folder of the grant's chats, made the first time and found by its
    owner after that: a folder of the owner's with the same name is never taken."""
    from kiro_crew.dashboard.chat_folders_records import create_folder_record

    lock = getattr(state, "_app_chat_folder_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        state._app_chat_folder_lock = lock
    async with lock:
        for folder in state._folders:
            if folder.get("owner_app") == claim:
                return str(folder["id"])
        made = await create_folder_record(state, name=name, request_app=claim)
        return str(made["id"])


async def _made(request: web.Request, grant_id: str, bot: str, title: str) -> web.StreamResponse:
    from kiro_crew.chat_names import ClearedName
    from kiro_crew.dashboard.chat_handlers import _persist_birth_line
    from kiro_crew.dashboard.crew_api_app_turn import session_memory_mode
    from kiro_crew.dashboard.crew_api_chat_create import OPERATION, _save_open_chats
    from kiro_crew.dashboard.crew_api_chats import _Context, _rows
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    state = request.app["state"]
    claim = LOCAL_GRANT_APP_PREFIX + grant_id
    try:
        memory, name = await asyncio.to_thread(_grant_terms, grant_id)
        folder_id = await _folder_of(state, claim, name)
        slot = state.get_or_create_slot(
            ClearedName(KEY_PREFIX + uuid.uuid4().hex),
            agent=bot,
            memory_mode=session_memory_mode(memory),
            app=claim,
        )
    except Exception as exc:
        logger.warning("Crew API app chat not created: %s", type(exc).__name__)
        return _unavailable(request, "the chat could not be created")
    shown, _ = redact_exfiltration_urls(title.strip()[:TITLE_MAX])
    slot.title, _ = redact_credentials(shown)
    # The caller named the title, so no background title refresh rewrites it.
    slot._titled, slot._title_origin = True, "user"
    slot._title_epoch += 1
    slot.folder_id = folder_id
    state.push_slots_update()
    try:
        # The metadata line a message-less chat needs to come back after a restart.
        saved = await _persist_birth_line(state, slot)
        saved = await asyncio.to_thread(_save_open_chats, state, slot.key) and saved
        ctx = await asyncio.to_thread(
            _Context, grant_id, str(getattr(state, "owner_id", "") or ""), door=True
        )
        made = crew_api_chat_id(ctx, slot)
        row = next((r for r in await _rows(state, ctx, titles=True) if r["id"] == made), None)
    except Exception as exc:
        logger.warning("Crew API app chat made but not read: %s", type(exc).__name__)
        return _unavailable(request, "the chat was made but cannot be read: look in the list")
    if row is None or (not saved and slot.memory_mode == "persistent"):
        return _unavailable(request, "the chat was made but could not be saved: look in the list")
    await audit(request, OPERATION, f"chat={row['id']} grant={grant_id}")
    return web.json_response(row, status=201)


def crew_api_chat_id(ctx: Any, slot: Any) -> str:
    from kiro_crew.dashboard import crew_api_chat_rows
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    return crew_api_chat_rows.chat_id(ctx.key, slot_history_key(slot))


async def create(request: web.Request, grant_id: str) -> web.StreamResponse:
    """``POST /v1/crew/chats`` for an app: ``{"bot", "title"}``, both required, the Bot
    one the grant may run now."""
    from kiro_crew.dashboard import crew_api_idempotency
    from kiro_crew.dashboard.crew_api_chat_create import OPERATION
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.handlers._shared import read_bounded_json
    from kiro_crew.shared_crew.preview import preview_enabled

    if preview_enabled():
        message = "not available while Shared Crew is on: open the chat in the dashboard"
        await audit(request, OPERATION, "shared_crew=on", "capability_unavailable")
        return contract_error(422, "capability_unavailable", message, request_id_for(request))
    body, refused = await read_bounded_json(request, max_bytes=BODY_MAX)
    if body is None:
        if refused is not None and refused.status != 400:
            return refused
        return _bad(request, "the body must be a JSON object")
    if set(body) != {"bot", "title"}:
        return _bad(request, "the body must hold bot and title, and nothing else")
    bot, title = body["bot"], body["title"]
    if not (isinstance(bot, str) and bot and isinstance(title, str) and title.strip()):
        return _bad(request, "bot and title must be text that is not empty")
    try:
        allowed = await asyncio.to_thread(_allowed_bots, grant_id)
    except Exception as exc:  # noqa: BLE001 - neither the roster's nor the record's text is kept
        logger.warning("Crew API app chat Bots not read: %s", type(exc).__name__)
        return _unavailable(request, "the Bot roster is unavailable")
    if bot not in allowed:
        await audit(request, OPERATION, f"grant={grant_id}", "model_not_found")
        return contract_error(
            404,
            "model_not_found",
            "no Bot this grant may run has that name",
            request_id_for(request),
        )
    return await crew_api_idempotency.run_once(
        request, json.loads(json.dumps(body)), lambda: _made(request, grant_id, bot, title)
    )


# ── close ────────────────────────────────────────────────────────────────────


async def close(request: web.Request, grant: str) -> web.StreamResponse:
    """``POST .../close`` for an app: its own chat, only while no turn runs in it and no
    message of the owner's waits there; otherwise ``409 chat_busy`` and nothing stops."""
    from kiro_crew.dashboard.chat_handlers import close_as_person
    from kiro_crew.dashboard.crew_api_chat_close import CLOSE_OPERATION, _busy, _closed, _not_found
    from kiro_crew.dashboard.crew_api_chat_stream_route import _find
    from kiro_crew.dashboard.crew_api_closed_chats import closed_own
    from kiro_crew.dashboard.crew_api_conversations import audit

    state = request.app.get("state")
    chat = request.match_info["chat_id"]
    try:
        found = await _find(state, chat, grant)
        closed = found is None and await closed_own(state, chat, grant)
    except Exception as exc:
        logger.warning("Crew API app chat close read failed: %s", type(exc).__name__)
        return _unavailable(request, "the chat is unavailable")
    if found is None:
        await audit(request, CLOSE_OPERATION, "found=closed" if closed else "found=no")
        return _closed(chat, already=True) if closed else _not_found(request)
    slot = found[1]
    if turn_runs(slot) or owner_waits(slot, grant):
        await audit(request, CLOSE_OPERATION, f"chat={chat} found=busy")
        return _busy(request, "a turn runs or a message of the owner's waits; nothing was stopped")
    await audit(request, CLOSE_OPERATION, f"chat={chat} found=yes")

    def still_idle() -> None:
        from kiro_crew.dashboard.chat_handlers import SlotCloseError

        if turn_runs(slot) or owner_waits(slot, grant):
            raise SlotCloseError("the chat is busy", code="chat_busy", status=409)

    try:
        await close_as_person(state, slot, slot.key, pre_pop_check=still_idle)
    except Exception as exc:
        if getattr(exc, "status", None) == 409:
            return _busy(
                request, "a turn runs or a message of the owner's waits; nothing was stopped"
            )
        logger.warning("Crew API app chat close failed: %s", type(exc).__name__)
        return _unavailable(request, "the chat could not be closed")
    return _closed(chat, already=False)
