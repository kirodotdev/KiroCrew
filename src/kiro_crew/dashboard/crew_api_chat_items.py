"""``GET /v1/crew/chats/{chat_id}/items``: one chat's messages, as output items.

Who it serves: the machine owner and a Shared Crew teammate (``crew_api_teammate``). An
app credential is refused ``403 owner_only`` before the handler (no row of
``crew_api_auth.APP_SERVED_ROUTES`` names the route), and any other caller in it.

Which chats: exactly the ids ``GET /v1/crew/chats`` lists to the caller now. Each
request walks the live slots, asks :func:`crew_api_chat_rows.listed` of each and
compares the id it would list with ``hmac.compare_digest``; no id is kept between
requests. An id no listed chat has, an incognito or temporary chat's included, is
``404 not_found``, with the same body and the same audit row as an id nobody made.

What it answers: the list envelope of ``message`` items, oldest first with ``order=asc``
and newest first with ``desc`` (the default), paged by ``after`` (an item id of
this chat), ``limit`` (1 to 100, default 20) and ``order``, with the 400s of
``GET /v1/conversations/{conversation_id}/items``. A page is then cut before the item,
after its first, that would take its serialized items past the slot detail page's byte
budget (``SLOT_DETAIL_PAGE_BYTE_BUDGET``), or at its end. ``after`` reads on after the
first item with the id it names in the page's order, so when items follow the cut the
page ends on an item whose id no item before it has: the last one up to the cut, else
the first one past it, where the page passes the budget; a page none of whose items has
such an id is not cut. A page cut short says ``has_more``, with ``last_id`` on its last
item. The cut does not count ``crew_tool_data.FIELDS``.
The rows are the transcript the dashboard's whole read gets for the chat: every
chained file, the rows a size rotation archived included
(``derive_messages_chained_full_with_keys``, the derivation seam), then the window rows
not saved yet, without the rows behind a cron tab's display floor. A page is first read from the
newest rows alone (the dashboard's own bounded page, under the same derivation fence,
cut at a turn opener), and from the whole transcript only when those rows cannot give
the page the whole read gives (:func:`_window_items`): the newest page of a long chat
costs its newest rows, not its whole history. A ``user`` or ``assistant`` row the chat draws as speech becomes a ``message``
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
there. Every other caller, a teammate too, gets ``redact_exfiltration_urls``, then
``redact_credentials`` in full, whatever the setting. An item's id is a keyed hash of the chat and of its row's own identity
(``meta.mid``), never of its place, so it stays the same across reads.

Every item carries a ``crew`` object, which only this route gives: ``crew.ts`` is its
row's ``ts`` as the dashboard's chat rows carry it, copied unchanged (``null`` when the
row has none), so a reader can place the item among the rows it reads from ``/api``; a
call's is the ``ts`` of the row that opened it. An ``mcp_call``'s ``crew.tool_call_id``
is the call's ``meta.tool_call_id`` (``null`` when it names none), the key the
dashboard gives a tool row's live state, redacted whatever the owner's setting. Beside
it are the ``kind`` and the ``status`` word (``failed`` included, which the top-level
fields do not tell) the engine gave the call, each ``null`` when it gave none and for a
row saved before they were kept. A call that never ended keeps the last status the engine
gave. The other ``crew_tool_data.FIELDS`` are always ``null`` here: no row keeps them, and
only the live stream gives them. A teammate is given none of ``crew_tool_data.FIELDS``
and no ``arguments`` or ``output`` (``crew_api_teammate.for_teammate``).

The ``user`` message that answered a Bot's decision card has ``crew.decision_card`` for the
machine owner (:func:`_decision_card`), whether or not that preview is on: it is the chat's
history. A teammate's item and an app's do not have it.

A file attached to a ``user`` message is given by its name, ``File: a.pdf`` or
``Image: shot.png``, and never by its path on this host
(``crew_api_chat_files.without_paths``).

Logs and audit rows carry ids, counts and ``found=yes/no/busy``; never a text.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from collections.abc import Iterable
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import (
    crew_api_chat_files,
    crew_api_chat_rows,
    crew_api_teammate,
    tab_waits,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_names import ID_PREFIX, ITEMS_PATH
from kiro_crew.dashboard.crew_api_conversation_lists import _page, _paging
from kiro_crew.dashboard.crew_api_conversations import audit
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_reads import _bad, _Invalid
from kiro_crew.dashboard.crew_tool_data import FIELDS, META_KEY, SAVED, saved_fields, shown_id
from kiro_crew.history import TranscriptBusy, TranscriptWithheld
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.superseded_steer_rows import hidden_superseded_steers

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
    rows: Iterable[tuple[dict[str, Any], Any]],
    wanted: str,
    owner_id: str,
    *,
    any_creator: bool = False,
) -> tuple[Any, bytes, str] | None:
    """The live slot, the id key and the history key of the listed chat whose id is
    *wanted*, else ``None``. *any_creator* for a teammate's read. Blocks: it reads the
    gateway secret and the owner's principal ids."""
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
    for row, slot in rows:
        if not crew_api_chat_rows.listed(
            row, slot, is_owner, shared=shared, any_creator=any_creator
        ):
            continue
        # Every listed chat is compared, so the time taken does not say which one matched.
        if hmac.compare_digest(crew_api_chat_rows.chat_id(key, row["history_key"]), wanted):
            found = (slot, key, row["history_key"])
    return found


