"""The dashboard carrier: an owner action asked as an ``owner.action`` card in the asking chat.

:class:`CardCarrier` raises the card in the owner's own dashboard chat that asked
(``change_card_owner_action``), and reads the owner's saved Decline (or a dismissed card)
as the owner's no, and a card that closed by itself (it expired, its chat closed, the store no
longer holds it) as no answer. :func:`perform_card` is what the owner's press runs, through
``POST /api/owner-actions/perform``: it resolves the facts again and acts only on what the
card showed (``facts_changed`` otherwise, with a fresh card in the same chat), then hands
the outcome to the tool still waiting for it. A press that was refused leaves the question
open, as its card does: the owner can press again. A press after the tool stopped waiting still
acts, and the asking chat's next turn reads how the card ended, as for any card.

:func:`teammate_refusal` is what the card hook asks before a Shared Crew teammate's press
is admitted: in a session a teammate's press is an answer, in a Bot's chat it is not, and
a standing grant is made by the machine owner alone, in every chat.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from kiro_crew.owner_actions import callers
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import VIA_CARD, Answerer
from kiro_crew.owner_actions.request_kinds import BadRequest, spec_of

logger = logging.getLogger(__name__)

CARD_REQUIRED = "card_required"
#: The one sentence a teammate's press of an owner action card in a Bot's chat gets.
BOT_CHAT_OWNER_ONLY = "Only the machine owner answers an owner action in a Bot's chat."
#: The one sentence a teammate's press of an ``owner.grant`` card gets.
GRANT_OWNER_ONLY = "Only the machine owner can make a standing grant."
CUTOVER_OWNER_ONLY = "Only the machine owner can make another checkout live."
HOSTS_OWNER_ONLY = "Only the machine owner can attach or detach a machine."
#: The core kinds whose page routes are the machine owner's alone
#: (``teammate_access.HOSTS_ATTACHED_PATH_PREFIXES``, ``GATEWAY_CUTOVER_PATHS``): a
#: teammate's press of their card is refused in every chat, as the route refuses them.
OWNER_ONLY_KINDS = {
    "host.attach": HOSTS_OWNER_ONLY,
    "host.detach": HOSTS_OWNER_ONLY,
    "gateway.cutover": CUTOVER_OWNER_ONLY,
}
ALREADY_ANSWERED = "already_answered"
#: What a press on changed facts answers when a new card with the current facts is posted.
ASKED_AGAIN = (
    "What the owner saw has changed, so nothing was done; a new question with the current "
    "facts is in the chat; do not ask again."
)
_ENDED_STATUSES = frozenset({"cancelled", "expired"})
#: The code of a question whose card closed with no answer: it expired, its chat closed, or
#: the store no longer holds it. Nobody said no.
CARD_CLOSED = "card_closed"
CARD_CLOSED_TEXT = "The question closed before the owner answered, so nothing was done."


def card_params(req: flow.OwnerRequest) -> dict[str, Any]:
    return {
        "request_id": req.id,
        "kind": req.kind,
        "app": req.app,
        "app_label": req.app_label,
        "tool": req.tool,
        "args": req.args,
        "facts": req.facts,
    }


def _same(a: Any, b: Any) -> bool:
    """Whether two fact sets read the same once both went through JSON."""
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


class CardCarrier:
    """Asks in the owner's own dashboard chat with an ``owner.action`` card."""

    name = "card"

    def serves(self, chat: callers.AskingChat) -> bool:
        return chat.kind == callers.OWNER_CHAT and bool(chat.slot_key)

    async def ask(self, state: Any, req: flow.OwnerRequest) -> bool:
        from kiro_crew.change_card_catalog import CardCatalogError
        from kiro_crew.change_card_owner_action import KIND_OWNER_ACTION
        from kiro_crew.dashboard.change_cards import CardError
        from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot

        try:
            rec = await propose_in_slot(
                state,
                req.slot_key,
                req.session_key,
                kind=KIND_OWNER_ACTION,
                params=card_params(req),
                reason="",
            )
        except (CardError, CardCatalogError) as exc:
            logger.info("owner action card not raised: %s", getattr(exc, "code", exc))
            # A repeat names the open card that asks the same: :meth:`standing` joins that
            # one by its id instead of searching again.
            req.card_id = str(getattr(exc, "card_id", "") or "")
            return False
        req.card_id = str(rec.get("id") or "")
        return bool(req.card_id)

    async def standing(self, state: Any, req: flow.OwnerRequest) -> Optional[flow.OwnerRequest]:
        from kiro_crew.change_card_owner_action import KIND_OWNER_ACTION
        from kiro_crew.dashboard.change_cards import CardError, card_store_for

        store = card_store_for(state)
        if req.card_id:
            # The card the refused repeat named, joined by that id: a card that settled since
            # is still the one this question waits on, and it says how it ended.
            try:
                card: Optional[dict[str, Any]] = store.get(req.card_id)
            except CardError:
                return None
        else:
            card = store.open_duplicate(req.slot_key, KIND_OWNER_ACTION, card_params(req))
        if card is None:
            return None
        found = flow.find(state, card["params"]["request_id"])
        if found is None:
            # A card from before a restart: its request is known from the card alone.
            found = _request_from_card(card)
            found.line, found.turn_by, found.carrier = req.line, req.turn_by, self.name
            found.expires_at = float(card["expires_at"])
            flow.remember(state, found)
        if found.answer is not None and _may_press_again(found.answer):
            # Its earlier press was refused, and the card is pressed again.
            found.answer = None
        # The ask that raised the card names it only once the card is saved and shown.
        found.card_id = card["id"]
        return found

    async def still_open(self, state: Any, req: flow.OwnerRequest) -> Optional[dict[str, Any]]:
        """``None`` while the card is open, else how it ended: the owner's no only for a
        Decline (or a dismiss) the store has saved, which a failed save takes back."""
        from kiro_crew.change_card_owner_action import DECLINED_KEY
        from kiro_crew.dashboard.change_cards import CardError, card_store_for

        store = card_store_for(state)
        try:
            rec = store.get(req.card_id) if req.card_id else None
        except CardError:
            rec = None
        status = str(rec.get("status")) if rec else "expired"
        declined = rec is not None and (
            (status == "cancelled" and (rec.get("result") or {}).get(DECLINED_KEY) is True)
            or (status not in _ENDED_STATUSES and bool(rec.get("dismissed")))
        )
        if declined:
            if not store.committed(req.card_id):
                return None
            return flow.outcome(flow.DECLINED, req.kind, req.id, card_id=req.card_id)
        if status in _ENDED_STATUSES:
            return flow.outcome(
                flow.OWNER_NO_ANSWER,
                req.kind,
                req.id,
                code=CARD_CLOSED,
                error=CARD_CLOSED_TEXT,
                card_id=req.card_id or None,
            )
        return None


