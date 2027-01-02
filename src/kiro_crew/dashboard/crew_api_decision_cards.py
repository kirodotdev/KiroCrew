"""The host owner's open decision cards without a dashboard: list, read, pictures, answer.

Handlers for ``GET /v1/crew/owner/decision-cards``, ``GET …/{card_id}``,
``GET …/{card_id}/pictures/{name}`` and ``POST …/{card_id}/answer``, served only through
:func:`kiro_crew.dashboard.crew_api_owner.owner_route` and only to the host owner: a Shared
Crew teammate, an app credential, a remote owner credential and an internal caller get 403
``owner_only`` before a card is read. While the ``decision_cards`` Feature Preview is off the
owner gets 422 ``capability_unavailable`` and the card store is not loaded.

These are the cards a Bot asks its owner with (``decision_cards``), not the change cards of
``/v1/crew/owner/cards`` and not a tool approval.

A list and a read come from the store in memory and open no chat file. A draft, which only
its Bot sees, answers as a card that does not exist. The chat a card names is the ``chat_`` id
``GET /v1/crew/chats`` gives; a card is listed also while that chat is not open.

An answer takes the path the dashboard's takes: ``POST /api/chat`` with
``origin: "decision_card"``, called in this process on a clone of the request that keeps the
caller's identity (as ``crew_api_chat_send`` sends a message), so one place decides who wins,
what is sent and what is saved. Two things come before it: the Bot's chat is opened when it is
not, and an answer marked ``final`` needs ``confirm_final``.

No log line or audit row holds a card's text or an answer, and every answer of these routes
is ``Cache-Control: no-store``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import decision_cards_gate
from kiro_crew.dashboard.crew_api_chat_when_busy import CHOICES, STEER
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_questions import _error, _no_store
from kiro_crew.dashboard.handlers._shared import read_bounded_json

logger = logging.getLogger(__name__)

LIST_OPERATION: Final = "crew_api.decision_cards.list"
READ_OPERATION: Final = "crew_api.decision_cards.read"
PICTURE_OPERATION: Final = "crew_api.decision_cards.picture"
ANSWER_OPERATION: Final = "crew_api.decision_cards.answer"

LIMIT_DEFAULT: Final = 20
LIMIT_MAX: Final = 100
#: The largest answer body: the bound of a chat message's (``crew_api_chat_send.BODY_MAX``).
BODY_MAX: Final = 1024 * 1024

CHOOSE: Final = "choose"
REPLY: Final = "reply"
DECLINE: Final = "decline"
#: The one field each action takes besides the fields every answer has.
_ACTIONS: Final = {CHOOSE: "answer_id", REPLY: "text", DECLINE: ""}
#: What ``reply`` and ``decline`` are sent as. No answer of a card has one of these ids.
_RESERVED_IDS: Final = (
    decision_cards_gate.TYPED_ANSWER_ID,
    decision_cards_gate.DECLINED_ANSWER_ID,
)
_COMMON: Final = frozenset({"chat", "open_id", "action", "confirm_final", "when_busy"})
#: What of a stored answer a client is given, each only when the answer has it.
_ANSWER_TEXTS: Final = ("effect", "hint")
#: What of a card is given as it is stored, each only when the card has it.
_AS_STORED: Final = ("subtitle", "chart", "big", "look")


def _unknown() -> web.Response:
    return _error(404, "decision_card_not_found", "this card is not open")


def _answering() -> web.Response:
    return _error(409, "decision_card_answering", "this card is being answered")


async def _store_or_refusal(request: web.Request, operation: str) -> Any:
    """The loaded card store for the host owner, or the refusal: who asks is settled before
    the preview is read, and the preview before the store module is loaded."""
    if (denied := await _host_owner_refusal(request, operation)) is not None:
        return denied
    if not await asyncio.to_thread(decision_cards_gate.enabled):
        return _preview_off()
    from kiro_crew.dashboard import decision_cards

    try:
        return await decision_cards.ready(request.app["state"])
    except decision_cards.CardError:
        return _error(503, "instance_unavailable", "the decision cards cannot be read right now")


def _preview_off() -> web.Response:
    return _error(422, "capability_unavailable", "decision cards are turned off on this Kiro Crew")


async def _id_key() -> bytes:
    from kiro_crew.dashboard.crew_api_chat_rows import id_key
    from kiro_crew.dashboard.token_secret import _get_secret

    return id_key(await asyncio.to_thread(_get_secret))


def _chat(key: bytes, rec: dict[str, Any]) -> str:
    from kiro_crew.dashboard.crew_api_chat_rows import chat_id

    return chat_id(key, str(rec.get("session_key") or ""))


def _card(rec: dict[str, Any], key: bytes) -> dict[str, Any]:
    """*rec* in the contract's ``DecisionCard`` shape."""
    pictures = (rec.get("media") or {}).get("pictures") or {}
    answers = []
    for one in rec["answers"]:
        answers.append(
            {
                "id": one["id"],
                "label": one["label"],
                "recommended": one.get("recommended") is True,
                "final": one.get("final") is True,
                "has_picture": one["id"] in pictures,
                **{k: one[k] for k in _ANSWER_TEXTS if one.get(k)},
            }
        )
    card = {
        "id": rec["card_id"],
        "object": "decision_card",
        "open_id": str(rec.get("open_id") or ""),
        "chat": _chat(key, rec),
        "bot": rec["owner_name"],
        "kind": rec["kind"],
        "title": rec["title"],
        "answers": answers,
        "has_page": bool(rec.get("body_html")),
        "created_at": int(rec["created"]),
        "expires_at": int(rec["expires"]),
        **{k: rec[k] for k in _AS_STORED if rec.get(k)},
    }
    if rec.get("images"):
        card["images"] = [
            {"name": i["file"], **{k: v for k, v in i.items() if k != "file"}}
            for i in rec["images"]
        ]
    return card