def _seam(withhold: bool) -> dict[str, bool]:
    """The derivation seam's keyword for a read that does not withhold, else none."""
    return {} if withhold else {"withhold": False}


async def _transcript(state: Any, slot: Any, *, withhold: bool = True) -> list[dict[str, Any]]:
    """The chat's rows, as the dashboard's whole read gets them (``slot_detail``'s full
    reader): every chained file, the archived rows included, then the window rows not
    saved yet, after the reconciliation that read runs, and without the rows at or
    before a cron tab's display floor, which the dashboard does not show either. The
    loads run off the loop. *withhold* is the derivation seam's."""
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
        disk, _chain = await asyncio.to_thread(
            log.derive_messages_chained_full_with_keys, key, **_seam(withhold)
        )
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
    content = _content(row, owner)
    if role == "user" and isinstance(content, str):
        content = crew_api_chat_files.without_paths(content, row.get("meta"))
    text = _redacted(content, owner=owner, field=str(role))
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


def _decision_card(row: dict[str, Any], owner: bool) -> dict[str, Any] | None:
    """Which decision card the user's *row* answers, what was picked and who sent it, or
    ``None``. The person is the author the gateway stamped on the row, never a client."""
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        DECISION_CARD_FACE_META_KEY,
        DECISION_CARD_OPEN_META_KEY,
        queue_card_meta,
    )
    from kiro_crew.dashboard.decision_card_face import chosen_label
    from kiro_crew.dashboard.decision_cards_gate import DECLINED_ANSWER_ID, TYPED_ANSWER_ID
    from kiro_crew.shared_crew.attribution import message_author
    from kiro_crew.shared_crew.contracts import PrincipalKind

    meta = row.get("meta")
    card_id = next(iter(queue_card_meta(meta).values()), None)
    face = meta.get(DECISION_CARD_FACE_META_KEY) if isinstance(meta, dict) else None
    chosen = face.get("chosen") if isinstance(face, dict) else None
    if (
        row.get("role") != "user"
        or card_id is None
        or not isinstance(meta, dict)
        or not isinstance(face, dict)
        or not isinstance(chosen, str)
    ):
        return None
    action = {TYPED_ANSWER_ID: "reply", DECLINED_ANSWER_ID: "decline"}.get(chosen, "choose")
    author = message_author(meta)
    known = author.kind is not PrincipalKind.UNKNOWN
    return {
        "card_id": _redacted(card_id, owner=owner),
        "open_id": _redacted(meta.get(DECISION_CARD_OPEN_META_KEY), owner=owner),
        "title": _redacted(face.get("title"), owner=owner),
        "action": action,
        "answer_id": _redacted(chosen, owner=owner) if action == "choose" else None,
        "label": _redacted(chosen_label(meta), owner=owner) if action == "choose" else None,
        "answered_by": (
            {"id": author.id, "name": _redacted(author.display.name, owner=owner)}
            if known
            else None
        ),
    }


