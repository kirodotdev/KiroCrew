"""Which background jobs Kiro Crew moved to the background by hand, and when each began.

KAS names the moment a call moved to the background as its job's start. A call KAS
moves itself moved a fixed time after its command began
(``dashboard.background_job_relief._AUTO_MOVE_SECS``). A call a person moved, with the
Stop-and-background button or a steer, moved at any moment, so its job's start says
nothing of when its command began: the command started nearest that moment may be another
one, run in the foreground: KAS starts a step's next command as this one moves. So each
running call's own start is kept (:func:`note_call`), and so is the moment of the ask. A
memory stop that ties a job to its command by start time reads both for such a job
(``background_job_relief.job_start``): its command began near that start, before the ask.

Both moves go through ``background_tasks.provider_job_call`` with ``METHOD_JOB_MOVE``,
which records the call before it asks (:func:`asking`) and the job KAS names after
(:func:`answered`). A call KAS answers it did not move is forgotten, since KAS may still
move it itself later. Both records live on the store (``BackgroundTaskStore.hand_moved``
and ``calls_running``), each bounded by :data:`MOVED_MAX`.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.background_tasks import BackgroundTask, BackgroundTaskStore

logger = logging.getLogger(__name__)

#: The most call and job ids kept; the oldest go first. A job lives a few hours at most.
MOVED_MAX = 1024

#: KAS's answers that say the call did not move: no job came of this ask.
NOT_MOVED = frozenset({"ended", "not_movable", "move_failed"})


class Move(NamedTuple):
    """One move by hand, in epoch seconds."""

    began: float | None  # when the call's command began; None: not seen
    asked: float  # when KAS was asked to move it


def note_call(store: BackgroundTaskStore, update: dict[str, Any]) -> None:
    """Keep when the call a KAS ``tool_call_update`` names began, until the call ends.

    KAS says ``in_progress`` as it starts the call's command, after any approval. It may
    say it again while the command runs, so the first one counts.
    """
    from kiro_crew.agent_sdk.background_tasks import plain_id

    status = update.get("status")
    if status not in ("in_progress", "completed", "failed"):
        return
    found = plain_id(update.get("toolCallId"))
    if found is None:
        return
    if status != "in_progress":
        store.calls_running.pop(found, None)
        return
    store.calls_running.setdefault(found, time.time())
    if len(store.calls_running) > MOVED_MAX:
        store.calls_running.popitem(last=False)
        if not store.calls_dropped:
            logger.warning(
                "More than %d running calls: the oldest one's start is forgotten, so its "
                "job is not stopped for memory if a person moves it",
                MOVED_MAX,
            )
        store.calls_dropped += 1


def note(store: BackgroundTaskStore, found: str | None, move: Move) -> None:
    """Record *move* under *found*, the moved call's id or its job's."""
    if found is None:
        return
    store.hand_moved[found] = move
    store.hand_moved.move_to_end(found)
    while len(store.hand_moved) > MOVED_MAX:
        store.hand_moved.popitem(last=False)


def asking(store: BackgroundTaskStore, call_id: Any) -> Move | None:
    """Record that KAS is asked to move *call_id*, before the ask: its job's first frame
    may come before the answer. The move goes back to :func:`answered` with the answer."""
    from kiro_crew.agent_sdk.background_tasks import plain_id

    found = plain_id(call_id)
    if found is None:
        return None
    if found not in store.hand_moved:  # an ask with no answer may have moved it already
        note(store, found, Move(store.calls_running.get(found), time.time()))
    return store.hand_moved[found]


def answered(
    store: BackgroundTaskStore, call_id: Any, move: Move | None, answer: Any, *, refused: bool
) -> None:
    """Record KAS's *answer* to the move of *call_id*, or that it *refused* the ask.

    *move* is what :func:`asking` gave for this ask. The button and a steer may both ask
    for one call, and the ask KAS did not act on may be answered first, so a ``moved``
    answer records its own ask's move under the call and its job. A call KAS did not move
    is forgotten; one whose answer is unknown (no answer in time, a lost connection) stays
    recorded.
    """
    from kiro_crew.agent_sdk.background_tasks import plain_id

    call = plain_id(call_id)
    outcome = answer.get("outcome") if isinstance(answer, dict) else None
    if outcome == "moved" and move is not None:
        note(store, call, move)
        note(store, plain_id(answer.get("jobId")), move)
    elif refused or outcome in NOT_MOVED:
        store.hand_moved.pop(call or "", None)


def move_of(store: BackgroundTaskStore, task: BackgroundTask) -> Move | None:
    """The move of *task*, when a person moved it to the background while its call ran."""
    return store.hand_moved.get(task.id) or store.hand_moved.get(task.tool_call_id or "")
