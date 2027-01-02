"""Tell the agent that Pause all cut its work, when a person's queued words run first.

Resume all continues the stopped turn, except where the person queued a message while paused:
that message runs in place of the Continue (``handlers/crew_pause.py``). The agent is not
otherwise told that its turn and background commands were cut, so it answers the message and
leaves the earlier step undone.

One pause owes one line (``slot._pause_cut_owed``, memory only), claimed by the first turn a
person's words start. It travels as a gateway notice (``slot._pending_subagent_failures``), so
a turn the model never read keeps it, and a person's Stop takes it back.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import crew_pause
from kiro_crew.dashboard import refused_request
from kiro_crew.dashboard.chat_utils_injected_rows import persons_send
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

LINE = (
    "[Kiro Crew] The person paused all work and has now resumed it. The pause interrupted your "
    "work. Answer the message below, then carry on with what you were doing, unless that "
    "message changes it. If a background command was running, check its status and how far it "
    "got before you start it again."
)


def mark(slot: Any) -> None:
    """*slot*'s turn or job was stopped by a pause that is now being lifted.

    Called while the pause still holds the queue, so no turn can start unmarked. Not where a
    person's Stop ended that turn meanwhile.
    """
    if slot is not None and not crew_pause.stop_pressed(slot):
        slot._pause_cut_owed = True


def _claim(slot: Any, person: bool) -> None:
    """A person's words run in place of the Continue: queue the line for their turn, once."""
    if person and getattr(slot, "_pause_cut_owed", False) is True:
        slot._pause_cut_owed = False
        if LINE not in slot._pending_subagent_failures:
            slot._pending_subagent_failures.append(LINE)


def tell(slot: Any, consumed: list[dict[str, Any]]) -> None:
    """A queue drain starts a turn with *consumed*.

    A restored card carries no sender stamp; only a person's plain prompts are restored.
    """
    _claim(slot, any(persons_send(e) or e.get(RESTORED_QUEUE_KEY) for e in consumed))


def at_turn(turn: Any) -> None:
    """A turn builds its prompt: a person's send that never queued claims the line here.

    A Continue or another recovery turn carries the cut work on by itself.
    """
    if turn._synthetic_recovery_turn:
        turn.slot._pause_cut_owed = False
    else:
        _claim(turn.slot, bool(turn._directive_user_origin and not turn._turn_actor))


def take_back(slot: Any) -> None:
    """A person's Stop: nothing is left to carry on."""
    slot._pause_cut_owed = False
    pending = getattr(slot, "_pending_subagent_failures", None)
    if pending:
        pending[:] = [one for one in pending if one != LINE]


def still_due(slot: Any, notices: list[str]) -> list[str]:
    """*notices* of a turn the model never read, less the line when a person stopped that turn."""
    if not crew_pause.stop_pressed(slot):
        return notices
    return [one for one in notices if one != LINE]


def brings_no_words(notice: str) -> bool:
    """Whether *notice* is Kiro Crew's own line, so who may answer the turn's cards stays."""
    return notice == LINE or refused_request.is_line(notice)