def _drawings(rec: dict[str, Any]) -> dict[str, Any]:
    """What one card's read adds: its page, its backdrop and its answers' pictures."""
    from kiro_crew.dashboard.decision_card_document import whole_page
    from kiro_crew.dashboard.decision_card_images import REF

    media = rec.get("media") or {}
    out: dict[str, Any] = {}
    if rec.get("body_html"):
        out["page"] = {"html": whole_page(rec), "drawn": bool(rec.get("drawn"))}
    if media.get("art"):
        out["art"] = media["art"]
    if media.get("pictures"):
        out["answer_pictures"] = {
            answer: {"name": p[len(REF) :]} if p.startswith(REF) else {"data_url": p}
            for answer, p in media["pictures"].items()
        }
    return out


async def list_cards(request: web.Request) -> web.Response:
    """The open cards of every Bot, oldest first."""
    store = await _store_or_refusal(request, LIST_OPERATION)
    if isinstance(store, web.Response):
        return store
    raw_limit = request.query.get("limit", str(LIMIT_DEFAULT))
    if len(raw_limit) > len(str(LIMIT_MAX)) or not (
        raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= LIMIT_MAX
    ):
        return _error(400, "invalid_request", f"limit must be 1 to {LIMIT_MAX}")
    key = await _id_key()
    records = store.open_records()
    if "after" in request.query:
        ids = [rec["card_id"] for rec in records]
        if request.query["after"] not in ids:
            return _error(400, "invalid_request", "after names no card in this list")
        records = records[ids.index(request.query["after"]) + 1 :]
    limit = int(raw_limit)
    data = [_card(rec, key) for rec in records[:limit]]
    return web.json_response(
        {
            "object": "list",
            "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": len(records) > limit,
        }
    )


def _shown(store: Any, card_id: str) -> dict[str, Any] | None:
    """The record of *card_id*, open or being answered. A draft is no card here."""
    from kiro_crew.dashboard.decision_cards import STATUS_DRAFT

    rec = store.get_shown(card_id)
    return None if rec is None or rec["status"] == STATUS_DRAFT else rec


def _open_or_refusal(store: Any, card_id: str) -> Any:
    from kiro_crew.dashboard.decision_cards import STATUS_OPEN

    rec = _shown(store, card_id)
    if rec is None:
        return _unknown()
    return rec if rec["status"] == STATUS_OPEN else _answering()


async def read_card(request: web.Request) -> web.Response:
    """One open card with its page and its drawings."""
    store = await _store_or_refusal(request, READ_OPERATION)
    if isinstance(store, web.Response):
        return store
    key = await _id_key()
    rec = _open_or_refusal(store, request.match_info["card_id"])
    if isinstance(rec, web.Response):
        return rec
    return web.json_response({**_card(rec, key), **_drawings(rec)})


