"""How a sub-agent run ended, as one closed vocabulary.

:class:`SubagentEnding` is the fine-grained ending computed from the run record
(``SubagentInfo.ending``); the parent's completion announce reads it, and only
``outcome`` goes out on the wire. Its :attr:`~SubagentEnding.coarse` value is the
three-way ``outcome`` (``completed`` / ``failed`` / ``stopped``) that
the task queue, the panels, the metrics series and the crew log already read, so
adding a finer ending changes none of them.
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.subagent import SubagentInfo


class SubagentEnding(str, Enum):
    """The ending of one sub-agent run.

    ``COMPLETED``: the run ended normally with an answer.
    ``PARTIAL``: the run ended without an error, but its answer is incomplete, for
    example a turn that called tools and then wrote no reply.
    ``INTERRUPTED_BY_PARENT``: a deliberate stop from outside the run, which is a
    user Stop, the parent's own Stop or the parent conversation ending.
    ``REAPED``: a deadline or the reaper ended the run: its own execution
    timeout, or a reap for a deadline, a startup or start-queue limit, a silent
    first prompt or a spawn approval that never came.
    ``FAILED``: the run's own error.
    """

    COMPLETED = "completed"
    PARTIAL = "partial"
    INTERRUPTED_BY_PARENT = "interrupted_by_parent"
    REAPED = "reaped"
    FAILED = "failed"

    @property
    def coarse(self) -> str:
        """The three-way ``outcome`` this ending is reported as."""
        return _COARSE[self]


_COARSE: dict[SubagentEnding, str] = {
    SubagentEnding.COMPLETED: "completed",
    SubagentEnding.PARTIAL: "completed",
    SubagentEnding.INTERRUPTED_BY_PARENT: "stopped",
    SubagentEnding.REAPED: "failed",
    SubagentEnding.FAILED: "failed",
}


#: What an ``INTERRUPTED_BY_PARENT`` ending is told as, after the subject that names
#: who stopped it ("Stopped by the user", "Stopped"). The parent's completion event
#: and the sub-agent read tools say it in these same words.
STOPPED_BEFORE_COMPLETING = (
    "before completing. Do NOT treat this as a finished result or retry it unprompted."
)
#: The same, for a stop that landed as the run finished its whole answer.
STOPPED_AS_IT_FINISHED = "as it finished its answer. Do NOT retry it unprompted."
#: The who/why of a run whose start card a person rejected (``SubagentInfo._stop_origin``).
START_REJECTED_ORIGIN = "the person rejected its start"
#: What the parent is told of that run, in the words a rejected tool call is told in
#: (``dashboard/approval_news.py``). Said by the completion event and by every read of it.
START_REJECTED_NOTE = (
    "The person rejected the start of this sub-agent. It did not run. Do not start it, or "
    "another sub-agent for the same work, again unless the person asks for it."
)


def mark_start_rejected(info: SubagentInfo) -> None:
    """Record that a person said no to *info*'s start card.

    A person's no is a neutral stop, not a failure of the run, so ``error`` stays unset.
    A refusal nobody answered (no surface, a closed window) is a failure and never comes here.
    """
    info.user_stopped = True
    info.start_rejected = True
    info._stop_origin = START_REJECTED_ORIGIN


def classify_ending(
    *, user_stopped: bool, error: str, deadline_ending: bool, partial: bool
) -> SubagentEnding:
    """The ending a run record describes, decided in one fixed order.

    A stop wins over an error, as the three-way ``outcome`` always has: a stopped
    run's error text names what the stop could not do, not a failure of the run.
    An error is ``reaped`` only when a deadline or the reaper wrote it; an error
    the run recorded first stays ``failed`` even when a reap later tore the run
    down. ``partial`` without an error is an incomplete answer, still reported
    as ``completed``.
    """
    if user_stopped:
        return SubagentEnding.INTERRUPTED_BY_PARENT
    if error:
        return SubagentEnding.REAPED if deadline_ending else SubagentEnding.FAILED
    if partial:
        return SubagentEnding.PARTIAL
    return SubagentEnding.COMPLETED