def teammate_refusal(state: Any, card: dict[str, Any]) -> str:
    """The sentence refusing a press of *card* by anyone but the machine owner, else ``""``.

    An ``owner.action`` card in a Bot's chat (``background_tasks.is_bot_slot``, which reads
    a chat it cannot find as a Bot's) is the machine owner's to answer, as a ``memory.send``
    card is; in a session a teammate's press is an answer. An ``owner.grant`` card is the
    machine owner's in every chat: a grant answers for them later, wherever it is used.
    Revoking (``owner.revoke``) only narrows, so a teammate may. A card of a kind in
    :data:`OWNER_ONLY_KINDS` is the machine owner's in every chat, as its page route is.
    """
    from kiro_crew.change_card_owner_action import KIND_OWNER_ACTION
    from kiro_crew.change_card_owner_kinds import KIND_GRANT
    from kiro_crew.dashboard.background_tasks import is_bot_slot

    if card.get("kind") == KIND_GRANT:
        return GRANT_OWNER_ONLY

    if card.get("kind") == KIND_OWNER_ACTION:
        params = card.get("params")
        kind = str(params.get("kind") or "") if isinstance(params, dict) else ""
        refusal = OWNER_ONLY_KINDS.get(kind)
        if refusal:
            return refusal
        slot_key = str(card.get("slot_key") or "")
        try:
            slot = state.get_slot(slot_key) if slot_key else None
        except Exception:  # noqa: BLE001 - a chat that cannot be read is read as a Bot's
            slot = None
        if is_bot_slot(slot):
            return BOT_CHAT_OWNER_ONLY
    return ""


