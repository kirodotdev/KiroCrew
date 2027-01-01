"""The calls no rule may approve on its own, and which of them an approval mode answers.

Five sources, asked together so a caller has one question to ask:

* an organisation's ``ask`` on a KAS call (``web_ask_rule``);
* a call of the AWS access tool (``aws_vend.hold``);
* a Kiro Agent workflow plan handoff (``kas_workflows.chat.needs_a_person``),
  because approving a plan is the person deciding what the run does next;
* a call Kiro Agent's own safety check found unsafe under Approve for me
  (``kas_approve_for_me.flagged_reason``);
* a cloud CLI command that cannot be undone (``security.soft_confirm``), only when
  the caller passes ``soft_confirm=True``: a caller that can show a card and is not
  under YOLO. A caller with nobody to ask leaves it off, so the call runs as before.

Every place that can answer a permission request without a person asks this
module beside the held Bot limits (``mate_held_rules.held_for``). A call named
here takes the held path there: no rung approves it on its own, a surface with
no approver refuses it, and its waiting card carries the person-only mark, so a
Trust or YOLO grant's sweep of waiting cards leaves it open. A plan handoff, a first
use of the AWS access tool and a flagged call are the exceptions there: every approval mode (a YOLO, an
``auto`` mode, a Trust whoever set it) and the Trust and YOLO sweeps answer them
as they answer any other request (:func:`held_past_trust`), in every kind of session.
In a messaging conversation a first AWS use takes the owner's own Trust or YOLO, never
the default ``auto`` or a sender's Trust (``messaging.person_holds``). A rule that is no
mode (a hook rule, a grant, a source's or a spawn rule, a default approval) leaves them
to a person, and a surface with no approver refuses them.

:func:`needs_person` and :func:`held_phrases` are coroutines because the AWS
source resolves an identity for the card, off the event loop, the first time it
sees a call.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from kiro_crew import web_ask_rule
from kiro_crew.aws_vend import hold as aws_hold
from kiro_crew.kas_workflows.chat import needs_a_person
from kiro_crew.security import soft_confirm as _soft

#: The approval card's meta field marking a card :func:`needs_person` raised.
CARD_META_KEY = web_ask_rule.CARD_META_KEY

#: What :func:`needs_person` answers for a plan handoff, which is also its audit reason.
PLAN_TERM = "kas_plan_handoff"

#: What :func:`needs_person` answers for a call Kiro Agent flagged, and its audit reason.
FLAG_TERM = "kas_safety_check"

#: What every surface but the chat says of a flagged call.
FLAG_NOTICE = "Kiro's safety check flagged this step."

#: How Kiro Agent's line on a flagged call starts, which a card says in its own words.
_FLAG_LEAD = "Kiro's safety check flagged this: "

#: The terms an approval mode answers with no card.
MODE_TERMS = (aws_hold.TERM, FLAG_TERM)

#: :func:`held_phrases`'s phrase for a flagged call.
FLAG_HELD_PHRASE = "Kiro's safety check flagged this call"

#: :func:`held_phrases`'s phrase for a plan handoff.
PLAN_HELD_PHRASE = "this request hands a Kiro Workflows run its plan"


def plan_handoff(event: Any) -> str:
    """:data:`PLAN_TERM` when *event* is a Kiro Agent workflow plan handoff, else ``""``.

    The plan source alone, told by the request's tool id.
    """
    return PLAN_TERM if needs_a_person(event) else ""


def flagged(event: Any) -> str:
    """Kiro Agent's line on a call its safety check found unsafe, else ``""``."""
    line = getattr(event, "kas_flagged", "")
    return line if isinstance(line, str) else ""


async def needs_person(
    event: Any, *, soft_confirm: bool = False, allowed: frozenset[str] = frozenset()
) -> str:
    """Why a person must approve *event* (the web term, :data:`PLAN_TERM`, the AWS term,
    :data:`FLAG_TERM` or the soft-confirm term), or ``""``.

    One term per request: the first source that holds the call names it, so one
    card asks once. *allowed* are the cloud services whose dangerous commands the
    session already allows (``session_approvals.cloud_services``).
    """
    return (
        web_ask_rule.needs_person(event)
        or await aws_hold.first_use(event)
        or (await _soft.held(event, allowed) if soft_confirm else "")
        or (FLAG_TERM if flagged(event) else "")
        or plan_handoff(event)
    )