async def read_picture(request: web.Request) -> web.StreamResponse:
    """One picture file the open card names, and no other file."""
    store = await _store_or_refusal(request, PICTURE_OPERATION)
    if isinstance(store, web.Response):
        return store
    from kiro_crew.dashboard import decision_card_images

    rec = _open_or_refusal(store, request.match_info["card_id"])
    if isinstance(rec, web.Response):
        return rec
    name = request.match_info["name"]
    folder = store.pictures.folder if name in decision_card_images.files_of(rec) else None
    return await decision_card_images.reply(folder, name)


# ── the answer ──


def _body_fault(body: dict[str, Any]) -> str | None:
    """What is wrong with an answer's *body*, or ``None``."""
    action = body.get("action")
    if not isinstance(action, str) or action not in _ACTIONS:
        return f"action must be one of {', '.join(_ACTIONS)}"
    own = _ACTIONS[action]
    takes = _COMMON | ({own} if own else set())
    if not set(body) <= takes:
        return f"{action} takes {', '.join(sorted(takes))}"
    for name in ("chat", "open_id", *([own] if own else [])):
        if not isinstance(body.get(name), str) or not body[name].strip():
            return f"{name} must be a text that is not empty"
    if not isinstance(body.get("confirm_final", False), bool):
        return "confirm_final must be true or false"
    if body.get("when_busy", STEER) not in CHOICES:
        return f"when_busy must be one of {', '.join(CHOICES)}"
    return None


def _answer_id(body: dict[str, Any]) -> str:
    """The answer id ``POST /api/chat`` knows *body*'s answer by."""
    if body["action"] == REPLY:
        return decision_cards_gate.TYPED_ANSWER_ID
    if body["action"] == DECLINE:
        return decision_cards_gate.DECLINED_ANSWER_ID
    return body["answer_id"]  # type: ignore[no-any-return]


def _slot_key_of(state: Any, key: bytes, chat: str) -> str | None:
    """The live Bot chat whose ``chat_`` id is *chat*: where a card that has left the store
    left its answer."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.dashboard.crew_api_chat_rows import chat_id
    from kiro_crew.members import DM_SLOT_MODE

    for slot in list(state._slots.values()):
        if slot.mode == DM_SLOT_MODE and chat_id(key, str(slot_history_key(slot) or "")) == chat:
            return str(slot.key)
    return None


async def _open_chat(request: web.Request, rec: dict[str, Any]) -> web.Response | None:
    """Open the chat of the open card *rec* as the dashboard's page does before it answers,
    but make none: the chat that asked is on disk, or was deleted and its card goes with it.
    ``None`` once it is open, else the refusal."""
    from kiro_crew.dashboard import decision_cards, goal_reminder
    from kiro_crew.dashboard.handlers.members import open_member_thread
    from kiro_crew.dashboard.state import SlotOrigin
    from kiro_crew.members import member_slug

    state = request.app["state"]
    if rec["slot"] in state._slots:
        return None
    try:
        slug = await asyncio.to_thread(member_slug, rec["owner_name"])
    except ValueError:
        return _unknown()
    deleted = await decision_cards.gone_with_its_chat(state, rec)
    if deleted:
        return _unknown()
    if deleted is False:
        await goal_reminder._load_thread(state, rec["slot"])
    answer = await open_member_thread(
        state,
        slug,
        caller=str(request.get("user") or "owner"),
        origin=SlotOrigin.USER,
        refuse_new=lambda: _error(
            503, "instance_unavailable", "the chat of this card cannot be read right now"
        ),
    )
    if answer.status == 200:
        # Another chat under this Bot's name is not the one that asked.
        return None if rec["slot"] in state._slots else _unknown()
    return _unknown() if answer.status == 404 else answer


async def _through_the_dashboard(
    template: web.Request, slot_key: str, card_id: str, body: dict[str, Any]
) -> web.StreamResponse:
    """Send the answer as the dashboard does, on a clone of the caller's request."""
    from kiro_crew.dashboard.chat_handlers import api_chat
    from kiro_crew.dashboard.crew_api_idempotency import HEADER
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload

    sent: dict[str, Any] = {
        "slot": slot_key,
        "message": body.get("text", ""),
        "origin": decision_cards_gate.ANSWER_ORIGIN,
        "decision": {
            "card_id": card_id,
            "answer_id": _answer_id(body),
            "open_id": body["open_id"],
        },
    }
    if body.get("when_busy", STEER) == STEER:
        sent["steer"] = True
    raw = json.dumps(sent).encode()
    # That path refuses an answer with a key: the card itself lets one answer through.
    dropped = {"content-length", "content-type", HEADER.lower()}
    sub = template.clone(
        rel_url="/api/chat?ws=1",
        headers={
            **{k: v for k, v in template.headers.items() if k.lower() not in dropped},
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        },
        # As ``crew_api_chat_send`` does: a clone reads the peer address off the socket again.
        remote=template.remote or "",
    )
    sub[decision_cards_gate.ANSWER_UNCONFIRMED_KEY] = body.get("confirm_final") is not True
    _replay_payload(sub, raw)
    return await api_chat(sub)