def _tool_text(value: object, owner: bool) -> str | None:
    return _redacted(value, owner=owner) if isinstance(value, str) else None


def _tool_item(row: dict[str, Any], owner: bool, teammate: bool = False) -> dict[str, Any]:
    from kiro_crew.tool_row_prefix import strip_tool_row_lead

    raw = row.get("meta")
    meta: dict[str, Any] = raw if isinstance(raw, dict) else {}
    server, name = meta.get("mcp_server"), meta.get("tool_name")
    title = strip_tool_row_lead(str(row.get("content") or ""))
    if teammate:
        # A shell call's title is its command; a teammate is not given arguments.
        title = crew_api_teammate.NO_NAME
    return {
        "type": "mcp_call",
        "server_label": (
            _redacted(server, owner=owner) if isinstance(server, str) and server else "builtin"
        ),
        "name": _redacted(name if isinstance(name, str) and name else title, owner=owner),
        "arguments": _tool_text(meta.get("input"), owner) or "",
        "output": _tool_text(meta.get("output"), owner),
        "error": None,
        # The opening row's: a later row of the call changes only arguments, output and
        # what the engine said of it.
        # The id is redacted whatever the owner's setting, as the stream and an approval
        # give it; the raw id still groups the call's rows in ``_items``.
        "crew": {
            "ts": _ts(row, owner),
            "tool_call_id": shown_id(_call_id(row)),
            **saved_fields(meta.get(META_KEY)),
        },
    }


def _call_id(row: dict[str, Any]) -> str:
    meta = row.get("meta")
    value = meta.get("tool_call_id") if isinstance(meta, dict) else None
    return value if isinstance(value, str) else ""


def _items(
    rows: list[dict[str, Any]],
    key: bytes,
    history_key: str,
    owner: bool = False,
    teammate: bool = False,
    grant: str = "",
) -> list[dict[str, Any]]:
    """The message and tool call items of *rows*, oldest first, their texts redacted for
    the owner's own dashboard session when *owner* (:func:`_redacted`); for an app's own
    chat, of the turns *grant* started only (``crew_api_app_chats.app_rows``). Blocks: it
    redacts every text."""
    from kiro_crew.crew_timeline import _opens_turn
    from kiro_crew.dashboard.crew_api_app_chats import app_rows
    from kiro_crew.tool_row_prefix import strip_tool_row_lead, tool_row_kind

    if grant:
        rows = app_rows(rows, grant)

    items: list[dict[str, Any]] = []
    calls: dict[str, dict[str, Any]] = {}
    superseded = hidden_superseded_steers(rows)

    def _id(prefix: str, row: dict[str, Any]) -> str:
        identity = f"{history_key}\n{_identity(row)}".encode("utf-8", "surrogatepass")
        return prefix + hmac.new(key, identity, hashlib.sha256).hexdigest()[:_ID_HEX]

    for index, row in enumerate(rows):
        if index in superseded:
            # The dashboard draws its text once, on the row of the turn that ran it.
            # The mark keeps the id a page could already have ended on (:func:`_visible`).
            items.append({"id": _id("msg_", row), "type": _HIDDEN})
            continue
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
                item = {"id": _id("mcp_", row), **_tool_item(row, owner, teammate), "error": error}
            elif call in calls:
                # The same call again (its result landed): what the newer row holds wins.
                newer = _tool_item(row, owner, teammate)
                calls[call].update({k: newer[k] for k in ("arguments", "output") if newer[k]})
                said = {k: newer["crew"][k] for k in SAVED if newer["crew"][k]}
                calls[call]["crew"].update(said)
                continue
            else:
                item = {"id": _id("mcp_", row), **_tool_item(row, owner, teammate)}
            if call:
                calls[call] = item
            items.append(item)
            continue
        if role not in ("user", "assistant"):
            continue
        message = _message(row, owner)
        if message is not None:
            if not (teammate or grant) and (card := _decision_card(row, owner)) is not None:
                message["crew"]["decision_card"] = card
            items.append({"id": _id("msg_", row), **message})
    return items


