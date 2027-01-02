"""Decision-card routes: the Bot opens and withdraws, the owner's dashboard reads.

``POST /api/agent-decision/open`` / ``POST /api/agent-decision/{card_id}/withdraw``
    Machine routes for a Bot's own decision cards. Strict internal paths: the caller
    is the session the transport attests, and the card goes to that session's own
    crewmate DM thread. Nothing else can name a thread.

``GET /api/decision-cards``
    The open cards of every Bot, for the owner's dashboard. Also pushed as
    ``decision_cards_changed`` over the owner sockets whenever the list changes.

``GET /api/decision-cards/recent``
    The cards answered last, from every Bot's own chat: the question, the answer and where
    it stands. Read from the chats at each call; nothing is kept for it.

``GET /api/decision-cards/{card_id}/frame``
    What the card's Bot drew, as checked and redacted at open: ``{html, art, pictures}``,
    each only when the card has it. The dashboard draws a plain page itself, a drawn one in
    a locked frame, and a picture as an image.

``GET /api/decision-cards/{card_id}/picture/{name}``
    One of the pictures that card names, as the gateway wrote it at open.

While the ``decision_cards`` Feature Preview is off (the default), every route here
answers ``404 decision_cards_preview_off`` before the store is read.

The answer is not a route here: it is ``POST /api/chat`` with ``origin:
"decision_card"`` (:mod:`kiro_crew.dashboard.decision_cards`), so it goes through
the one send path every chat message takes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import decision_cards_gate
from kiro_crew.dashboard.app_token_refusal import app_token_refusal
from kiro_crew.dashboard.chat_utils import dashboard_slot_key
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.member_memory_auth import session_key_is_attested
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def _audit(
    request: web.Request, operation: str, outcome: str, caller: str, error: str = ""
) -> None:
    try:
        sel().log_api_access(
            caller=caller or str(request.get("user") or "anonymous"),
            operation=operation,
            outcome=outcome,
            source="decision_cards",
            resources="/api/decision-cards",
            error=error,
        )
    except Exception:
        logger.warning("SEL audit failed for decision cards", exc_info=True)


def _owner_refusal(request: web.Request, operation: str) -> web.Response | None:
    """The owner's dashboard only, a Shared Crew teammate included, as card sends are."""
    if request.get("app", ""):
        _audit(request, operation, "denied", "", "app_token_forbidden")
        return app_token_refusal(
            "read the owner's decision cards", "The owner answers them on the dashboard."
        )
    if not is_owner_dashboard_request(request):
        _audit(request, operation, "denied", "", "owner_only")
        return web.json_response(
            {"error": "only the owner's dashboard reads decision cards", "code": "owner_only"},
            status=403,
        )
    return None


async def _caller_thread(
    request: web.Request, operation: str
) -> tuple[str, str, str] | web.Response:
    """``(session_key, slot_key, bot)`` of the attested crewmate DM session, or a refusal."""
    from kiro_crew.members import member_identity_for_session

    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = (
        request.get("internal_auth") is True
        and bool(session_key)
        and await asyncio.to_thread(session_key_is_attested, request, session_key)
    )
    if not attested:
        _audit(request, operation, "denied", session_key, "session_unattested")
        return web.json_response(
            {"error": "caller session is not attested", "code": "session_unattested"}, status=403
        )
    identity = await asyncio.to_thread(member_identity_for_session, session_key)
    slot_key = dashboard_slot_key(session_key)
    state = request.app["state"]
    slot = (getattr(state, "_slots", None) or {}).get(slot_key)
    if identity is None or slot is None or getattr(slot, "agent", "") != identity["name"]:
        _audit(request, operation, "denied", session_key, "not_a_bot_thread")
        return web.json_response(
            {
                "error": "decision cards come only from a Bot's own chat with the owner",
                "code": "not_a_bot_thread",
            },
            status=403,
        )
    return session_key, slot_key, identity["name"]


async def _json_body(request: web.Request) -> dict[str, Any] | web.Response:
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_body"}, status=400
        )
    return body


async def _preview_off() -> web.Response | None:
    """The refusal while the Decision cards preview is off, before anything is read.

    The store module (``decision_cards``) is imported by each handler only past this
    check, so a request with the preview off never loads it.
    """
    if await asyncio.to_thread(decision_cards_gate.enabled):
        return None
    return decision_cards_gate.preview_off()


async def _page_look(bot: str) -> dict[str, Any] | None:
    """The colours of *bot*'s own Dashboard page, for a card that names none, or None."""
    from kiro_crew.dashboard.decision_card_look import panel_look
    from kiro_crew.dashboard.widget_snapshot import package_in_force
    from kiro_crew.members import member_slug

    try:
        package, _version = await package_in_force(await asyncio.to_thread(member_slug, bot), bot)
        return panel_look(package)
    except Exception:
        # The card opens in the dashboard's colours: a page that cannot be read is no fault
        # of the question.
        logger.debug("decision card: %r's page could not be read", bot, exc_info=True)
        return None


