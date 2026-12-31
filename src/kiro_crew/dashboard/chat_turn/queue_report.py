"""Which agent a queued turn reports to a scheduled job as.

An owner composed by :mod:`kiro_crew.dashboard.chat_runner` (see the package's
docstring): the queue marks a sub-agent delivery entry with the agent its turn reports
as, and the turn reads it back while it streams.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.dashboard.chat_utils import SUBAGENT_DELIVERY_KINDS
from kiro_crew.dashboard.slot_queue_repository import REPORT_AGENT_KEY

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from kiro_crew.cron_turn_agents import report_turn_note
    from kiro_crew.dashboard.chat_runner import _ChatSlot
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