def _parsed(response: web.StreamResponse) -> dict[str, Any]:
    try:
        parsed = json.loads(getattr(response, "body", b"") or b"")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _unconfirmed(rec: dict[str, Any], body: dict[str, Any]) -> bool:
    """Whether *body* is a final answer to *rec* without ``confirm_final``. Asked here of a
    card that is open, before its chat is opened; the send asks it again of the open it
    reserves (``ANSWER_UNCONFIRMED_KEY``), since the card may be taken and come back."""
    from kiro_crew.dashboard.decision_cards import is_final

    return body.get("confirm_final") is not True and is_final(rec, body.get("answer_id"))


async def _answer(request: web.Request, template: web.Request, store: Any) -> web.StreamResponse:
    body, refused = await read_bounded_json(request, max_bytes=BODY_MAX)
    if refused is not None:
        if refused.status == 400:
            return _error(400, "invalid_request", "the body must be a JSON object")
        return refused  # 413 or 415, with its code
    assert body is not None
    if (fault := _body_fault(body)) is not None:
        return _error(400, "invalid_request", fault)
    if body.get("answer_id") in _RESERVED_IDS:
        return _error(400, "decision_answer_invalid", "no such answer on this card")
    state, card_id = request.app["state"], request.match_info["card_id"]
    key = await _id_key()
    if store.unsaved(card_id):
        # An answer or a withdrawal is being written. If that fails the card is open again,
        # and its chat may have to be opened.
        async with store.open_lock:
            pass
    rec = store.get_shown(card_id)
    if rec is not None:
        if _shown(store, card_id) is None or body["chat"] != _chat(key, rec):
            return _unknown()
        # An earlier open of the card opens no chat: the send finds the answer it got, if any.
        if store.get_open(card_id) is not None and rec.get("open_id") == body["open_id"]:
            if _unconfirmed(rec, body):
                return _error(
                    400,
                    decision_cards_gate.CODE_FINAL_UNCONFIRMED,
                    decision_cards_gate.FINAL_UNCONFIRMED,
                )
            if (not_open := await _open_chat(request, rec)) is not None:
                return not_open
        slot_key = rec["slot"]
    else:
        slot_key = _slot_key_of(state, key, body["chat"])
        if slot_key is None:
            return _unknown()
    response = await _through_the_dashboard(template, slot_key, card_id, body)
    said = _parsed(response)
    if response.status >= 400:
        if said.get("code") == decision_cards_gate.CODE_PREVIEW_OFF:
            return _preview_off()
        return response
    return web.json_response(
        {
            "object": "decision_card.answer",
            "card_id": card_id,
            "state": "answered",
            "already": said.get("already") is True,
        }
    )


async def answer_card(request: web.Request) -> web.StreamResponse:
    """Answer one open card. The first answer wins, from here or from the dashboard."""
    # Before the body is read: aiohttp clones no request whose body was.
    template = request.clone(remote=request.remote or "")
    store = await _store_or_refusal(request, ANSWER_OPERATION)
    if isinstance(store, web.Response):
        return store
    response = await _answer(request, template, store)
    await _audit(request, response)
    return response


async def _audit(request: web.Request, response: web.StreamResponse) -> None:
    from kiro_crew.dashboard.decision_cards import valid_card_id

    caller, card_id = str(request["user"]), request.match_info["card_id"]
    named = card_id if valid_card_id(card_id) else "invalid"
    error = str(_parsed(response).get("code") or "") if response.status >= 400 else ""

    def write() -> None:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=ANSWER_OPERATION,
            outcome="denied" if error else "allowed",
            source="crew-api",
            resources=f"decision_card={named}",
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("Decision card API audit failed")


api_list_decision_cards = _no_store(owner_route(list_cards, LIST_OPERATION))
api_read_decision_card = _no_store(owner_route(read_card, READ_OPERATION))
api_read_decision_card_picture = _no_store(owner_route(read_picture, PICTURE_OPERATION))
api_answer_decision_card = _no_store(owner_route(answer_card, ANSWER_OPERATION))
