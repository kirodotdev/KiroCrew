"""The agent a running cron turn is judged as, by its session key.

A cron turn's tool gate judges every call under the job's agent (the capture's
``gate_agent``, or a sequence step's alias), so a task profile bound to that name
decides what the turn may do. A ``spawn_run`` or ``spawn_sub_agents`` from the
turn reaches the spawn gate with only the turn's session key, ``cron:...``. The
gate reads the agent here (``subagent_parts.agent_policy._spawning_agents``), so
the spawn is judged by the same profile as the turn's other calls.

A note lasts only while its turn streams. Any other spawn under a ``cron:`` key
(a person's turn on the job's tab, a key never noted) is judged by the surface
profile alone. shortcut: a child queued past its turn's end is re-vetted at its
start (``run_turn``) on the surface alone; carry the spawning agent on the child
if that refusal is ever reported.

Notes are written on the event loop only; the spawn gate may read from a worker
thread, and one dict read is atomic, so the table needs no lock.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

#: Session key -> (the noting turn's own token, the agent that turn is judged as).
_AGENTS: dict[str, tuple[object, str]] = {}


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
