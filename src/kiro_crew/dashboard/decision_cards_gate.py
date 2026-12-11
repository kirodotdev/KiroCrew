"""Everything outside :mod:`kiro_crew.dashboard.decision_cards` touches before loading it.

The decision-card store is an optional, preview-gated subsystem, so the gateway's boot
and every ordinary chat send must not import it while the ``decision_cards`` Feature
Preview is off. This module holds what those callers need without it: the preview
check, the request keys and origin a ``POST /api/chat`` answer is told by, and the
small steps of the send path that only read them. Each step imports the store module
only when the request is a decision-card answer, or the preview is on.

Callers of each import of the store module outside its own package, and why it cannot
load with the switch off:

| Caller | When it runs | Guard |
|---|---|---|
| ``chat_api/chat_send.py`` (:func:`card_gate`, :func:`settle_after`, :func:`mark_row`, :func:`note_committed`) | every chat send | only an ``origin: "decision_card"`` body or a request that reserved a card |
| ``handlers/decision_cards.py`` | a decision-card route, bound through ``_deferred`` | the preview check before the store module loads |
| ``server_runtime/session_restore.py`` | startup | :func:`enabled` |
| ``member_slot_retry.py`` | a deferred thread built after boot | a store already attached to the state |
| ``server_runtime/config_watch.py`` (:func:`on_preview_change`) | a ``dashboard.feature_previews`` change | the preview turned on |
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY

#: The Feature Preview (Settings > Developer > Feature previews) the whole feature sits
#: behind, under ``dashboard.feature_previews``.
PREVIEW = "decision_cards"
CODE_PREVIEW_OFF = "decision_cards_preview_off"
#: The ``origin`` a ``POST /api/chat`` body names to answer a decision card.
ANSWER_ORIGIN = "decision_card"
#: First words of a refused answer's audit tag, before a card's title is known.
DECISION_TURN_PREFIX = "[Decision card] "
#: Request key: the id of the card this ``POST /api/chat`` answers, once reserved.
ANSWER_REQUEST_KEY = "kirocrew_decision_answer"
#: Request key: set just before the answer's user row is appended (:func:`note_committed`).
ANSWER_COMMITTED_KEY = "kirocrew_decision_answer_committed"


def enabled(cfg: Any = None) -> bool:
    """Whether the preview is on. ``False`` on any read failure and in an LTS build."""
    from kiro_crew.edition_locks import preview_on

    return preview_on(PREVIEW, cfg)


def preview_off() -> web.Response:
    """The refusal every decision-card route answers while the preview is off."""
    return web.json_response(
        {
            "error": "Turn on Decision cards in Settings > Developer > Feature previews.",
            "code": CODE_PREVIEW_OFF,
        },
        status=404,
    )


def claims_answer(body: dict) -> bool:
    """Whether a ``POST /api/chat`` body answers a decision card."""
    return body.get("origin") == ANSWER_ORIGIN


async def card_gate(
    request: web.Request, state: Any, slot: Any, body: dict, message: str
) -> tuple[bool, str, str | web.Response]:
    """``(card_origin, tag, text or refusal)`` for one ``POST /api/chat`` body.

    A Dashboard card's send is checked by ``card_send``; a decision card's answer is
    looked up on the card (``decision_cards.answer_gate``); any other send passes
    through with its own *message*, and the store module is not loaded for it.
    """
    from kiro_crew.dashboard import card_send

    if claims_answer(body):
        if not await asyncio.to_thread(enabled):
            off = preview_off()
            card_send._audit(request, slot, off)
            return True, DECISION_TURN_PREFIX, off
        from kiro_crew.dashboard import decision_cards

        return await decision_cards.answer_gate(request, state, slot, body)
    if not card_send.claims_card_origin(body):
        return False, "", message
    refusal = await card_send.card_send_refusal(request, state, slot, message)
    return True, card_send.CARD_TURN_PREFIX, refusal if refusal is not None else message


async def settle_after(
    request: web.Request, send: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    """Run *send*, then settle the decision card it reserved, if it reserved one."""
    try:
        resp = await send(request)
    except BaseException:
        if request.get(ANSWER_REQUEST_KEY) is not None:
            from kiro_crew.dashboard import decision_cards

            await decision_cards.after_chat_send(request, None)
        raise
    if request.get(ANSWER_REQUEST_KEY) is not None:
        from kiro_crew.dashboard import decision_cards

        await decision_cards.after_chat_send(request, resp)
    return resp


def mark_row(request: web.Request, row_meta: dict[str, Any]) -> None:
    """Stamp the user row of a decision answer with the card it answers."""
    card_id = request.get(ANSWER_REQUEST_KEY)
    if card_id:
        row_meta[DECISION_CARD_ID_META_KEY] = card_id


def note_committed(request: web.Request) -> None:
    """Mark that the answer's user row is being written into its thread.

    Called just before the append, past every refusal of chat admission. An error
    after this mark keeps the card ``sending``: only its row on disk finishes it.
    """
    if request.get(ANSWER_REQUEST_KEY):
        request[ANSWER_COMMITTED_KEY] = True


def on_preview_change(state: Any, change: Any) -> None:
    """The ``dashboard.feature_previews`` applier: turned on, settle as startup would."""
    if enabled(change.new) and (change.old is None or not enabled(change.old)):
        from kiro_crew.dashboard import decision_cards

        decision_cards.schedule_settle(state, 0.0)
