"""The calls only a person may approve, whatever approval mode is on.

Five sources, asked together so a caller has one question to ask:

* an organisation's ``ask`` on a KAS call (``web_ask_rule``);
* a call of the AWS access tool (``aws_vend.hold``);
* a Kiro Agent workflow plan handoff (``kas_workflows.chat.needs_a_person``),
  because approving a plan is the person deciding what the run does next;
* Google Antigravity's own question whether to trust a folder's hook commands
  (``acp.antigravity_hooks_trust``), because a yes is stored for the folder and
  lets its hooks run in every later session there;
* a cloud CLI command that cannot be undone (``security.soft_confirm``), only when
  the caller passes ``soft_confirm=True``: a caller that can show a card and is not
  under YOLO. A caller with nobody to ask leaves it off, so the call runs as before.

Every place that can answer a permission request without a person asks this
module beside the held Bot limits (``mate_held_rules.held_for``). A call named
here takes the held path there: no rung approves it on its own, a surface with
no approver refuses it, and its waiting card carries the person-only mark, so a
Trust or YOLO grant's sweep of waiting cards leaves it open. A plan handoff is
the exception there: every approval mode (a YOLO, an ``auto`` mode, a Trust
whoever set it) and the Trust and YOLO sweeps answer it
as they answer any other request (:func:`held_past_trust`), while a rule that is no
mode (a hook rule, a grant, a source's or a spawn rule, a default approval) leaves
it to a person and a surface with no approver refuses it.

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

#: :func:`held_phrases`'s phrase for a plan handoff.
PLAN_HELD_PHRASE = "this request hands a Kiro Workflows run its plan"

#: What :func:`needs_person` answers for Antigravity's hooks-trust question.
HOOKS_TRUST_TERM = "antigravity_hooks_trust"

#: :func:`held_phrases`'s phrase for Antigravity's hooks-trust question.
HOOKS_TRUST_HELD_PHRASE = "Antigravity asks whether to trust this folder's hook commands"


def plan_handoff(event: Any) -> str:
    """:data:`PLAN_TERM` when *event* is a Kiro Agent workflow plan handoff, else ``""``.

    The plan source alone, told by the request's tool id.
    """
    return PLAN_TERM if needs_a_person(event) else ""


def hooks_trust(event: Any) -> str:
    """:data:`HOOKS_TRUST_TERM` when *event* is Antigravity's hooks-trust question, else ``""``."""
    return HOOKS_TRUST_TERM if getattr(event, "antigravity_hooks_trust", False) is True else ""


async def needs_person(event: Any, *, soft_confirm: bool = False) -> str:
    """Why a person must approve *event* (the web term, :data:`HOOKS_TRUST_TERM`,
    :data:`PLAN_TERM`, the AWS or the soft-confirm term), or ``""``.

    One term per request: the first source that holds the call names it, so one
    card asks once.
    """
    return (
        web_ask_rule.needs_person(event)
        or hooks_trust(event)
        or plan_handoff(event)
        or await aws_hold.first_use(event)
        or (await _soft.held(event) if soft_confirm else "")
    )


def unattended_held_phrases(event: Any) -> list[str]:
    """The held limits a surface with nobody to ask refuses *event* on, for the paths
    that read no other source: an organisation's web ask and Antigravity's hooks-trust
    question. ``[]`` when neither holds it."""
    phrases = web_ask_rule.held_phrases(event)
    if hooks_trust(event):
        phrases = [*phrases, HOOKS_TRUST_HELD_PHRASE]
    return phrases


async def held_phrases(event: Any, *, soft_confirm: bool = False) -> list[str]:
    """*event*'s :func:`needs_person` answer as held limits; ``[]`` when nobody must approve."""
    phrases = web_ask_rule.held_phrases(event)
    if hooks_trust(event):
        phrases = [*phrases, HOOKS_TRUST_HELD_PHRASE]
    if plan_handoff(event):
        phrases = [*phrases, PLAN_HELD_PHRASE]
    if await aws_hold.first_use(event):
        phrases = [*phrases, aws_hold.HELD_PHRASE]
    elif soft_confirm and await _soft.held(event):
        phrases = [*phrases, _soft.HELD_PHRASE]
    return phrases


def held_past_trust(phrases: list[str]) -> list[str]:
    """The *phrases* (:func:`held_phrases`, or the limits an approver reads inside
    ``mate_held_rules.held_call``) an approval mode still leaves to a person.

    Every phrase but a plan handoff's: under YOLO, Trust or an ``auto`` mode a plan
    goes ahead like any other request, as on the dashboard chat path. A hook rule, a
    grant or a default approval still leaves a plan to a person.
    """
    return [phrase for phrase in phrases if phrase != PLAN_HELD_PHRASE]


def term_past_trust(term: str) -> str:
    """*term* (:func:`needs_person`), or ``""`` for a plan handoff.

    The dashboard chat holds no plan handoff: it takes the path of any other request.
    """
    return "" if term == PLAN_TERM else term


def card_notice(term: str) -> str:
    """The line the approval card shows for a request :func:`needs_person` named."""
    if term == aws_hold.TERM:
        return aws_hold.CARD_NOTICE
    if term == PLAN_TERM:
        return f"Auto-approve not applied: {PLAN_HELD_PHRASE}, which a person approves."
    if term == HOOKS_TRUST_TERM:
        return f"Auto-approve not applied: {HOOKS_TRUST_HELD_PHRASE}, which a person decides."
    if term == _soft.TERM:
        return _soft.CARD_NOTICE
    return web_ask_rule.card_notice(term)


#: The card fields that offer a standing grant (Trust for the chat, or for the tool).
_STANDING_GRANT_FIELDS = ("trust_grantable", "trust_command_grantable", "trust_base_grantable")


def strip_standing_grants(term: str, card_meta: dict[str, Any]) -> None:
    """Take the standing-grant offers off a first-use AWS, a soft-confirm or a
    hooks-trust card, in place.

    The card answers one call. Without the server's proof fields the card shows
    no Trust control, and the approve route refuses a trust verb sent for it. A
    soft-confirm row is turned off for good only by its own Always allow.
    """
    if term in (aws_hold.TERM, _soft.TERM, HOOKS_TRUST_TERM):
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
    return (
        term if term in (aws_hold.TERM, PLAN_TERM, _soft.TERM, HOOKS_TRUST_TERM) else "web_ask_rule"
    )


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
    if term == HOOKS_TRUST_TERM:
        return f"{HOOKS_TRUST_HELD_PHRASE}, so a person must answer it", HOOKS_TRUST_TERM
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
    elif HOOKS_TRUST_HELD_PHRASE in phrases:
        held = HOOKS_TRUST_TERM
    elif PLAN_HELD_PHRASE in phrases:
        held = PLAN_TERM
    elif _soft.HELD_PHRASE in phrases:
        held = _soft.TERM
    else:
        held = "web_ask_rule"
    return f"{held}_headless"