#: The ``type`` of the mark :func:`_items` leaves where a superseded steer row was.
_HIDDEN: Final = "superseded_steer"


def _visible(
    items: list[dict[str, Any]], newest_first: bool, after: str | None
) -> tuple[list[dict[str, Any]], str | None]:
    """*items* without the marks of superseded steer rows, and the cursor to read on
    from. A cursor naming a listed item stays, even when a mark has its id too. A
    cursor naming only a mark reads on from the nearest item before it in page order,
    or from the start: a page that ended on that row before its text ran again loses
    no item and repeats none. Only the whole list moves a cursor onto another item:
    a window :func:`_settles` accepts already lists the item the cursor names."""
    shown = [item for item in items if item.get("type") != _HIDDEN]
    if after is not None and all(item["id"] != after for item in shown):
        ordered = items[::-1] if newest_first else items
        ids = [item["id"] for item in ordered]
        # The oldest item first, the newest first: as ``_page`` picks among equal ids.
        at = ids.index(after) if after in ids else None
        if at is not None and ordered[at].get("type") == _HIDDEN:
            before = [item for item in ordered[:at] if item.get("type") != _HIDDEN]
            after = before[-1]["id"] if before else None
    return shown, after


def _within_budget(
    items: list[dict[str, Any]], limit: int, newest_first: bool, after: str | None
) -> dict[str, Any]:
    """The page of *items* :func:`_page` gives, cut to the slot detail page's byte budget.

    The cut falls before the item, after the first, that takes the page's serialized
    items past the budget, else at the page's end. ``after`` reads on after the first item
    with the id it names in page order, so when items follow the cut the page ends on an
    item whose id no item before it has: the last one up to the cut, else the first one
    past it, where the page passes the budget; a page none of whose items has such an id
    is not cut. An item is counted without ``crew_tool_data.FIELDS``, so what the engine
    said of a call never changes which items a page holds."""
    from kiro_crew.dashboard.chat_handlers import SLOT_DETAIL_PAGE_BYTE_BUDGET

    items, after = _visible(items, newest_first, after)
    page = _page(items, limit, newest_first, after)
    data = page["data"]
    ids = [item["id"] for item in (items[::-1] if newest_first else items)]
    seen = set(ids[: ids.index(after) + 1] if after is not None else [])
    cut, used = len(data), 0
    ends: list[int] = []
    for index, item in enumerate(data):
        if cut == len(data):
            crew = {k: v for k, v in item["crew"].items() if k not in FIELDS}
            used += len(json.dumps({**item, "crew": crew})) + 2
            if index and used > SLOT_DETAIL_PAGE_BYTE_BUDGET:
                cut = index
        # A page that ends on this item reads on right after it.
        if item["id"] not in seen:
            ends.append(index + 1)
        seen.add(item["id"])
    if cut == len(data) and not page["has_more"]:
        return page
    kept = max([n for n in ends if n <= cut] or ends[:1] or [len(data)])
    more = kept < len(data) or page["has_more"]
    return {**page, "data": data[:kept], "last_id": data[kept - 1]["id"], "has_more": more}


def _answer(
    items: list[dict[str, Any]],
    limit: int,
    newest_first: bool,
    after: str | None,
    *,
    teammate: bool,
) -> dict[str, Any]:
    """The page of *items* (:func:`_within_budget`), as a teammate is given it when
    *teammate*."""
    if teammate:
        items = crew_api_teammate.for_teammate(items)
    return _within_budget(items, limit, newest_first, after)


