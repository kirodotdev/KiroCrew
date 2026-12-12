"""The calls only a person may approve, whatever approval mode is on.

Three sources, asked together so a caller has one question to ask:

* an organisation's ``ask`` on a KAS call (``web_ask_rule``);
* a call of the AWS access tool (``aws_vend.hold``);
* a Kiro Agent workflow plan handoff (``kas_workflows.chat.needs_a_person``),
  because approving a plan is the person deciding what the run does next.

Every place that can answer a permission request without a person asks this
module beside the held Bot limits (``mate_held_rules.held_for``). A call named
here takes the held path there: no rung approves it on its own, a surface with
no approver refuses it, and its waiting card carries the person-only mark, so a
Trust or YOLO grant's sweep of waiting cards leaves it open. A path that reads
the organisation's ``ask`` through ``web_ask_rule`` itself asks only
:func:`plan_handoff` here, so the AWS source does not reach it.

:func:`needs_person` and :func:`held_phrases` are coroutines because the AWS
source resolves an identity for the card, off the event loop, the first time it
sees a call.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import web_ask_rule
from kiro_crew.aws_vend import hold as aws_hold
from kiro_crew.kas_workflows.chat import needs_a_person

#: The approval card's meta field marking a card :func:`needs_person` raised.
CARD_META_KEY = web_ask_rule.CARD_META_KEY

#: What :func:`needs_person` answers for a plan handoff, which is also its audit reason.
PLAN_TERM = "kas_plan_handoff"

#: :func:`held_phrases`'s phrase for a plan handoff.
PLAN_HELD_PHRASE = "this request hands a Kiro Workflows run its plan"


def plan_handoff(event: Any) -> str:
    """:data:`PLAN_TERM` when *event* is a Kiro Agent workflow plan handoff, else ``""``.

    The plan source alone, told by the request's tool id, for a path that asks
    for no other source here.
    """
    return PLAN_TERM if needs_a_person(event) else ""


async def needs_person(event: Any) -> str:
    """Why a person must approve *event* (``web_ask_rule``'s term, :data:`PLAN_TERM`, or
    the AWS term), or ``""``."""
    return (
        web_ask_rule.needs_person(event) or plan_handoff(event) or await aws_hold.first_use(event)
    )


async def held_phrases(event: Any) -> list[str]:
    """*event*'s :func:`needs_person` answer as held limits; ``[]`` when nobody must approve."""
    phrases = web_ask_rule.held_phrases(event)
    if plan_handoff(event):
        phrases = [*phrases, PLAN_HELD_PHRASE]
    if await aws_hold.first_use(event):
        phrases = [*phrases, aws_hold.HELD_PHRASE]
    return phrases


def card_notice(term: str) -> str:
    """The line the approval card shows for a request :func:`needs_person` named."""
    if term == aws_hold.TERM:
        return aws_hold.CARD_NOTICE
    if term == PLAN_TERM:
        return f"Auto-approve not applied: {PLAN_HELD_PHRASE}, which a person approves."
    return web_ask_rule.card_notice(term)


#: The card fields that offer a standing grant (Trust for the chat, or for the tool).
_STANDING_GRANT_FIELDS = ("trust_grantable", "trust_command_grantable", "trust_base_grantable")


def strip_standing_grants(term: str, card_meta: dict[str, Any]) -> None:
    """Take the standing-grant offers off a first-use AWS card, in place.

    The card answers one call. Without the server's proof fields the card shows
    no Trust control, and the approve route refuses a trust verb sent for it.
    """
    if term == aws_hold.TERM:
        for name in _STANDING_GRANT_FIELDS:
            card_meta.pop(name, None)


def aws_card_mark(term: str) -> dict[str, str]:
    """The card field marking a first-use AWS card; ``{}`` for any other *term*.

    Such a card's text is the gateway's own (the account and role the request
    resolved to), which the tool call's row does not show, so every form of the
    card shows that text beside its choices.
    """
    return {"aws_first_use": "1"} if term == aws_hold.TERM else {}


def audit_reason(term: str) -> str:
    """The audit reason for an auto-approve withheld for *term*."""
    return term if term in (aws_hold.TERM, PLAN_TERM) else "web_ask_rule"


def held_audit_reason(term: str) -> str:
    """The audit reason for a held call: *term*'s, or the Bot limit's when there is none."""
    return audit_reason(term) if term else "bot_limit_held"


def decline_audit(term: str) -> tuple[str, str]:
    """``(error text, reason)`` for the audit row of an auto-approve withheld for *term*."""
    if term == aws_hold.TERM:
        return f"{aws_hold.HELD_PHRASE}, so a person must approve it", aws_hold.TERM
    if term == PLAN_TERM:
        return f"{PLAN_HELD_PHRASE}, so a person must approve it", PLAN_TERM
    return (
        "the organization's policy asks before this tool, so a person must approve it",
        "web_ask_rule",
    )


def headless_reason(phrases: list[str]) -> str:
    """The audit reason for refusing a call under *phrases* where nobody can be asked."""
    if aws_hold.HELD_PHRASE in phrases:
        held = aws_hold.TERM
    elif PLAN_HELD_PHRASE in phrases:
        held = PLAN_TERM
    else:
        held = "web_ask_rule"
    return f"{held}_headless"
