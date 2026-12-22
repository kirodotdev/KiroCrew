"""Which rungs of the channel approval ladder pass a call held for a person.

``TurnDriver`` asks these with :func:`holds_on`'s list: what ``mate_held_rules.held_for``
and ``person_ask.held_phrases`` give a call. A plan handoff or a first AWS use held for
nothing else (``person_ask.held_past_trust``) passes the two Trust rungs, and a plan
handoff ``auto`` too, which are approval modes, and not the spawn hook, which is a rule;
a live YOLO passes a held Bot limit too (:func:`yolo_answers`). A sender's own Trust is
not the owner's, and ``auto`` is a channel's default the owner did not pick for the
conversation, so neither confirms an AWS account and role. Only a decider reaches a
person, and under ``auto`` or ``trust`` most channels build none (messaging.md, "A held
request skips the ladder"), so any other held call is refused there, never approved.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable


def yolo_answers(driver: Any) -> bool:
    """Whether a live YOLO answers *driver*'s turn, read now.

    Never on a turn that takes none of the owner's grants (``auto_approve_session`` is
    None: a guest, or a sender who is not the channel's owner). A turn a person drives
    passes its surface's own check (``soft_confirm_yolo``). A monitor wake passes none,
    so nobody is asked about its cloud commands and each one is audited
    (``TurnDriver._soft_confirm_asks``); there the process-wide grant counts.
    """
    if driver.auto_approve_session is None:
        return False
    if driver.soft_confirm_yolo is not None:
        return driver.soft_confirm_yolo()
    from kiro_crew.safety_override import safety_override

    return safety_override().is_active()


async def holds_on(driver: Any, event: Any) -> list[str]:
    """What holds *event* for a person on *driver*'s turn, ``[]`` when nothing does."""
    from kiro_crew import mate_held_rules, person_ask

    limits = await asyncio.to_thread(
        mate_held_rules.held_for,
        event,
        session_key=driver.audit_session_key,
        agent=driver.audit_agent,
    )
    if yolo_answers(driver):
        limits = mate_held_rules.past_yolo(limits)
    asks = driver._soft_confirm_asks()
    return list(limits) + await person_ask.held_phrases(event, soft_confirm=asks)


def auto_reason(driver: Any, event: Any, held: list[str]) -> str:
    """The rung that approves *event* before the interactive ladder, or ``""``: the spawn
    hook, the session's Trust or a YOLO, or the sender's own Trust.

    The sender's own Trust is another person's grant, so it confirms no AWS account and
    role: that stays with the owner's modes and a person's answer.
    """
    from kiro_crew.aws_vend.hold import HELD_PHRASE as AWS_FIRST_USE
    from kiro_crew.person_ask import answered_by_mode, held_past_trust

    if held_past_trust(held):
        return ""
    if hook_approves(driver.auto_approve_tool, event, held):
        return "hook_auto_approve"
    if driver.auto_approve_session is not None and driver.auto_approve_session():
        answered_by_mode(event, "yolo" if yolo_answers(driver) else "trust")
        return "session_trust"
    if AWS_FIRST_USE in held or driver.auto_approve_sender is None:
        return ""
    return "sender_trust" if driver.auto_approve_sender(event) else ""


def mode_approves(driver: Any, event: Any) -> bool:
    """True, with *event* recorded as the approval mode's answer rather than a person's."""
    from kiro_crew.person_ask import answered_by_mode

    answered_by_mode(event, "yolo" if yolo_answers(driver) else "trust")
    return True


def held_for_person(approval_mode: str, held: list[str] | None) -> bool:
    """Whether *held* leaves a call to a person under the driver's *approval_mode*.

    ``auto`` and a permitted ``trust`` answer a plan approval held for nothing else
    (``person_ask.held_past_trust``), and ``trust`` a first AWS use too, as Trust does on
    the dashboard.
    """
    from kiro_crew.approval_mode_policy import session_mode_permitted
    from kiro_crew.aws_vend.hold import HELD_PHRASE as AWS_FIRST_USE
    from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_TRUST
    from kiro_crew.person_ask import held_past_trust

    if not held:
        return False
    if held_past_trust(held) or approval_mode not in (APPROVAL_AUTO, APPROVAL_TRUST):
        return True
    if approval_mode == APPROVAL_AUTO and AWS_FIRST_USE in held:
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
