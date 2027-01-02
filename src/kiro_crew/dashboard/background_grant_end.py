"""What becomes of a background job when the YOLO that approved it ends.

``dashboard.background_tasks`` stops a job once no YOLO holds it. A chat a person moved to
Trust keeps its job (:func:`trust_holds`): that Trust has no end and approves the same
call with no card. Every other end stops the job and says so (:data:`NOTICE`), and so does
the end under Trust of a job whose call Trust would have asked about: what Trust says is
recorded as the call is approved (:func:`note_trusted_call`) and goes to its job
(``BackgroundTask.trusted_call``).
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from kiro_crew.agent_sdk import background_tasks as bt

logger = logging.getLogger(__name__)

NOTICE = (
    '⚠ Kiro Crew is stopping the background job "{description}" in this chat: the YOLO '
    "that approved it ended."
)


#: The calls Trust would approve with no card, newest last (:func:`note_trusted_call`). A
#: call that is not here stops with the YOLO that approved it: one Trust asks about, one
#: never read, or one dropped past the bound.
TRUSTED_CALLS: OrderedDict[str, None] = OrderedDict()
TRUSTED_CALLS_MAX = 1024


async def note_trusted_call(
    slot: Any, event: Any, *, mode: str, held: bool, term: str, allowed: frozenset[str]
) -> None:
    """Record whether Trust would approve *event*'s call with no card. No deny rule is read
    here (:func:`note_denied_call`).

    *held*: a Bot limit with no earlier yes holds it. *term*: what else only a person may
    answer. Under YOLO (*mode*) a dangerous cloud command is not in *term*, so it is read
    here; *allowed* are the services with an earlier yes.
    """
    from kiro_crew.aws_vend import hold as aws_hold
    from kiro_crew.dashboard.background_tasks import timed_grant_on
    from kiro_crew.security import soft_confirm

    call = getattr(event, "tool_call_id", "") or ""
    forget_call(call)
    if not call or held or term not in ("", aws_hold.TERM):
        return
    if mode == "yolo":
        if not timed_grant_on(slot):
            return  # no end of that YOLO asks
        try:
            if not slot.unattended and await soft_confirm.held(event, allowed):
                return
        except Exception:  # noqa: BLE001 -- unknown: the job stops when the YOLO ends
            logger.debug("background jobs: cloud command not read", exc_info=True)
            return
    TRUSTED_CALLS[call] = None
    while len(TRUSTED_CALLS) > TRUSTED_CALLS_MAX:
        TRUSTED_CALLS.popitem(last=False)


def note_denied_call(slot: Any, tool_call_id: str | None, key: str, stop: str) -> None:
    """The deny rule *key* refuses the call, so Trust asks about it, unless Trust passes the
    rule: by the rule's own *stop*, or by an earlier yes in the session."""
    from kiro_crew.dashboard import session_approvals
    from kiro_crew.security import deny_scope

    if deny_scope.applies_in(stop, deny_scope.STOP_TRUST) and not session_approvals.covers(
        slot, session_approvals.deny_kind(key)
    ):
        forget_call(tool_call_id)


def forget_call(tool_call_id: str | None) -> None:
    """Trust would ask about the call, or its result came back."""
    TRUSTED_CALLS.pop(tool_call_id or "", None)


def trusts_call(tool_call_id: str | None) -> bool:
    """Whether Trust would approve the call with no card (:func:`note_trusted_call`)."""
    return tool_call_id in TRUSTED_CALLS


#: The grant ends that wait for a pick of Trust to write its mode: a list for each such pick
#: running now.
_WAITING: list[list[Callable[[], object]]] = []


def after_trust_pick(end: Callable[[], object]) -> None:
    """Run *end*, a grant's end, now, or once the running picks of Trust are written. On the loop."""
    if _WAITING:
        _WAITING[-1].append(end)
    else:
        end()


@contextmanager
def ends_wait_for_pick(mode: str) -> Iterator[None]:
    """Around the end of the gateway's YOLO that a pick of *mode* makes, on the loop.

    A pick of Trust for every chat ends that YOLO first and then, with no yield between,
    writes the chats' mode. What the end stops is judged by the mode the person picked: it
    waits until the pick yields again, whether the mode was written or refused.
    """
    if mode != "trust":
        yield
        return
    waiting: list[Callable[[], object]] = []
    _WAITING.append(waiting)

    def release() -> None:
        _WAITING[:] = [other for other in _WAITING if other is not waiting]
        for end in waiting:
            after_trust_pick(end)

    try:
        yield
    finally:
        asyncio.get_running_loop().call_soon(release)


def trust_holds(state: Any, session_key: str, tool_call_id: str | None) -> bool:
    """Whether chat *session_key* is on Trust now and it approves the call with no card."""
    return trusts_call(tool_call_id) and _on_lasting_trust(state, session_key)


def _on_lasting_trust(state: Any, session_key: str) -> bool:
    """Whether chat *session_key* is on a Trust with no end: the chat's own, never a scoped
    grant, which lapses. Never a cron run's or a sub-agent's own session, which has no slot.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return bool(session_key) and any(
        getattr(slot, "_trust", False) is True and effective_session_key(slot) == session_key
        for slot in list(state._slots.values())
    )


def released_to_trust(state: Any, session_id: str, task: bt.BackgroundTask) -> bool:
    """Whether *task*'s chat is on Trust, which then holds it for good: a later move of the
    chat to Normal leaves it running, as it leaves any job Trust approved."""
    chat = bt.STORE.session_key_of(session_id)
    if not (task.trusted_call and _on_lasting_trust(state, chat)):
        return False
    task.under_timed_grant = False
    task.timed_grant_holder = None
    return True


def notice(task: bt.BackgroundTask) -> str:
    """The stop's line for the person and, as its reason, for the model."""
    return NOTICE.format(description=task.description or task.id)
