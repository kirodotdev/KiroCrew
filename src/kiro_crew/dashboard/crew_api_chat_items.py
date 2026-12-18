"""``GET /v1/crew/chats/{chat_id}/items``: one chat's messages, as output items.

Who it serves: the machine owner alone. An app credential is refused ``403
owner_only`` before the handler (no row of ``crew_api_auth.APP_SERVED_ROUTES`` names
the route), and so is a Shared Crew teammate (``_host_owner_refusal``).

Which chats: exactly the ids ``GET /v1/crew/chats`` lists to the owner now. Each
request walks the live slots, asks :func:`crew_api_chat_rows.listed` of each and
compares the id it would list with ``hmac.compare_digest``; no id is kept between
requests. An id no listed chat has, an incognito or temporary chat's included, is
``404 not_found``, with the same body and the same audit row as an id nobody made.

What it answers: the list envelope of ``message`` items, oldest first with ``order=asc``
and newest first with ``desc`` (the default), paged by ``after`` (an item id of
this chat), ``limit`` (1 to 100, default 20) and ``order``, with the 400s of
``GET /v1/conversations/{conversation_id}/items``. The rows are the transcript the
dashboard's whole read gets for the chat: every chained file, the rows a size rotation
archived included (``derive_messages_chained_full_with_keys``, the derivation seam), then the window rows not saved yet,
without the rows behind a cron tab's display floor. A ``user`` or ``assistant`` row the chat draws as speech becomes a ``message``
item (``system_notices.is_speech_row``); a system notice, a sub-agent or workflow
completion envelope, a reply with no visible text, and the empty row that carries a
turn's file changes do not.

A tool call is one ``mcp_call`` item, at the place of its first row: every ``tool``
row of one ``tool_call_id`` within one turn is the same call (an engine may number the
calls of a later turn afresh), and the latest input and output any of
them holds are the item's. ``server_label`` is the MCP server that served the tool, or ``builtin`` for
the agent's own tools; ``name`` is the tool's name, or its title when the agent sent
none; ``arguments`` and ``output`` are what the dashboard shows the owner, redacted as it
redacts them. An approval is listed on its call: the ``Approved:`` row adds nothing, and
a ``Refused:`` row sets ``error`` to its text on the call of its ``tool_call_id``, or is
an ``mcp_call`` of its own when it names none. A finished approval is never an
``mcp_approval_request`` item: that item's id is the instance-wide ``apr_`` id, and the
transcript keeps no link from a finished prompt to it.

Every other row has no item here: notices, cards, queue rows, streaming rows, and the
variants other than the shown one. While a turn runs, its rows are left out: the
answer lists the rows up to and including the last row the chat held when the turn
opened (its prompt, as a rule), which :mod:`crew_api_chat_stream` keeps for each running
turn. A turn's rows are listed once it ends, and a reader reads again on
``chat.turn.completed``. The answer is ``409 chat_busy`` with ``Retry-After`` only when
no such row can be placed: a cron run holds the chat's linked session, a turn started
or ended during the read, or the row the turn opened at is not in the transcript.
For the machine owner's own dashboard session (:func:`_owner_own_dashboard`: the
session, not an ``Authorization`` credential, and not a request the pane relay
forwarded) every text gets the dashboard's own pass for the same field
(``chat_utils_display._redact_for_display``) and nothing else, so the texts follow the
owner's redaction setting as the slot detail's do, and a user's own words get none, as
there. Every other caller gets ``redact_exfiltration_urls``, then ``redact_credentials``
in full, whatever the setting. An item's id is a keyed hash of the chat and of its row's own identity
(``meta.mid``), never of its place, so it stays the same across reads.

Every item carries a ``crew`` object, which only this route gives: ``crew.ts`` is its
row's ``ts`` as the dashboard's chat rows carry it, copied unchanged (``null`` when the
row has none), so a reader can place the item among the rows it reads from ``/api``; a
call's is the ``ts`` of the row that opened it. An ``mcp_call``'s ``crew.tool_call_id``
is the call's ``meta.tool_call_id`` (``null`` when it names none), the key the
dashboard gives a tool row's live state.

Logs and audit rows carry ids, counts and ``found=yes/no/busy``; never a text.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_rows
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_names import ID_PREFIX, ITEMS_PATH
from kiro_crew.dashboard.crew_api_conversation_lists import _page, _paging
from kiro_crew.dashboard.crew_api_conversations import audit
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_reads import _bad, _Invalid
from kiro_crew.history import TranscriptBusy, TranscriptWithheld
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger(__name__)

OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[ITEMS_PATH]
_ID_HEX: Final = 32
#: What :func:`_read` answers while work holds the chat.
BUSY: Final = "busy"
#: The ``Retry-After`` of a ``409 chat_busy``: the 5 s the Crew API's other
#: wait-and-retry answer (``concurrency_limit`` on a wake) already gives. A reader
#: that follows the instance stream reads again on ``chat.turn.completed`` instead.
BUSY_RETRY_AFTER_SECS: Final = 5


#: The fields the dashboard's slot detail shows the owner with no credential pass,
#: whatever the setting: a user's own words (``_prepare_messages`` redacts only rows
#: whose role is not ``user``).
_NO_CREDENTIAL_PASS: Final = frozenset({"user"})


def _redacted(value: object, *, owner: bool = False, field: str = "") -> str:
    """*value* as its reader may see it. For the owner's own dashboard session (*owner*,
    :func:`_owner_own_dashboard`) the only pass is the one the dashboard's slot detail
    runs on that *field* (``chat_utils_display._redact_for_display``, which opens the
    chat seam and so follows the owner's redaction setting), so a credential in a link
    reads as the slot detail shows it. Every other reader gets the exfiltration-URL
    scanner, then ``redact_credentials`` in full."""
    text = value if isinstance(value, str) else ""
    if not owner:
        text, _ = redact_exfiltration_urls(text)
        text, _ = redact_credentials(text)
    elif field not in _NO_CREDENTIAL_PASS:
        from kiro_crew.dashboard.chat_utils_display import _redact_for_display

        text = _redact_for_display(text)
    return text


def _owner_own_dashboard(request: web.Request) -> bool:
    """Whether *request* is the machine owner's own dashboard: the owner, not an app,
    a Shared Crew teammate or a request the pane relay forwarded
    (``crew_api_slot_chat_id._is_owner_own_dashboard``), and not a call carrying a
    credential in ``Authorization``. However the dashboard was signed in (its session
    cookie, the owner's Tailscale identity, the Kiro relay naming the owner), this is
    the audience slot detail already serves under the owner's redaction setting
    (``redaction_seams.OWNER_DASHBOARD``), so both routes apply it the same
    credential-redaction policy. Fails closed."""
    from kiro_crew.dashboard.crew_api_auth import bearer_credential
    from kiro_crew.dashboard.crew_api_slot_chat_id import _is_owner_own_dashboard

    try:
        return bearer_credential(request) is None and _is_owner_own_dashboard(request)
    except Exception:
        return False


def _is_chat_id(value: str) -> bool:
    body = value[len(ID_PREFIX) :]
    return (
        value.startswith(ID_PREFIX)
        and len(body) == _ID_HEX
        and all(c in "0123456789abcdef" for c in body)
    )


def _find(
    rows: list[dict[str, Any]], slots: dict[str, Any], wanted: str, owner_id: str
) -> tuple[Any, bytes, str] | None:
    """The live slot, the id key and the history key of the listed chat whose id is
    *wanted*, else ``None``. Blocks: it reads the gateway secret and the owner's
    principal ids."""
    from kiro_crew.dashboard.crew_api_chats import owner_test
    from kiro_crew.dashboard.token_secret import _get_secret
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.preview import preview_enabled

    # No listed id has another shape, and ``compare_digest`` raises on a non-ASCII str.
    if not _is_chat_id(wanted):
        return None
    key = crew_api_chat_rows.id_key(_get_secret())
    is_owner = owner_test(owner_principal_ids(owner_id))
    shared = preview_enabled()
    found = None
    for row in rows:
        slot = slots.get(str(row.get("key") or ""))
        if not crew_api_chat_rows.listed(row, slot, is_owner, shared=shared):
            continue
        # Every listed chat is compared, so the time taken does not say which one matched.
        if hmac.compare_digest(crew_api_chat_rows.chat_id(key, row["history_key"]), wanted):
            found = (slot, key, row["history_key"])
    return found


async def _transcript(state: Any, slot: Any) -> list[dict[str, Any]]:
    """The chat's rows, as the dashboard's whole read gets them (``slot_detail``'s full
    reader): every chained file, the archived rows included, then the window rows not
    saved yet, after the reconciliation that read runs, and without the rows at or
    before a cron tab's display floor, which the dashboard does not show either. The
    loads run off the loop."""
    from kiro_crew.dashboard.chat_handlers import (
        _append_unflushed_tail,
        _reconcile_slot_window,
        _snapshot_slot_window,
    )
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.display_floor import clip_page_off_loop
    from kiro_crew.dashboard.state import load_window_off_loop

    await load_window_off_loop(slot)
    await _reconcile_slot_window(state, slot)
    log = getattr(state, "conversation_log", None)
    key = slot_history_key(slot)
    rows = list(slot.messages)
    if log:
        # The dashboard's whole read: every chained file, the rows a size rotation
        # archived included, then the window rows not saved yet.
        # Through the derivation seam: the rows leave this process, so a transcript
        # whose line turned restricted after the chat list's check raises instead.
        disk, _chain = await asyncio.to_thread(log.derive_messages_chained_full_with_keys, key)
        # Captured after the await, as the dashboard does: a trim meanwhile moves
        # the boundary.
        snapshot = _snapshot_slot_window(slot)
        rows = await asyncio.to_thread(_append_unflushed_tail, slot, disk, snapshot=snapshot)
    shown, _, _ = await clip_page_off_loop(log, key, rows, 0)
    return shown


def _held(slot: Any) -> bool:
    """Whether a cron run holds the chat's linked session: its rows have no turn
    record here, so no row can be placed where a finished turn ends."""
    return getattr(slot, "linked_turn_running", False) is True


def _turn_start(state: Any, slot: Any) -> tuple[int, str] | None:
    """The crew-log turn number and the opening row's ``meta.mid`` of the turn
    running in *slot*, else ``None``."""
    from kiro_crew.dashboard import crew_api_chat_stream

    return crew_api_chat_stream.turn_start(state, slot.key) if slot.running else None


def _finished(
    rows: list[dict[str, Any]], start: tuple[int, str] | None
) -> list[dict[str, Any]] | None:
    """*rows* without the running turn's own rows, or ``None`` when its opening row
    is not among them. With no running turn, every row."""
    from kiro_crew.dashboard.state import row_mid

    if start is None:
        return rows
    mid = start[1]
    if not mid:
        return None
    for index in range(len(rows) - 1, -1, -1):
        if row_mid(rows[index]) == mid:
            return rows[: index + 1]
    return None


def _identity(row: dict[str, Any]) -> str:
    """The row's own identity: its ``meta.mid``, else its role, time and text."""
    from kiro_crew.dashboard.state import row_mid

    mid = row_mid(row)
    if mid:
        return mid
    text = str(row.get("content", ""))
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{row.get('role')}@{row.get('ts', '')}@{digest}"


def _ts(row: dict[str, Any], owner: bool) -> str | None:
    """The row's ``ts``, else ``None``. Redacted like every meta text sent here: a time
    the gateway wrote passes unchanged, and a stored value that is not one cannot carry
    a credential out."""
    value = row.get("ts")
    return _redacted(value, owner=owner) or None if isinstance(value, str) and value else None


def _content(row: dict[str, Any], owner: bool) -> object:
    """The row's ``content``. For the owner's own dashboard session a row that is not
    the user's has an older build's blocked-link placeholders put back as the addresses
    its records kept, as the slot detail does before its display pass
    (``restore_legacy_blocked_links``); the saved row is never rewritten."""
    content = row.get("content")
    if owner and row.get("role") != "user" and isinstance(content, str):
        from kiro_crew.security.blocked_links import restore_legacy_blocked_links

        return restore_legacy_blocked_links(content, row.get("meta"))
    return content


def _message(row: dict[str, Any], owner: bool) -> dict[str, Any] | None:
    from kiro_crew.dashboard.system_notices import is_file_changes_row, is_speech_row

    role = row.get("role")
    # What the dashboard's chat draws as speech (``is_speech_row``): not a system
    # notice, a sub-agent completion envelope, a workflow envelope, or a reply with no
    # visible text.
    speech = is_speech_row(role, row.get("content"), row.get("meta"), variants=row.get("variants"))
    if not speech or is_file_changes_row(row):
        return None
    text = _redacted(_content(row, owner), owner=owner, field=str(role))
    part: dict[str, Any] = (
        {"type": "input_text", "text": text}
        if role == "user"
        else {"type": "output_text", "text": text, "annotations": []}
    )
    return {
        "type": "message",
        "role": role,
        "status": "completed",
        "content": [part],
        "crew": {"ts": _ts(row, owner)},
    }


def _tool_text(value: object, owner: bool) -> str | None:
    return _redacted(value, owner=owner) if isinstance(value, str) else None


def _tool_item(row: dict[str, Any], owner: bool) -> dict[str, Any]:
    from kiro_crew.tool_row_prefix import strip_tool_row_lead

    raw = row.get("meta")
    meta: dict[str, Any] = raw if isinstance(raw, dict) else {}
    server, name = meta.get("mcp_server"), meta.get("tool_name")
    title = strip_tool_row_lead(str(row.get("content") or ""))
    return {
        "type": "mcp_call",
        "server_label": (
            _redacted(server, owner=owner) if isinstance(server, str) and server else "builtin"
        ),
        "name": _redacted(name if isinstance(name, str) and name else title, owner=owner),
        "arguments": _tool_text(meta.get("input"), owner) or "",
        "output": _tool_text(meta.get("output"), owner),
        "error": None,
        # The opening row's: a later row of the call changes only arguments and output.
        # Redacted like every other meta string the dashboard sends; the raw id still
        # groups the call's rows in ``_items``.
        "crew": {
            "ts": _ts(row, owner),
            "tool_call_id": _redacted(_call_id(row), owner=owner) or None,
        },
    }


def _call_id(row: dict[str, Any]) -> str:
    meta = row.get("meta")
    value = meta.get("tool_call_id") if isinstance(meta, dict) else None
    return value if isinstance(value, str) else ""


def _items(
    rows: list[dict[str, Any]], key: bytes, history_key: str, owner: bool = False
) -> list[dict[str, Any]]:
    """The message and tool call items of *rows*, oldest first, their texts redacted for
    the owner's own dashboard session when *owner* (:func:`_redacted`). Blocks: it
    redacts every text."""
    from kiro_crew.crew_timeline import _opens_turn
    from kiro_crew.tool_row_prefix import strip_tool_row_lead, tool_row_kind

    items: list[dict[str, Any]] = []
    calls: dict[str, dict[str, Any]] = {}

    def _id(prefix: str, row: dict[str, Any]) -> str:
        identity = f"{history_key}\n{_identity(row)}".encode("utf-8", "surrogatepass")
        return prefix + hmac.new(key, identity, hashlib.sha256).hexdigest()[:_ID_HEX]

    for row in rows:
        role = row.get("role")
        meta = row.get("meta")
        # shortcut: a drained queued send's turn has no opener row, so an id it reuses
        # merges with the earlier turn's call; upgrade when the drain records its start.
        if _opens_turn(role, meta if isinstance(meta, dict) else {}):
            # A new turn: an engine numbers its calls afresh in a new turn, so an id
            # seen before is another call.
            calls = {}
        if role == "tool":
            kind = tool_row_kind(str(row.get("content") or ""))
            call = _call_id(row)
            if kind == "approved" or kind is None:
                continue
            if kind == "refused":
                shown = str(_content(row, owner) or "")
                error = _redacted(strip_tool_row_lead(shown), owner=owner)
                if call in calls:
                    calls[call]["error"] = error
                    continue
                item = {"id": _id("mcp_", row), **_tool_item(row, owner), "error": error}
            elif call in calls:
                # The same call again (its result landed): what the newer row holds wins.
                newer = _tool_item(row, owner)
                calls[call].update({k: newer[k] for k in ("arguments", "output") if newer[k]})
                continue
            else:
                item = {"id": _id("mcp_", row), **_tool_item(row, owner)}
            if call:
                calls[call] = item
            items.append(item)
            continue
        if role not in ("user", "assistant"):
            continue
        message = _message(row, owner)
        if message is not None:
            items.append({"id": _id("msg_", row), **message})
    return items


def _not_found(request: web.Request) -> web.Response:
    return contract_error(404, "not_found", "no such chat", request_id_for(request))


async def _list_items(request: web.Request) -> web.Response:
    if (denied := await _host_owner_refusal(request, OPERATION)) is not None:
        return denied
    try:
        limit, newest_first, after = _paging(request)
    except _Invalid as invalid:
        return _bad(request, str(invalid))
    wanted = request.match_info["chat_id"]
    named = wanted if _is_chat_id(wanted) else "invalid"
    state = request.app.get("state")
    try:
        if state is None:
            raise RuntimeError("no dashboard state")
        from kiro_crew.dashboard.slot_list_pass import shared_slot_list

        # The app audience's rows, as the chat list reads them.
        source = await shared_slot_list(state, include_check_status=False, dashboard_user=False)
        owner_id = str(getattr(state, "owner_id", "") or "")
        found = await asyncio.to_thread(_find, source, dict(state._slots), wanted, owner_id)
        items: list[dict[str, Any]] | str | None = None
        if found is not None:
            items = await _read(state, *found, owner=_owner_own_dashboard(request))
    except TranscriptBusy:
        items = BUSY
    except TranscriptWithheld:
        items = None
    except Exception as exc:
        # The class name only: no row text and no chat key is logged.
        logger.warning("Crew API chat items read failed: %s", type(exc).__name__)
        return contract_error(
            503, "instance_unavailable", "the chat is unavailable", request_id_for(request)
        )
    found_word = "no" if items is None else ("busy" if items == BUSY else "yes")
    await audit(request, OPERATION, f"chat={named} found={found_word}")
    if items is None:
        return _not_found(request)
    if isinstance(items, str):
        return contract_error(
            409,
            "chat_busy",
            "a turn holds the chat; read again once it ends",
            request_id_for(request),
            headers={"Retry-After": str(BUSY_RETRY_AFTER_SECS)},
            extra={"retry_after": BUSY_RETRY_AFTER_SECS},
        )
    logger.debug("Crew API chat items: chat=%s items=%d", named, len(items))
    try:
        return web.json_response(_page(items, limit, newest_first, after))
    except _Invalid as invalid:
        return _bad(request, str(invalid))


async def _read(
    state: Any, slot: Any, key: bytes, history_key: str, *, owner: bool = False
) -> list[dict[str, Any]] | str:
    """The items of *slot*'s finished turns, or :data:`BUSY` when the running turn's
    rows cannot be told apart. The loads and the redaction run off the loop."""
    if _held(slot):
        return BUSY
    generation = getattr(slot, "_turn_generation", 0)
    start = _turn_start(state, slot)
    rows = await _transcript(state, slot)
    # A turn that starts or ends during the read moves the place its rows begin.
    if (
        _held(slot)
        or getattr(slot, "_turn_generation", 0) != generation
        or _turn_start(state, slot) != start
    ):
        return BUSY
    finished = _finished(rows, start)
    if finished is None:
        return BUSY
    return await asyncio.to_thread(_items, finished, key, history_key, owner)


#: GET /v1/crew/chats/{chat_id}/items. The owner gate judges every caller, and refuses
#: an app credential; the handler then asks for the machine owner.
api_chat_items = owner_route(_list_items, OPERATION)