def _not_found(request: web.Request) -> web.Response:
    return contract_error(404, "not_found", "no such chat", request_id_for(request))


async def _list_items(request: web.Request) -> web.Response:
    from kiro_crew.dashboard.crew_api_app_chats import caller_grant

    grant = caller_grant(request)
    denied = None if grant else await crew_api_teammate.chat_reader_refusal(request, OPERATION)
    if denied is not None:
        return denied
    teammate = crew_api_teammate.is_teammate(request)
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
        owner_id = str(getattr(state, "owner_id", "") or "")

        async def _listed_chat() -> tuple[Any, bytes, str] | None:
            if grant:
                from kiro_crew.dashboard.crew_api_chat_stream_route import _find as _own

                own = await _own(state, wanted, grant)
                return None if own is None else (own[1], own[2].key, own[0]["history_key"])
            # The live slots' minimal rows: listed() judges the same fields
            # the chat list's rows carry, without serializing every chat.
            def _lookup() -> tuple[Any, bytes, str] | None:
                return _find(
                    list(crew_api_chat_rows.live_minimal_rows(state)),
                    wanted,
                    owner_id,
                    any_creator=teammate,
                )

            return await asyncio.to_thread(_lookup)

        found, loading = await tab_waits.crew_api_find(request, _listed_chat)
        if loading is not None:
            return loading
        items: list[dict[str, Any]] | str | None = None
        if found is not None:
            items = await _read(
                state,
                *found,
                owner=_owner_own_dashboard(request),
                page=(limit, newest_first, after),
                teammate=teammate,
                grant=grant,
            )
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
        # Off the loop: both pass over every item, and only this request holds them.
        body = await asyncio.to_thread(
            _answer, items, limit, newest_first, after, teammate=teammate
        )
        return web.json_response(body)
    except _Invalid as invalid:
        return _bad(request, str(invalid))


#: The newest-row windows a page is first read from, smallest first. A window that
#: cannot settle the page is followed by the next, and the last by the whole read.
_WINDOW_ROWS: Final = (400, 1600, 6400)

#: A page: ``limit``, ``newest_first`` and ``after``, as ``_paging`` reads them.
Paging = tuple[int, bool, "str | None"]


async def _newest_rows(
    state: Any, slot: Any, want: int, *, withhold: bool = True
) -> tuple[list[dict[str, Any]], bool] | None:
    """The newest *want* rows of the transcript :func:`_transcript` reads, and whether
    they are all of it; ``None`` when only the whole read can tell.

    The rows are the page the dashboard's own bounded read composes for the chat
    (``slot_detail._bounded_slot_page``: the durable rows from the newest file pages,
    the window rows not saved yet), read under the derivation seam's chain fence
    (``derive_within_chain``), so a restricted line is refused as the whole read
    refuses it. A cron tab (its display floor), a chat with no log, a window not
    loaded, a transcript with archived rows (or whose archived rows cannot be counted),
    a chain that grew past the one the fence validated, and every case the
    bounded read hands to its full reader answer ``None``. *withhold* is the derivation
    seam's."""
    from kiro_crew.dashboard import archived_prefix
    from kiro_crew.dashboard.chat_handlers import (
        _bounded_slot_page,
        _durable_prefix_counter,
        _snapshot_slot_window,
    )
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    log = getattr(state, "conversation_log", None)
    key = slot_history_key(slot)
    if log is None or key.startswith("cron:") or getattr(slot, "window_pending", False) is True:
        return None
    snapshot = _snapshot_slot_window(slot)

    def _within(validated: tuple[str, ...]) -> None:
        # The page reader resolves the chain itself: a chain that grew past the one
        # the fence validated is refused, before and after the read.
        if not set(log.chained_keys(key) or [key]) <= set(validated):
            raise TranscriptBusy("the chain changed while it was being read")

    def _read(validated: tuple[str, ...]) -> tuple[list[dict[str, Any]], bool] | None:
        # The archived rows are counted inside the chain fence too, so no line is read
        # before it is validated. shortcut: a rotated chat is read whole, because the
        # whole read matches its window against the archive's rows too and the bounded
        # page does not; upgrade when the two index the window the same way.
        if archived_prefix.count(log, key) != 0:
            return None
        _within(validated)
        rows, _total, more, _start, _plan = _bounded_slot_page(
            log,
            slot,
            key,
            limit=want,
            before=None,
            snapshot=snapshot,
            durable_prefix_count=_durable_prefix_counter(slot),
        )
        _within(validated)
        return rows, not more

    try:
        result = await asyncio.to_thread(log.derive_within_chain, key, _read, **_seam(withhold))
        if result is not None:
            old_count, old_window = snapshot
            new_count, new_window = _snapshot_slot_window(slot)
            # Streaming chunks append rows, so the old window still gives a valid
            # snapshot. Reject rewrites and trims so discarded rows stay discarded.
            if new_count != old_count or new_window[: len(old_window)] != old_window:
                return None
        return result
    except (TranscriptBusy, TranscriptWithheld):
        raise
    except Exception as exc:
        # The bounded read's own hand-overs (a prefix mismatch, a revision that moved,
        # a window that does not start on disk), an archive directory that cannot be
        # listed, or a log with no paging index: the whole read answers instead.
        logger.debug("Crew API chat items: window read handed over: %s", type(exc).__name__)
        return None


