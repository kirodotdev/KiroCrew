"""The first call of the AWS access tool for an identity asks a person, unless a mode answers.

Every caller that could answer a permission request on its own asks
``person_ask`` first, and ``person_ask`` asks :func:`first_use`. For a call of
the access tool it answers :data:`TERM` until a person has confirmed the account
and role the call resolves to. A live YOLO and a chat's Trust answer such a call
with no card, in every kind of session (``person_ask.held_past_trust``), and the
confirm is then recorded as the mode's, for that session alone
(:func:`answered_by`). Nothing else does: no grant, hook rule or trusted pattern, no
channel sender's own Trust, which is not the owner's, and a surface with nobody to ask
and neither mode refuses it.

Once a person has confirmed that identity in any chat of this gateway, a call
that resolves to it is not held: it is an ordinary tool call, answered as the
asking chat's approval mode answers any other. A call that resolves to another
identity, or to none, is held.

The tool is told by the transport's trusted identity alone. A call whose title
or payload merely names the tool is not held here; it also cannot be approved
into anything, because an approval is recorded only for a call this hold saw
(``state.note_approval``).

Seeing the call is also where the gateway resolves which identity the request
means, so the person is shown the account and role the host setup gives and not
the agent's words. A request that does not resolve is still held: the card says
so, and a yes then records nothing. The resolved identity goes to the card
only; no text this module hands back for the agent names it.

On a host that is not served (``resolve.host_is_served``) nothing is ever
handed out, so no call is held: a card there could only grant nothing, once per
call. The ask is still recorded, and the tool refuses the call with the reason
and the agent's next step (``access.answer``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.aws_vend import identity, state

logger = logging.getLogger(__name__)

#: What ``person_ask.needs_person`` answers for a call of the access tool.
TERM = "aws_first_use"
#: The held limit as a refusal or a prompt words it. Names no identity.
HELD_PHRASE = "a person confirms each AWS account and role before an agent uses it"
CARD_NOTICE = (
    "Auto-approve not applied: a person confirms the first use of an AWS account and role."
)


async def _ask_for(event: Any) -> state.Ask:
    """The ask for *event*: the one already recorded for this call, or a fresh reading."""
    from kiro_crew.aws_consent import _PROFILE_RE
    from kiro_crew.aws_vend import resolve

    call_id = getattr(event, "tool_call_id", "") or ""
    args = state.call_arguments(event)
    if args is None:
        return await _unread("", "", "The call's arguments could not be read.")
    digest = state.args_digest(args) or ""
    known = state.ask_for(call_id)
    if known is not None and known.args_digest == digest:
        return known
    profile, task = args["profile"], args["task"]
    if profile and not _PROFILE_RE.match(profile):
        ask = await _unread(digest, task, "The profile name is not valid.")
    else:
        resolved = await resolve.identity(profile)
        ask = state.Ask(
            digest, profile, task, resolved.key, resolved.detail, served=resolved.served
        )
    return state.note_ask(call_id, ask)


async def _unread(digest: str, task: str, why: str) -> state.Ask:
    """The ask for a request the resolver is never asked about, which resolves nothing.

    The one place such an ask is built, so each says whether this host is served:
    where it is not, that is the reason, whatever else is wrong with the request.
    """
    from kiro_crew.aws_vend import resolve

    served = await asyncio.to_thread(resolve.host_is_served)
    return state.Ask(digest, "", task, None, why if served else resolve.NOT_SERVED, served=served)


async def first_use(event: Any) -> str:
    """:data:`TERM` when *event* is a first call of the access tool for its identity, else ``""``.

    For a call of the tool the identity is resolved (once per call). When a
    person already confirmed that identity, or the host is not served, the call
    is not held. Otherwise the event's display input becomes the text a person
    confirms. Fails closed: a call that is the tool's is held whatever goes
    wrong while it is read.
    """
    if not state.is_access_call(event):
        return ""
    try:
        ask = await _ask_for(event)
        if not ask.served or state.confirmed_in(ask.key):
            return ""
        event.tool_input = identity.card_text(ask.key, ask.profile, ask.task, ask.detail)
    except Exception as exc:  # noqa: BLE001 -- held either way
        logger.warning("aws hand-out: first-use card not prepared (%s)", type(exc).__name__)
        try:
            event.tool_input = identity.card_text(None, "", "", "")
        except Exception:  # noqa: BLE001
            pass
    return TERM


def answered_by(event: Any, mode: str) -> None:
    """Record that approval *mode* (``yolo``, ``trust``) answers *event*, when it is a call
    of the access tool, so the audit row of its confirm names the mode; ``""`` for a
    person's answer."""
    if state.is_access_call(event):
        state.note_answered_by(getattr(event, "tool_call_id", "") or "", mode)