async def _taken(
    bot: str, fields: dict[str, Any], files: dict[str, bytes]
) -> tuple[Any, dict[str, int]] | None:
    """The picture of the card *fields* and *files* make and its drawing's measures, or None.

    None is no fault of the card: no browser this gateway may run, a machine short of memory,
    or a picture that took too long. The card then opens unmeasured, and scrolls if it is tall.
    """
    from kiro_crew import dashboard_verify
    from kiro_crew.dashboard import decision_card_images, decision_card_picture

    try:
        image, drawing = await asyncio.wait_for(
            asyncio.to_thread(
                lambda: decision_card_picture.take(bot, decision_card_images.inline(fields, files))
            ),
            timeout=dashboard_verify.REPLY_SECONDS,
        )
    except Exception:
        logger.warning("decision card: no picture first", exc_info=True)
        return None
    if not image.png:
        logger.info("decision card: no picture first: %s", image.reason)
        return None
    return image, drawing


async def _spooled(bot: str, image: Any, drawing: dict[str, int]) -> dict[str, Any] | None:
    """*image* as a file its Bot can open: ``{path, width, height, drawing}``, or None when it
    cannot be written. The card then opens without it."""
    from kiro_crew.dashboard.handlers.agent_panel import spool_png
    from kiro_crew.members import member_slug

    try:
        slug = await asyncio.to_thread(member_slug, bot)
        path = await asyncio.to_thread(spool_png, slug, image.png)
    except Exception:
        logger.warning("decision card: its picture could not be written", exc_info=True)
        return None
    return {"path": path, "width": image.width, "height": image.height, "drawing": drawing}


async def _checked_open(
    store: Any, body: dict[str, Any], files: dict[str, bytes]
) -> dict[str, Any]:
    """``decision_cards.validate_open`` on a thread, in turn when *body* brings pictures."""
    from kiro_crew.dashboard import decision_card_images, decision_cards
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.executors import image_executor

    if not decision_card_images.brings_files(body):
        return await asyncio.to_thread(decision_cards.validate_open, body, files)
    try:
        async with store.pictures.turn():
            # To its end even when the request is dropped: the thread goes on, and the next
            # card's pictures must not be unpacked beside it.
            return await run_to_completion(
                asyncio.get_running_loop().run_in_executor(
                    image_executor(), decision_cards.validate_open, body, files
                )
            )
    except TimeoutError:
        raise decision_cards.CardError(
            503,
            "checkpoint_failed",
            "the pictures of other cards are still being read. Send this card again in a minute",
        ) from None


