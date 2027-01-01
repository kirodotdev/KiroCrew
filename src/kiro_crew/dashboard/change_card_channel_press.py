"""A change card pressed in a messaging channel, run without a browser.

The owner presses Apply, Decline or Undo on the card a channel shows
(``change_card_channel_posts``). :func:`press` turns that press into the one request
the dashboard owner's own decision is, ``POST /v1/crew/owner/cards/{card_id}/decision``
(``crew_api_owner_cards``) at the revision the channel's message shows, sent to the
gateway's own loopback listener with a press token (``change_card_press_token``) bound
to that request alone. The decision route
then runs the card's plan exactly as it runs a headless owner's: each step through the
route it names and ``change_card_middleware`` (the plan match, the re-read before the
first write, the checkpoint, the undo plan), an SEL row per step, the LTS gate, and a
refusal of a card that needs a value or a sign-in only the dashboard takes.

Only the channel's owner presses: :func:`press` refuses anyone else before anything is
minted, and writes an SEL row (:data:`OPERATION`) naming the channel's presser for
every press. It takes an op only from a card state a channel draws that op's button
for (``change_card_channel.ops_for``): Apply and Decline on a pending card, Undo on an
applied or partly applied one. Any other press, a Decline of an applied card or a second Apply, is
answered as stale and sends nothing, so a press from a message drawn before the card
was answered elsewhere never dismisses or re-runs it.

A press goes to the loopback decision route rather than running in this process so
that it is the dashboard owner's press in every respect: the same token auth and route
admission, the same revision check, the same per-step audit. A gateway bound to one
address that is not loopback takes no loopback request, so it draws no button
(``change_card_channel.needs_dashboard``). A press that was never sent (no listener,
the connection refused) answers :data:`UNREACHABLE_TEXT`: nothing changed. A press
that was sent but whose answer was lost (the connection dropped, the wait ran out)
may have run, so it answers :data:`UNCONFIRMED_TEXT` with how the card stands when
it is read again, never that nothing changed.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.dashboard import change_card_press_token as press_token

logger = logging.getLogger(__name__)

OPERATION = "change_card.channel_press"

OP_APPLY = "apply"
OP_DECLINE = "decline"
OP_UNDO = "undo"
#: A channel press, as the decision route names it.
DECISIONS = {OP_APPLY: "apply", OP_DECLINE: "dismiss", OP_UNDO: "undo"}

#: How long a press waits for the decision route (a plan step can install a server).
PRESS_TIMEOUT_SECS = 300.0

NOT_OWNER_TEXT = "Only the owner of this Kiro Crew can press this card."
NEEDS_DASHBOARD_TEXT = "This card asks for a value or a sign-in: answer it in the dashboard."
CONFIRM_IN_DASHBOARD_TEXT = (
    "This card lets bots do more: apply it in the dashboard, which asks you to confirm."
)
STALE_TEXT = "This card changed since it was shown. Read it again before you press."
BUSY_TEXT = "This card is running now. Its message changes when it is done."
GONE_TEXT = "This proposal is no longer open."
UNREACHABLE_TEXT = "Answer this in the dashboard. Nothing changed."
UNCONFIRMED_TEXT = (
    "This press was sent, but its answer was lost, so it is not confirmed."
    " The card now says: {status}"
)
UNCONFIRMED_UNREAD_TEXT = (
    "This press was sent, but its answer was lost, so it is not confirmed."
    " Check the card in the dashboard."
)
FAILED_TEXT = "The change did not go through. The card says what happened."

#: Sends one request; raises :class:`PressNotSent` when it was never sent, and any
#: other exception when it may have been.
Send = Callable[[str, str, dict[str, str], bytes], Awaitable[tuple[int, Any]]]


class PressNotSent(Exception):
    """The request never left: no listener, or the connection was refused."""


@dataclass(frozen=True)
class ChannelPresser:
    """Who pressed: the channel, the person's id there, and whether it is its owner."""

    channel: str
    user_id: str
    is_owner: bool


@dataclass(frozen=True)
class PressOutcome:
    """What the press did. ``card`` is the card as the route answered, when it did."""

    ok: bool
    code: str = ""
    message: str = ""
    card: dict[str, Any] | None = None


def _caller(presser: ChannelPresser) -> str:
    """The presser as an SEL caller: ``<channel>:<user id>``."""
    return f"{presser.channel}:{presser.user_id or 'unknown'}"


def decision_path(card_id: str) -> str:
    return f"/v1/crew/owner/cards/{urllib.parse.quote(card_id, safe='')}/decision"


def audit(
    presser: ChannelPresser,
    outcome: str,
    resources: str,
    error: str = "",
    *,
    operation: str = OPERATION,
) -> None:
    """One SEL row naming the channel's presser. It never holds a card's text."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=_caller(presser),
            operation=operation,
            outcome=outcome,
            source=presser.channel or "channel",
            resources=resources,
            error=error,
        )
    except Exception:  # an audit failure must not change the answer
        logger.debug("channel press audit failed", exc_info=True)


async def _loopback_send(
    method: str, path: str, headers: dict[str, str], body: bytes
) -> tuple[int, Any]:
    """Send one request to this gateway's own loopback listener."""
    import aiohttp

    from kiro_crew.relay_client.provider import gateway_listener

    try:
        host, port = gateway_listener()
    except Exception as exc:
        raise PressNotSent(str(exc)) from exc
    bracketed = f"[{host}]" if ":" in host else host
    # The canonical loopback host of the family, as the relay hand-off names it: the
    # gateway's Host check allows 127.0.0.1 and [::1] whatever it is bound to.
    sent = {**headers, "Host": f"[::1]:{port}" if ":" in host else f"127.0.0.1:{port}"}
    timeout = aiohttp.ClientTimeout(total=PRESS_TIMEOUT_SECS)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        try:
            async with session.request(
                method,
                f"http://{bracketed}:{port}{path}",
                data=body,
                headers=sent,
                allow_redirects=False,
            ) as resp:
                raw = await resp.read()
        except aiohttp.ClientConnectorError as exc:
            raise PressNotSent(str(exc)) from exc
    try:
        return resp.status, json.loads(raw.decode("utf-8")) if raw else None
    except (ValueError, UnicodeDecodeError):
        return resp.status, None


