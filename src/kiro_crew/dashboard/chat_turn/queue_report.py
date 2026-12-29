"""Which agent a queued turn reports to a scheduled job as, and a queued steer's record.

An owner composed by :mod:`kiro_crew.dashboard.chat_runner` (see the package's
docstring): the queue marks a sub-agent delivery entry with the agent its turn reports
as, and the turn reads it back while it streams. A person's steer into a Crew Mode
worker is recorded when the drain hands its queued entry over.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import SUBAGENT_DELIVERY_KINDS
from kiro_crew.dashboard.slot_queue_repository import REPORT_AGENT_KEY

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from kiro_crew.cron_turn_agents import report_turn_note
    from kiro_crew.dashboard.chat_runner import DashboardState, _ChatSlot, logger
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def stamp_reported_agent(slot: _ChatSlot, queue_id: str, agent: str | None) -> None:
    """Mark the queued entry *queue_id* with the *agent* its turn reports as
    (``cron_turn_agents.report_agent_of``), under :data:`REPORT_AGENT_KEY`; ``None`` for
    one that is no report to a scheduled job.
    """
    if agent is None:
        return
    for entry in slot._queue:
        if entry.get("id") == queue_id:
            entry[REPORT_AGENT_KEY] = agent
            return


def reported_agent(entries: "tuple[dict, ...]") -> str | None:
    """The agent a turn drained from *entries* reports to a scheduled job as, ``""`` for a
    report of a job with no agent name, ``None`` for any other turn.

    Only a turn drained from one sub-agent delivery entry has one: a person's or an
    app's message never carries the key, an edit removes it, and a delivery never
    merges.
    """
    if len(entries) != 1 or entries[0].get("kind") not in SUBAGENT_DELIVERY_KINDS:
        return None
    agent = entries[0].get(REPORT_AGENT_KEY)
    return agent if isinstance(agent, str) else None


def turn_reported_agent(turn: _ChatTurn) -> str | None:
    """The agent *turn* reports as (:func:`reported_agent`), or ``None``.

    None once another sender's words were put in front of its prompt or reached it
    while it ran (``_carries_others_words``). A cold start's history replay counts,
    as it can hold a stopped request; gateway notices do not.
    """
    if turn._carries_others_words:
        return None
    return reported_agent(turn._queued_entries)


def turn_report_note(turn: _ChatTurn) -> AbstractContextManager[None]:
    """The note *turn* holds while it streams (``cron_turn_agents.report_turn_note``).

    It names :func:`turn_reported_agent`. When other words reach the turn and end
    it, the turn carries them from then on, so a retry of it reports as no agent.
    """

    def _words_arrived() -> None:
        turn._carries_others_words = True

    return report_turn_note(
        turn.slot.key, turn.session_key, turn_reported_agent(turn), on_words=_words_arrived
    )


def _record_queued_crew_steers(state: DashboardState, consumed: list[dict]) -> None:
    """Record the person's queued steers into a Crew Mode worker as they are delivered.

    A send the person typed into a busy worker is queued with ``(root, worker)``
    on its entry (``crew_steer.mark_crew_steer``). The ``steer`` event is written
    HERE, when the drain hands the entry to the worker, from the entry's text as it
    is now (an edit while queued is what the worker gets), so a cancelled entry
    records nothing. Off the drain's path: a tracked task, and a fault never
    blocks the turn. The marker is in memory only, so an entry a restart restores
    is delivered and never recorded.
    """
    from kiro_crew.dashboard.chat_handlers import CREW_STEER_QUEUE_KEY

    for item in consumed:
        marker = item.pop(CREW_STEER_QUEUE_KEY, None)
        if not (isinstance(marker, tuple) and len(marker) == 2):
            continue
        root, worker = marker
        text = item.get("content")
        if not isinstance(text, str) or not text:
            continue
        try:
            from kiro_crew.dashboard.chat_handlers import record_crew_steer_later

            # The one ordered path every steer record takes, so this one lands
            # after the worker's earlier steers and a failure reaches the composer.
            record_crew_steer_later(state, root, worker, text)
        except Exception:
            logger.warning("crew steer: a queued steer was not recorded", exc_info=True)