async def held_phrases(
    event: Any, *, soft_confirm: bool = False, allowed: frozenset[str] = frozenset()
) -> list[str]:
    """*event*'s :func:`needs_person` answer as held limits; ``[]`` when nobody must approve."""
    phrases = web_ask_rule.held_phrases(event)
    if plan_handoff(event):
        phrases = [*phrases, PLAN_HELD_PHRASE]
    if await aws_hold.first_use(event):
        phrases = [*phrases, aws_hold.HELD_PHRASE]
    elif soft_confirm and await _soft.held(event, allowed):
        phrases = [*phrases, _soft.HELD_PHRASE]
    if flagged(event):
        phrases = [*phrases, FLAG_HELD_PHRASE]
    return phrases


def held_past_trust(phrases: list[str]) -> list[str]:
    """The *phrases* (:func:`held_phrases`, or the limits an approver reads inside
    ``mate_held_rules.held_call``) an approval mode still leaves to a person.

    Every phrase but a plan handoff's, a first AWS use's and a flagged call's: under YOLO,
    Trust or an ``auto`` mode they go ahead like any other request, as on the dashboard
    chat path. A hook rule, a grant or a default approval still leaves them to a person.
    """
    answered = (PLAN_HELD_PHRASE, aws_hold.HELD_PHRASE, FLAG_HELD_PHRASE)
    return [phrase for phrase in phrases if phrase not in answered]


def only_limits(phrases: list[str]) -> list[str]:
    """The held Bot limits and guard holds of *phrases*, without :func:`held_phrases`'s
    own that a mode answers or the request itself names again."""
    return [p for p in held_past_trust(phrases) if p != _soft.HELD_PHRASE]


def answered_by_mode(event: Any, mode: str) -> None:
    """Record that approval *mode* (``yolo``, ``trust``) answers *event*, for the sources
    whose record names who said yes (the AWS access tool's)."""
    aws_hold.answered_by(event, mode)


def term_past_mode(term: str, mode: str) -> str:
    """*term* (:func:`needs_person`) as a dashboard chat holds it under *mode*
    (``yolo``, ``trust`` or ``""``).

    It holds no plan handoff, which takes the path of any other request, and no first
    AWS use or flagged call while a mode answers.
    """
    return "" if term == PLAN_TERM or (mode and term in MODE_TERMS) else term


def card_notice(term: str) -> str:
    """The chat line beside the approval card of a request :func:`needs_person` named.

    None for a dangerous cloud command: its card says it, and what a yes covers. None for
    a flagged call, which shows Kiro Agent's own line whatever holds it (:func:`flagged`).
    """
    if term == aws_hold.TERM:
        return aws_hold.CARD_NOTICE
    if term == PLAN_TERM:
        return f"Auto-approve not applied: {PLAN_HELD_PHRASE}, which a person approves."
    if term in (_soft.TERM, FLAG_TERM):
        return ""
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


def flag_card_mark(event: Any) -> dict[str, str]:
    """The card fields of a call Kiro Agent flagged, whatever else holds it; ``{}`` for any
    other. ``safety_flagged`` says that it did, for every card. ``safety_flag_reason`` is why,
    in the engine's words, which quote the call: for the chat's own cards alone."""
    mark = flagged_mark(event)
    return mark and {**mark, "safety_flag_reason": flagged(event).removeprefix(_FLAG_LEAD)}


def flagged_mark(event: Any) -> dict[str, str]:
    """:func:`flag_card_mark` without why, for a card outside the call's own chat."""
    return {"safety_flagged": "1"} if flagged(event) else {}


async def soft_card_mark(
    term: str, event: Any, allowed: frozenset[str] = frozenset()
) -> dict[str, str]:
    """The card fields naming a soft-confirm card's row; ``{}`` for any other *term*."""
    return await _soft.card_mark(event, allowed) if term == _soft.TERM else {}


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
    return term if term in (aws_hold.TERM, PLAN_TERM, FLAG_TERM, _soft.TERM) else "web_ask_rule"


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
    if term == PLAN_TERM:
        return f"{PLAN_HELD_PHRASE}, so a person must approve it", PLAN_TERM
    if term == FLAG_TERM:
        return f"{FLAG_HELD_PHRASE}, so a person must approve it", FLAG_TERM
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
    elif PLAN_HELD_PHRASE in phrases:
        held = PLAN_TERM
    elif _soft.HELD_PHRASE in phrases:
        held = _soft.TERM
    elif FLAG_HELD_PHRASE in phrases:
        held = FLAG_TERM
    else:
        held = "web_ask_rule"
    return f"{held}_headless"