def _error_of(data: Any) -> tuple[str, str]:
    """``(code, message)`` from either error shape a card route answers with."""
    if not isinstance(data, dict):
        return "", ""
    err = data.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or ""), str(err.get("message") or "")
    return str(data.get("code") or ""), str(err or "")


def _refusal_text(status: int, code: str, message: str) -> str:
    if code == "capability_unavailable":
        return NEEDS_DASHBOARD_TEXT
    if code == "stale_revision":
        return STALE_TEXT
    if code == "card_busy":
        return BUSY_TEXT
    if status == 404 or code in ("not_found", "card_expired", "card_cancelled"):
        return GONE_TEXT
    return message or FAILED_TEXT


def _not_offered(card: dict[str, Any], op: str, channel: str) -> str:
    """Why *card* as it stands takes no press of *op* on *channel*, or ``""`` when it
    takes one."""
    from kiro_crew.dashboard.change_card_channel import (
        apply_waits_for_a_confirm,
        needs_dashboard,
        ops_for,
    )

    if op in ops_for(card, channel=channel):
        return ""
    if card.get("step_running"):
        return BUSY_TEXT
    if (
        card.get("status") == "pending"
        and op == OP_APPLY
        and needs_dashboard(card, channel=channel)
    ):
        if apply_waits_for_a_confirm(card, channel):
            return CONFIRM_IN_DASHBOARD_TEXT
        return NEEDS_DASHBOARD_TEXT
    return STALE_TEXT


def _unconfirmed(store: Any, card_id: str) -> PressOutcome:
    """A sent press whose answer was lost: how the card stands now, read again."""
    from kiro_crew.dashboard.change_card_channel import status_text

    try:
        card = store.public(store.get(card_id))
    except Exception:
        return PressOutcome(False, "unconfirmed", UNCONFIRMED_UNREAD_TEXT)
    text = UNCONFIRMED_TEXT.format(status=status_text(card))
    return PressOutcome(False, "unconfirmed", text, card=card)


async def press(
    state: Any,
    card_id: str,
    op: str,
    presser: ChannelPresser,
    *,
    revision: int | None = None,
    send: Send | None = None,
) -> PressOutcome:
    """Run the owner's channel press *op* (:data:`DECISIONS`) on card *card_id*.

    *revision* is the one the presser saw, which the decision route holds the card
    to (``stale_revision`` once it moved on); none presses the card as it stands.
    """
    from kiro_crew.dashboard.change_cards import CardError, card_store_for

    resources = f"card={card_id} op={op}"
    if not presser.is_owner:
        audit(presser, "denied", resources, "not the owner")
        return PressOutcome(False, "not_owner", NOT_OWNER_TEXT)
    decision = DECISIONS.get(op)
    if decision is None:
        audit(presser, "denied", resources, "unknown op")
        return PressOutcome(False, "invalid_op", FAILED_TEXT)
    try:
        store = card_store_for(state)
        await store.warm()
        rec = store.get(card_id)
        card = store.public(rec)
    except CardError as exc:
        audit(presser, "denied", resources, exc.code)
        return PressOutcome(False, exc.code, GONE_TEXT)
    refused = _not_offered(card, op, presser.channel)
    if refused:
        audit(presser, "denied", resources, f"op not offered status={card.get('status')}")
        return PressOutcome(False, "not_offered", refused, card=card)
    if revision is None:
        revision = int(rec["revision"])
    resources = f"card={card_id} kind={rec.get('kind')} op={op} revision={revision}"
    path = decision_path(card_id)
    body = json.dumps({"decision": decision, "revision": revision}).encode()
    token = press_token.mint(
        card_id, revision, decision, 0, "POST", path, body, presser=_caller(presser)
    )
    headers = {
        press_token.PRESS_HEADER: token,
        "X-Card-Id": card_id,
        "X-Card-Revision": str(revision),
        "X-Card-Op": decision,
        "X-Card-Step": "0",
        "Content-Type": "application/json",
    }
    audit(presser, "requested", resources)
    try:
        status, data = await (send or _loopback_send)("POST", path, headers, body)
    except PressNotSent as exc:
        logger.warning("channel press: the gateway could not be reached (%s)", exc)
        audit(presser, "error", resources, "loopback unreachable")
        return PressOutcome(False, "unreachable", UNREACHABLE_TEXT)
    except Exception as exc:
        logger.warning("channel press: its answer was lost (%r)", exc)
        audit(presser, "error", resources, "answer lost")
        return _unconfirmed(store, card_id)
    if 200 <= status < 300 and isinstance(data, dict):
        audit(presser, "allowed", resources)
        return PressOutcome(True, card=data)
    code, message = _error_of(data)
    audit(presser, "error", resources, f"status={status} code={code}")
    return PressOutcome(False, code or f"http_{status}", _refusal_text(status, code, message))