def _request_from_card(card: dict[str, Any]) -> flow.OwnerRequest:
    p = card["params"]
    return flow.OwnerRequest(
        id=p["request_id"],
        kind=p["kind"],
        app=p["app"],
        tool=p["tool"],
        args=dict(p["args"]),
        facts=dict(p["facts"]),
        line="",
        session_key=str(card.get("session_key") or ""),
        slot_key=str(card.get("slot_key") or ""),
        app_label=p["app_label"],
        card_id=str(card.get("id") or ""),
    )


async def perform_card(
    state: Any, card: dict[str, Any], secret: str = "", *, by: Answerer
) -> tuple[int, dict[str, Any]]:
    """Act on *by*'s press of *card*: ``(status, body)`` for the perform route.

    *by* is the person who pressed (``Answerer.of_request``): the action's audit rows name
    them, and an action only the machine owner may take refuses anyone else. *secret* is
    what they typed into the card's field, for a secret kind only.
    """
    from kiro_crew.change_card_owner_action import KIND_OWNER_ACTION

    if card.get("kind") != KIND_OWNER_ACTION:
        return 403, {"code": CARD_REQUIRED, "error": "only an owner action card performs here"}
    shown = _request_from_card(card)
    live = flow.find(state, shown.id)
    if live is not None and live.answer is not None:
        if not _may_press_again(live.answer):
            first = live.answer
            if first.get("state") == flow.REFUSED:
                # The card keeps saying why the first press did nothing.
                return 409, {
                    "code": first.get("code"),
                    "error": first.get("error"),
                    "owner_action": first,
                }
            return 409, {"code": ALREADY_ANSWERED, "error": "this question was already answered"}
        live.answer = None
    if live is None:
        # A card from before a restart: its request is registered before the press waits
        # for anything, so a tool that asks the same again joins this press.
        shown.carrier = CardCarrier.name
        shown.expires_at = float(card.get("expires_at") or 0.0)
        flow.remember(state, shown)
    req = live or shown
    _record_presser(state, card, by)
    req.acting = True
    try:
        return await _press(state, req, shown, secret, by)
    except BaseException:
        # The card is settled for review; the tool must not hear that nobody answered.
        unknown = flow.outcome(
            flow.APPROVED, req.kind, req.id, via=VIA_CARD, code=flow.OUTCOME_UNKNOWN
        )
        flow.settle(state, req.id, unknown)
        raise
    finally:
        req.acting = False


def _record_presser(state: Any, card: dict[str, Any], by: Answerer) -> None:
    """Name *by* on the card's result for its summary: only for a press that is admitted,
    so a repeat refused as answered keeps the first presser."""
    from kiro_crew.change_card_owner_action import ANSWERED_BY
    from kiro_crew.dashboard.change_cards import CardError, card_store_for

    try:
        card_store_for(state).add_result_data(
            str(card.get("id") or ""), ANSWERED_BY, {"caller": by.caller, "owner": by.host_owner}
        )
    except CardError:
        logger.debug("owner action card %s not found to name its presser", card.get("id"))


