"""The agent a running cron turn is judged as, by its session key.

A cron turn's tool gate judges every call under the job's agent (the capture's
``gate_agent``, or a sequence step's alias), so a task profile bound to that name
decides what the turn may do. A ``spawn_run`` or ``spawn_sub_agents`` from the
turn reaches the spawn gate with only the turn's session key, ``cron:...``. The
gate reads the agent here (``subagent_parts.agent_policy._spawning_agents``), so
the spawn is judged by the same profile as the turn's other calls.

A note also says the turn is the job's own, whoever else's turns run on its session
(:func:`own_turn_runs`), so a turn with no agent name holds a nameless one.

A note lasts only while its turn streams and is read by key alone. A child that
registers while a note is held records it (``SubagentInfo.parent_agent``), and the
turn that hands its report back to the session is judged as it and notes it while
it streams, as a scheduled turn does. In the job's dashboard tab that turn notes it
too (``dashboard.chat_turn.queue_report.turn_report_note``), unless its prompt
carries another sender's words, and until other words reach it there (a steer, an
answer: :func:`end_report_note`). A spawn under a ``cron:``
key with no noted turn streaming is judged by the surface profile alone: the
``dashboard`` one for a turn the owner typed into the job's tab
(``dashboard.cron_tab_owner_turn``), else the ``cron`` one.
shortcut: a re-check after the turn has ended (a queued child as the queue
drains, a child that inherits its agent as it starts in ``run_turn``) reads the
note of whatever turn then streams on the key, usually none, and a drained child
records the note held when it registers; carry the spawning agent on the queued
row and the run if that refusal is ever reported.

Notes are written on the event loop only; the spawn gate may read from a worker
thread, and one dict read is atomic, so the table needs no lock.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from typing import Any

#: Session key -> (the noting turn's own token, the agent that turn is judged as).
_AGENTS: dict[str, tuple[object, str]] = {}

#: Dashboard slot key -> (the note its running turn holds, what to call if other words
#: end it first, whether it is a report turn) (:func:`report_turn_note`).
_SLOT_NOTES: dict[str, tuple[ExitStack, Callable[[], None] | None, bool]] = {}


@contextmanager
def cron_turn_agent(session_key: object, agent: object) -> Iterator[None]:
    """Note *agent* as the one the cron turn on *session_key* is judged as, while it runs.

    A key that is not a cron key, or *agent* ``None``, notes nothing. A turn takes
    out only its own note, so a later turn on the same key keeps its note until
    that turn ends.
    """
    if not isinstance(session_key, str) or not session_key.startswith("cron:") or agent is None:
        yield
        return
    name = agent.strip() if isinstance(agent, str) else ""
    token = object()
    _AGENTS[session_key] = (token, name)
    try:
        yield
    finally:
        held = _AGENTS.get(session_key)
        if held is not None and held[0] is token:
            del _AGENTS[session_key]


def running_cron_agent(session_key: str) -> str:
    """The agent the running cron turn on *session_key* is judged as, or ``""``."""
    held = _AGENTS.get(session_key)
    return held[1] if held is not None else ""


def report_agent_of(run: Any) -> str | None:
    """The agent the turn that hands back sub-agent *run*'s report is judged as, ``""`` for
    one with no name, or ``None`` when no turn of a job's own started *run*."""
    agent = getattr(run, "parent_agent", "") or ""
    of_job = str(getattr(run, "parent_session_key", "") or "").startswith("cron:")
    from kiro_crew.dashboard.answering_mode import run_follows

    own = agent or (of_job and run_follows(run))
    return agent if own else None


def own_turn_runs(session_key: str) -> bool:
    """Whether the job's own turn streams on *session_key* now: a run, or a report turn."""
    return session_key in _AGENTS


def report_runs(slot_key: str) -> bool:
    """Whether a report turn runs in dashboard slot *slot_key*, with no other words in it."""
    held = _SLOT_NOTES.get(slot_key)
    return held is not None and held[2]


@contextmanager
def report_turn_note(
    slot_key: str,
    session_key: object,
    agent: object,
    *,
    on_words: Callable[[], None] | None = None,
) -> Iterator[None]:
    """Note *agent* for the report turn running in dashboard slot *slot_key*, or ``None``
    for any other turn there.

    The note is :func:`cron_turn_agent`'s, so it holds only for a cron key. It ends with the turn, or earlier when other words reach the turn
    (:func:`end_report_note`), which then calls *on_words*.
    """
    note = ExitStack()
    note.enter_context(cron_turn_agent(session_key, agent))
    held = (note, on_words, agent is not None)
    _SLOT_NOTES[slot_key] = held
    try:
        yield
    finally:
        if _SLOT_NOTES.get(slot_key) is held:
            del _SLOT_NOTES[slot_key]
        note.close()


def end_report_note(slot_key: str) -> None:
    """Other words reached the turn running in slot *slot_key*: end its report note.

    From then on that turn's spawns are judged as a person's turn on the key is.
    Called wherever text reaches a running turn
    (``slack.turn_requester.forget_turn_requester``).
    """
    held = _SLOT_NOTES.pop(slot_key, None)
    if held is not None:
        note, on_words, _reports = held
        note.close()
        if on_words is not None:
            on_words()