async def api_agent_decision_open(request: web.Request) -> web.Response:
    """POST /api/agent-decision/open — open a card in the caller's own Bot thread.

    Body: the card (``kind``, ``title``, ``answers`` ...) and an optional 32-hex
    ``card_id`` that makes a retried open idempotent. Responds ``{card_id}``.

    With ``preview: true`` a card its Bot drew is saved as a draft first, which the person is
    not shown, and the reply has its picture too (``draft``: :func:`_spooled` and
    ``opens_in``). The next open for that draft (``draft``: its id, or the same title) puts
    the card it carries in the draft's place and opens it. Without one the draft opens by
    itself, after ``decision_cards.DRAFT_SECS`` or at a restart. When no picture can be
    taken the card opens at once.

    Every open of a drawn card is measured, the second one too, and a drawing or a whole card
    that is too tall is refused before anything is saved (``decision_card_checks.too_tall``).
    """
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards
    from kiro_crew.dashboard.decision_card_checks import too_tall

    caller = await _caller_thread(request, "decision_card_open")
    if isinstance(caller, web.Response):
        return caller
    session_key, slot_key, bot = caller
    # The chat that asked, as authorized: one deleted and reopened under its name during
    # the awaits below is another chat, and the card must not take its transcript.
    asking = request.app["state"]._slots.get(slot_key)
    body = await _json_body(request)
    if isinstance(body, web.Response):
        return body
    requested = body.get("card_id")
    if requested is not None and not decision_cards.valid_card_id(requested):
        return web.json_response(
            {"error": "card_id must be 32 hex chars", "code": "invalid_card_id"}, status=400
        )
    draft = body.get("draft") or ""
    if draft and not decision_cards.valid_card_id(draft):
        return web.json_response(
            {"error": "draft must be 32 hex chars", "code": "invalid_card_id"}, status=400
        )
    state = request.app["state"]
    store = decision_cards.store_for(state)
    try:
        # Off the loop: a page at the size cap takes about half a second to check. It reads
        # only the body; the open itself is decided under the store's lock below.
        files: dict[str, bytes] = {}
        fields = await _checked_open(store, body, files)
        body = {"preview": body.get("preview")}  # its pictures' bytes are not held below
        if "look" not in fields and (look := await _page_look(bot)):
            fields["look"] = look
        await store.warm()
        transcript = await decision_cards.transcript_of(state, session_key)
        if transcript == "" and asking is not None:
            # A first turn's thread may not be saved yet: save it, so the card is tied to
            # a transcript a chat reopened under this name later does not have.
            await asyncio.to_thread(state.flush_slot_now, asking)
            transcript = await decision_cards.transcript_of(state, session_key)
        if not transcript:
            # Unknown or not on disk: a card tied to no transcript would outlive its chat.
            return _unreadable_thread()
        taken = await _taken(bot, fields, files) if fields.get("drawn") else None
        if taken and (fault := too_tall(taken[1])):
            raise decision_cards.CardError(400, "invalid_card", fault)
        picture = None
        if body.get("preview") is True:
            draft = draft or store.draft_titled(slot_key, transcript, fields["title"])
            if not draft and taken:
                picture = await _spooled(bot, *taken)
        if _chat_gone(state, slot_key, session_key, asking):
            return _chat_closed()
        # Saved before the Bot is told it is open, so a restart cannot lose a card it waits
        # on; a concurrent retry of this open waits until that write settled.
        async with store.pictures.holding(files, store.every_card):
            rec, _created = await store.open_saved(
                slot_key=slot_key,
                owner_kind=decision_cards.OWNER_BOT,
                owner_name=bot,
                session_key=session_key,
                fields=fields,
                card_id=requested,
                transcript=transcript,
                after=decision_cards.newest_user_mid(asking),
                opens_in=decision_cards.DRAFT_SECS if picture else 0.0,
                replaces=draft,
            )
        if _chat_gone(state, slot_key, session_key, asking):
            # The chat went while the card was saved: it goes with it. A retry of the
            # open is told the same, and the request that made the card takes it back.
            if _created and await store.withdraw_saved(rec["card_id"], slot_key, transcript):
                await decision_cards.publish(state)
            return _chat_closed()
    except decision_cards.CardError as exc:
        _audit(request, "decision_card_open", "denied", session_key, exc.code)
        return exc.response()
    except OSError:
        logger.warning("decision card: its pictures could not be saved", exc_info=True)
        return web.json_response(
            {"error": "the card's pictures could not be saved", "code": "checkpoint_failed"},
            status=503,
        )
    _audit(request, "decision_card_open", "allowed", session_key)
    await decision_cards.publish(state)
    reply: dict[str, Any] = {"card_id": rec["card_id"]}
    if picture:
        reply["draft"] = {**picture, "opens_in": int(decision_cards.DRAFT_SECS)}
    return web.json_response(reply)


async def api_agent_decision_withdraw(request: web.Request) -> web.Response:
    """POST /api/agent-decision/{card_id}/withdraw — take back one of the caller's cards."""
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    caller = await _caller_thread(request, "decision_card_withdraw")
    if isinstance(caller, web.Response):
        return caller
    session_key, slot_key, _bot = caller
    asking = request.app["state"]._slots.get(slot_key)
    card_id = request.match_info.get("card_id", "")
    if not decision_cards.valid_card_id(card_id):
        return web.json_response(
            {"error": "card_id must be 32 hex chars", "code": "invalid_card_id"}, status=400
        )
    state = request.app["state"]
    store = decision_cards.store_for(state)
    try:
        await store.warm()
    except decision_cards.CardError as exc:
        return exc.response()
    transcript = await decision_cards.transcript_of(state, session_key)
    if transcript is None:
        return _unreadable_thread()
    if _chat_gone(state, slot_key, session_key, asking):
        return _chat_closed()
    try:
        withdrawn = await store.withdraw_saved(card_id, slot_key, transcript)
    except decision_cards.CardError as exc:
        # A tab that listed the cards meanwhile saw it gone: tell it the card is back.
        await decision_cards.publish(state)
        return exc.response()
    _audit(request, "decision_card_withdraw", "allowed", session_key)
    if withdrawn is not None:
        await decision_cards.publish(state)
    return web.json_response({"withdrawn": withdrawn is not None})


