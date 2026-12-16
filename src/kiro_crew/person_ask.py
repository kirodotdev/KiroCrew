"""The calls only a person may approve, whatever approval mode is on.

Three sources, asked together so a caller has one question to ask:

* an organisation's ``ask`` on a KAS call (``web_ask_rule``);
* a call of the AWS access tool (``aws_vend.hold``);
* a cloud CLI command that cannot be undone (``security.soft_confirm``), only when
  the caller passes ``soft_confirm=True``: a caller that can show a card and is not
  under YOLO. A caller with nobody to ask leaves it off, so the call runs as before.

Every place that can answer a permission request without a person asks this
module beside the held Bot limits (``mate_held_rules.held_for``). A call named
here takes the held path there: no rung approves it on its own, a surface with
no approver refuses it, and its waiting card carries the person-only mark, so a
Trust or YOLO grant's sweep of waiting cards leaves it open.

The functions are coroutines because the AWS source resolves an identity for
the card, off the event loop, the first time it sees a call.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from kiro_crew import web_ask_rule
from kiro_crew.aws_vend import hold as aws_hold
from kiro_crew.security import soft_confirm as _soft

#: The approval card's meta field marking a card :func:`needs_person` raised.
CARD_META_KEY = web_ask_rule.CARD_META_KEY


async def needs_person(event: Any, *, soft_confirm: bool = False) -> str:
    """Why a person must approve *event* (the web, AWS or soft-confirm term), or ``""``.

    One term per request: the first source that holds the call names it, so one
    card asks once.
    """
    return (
        web_ask_rule.needs_person(event)
        or await aws_hold.first_use(event)
        or (await _soft.held(event) if soft_confirm else "")
    )


async def held_phrases(event: Any, *, soft_confirm: bool = False) -> list[str]:
    """*event*'s :func:`needs_person` answer as held limits; ``[]`` when nobody must approve."""
    phrases = web_ask_rule.held_phrases(event)
    if await aws_hold.first_use(event):
        phrases = [*phrases, aws_hold.HELD_PHRASE]
    elif soft_confirm and await _soft.held(event):
        phrases = [*phrases, _soft.HELD_PHRASE]
    return phrases


def card_notice(term: str) -> str:
    """The line the approval card shows for a request :func:`needs_person` named."""
    if term == aws_hold.TERM:
        return aws_hold.CARD_NOTICE
    if term == _soft.TERM:
        return _soft.CARD_NOTICE
    return web_ask_rule.card_notice(term)


#: The card fields that offer a standing grant (Trust for the chat, or for the tool).
_STANDING_GRANT_FIELDS = ("trust_grantable", "trust_command_grantable", "trust_base_grantable")


def strip_standing_grants(term: str, card_meta: dict[str, Any]) -> None:
    """Take the standing-grant offers off a first-use AWS or a soft-confirm card, in place.

    The card answers one call. Without the server's proof fields the card shows
    no Trust control, and the approve route refuses a trust verb sent for it. A
    soft-confirm row is turned off for good only by its own Always allow.
    """
    if term in (aws_hold.TERM, _soft.TERM):
        for name in _STANDING_GRANT_FIELDS:
            card_meta.pop(name, None)


def aws_card_mark(term: str) -> dict[str, str]:
    """The card field marking a first-use AWS card; ``{}`` for any other *term*.

    Such a card's text is the gateway's own (the account and role the request
    resolved to), which the tool call's row does not show, so every form of the
    card shows that text beside its choices.
    """
    return {"aws_first_use": "1"} if term == aws_hold.TERM else {}


async def soft_card_mark(term: str, event: Any) -> dict[str, str]:
    """The card fields naming a soft-confirm card's row; ``{}`` for any other *term*."""
    return await _soft.card_mark(event) if term == _soft.TERM else {}


def soft_card_text(mark: Mapping[str, Any]) -> str:
    """The high-risk line and the row's reason a Slack or channel card shows, from
    :func:`soft_card_mark`'s fields; ``""`` when *mark* names no row."""
    if not mark.get("soft_confirm"):
        return ""
    return f"{_soft.HIGH_RISK_LINE} {mark.get('soft_confirm_why', '')}".rstrip()


async def soft_card_line(phrases: list[str], event: Any) -> str:
    """:func:`soft_card_text` for *event* when *phrases* (:func:`held_phrases`) hold
    it for soft confirm; ``""`` otherwise."""
    return soft_card_text(await _soft.card_mark(event)) if _soft.HELD_PHRASE in phrases else ""


def audit_reason(term: str) -> str:
    """The audit reason for an auto-approve withheld for *term*."""
    return term if term in (aws_hold.TERM, _soft.TERM) else "web_ask_rule"


def held_audit_reason(term: str, held: Iterable[str] = ()) -> str:
    """The audit reason for a held call: *term*'s, else a Bot limit's.

    *held* are the limits the call is held under: when each is a backend guard
    hold, the reason is the guard's own.
    """
    if term:
        return audit_reason(term)
    from kiro_crew.subagent_backend_guards import HELD_REASON, BackendGuardHold

    held = list(held)
    if held and all(isinstance(limit, BackendGuardHold) for limit in held):
        return HELD_REASON
    return "bot_limit_held"


def decline_audit(term: str) -> tuple[str, str]:
    """``(error text, reason)`` for the audit row of an auto-approve withheld for *term*."""
    if term == aws_hold.TERM:
        return f"{aws_hold.HELD_PHRASE}, so a person must approve it", aws_hold.TERM
    if term == _soft.TERM:
        return f"{_soft.HELD_PHRASE}, so a person must approve it", _soft.TERM
    return (
        "the organization's policy asks before this tool, so a person must approve it",
        "web_ask_rule",
    )


def headless_reason(phrases: list[str]) -> str:
    """The audit reason for refusing a call under *phrases* where nobody can be asked."""
    if aws_hold.HELD_PHRASE in phrases:
        held = aws_hold.TERM
    elif _soft.HELD_PHRASE in phrases:
        held = _soft.TERM
    else:
        held = "web_ask_rule"
    return f"{held}_headless"