def _settles(items: list[dict[str, Any]], page: Paging) -> bool:
    """Whether *page* of *items* (the newest items of a longer list, oldest first) is
    the page the whole list gives: the same items and the same ``has_more``."""
    limit, newest_first, after = page
    # The cursor as sent: one that names only a mark is not in ``ids`` below, so the
    # read widens until it is whole (:func:`_visible`).
    items = [item for item in items if item.get("type") != _HIDDEN]
    ordered = items[::-1] if newest_first else items
    if after is None:
        # Oldest first from the start needs the oldest item; newest first needs one
        # item past the page, so that has_more is true on both.
        return newest_first and len(ordered) > limit
    if not newest_first:
        # Oldest first, the whole read takes the OLDEST item with the cursor's id, and
        # an older one may sit before the window (an id a caller sent twice).
        return False
    ids = [item["id"] for item in ordered]
    if after not in ids:
        return False
    # Newest first, both reads take the newest item with the cursor's id.
    return len(ordered) - ids.index(after) - 1 > limit


async def _window_items(
    state: Any,
    slot: Any,
    key: bytes,
    history_key: str,
    owner: bool,
    start: tuple[int, str] | None,
    page: Paging,
    *,
    teammate: bool = False,
    grant: str = "",
    withhold: bool = True,
) -> list[dict[str, Any]] | None:
    """Items whose *page* is the page of the whole transcript's items, read from its
    newest rows only, or ``None`` when no window settles it.

    A window that is not the whole transcript is cut at its first turn opener, so a
    tool call's rows are all there (a call never crosses a turn), and every item it
    gives is the item the whole read gives: an item's id, place and texts depend only
    on its own turn's rows, and whether a superseded steer is hidden only on the rows
    after it (:func:`hidden_superseded_steers`), which every window holding it holds."""
    from kiro_crew.crew_timeline import _opens_turn
    from kiro_crew.dashboard.state import load_window_off_loop

    # shortcut: an oldest-first page reads the whole transcript, because a window of
    # the oldest rows cannot tell a steer whose successor lies past it from one whose
    # successor a fork dropped; upgrade when the successor can be looked up.
    if not page[1]:
        return None
    # As the whole read starts: the window loaded. No reconciliation: the bounded page
    # reads the disk rows past the window itself, as slot detail's page does.
    await load_window_off_loop(slot)
    # One read of the largest window; the smaller cuts are tried on those same rows,
    # so a page that needs more rows reads nothing twice.
    got = await _newest_rows(state, slot, _WINDOW_ROWS[-1], **_seam(withhold))
    if got is None:
        return None
    read, whole = got
    for want in _WINDOW_ROWS:
        all_rows = whole and want >= len(read)
        rows = read if all_rows else read[-want:]
        if not all_rows:
            opener = next(
                (
                    i
                    for i, row in enumerate(rows)
                    if _opens_turn(
                        row.get("role"), m if isinstance(m := row.get("meta"), dict) else {}
                    )
                ),
                None,
            )
            if opener is None:
                continue
            rows = rows[opener:]
        finished = _finished(rows, start)
        if finished is None:
            if all_rows:
                return None
            continue
        items = await asyncio.to_thread(_items, finished, key, history_key, owner, teammate, grant)
        if all_rows or _settles(items, page):
            return items
    return None


