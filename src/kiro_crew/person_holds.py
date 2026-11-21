"""Permission requests only a person may answer, judged from the request alone.

Two KAS requests wait for a person in every approval mode, on every approval
ladder: an organisation's ``ask`` on a web call (:mod:`kiro_crew.web_ask_rule`),
and a Kiro Agent workflow plan handoff
(:func:`kiro_crew.kas_workflows.chat.needs_a_person`), because approving a plan is
the person deciding what the run does next. A ladder reads both here, beside a
held Bot limit (``mate_held_rules.held_for``, the one hold that needs the session),
and routes all three one way: no auto-approve rung answers the request, the
approver is asked as a person's (``mate_held_rules.held_call``), a trust or YOLO
sweep of pending approvals leaves it open (``person_only``), and a surface with no
approver refuses it. A gate deny still refuses first.

``test/test_person_holds.py`` lists every approval ladder.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import web_ask_rule
from kiro_crew.kas_workflows.chat import needs_a_person

#: The audit code of a refused or withheld plan handoff, beside ``web_ask_rule``.
PLAN_HANDOFF_CODE = "kas_plan_handoff"

#: Every code :func:`hold_code` returns, for a table keyed by them.
HOLD_CODES: tuple[str, ...] = ("web_ask_rule", PLAN_HANDOFF_CODE)

#: :func:`held_phrases`'s phrase for a plan handoff.
_PLAN_HANDOFF_PHRASE = "this request hands a Kiro Workflows run its plan"


def held_phrases(event: Any) -> list[str]:
    """Why only a person may approve *event*, one phrase per reason; ``[]`` when nothing holds it."""
    phrases = list(web_ask_rule.held_phrases(event))
    if needs_a_person(event):
        phrases.append(_PLAN_HANDOFF_PHRASE)
    return phrases


def hold_code(event: Any) -> str:
    """The audit code of the reason *event* is held, or ``""`` when nothing holds it.

    ``"web_ask_rule"`` for an organisation's web ask, :data:`PLAN_HANDOFF_CODE` for a
    plan handoff; a KAS request is never both, since each is told by its tool id.
    """
    if web_ask_rule.needs_person(event):
        return "web_ask_rule"
    if needs_a_person(event):
        return PLAN_HANDOFF_CODE
    return ""


def unattended_refusal(event: Any) -> str:
    """The host's reason for refusing *event* on a surface with nobody to ask, or ``""``
    when nothing holds it."""
    phrases = held_phrases(event)
    if not phrases:
        return ""
    return "; ".join(phrases) + ", so a person must approve it, and this surface has no approver"
