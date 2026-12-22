"""Which rungs of the channel approval ladder pass a call held for a person.

``TurnDriver`` asks these with the list ``mate_held_rules.held_for`` and
``person_ask.held_phrases`` give a call. A plan handoff held for nothing else
(``person_ask.held_past_trust``) passes the two Trust rungs and ``auto``, which are
approval modes, and not the spawn hook, which is a rule. Only a decider reaches a
person, and under ``auto`` or ``trust`` most channels build none (messaging.md, "A
held request skips the ladder"), so a held call is refused there, never approved.
"""

from __future__ import annotations

from typing import Any, Callable


def held_for_person(approval_mode: str, held: list[str] | None) -> bool:
    """Whether *held* leaves a call to a person under the driver's *approval_mode*.

    ``auto`` and a permitted ``trust`` answer a plan approval held for nothing else
    (``person_ask.held_past_trust``), as Trust and YOLO do on the dashboard.
    """
    from kiro_crew.approval_mode_policy import session_mode_permitted
    from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_TRUST
    from kiro_crew.person_ask import held_past_trust

    if not held:
        return False
    if held_past_trust(held) or approval_mode not in (APPROVAL_AUTO, APPROVAL_TRUST):
        return True
    return approval_mode == APPROVAL_TRUST and not session_mode_permitted("trust")


def asks_person(approval_mode: str, held: list[str] | None) -> bool:
    """Whether the driver shows *held*'s call to its decider under *approval_mode*.

    Always under ``interactive``; otherwise as :func:`held_for_person` says.
    """
    from kiro_crew.messaging.driver import APPROVAL_INTERACTIVE

    return approval_mode == APPROVAL_INTERACTIVE or held_for_person(approval_mode, held)


def hook_approves(hook: Callable[[Any], bool] | None, event: Any, held: list[str]) -> bool:
    """Whether the spawn hook *hook* approves *event*; never a call *held* for a person."""
    return not held and hook is not None and hook(event)