async def api_agent_decision_list(request: web.Request) -> web.Response:
    """POST /api/agent-decision/list — the caller's own cards, so a Bot finds them again
    after a compaction or a restart: id, title, kind, status, age and expiry."""
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    caller = await _caller_thread(request, "decision_card_list")
    if isinstance(caller, web.Response):
        return caller
    session_key, slot_key, _bot = caller
    state = request.app["state"]
    # Every Bot-side card route checks the chat it authorized after its awaits.
    asking = state._slots.get(slot_key)
    store = decision_cards.store_for(state)
    try:
        await store.warm()
    except decision_cards.CardError as exc:
        return exc.response()
    transcript = await decision_cards.transcript_of(state, session_key)
    if transcript is None:
        return _unreadable_thread()
    if _chat_gone(state, slot_key, session_key, asking):
        return _chat_closed()
    return web.json_response({"cards": store.list_for_bot(slot_key, transcript)})


def _chat_gone(state: Any, slot_key: str, session_key: str, asking: Any) -> bool:
    """Whether the chat that asked is being deleted or another chat holds its name now.

    The session delete marks its transcript before its first await and keeps the mark
    until the chat is removed, so this sees a delete in any of its steps.
    """
    log = getattr(state, "conversation_log", None)
    return (
        state._slots.get(slot_key) is not asking
        or bool(getattr(asking, "is_closing", False))
        or (log is not None and bool(log.delete_in_flight(session_key)))
    )


def _chat_closed() -> web.Response:
    return web.json_response(
        {"error": "the chat that asked was closed", "code": "slot_closed"}, status=409
    )


def _unreadable_thread() -> web.Response:
    """The thread's transcript could not be read now, so which cards are its is unknown."""
    return web.json_response(
        {"error": "the thread could not be read; try again", "code": "checkpoint_failed"},
        status=503,
    )


async def api_decision_cards_list(request: web.Request) -> web.Response:
    """GET /api/decision-cards — every Bot's open decision cards, oldest first."""
    refused = _owner_refusal(request, "decision_cards_list")
    if refused is not None:
        return refused
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    state = request.app["state"]
    try:
        await decision_cards.ready(state)
    except decision_cards.CardError as exc:
        return exc.response()
    return web.json_response(decision_cards.listing(state))


async def api_decision_cards_recent(request: web.Request) -> web.Response:
    """GET /api/decision-cards/recent — the cards answered last, newest first."""
    refused = _owner_refusal(request, "decision_cards_recent")
    if refused is not None:
        return refused
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards_recent as recent

    state = request.app["state"]
    log = state.conversation_log
    folder = log._dir if log else None
    while True:
        waiting, private = recent.waiting_answers(state), recent.private_chats(state)
        answers = await asyncio.to_thread(recent.recent_answers, waiting, folder, private)
        # A listed chat that turned private during the read: once more, without that chat.
        if not recent.private_chats(state) & {a["slot"] for a in answers}:
            return web.json_response({"answers": answers})


async def api_decision_card_frame(request: web.Request) -> web.Response:
    """GET /api/decision-cards/{card_id}/frame — what the card's Bot drew, as stored."""

    refused = _owner_refusal(request, "decision_card_frame")
    if refused is not None:
        return refused
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_cards

    state = request.app["state"]
    store = decision_cards.store_for(state)
    try:
        await store.warm()
    except decision_cards.CardError as exc:
        return exc.response()
    rec = store.get_shown(request.match_info.get("card_id", ""))
    # The open the tab listed (``?open=``): a card opened again under the id since is
    # another page.
    seen_open = request.query.get("open", "")
    if rec is not None and rec.get("open_id") and seen_open != rec["open_id"]:
        rec = None
    page = decision_cards_gate.page_reply(rec or {})
    if not page:
        return web.json_response(
            {"error": "no page for this card", "code": "decision_card_not_found"}, status=404
        )
    # Checked and redacted at open. The tray draws a plain page from an allow-list and a drawn
    # one in a frame that runs and loads nothing; a picture is only ever an <img>.
    return web.json_response(page)


async def api_decision_card_picture(request: web.Request) -> web.Response:
    """GET /api/decision-cards/{card_id}/picture/{name} — a picture of an open card.

    Only one that card names (``decision_card_images.files_of``), so no other file is read.
    """
    refused = _owner_refusal(request, "decision_card_picture")
    if refused is not None:
        return refused
    off = await _preview_off()
    if off is not None:
        return off
    from kiro_crew.dashboard import decision_card_images, decision_cards

    store = decision_cards.store_for(request.app["state"])
    try:
        await store.warm()
    except decision_cards.CardError as exc:
        return exc.response()
    rec = store.get_shown(request.match_info.get("card_id", ""))
    name = request.match_info.get("name", "")
    folder = store.pictures.folder if name in decision_card_images.files_of(rec or {}) else None
    return await decision_card_images.reply(folder, name)