async def _read(
    state: Any,
    slot: Any,
    key: bytes,
    history_key: str,
    *,
    owner: bool = False,
    page: Paging | None = None,
    teammate: bool = False,
    grant: str = "",
) -> list[dict[str, Any]] | str:
    """The items of *slot*'s finished turns, or :data:`BUSY` when the running turn's
    rows cannot be told apart. With *page*, the newest rows are read first
    (:func:`_window_items`) and the whole transcript only when they cannot settle
    the page. The loads and the redaction run off the loop."""
    if _held(slot):
        return BUSY
    generation = getattr(slot, "_turn_generation", 0)
    start = _turn_start(state, slot)
    from kiro_crew.dashboard.crew_api_app_chats import door_grant

    # An app reads its own chat whatever the grant's memory setting: the setting governs
    # what the Bot's memory, search and consolidation take from it, not the app's view.
    withhold = not grant or door_grant(slot) != grant
    items = (
        await _window_items(
            state,
            slot,
            key,
            history_key,
            owner,
            start,
            page,
            teammate=teammate,
            grant=grant,
            withhold=withhold,
        )
        if page is not None
        else None
    )
    rows = await _transcript(state, slot, **_seam(withhold)) if items is None else []
    # A turn that starts or ends during the read moves the place its rows begin.
    if (
        _held(slot)
        or getattr(slot, "_turn_generation", 0) != generation
        or _turn_start(state, slot) != start
    ):
        return BUSY
    if items is not None:
        return items
    finished = _finished(rows, start)
    if finished is None:
        return BUSY
    if grant:
        return await asyncio.to_thread(
            _app_items, finished, key, history_key, owner, teammate, grant, page
        )
    return await asyncio.to_thread(_items, finished, key, history_key, owner, teammate, grant)


def _app_items(
    rows: list[dict[str, Any]],
    key: bytes,
    history_key: str,
    owner: bool,
    teammate: bool,
    grant: str,
    page: Paging | None,
) -> list[dict[str, Any]]:
    """:func:`_items` of *rows* for *grant*, the turns it started only. A newest-first
    *page* is first given from the newest of those turns, as :func:`_window_items` gives
    it, so an app's page costs the rows of its own newest turns. Blocks."""
    from kiro_crew.crew_timeline import _opens_turn
    from kiro_crew.dashboard.crew_api_app_chats import app_rows

    def opens(row: dict[str, Any]) -> bool:
        meta = row.get("meta")
        return _opens_turn(row.get("role"), meta if isinstance(meta, dict) else {})

    mine = app_rows(rows, grant)
    wants = _WINDOW_ROWS if page is not None and page[1] else ()
    for want in (want for want in wants if want < len(mine)):
        cut = mine[-want:]
        opener = next((i for i, row in enumerate(cut) if opens(row)), None)
        if opener is not None and page is not None:
            items = _items(cut[opener:], key, history_key, owner, teammate)
            if _settles(items, page):
                return items
    return _items(mine, key, history_key, owner, teammate)


#: GET /v1/crew/chats/{chat_id}/items. The owner gate judges every caller; an app reads
#: its own chats only, any other caller is the machine owner or a teammate.
api_chat_items = owner_route(_list_items, OPERATION, app_route=("GET", ITEMS_PATH))
