"""The agent a running cron turn is judged as, by its session key.

A cron turn's tool gate judges every call under the job's agent (the capture's
``gate_agent``, or a sequence step's alias), so a task profile bound to that name
decides what the turn may do. A ``spawn_run`` or ``spawn_sub_agents`` from the
turn reaches the spawn gate with only the turn's session key, ``cron:...``. The
gate reads the agent here (``subagent_parts.agent_policy._spawning_agents``), so
the spawn is judged by the same profile as the turn's other calls.

A note lasts only while its turn streams and is read by key alone. A child that
registers while a note is held records it (``SubagentInfo.parent_agent``), and the
turn that hands its report back to the session is judged as it and notes it while
it streams, as a scheduled turn does. In the job's dashboard tab that turn notes it
too (``dashboard.chat_turn.queue_drain.turn_report_note``), unless its prompt
carries another sender's words, and until other words reach it there (a steer, an
answer: :func:`end_report_note`). A spawn under a ``cron:``
key with no noted turn streaming (a person's turn on the job's tab) is judged by
the surface profile alone.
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

#: Session key -> (the noting turn's own token, the agent that turn is judged as).
_AGENTS: dict[str, tuple[object, str]] = {}

#: Session key -> (the noting turn's own token, whether that turn's Trust still holds).
_TRUST: dict[str, tuple[object, Callable[[], bool]]] = {}

#: Dashboard slot key -> (the note its running report turn holds, what to call if
#: other words end it first) (:func:`report_turn_note`).
_SLOT_NOTES: dict[str, tuple[ExitStack, Callable[[], None] | None]] = {}


@contextmanager
def cron_turn_agent(session_key: object, agent: object) -> Iterator[None]:
    """Note *agent* as the one the cron turn on *session_key* is judged as, while it runs.

    A key that is not a cron key, or a blank agent, notes nothing. A turn takes
    out only its own note, so a later turn on the same key keeps its note until
    that turn ends.
    """
    name = agent.strip() if isinstance(agent, str) else ""
    if not isinstance(session_key, str) or not session_key.startswith("cron:") or not name:
        yield
        return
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


@contextmanager
def cron_turn_trust(session_key: object, holds: Callable[[], bool] | None) -> Iterator[None]:
    """Note that the cron turn on *session_key* runs under its job's Trust, while it runs.

    *holds* is the turn's own per-call Trust check (the job, or the Bot that made it,
    is still on Trust: ``owner_grant.fire_approval_mode`` on the scheduler's current
    record), so a job switched off Trust mid-turn stops counting at the next read.
    ``None``, or a key that is not a cron key, notes nothing. The browser card reads
    it (``browser_card_ask.trusts_all_tools``): js, cdp, http_get and upload then run
    unasked, as every other call of that turn does.
    """
    if holds is None or not isinstance(session_key, str) or not session_key.startswith("cron:"):
        yield
        return
    token = object()
    _TRUST[session_key] = (token, holds)
    try:
        yield
    finally:
        held = _TRUST.get(session_key)
        if held is not None and held[0] is token:
            del _TRUST[session_key]


def cron_turn_trusted(session_key: str) -> bool:
    """Whether a cron turn is running on *session_key* under a Trust that still holds."""
    held = _TRUST.get(session_key)
    if held is None:
        return False
    try:
        return held[1]() is True
    except Exception:  # noqa: BLE001 - an unreadable job grants nothing
        return False


@contextmanager
def report_turn_note(
    slot_key: str,
    session_key: object,
    agent: object,
    *,
    on_words: Callable[[], None] | None = None,
) -> Iterator[None]:
    """Note *agent* for the report turn running in dashboard slot *slot_key*.

    The note is :func:`cron_turn_agent`'s, so it holds only for a cron key and a
    named agent. It ends with the turn, or earlier when other words reach the turn
    (:func:`end_report_note`), which then calls *on_words*.
    """
    note = ExitStack()
    note.enter_context(cron_turn_agent(session_key, agent))
    held = (note, on_words)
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
        note, on_words = held
        note.close()
        if on_words is not None:
            on_words()
