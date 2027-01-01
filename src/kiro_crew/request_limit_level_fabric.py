"""With the runtime fabric on, which waiting prompt Kiro's request limit gate sends first.

While Kiro limits a user's requests, the gate (``agent_sdk.request_limit``) sends the
prompts that wait in the order interactive, normal, background. One rule names a turn's
level (:func:`level_for`): a person's message is interactive on every channel, the turn of
a worker that a conductor dispatched is background, and every other turn is normal. So a
fleet of workers, however large, waits behind the people, the scheduled jobs and the
sub-agents of a person's chat.

Three places ask it, each with what its turn already carries:

* a session claim (:func:`claimed`), which every turn on every channel makes: its start
  class says that a person waits for it, the work ledger that its chat is a worker;
* a dashboard turn, right before its prompt (:func:`turn_level`): only the chat's rows say
  which message a turn that goes on after an interruption belongs to;
* a sub-agent's run (:func:`run_level`), which has the level of the chat it works for.

Fabric-only: with the switch off a turn has the level main gives it.
"""

from __future__ import annotations

import asyncio
import weakref
from typing import TYPE_CHECKING, Any

from kiro_crew import turn_class
from kiro_crew.agent_sdk import request_limit
from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY, HUMAN_TURN_META_KEY
from kiro_crew.messaging.link import canonical_key

if TYPE_CHECKING:
    from kiro_crew.subagent import SubagentInfo

#: The level each task's last claim set. A task can run many turns, each with its own claim.
_LEVELS: "weakref.WeakKeyDictionary[asyncio.Task[Any], int]" = weakref.WeakKeyDictionary()


def level_for(person: bool, work: tuple[int | None, str | None] = (None, None)) -> int:
    """The level of a turn. *person*: it answers a person's message. *work*: what
    ``turn_class.classify`` reads of its chat, a worker when that names a conductor and no
    class of the chat's own."""
    if person:
        return request_limit.PRIORITY_INTERACTIVE
    own_class, conductor = work
    if own_class is None and conductor is not None:
        return request_limit.PRIORITY_BACKGROUND
    return request_limit.PRIORITY_NORMAL


def claimed(task: "asyncio.Task[Any]", person: bool, work: tuple[int | None, str | None]) -> None:
    """Set the level of the turn that the running *task* just claimed a session for.

    Bound to *task* alone, so a helper that a worker's turn starts in a task of its own,
    and may wait for, stays normal. Bound only when it differs from the last claim's: a
    sub-agent's run sets its level and its wait watch for its whole task, and a binding
    hides both.
    """
    level = level_for(person, work)
    if level != _LEVELS.get(task, request_limit.PRIORITY_NORMAL):
        _LEVELS[task] = level
        request_limit.bind(level)


def turn_level(turn: Any) -> int:
    """The level of a dashboard *turn*, asked right before its prompt.

    A turn that goes on after an interruption has the level of the message it goes on
    with. So one press of Resume all, which goes on with every chat at once, puts the
    people's chats first and not the workers'.
    """
    from kiro_crew.dashboard.transient_resume import opener

    if turn._directive_user_origin and not getattr(turn, "_turn_start_background", False):
        return level_for(True)
    goes_on = getattr(turn, "_synthetic_recovery_turn", False)
    row = opener(turn.slot.messages) if goes_on else getattr(turn, "_current_replay_message", None)
    if _from_a_person(row):
        return level_for(True)
    try:
        task = asyncio.current_task()
    except RuntimeError:  # no loop runs, so nothing was claimed
        task = None
    normal = request_limit.PRIORITY_NORMAL
    return normal if task is None else _LEVELS.get(task, normal)


def _from_a_person(row: dict | None) -> bool:
    """Whether a person wrote *row*: here, on a linked channel, or as a decision card's
    answer, which runs without the person's authority."""
    from kiro_crew.dashboard.state_parts.slot_transcript import answers_decision_card

    meta = (row or {}).get("meta")
    return isinstance(meta, dict) and (
        meta.get(HUMAN_TURN_META_KEY) is True
        or meta.get(CHANNEL_ORIGIN_META_KEY) is True
        or answers_decision_card(meta)
    )


async def run_level(info: "SubagentInfo") -> int:
    """The level of a sub-agent's run: its chat's, where a worker's sub-agents wait with
    the workers. Normal when a person asked for it, in a worker's chat too."""
    chat = info.root_session_key or info.parent_session_key
    if info.person_child or not chat:
        return level_for(False)
    return level_for(False, await turn_class.classify(canonical_key(chat)))