def _may_press_again(answer: dict[str, Any]) -> bool:
    """Whether a press that ended with *answer* leaves the question open: it was refused, so
    nothing was done, and no newer card asks it."""
    return answer.get("state") == flow.REFUSED and not answer.get("retry_request_id")


async def _press(
    state: Any, req: flow.OwnerRequest, shown: flow.OwnerRequest, secret: str, by: Answerer
) -> tuple[int, dict[str, Any]]:
    """:func:`perform_card` once the card's question is known to be open."""
    spec = await spec_of(req.app, req.kind)
    if spec is None:
        return 409, {"code": flow.UNKNOWN_KIND, "error": "the app no longer declares it"}
    try:
        now = await spec.resolve(state, dict(req.args), req.app)
    except BadRequest as exc:
        answer = flow.outcome(
            flow.REFUSED,
            req.kind,
            req.id,
            via=VIA_CARD,
            code=exc.code,
            error=exc.error,
            **exc.extra,
        )
        flow.settle(state, req.id, answer)
        return 409, {"code": exc.code, "error": exc.error, "owner_action": answer}
    if not _same(now, shown.facts):
        fresh = await _ask_again(state, req, now)
        # With a new card in the chat, the tool is told not to ask again: a second request
        # would put a second live Allow beside it.
        said = ASKED_AGAIN if fresh else flow.sentence(flow.FACTS_CHANGED)
        answer = flow.outcome(
            flow.REFUSED,
            req.kind,
            req.id,
            via=VIA_CARD,
            code=flow.FACTS_CHANGED,
            error=said,
            retry_request_id=fresh.id if fresh else None,
            retry_card_id=fresh.card_id if fresh else None,
        )
        flow.settle(state, req.id, answer)
        return 409, {"code": flow.FACTS_CHANGED, "error": said, "owner_action": answer}
    answer = await flow.run_now(state, req, VIA_CARD, secret if spec.secret else "", by=by)
    flow.settle(state, req.id, answer)
    if answer.get("code") == flow.INVALID_ARGUMENT:
        return 400, {"code": flow.INVALID_ARGUMENT, "error": answer.get("error")}
    if answer["state"] == flow.DONE:
        return 200, {"ok": True, "owner_action": answer}
    if answer["state"] == flow.APPROVED:
        # Only an end nobody knows gets here: the card is settled for the owner to check.
        return 504, {"code": answer["code"], "error": answer["message"], "owner_action": answer}
    return 409, {"code": answer.get("code"), "error": answer.get("error"), "owner_action": answer}


async def _ask_again(
    state: Any, req: flow.OwnerRequest, facts: dict[str, Any]
) -> Optional[flow.OwnerRequest]:
    """A fresh card in the same chat for the same action, on the facts as they are now."""
    import secrets
    import time

    spec = await spec_of(req.app, req.kind)
    if spec is None:
        return None
    fresh = flow.OwnerRequest(
        id=secrets.token_hex(6),
        kind=req.kind,
        app=req.app,
        tool=req.tool,
        args=dict(req.args),
        facts=facts,
        line=spec.line(facts, req.app_label),
        session_key=req.session_key,
        slot_key=req.slot_key,
        app_label=req.app_label,
        turn_by=req.turn_by,
    )
    fresh.expires_at = time.time() + flow.REQUEST_TTL_SECS
    fresh.carrier = CardCarrier.name
    return await flow.ask_owner(state, CARRIER, fresh) if req.slot_key else None


CARRIER = CardCarrier()

__all__ = [
    "ALREADY_ANSWERED",
    "BOT_CHAT_OWNER_ONLY",
    "CUTOVER_OWNER_ONLY",
    "HOSTS_OWNER_ONLY",
    "OWNER_ONLY_KINDS",
    "CARD_CLOSED",
    "CARD_CLOSED_TEXT",
    "CARD_REQUIRED",
    "CARRIER",
    "CardCarrier",
    "GRANT_OWNER_ONLY",
    "card_params",
    "perform_card",
    "teammate_refusal",
]
