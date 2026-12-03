"""The agent a cron session's turns are judged as, by its session key.

A cron turn's tool gate judges every call under the job's agent (the capture's
``gate_agent``, or a sequence step's alias), so a task profile bound to that name
decides what the turn may do. A ``spawn_run`` or ``spawn_sub_agents`` from the
turn reaches the spawn gate with only the turn's session key, ``cron:...``. The
gate reads the agent here (``subagent_parts.agent_policy._spawning_agents``), so
the spawn is judged by the same profile as the turn's other calls.

Each turn notes its agent as it starts, replacing the last fire's. The note stays
after the turn ends, so a child admitted during the turn and re-vetted when it
starts (``run_turn``) is judged as the same agent. A turn with no agent takes the
note out. A key never noted, as after a restart, keeps the surface profile alone.

A stateless job's fires each get a new key (``cron:{job}:{uuid}``) that is never
used again, so the table keeps only the :data:`MAX_NOTES` most recently noted
keys. A key dropped from it is judged by the surface profile alone, as before.

Notes are written on the event loop only; the spawn gate may read from a worker
thread, and one dict read is atomic, so the table needs no lock.
"""

from __future__ import annotations

#: How many cron keys keep a note. Far more than the turns that can be running
#: at once, so only a key whose turn ended long ago is ever dropped.
MAX_NOTES = 1024

#: Session key -> the agent the latest cron turn on it is judged as, oldest first.
_AGENTS: dict[str, str] = {}


def note_cron_turn_agent(session_key: object, agent: object) -> None:
    """Note *agent* as the one the cron turn on *session_key* is judged as.

    A blank or non-string *agent* takes any earlier note out. A key that is not
    a cron key notes nothing.
    """
    if not isinstance(session_key, str) or not session_key.startswith("cron:"):
        return
    name = agent.strip() if isinstance(agent, str) else ""
    _AGENTS.pop(session_key, None)
    if not name:
        return
    _AGENTS[session_key] = name
    while len(_AGENTS) > MAX_NOTES:
        del _AGENTS[next(iter(_AGENTS))]


def cron_turn_agent(session_key: str) -> str:
    """The agent the latest cron turn on *session_key* is judged as, or ``""``."""
    return _AGENTS.get(session_key, "")
