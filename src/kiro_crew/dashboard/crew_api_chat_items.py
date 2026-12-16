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

Every other row has no item here: tool calls and approvals (``function_call``,
``mcp_call`` and ``mcp_approval_request`` are not listed yet), notices, cards, queue
rows, streaming rows, and the variants other than the shown one. While work holds the
chat (a turn runs or is reserved, a cron run holds its linked session, or a send waits in
its queue) the answer is ``409 chat_busy`` with ``Retry-After``: the transcript holds
no record of which rows a finished turn wrote, so none is listed then, and a reader
reads again on ``chat.turn.completed``. Every text is redacted
(``redact_exfiltration_urls`` then ``redact_credentials``, the order the dashboard
uses). An item's id is a keyed hash of the chat and of its row's own identity
(``meta.mid``), never of its place, so it stays the same across reads.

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


def _redacted(value: object) -> str:
    text = value if isinstance(value, str) else ""
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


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


def _busy(slot: Any) -> bool:
    """Whether work holds the chat: a turn its own task runs or a send has reserved,
    a run on its linked cron session, or a send waiting in its queue. While it does,
    no rule can say which rows belong to a finished turn, so none are listed."""
    return (
        slot.running
        or getattr(slot, "linked_turn_running", False) is True
        or bool(getattr(slot, "_queue", None))
    )


def _identity(row: dict[str, Any]) -> str:
    """The row's own identity: its ``meta.mid``, else its role, time and text."""
    from kiro_crew.dashboard.state import row_mid

    mid = row_mid(row)
    if mid:
        return mid
    text = str(row.get("content", ""))
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    return f"{row.get('role')}@{row.get('ts', '')}@{digest}"


def _message(row: dict[str, Any]) -> dict[str, Any] | None:
    from kiro_crew.dashboard.system_notices import is_file_changes_row, is_speech_row

    role = row.get("role")
    # What the dashboard's chat draws as speech (``is_speech_row``): not a system
    # notice, a sub-agent completion envelope, a workflow envelope, or a reply with no
    # visible text.
    speech = is_speech_row(role, row.get("content"), row.get("meta"), variants=row.get("variants"))
    if not speech or is_file_changes_row(row):
        return None
    part: dict[str, Any] = (
        {"type": "input_text", "text": _redacted(row.get("content"))}
        if role == "user"
        else {"type": "output_text", "text": _redacted(row.get("content")), "annotations": []}
    )
    return {"type": "message", "role": role, "status": "completed", "content": [part]}


def _items(rows: list[dict[str, Any]], key: bytes, history_key: str) -> list[dict[str, Any]]:
    """The message items of *rows*, oldest first. Blocks: it redacts every text."""
    items: list[dict[str, Any]] = []
    for row in rows:
        if row.get("role") not in ("user", "assistant"):
            continue
        item = _message(row)
        if item is None:
            continue
        identity = f"{history_key}\n{_identity(row)}".encode("utf-8", "surrogatepass")
        digest = hmac.new(key, identity, hashlib.sha256).hexdigest()[:_ID_HEX]
        items.append({"id": "msg_" + digest, **item})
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
            items = await _read(state, *found)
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


async def _read(state: Any, slot: Any, key: bytes, history_key: str) -> list[dict[str, Any]] | str:
    """The items of *slot*'s rows, or :data:`BUSY` while work holds the chat. The loads
    and the redaction run off the loop."""
    if _busy(slot):
        return BUSY
    generation = getattr(slot, "_turn_generation", 0)
    rows = await _transcript(state, slot)
    # A turn that starts during the read invalidates the rows even if it ends.
    if _busy(slot) or getattr(slot, "_turn_generation", 0) != generation:
        return BUSY
    return await asyncio.to_thread(_items, rows, key, history_key)


#: GET /v1/crew/chats/{chat_id}/items. The owner gate judges every caller, and refuses
#: an app credential; the handler then asks for the machine owner.
api_chat_items = owner_route(_list_items, OPERATION)
