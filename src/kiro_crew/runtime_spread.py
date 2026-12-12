"""Where a workflow step's session goes among the shared engines of its key.

A KAS engine is one node thread, and a workflow step keeps it busy for its whole
turn: one engine running 16 steps of a 1000-step workflow sat at 112% CPU, about
3.4 CPU seconds a step, and took 2641 s where 16 engines took 988 s (a test
host). The start burst (``START_BURST``) spreads
chats only while they START; a pool worker starts two at a time and then runs
step after step, so every worker of a run landed on one engine. So a step's
session counts against the engine it is on for as long as it holds its lease:
an engine takes :data:`BUSY_PER_ENGINE` of them before the next one founds
another engine, up to :func:`engine_ceiling` engines of one key, and past that
each joins the engine with the fewest.

shortcut: steps are counted, not CPU; when a step is cheap enough that one engine
serves a whole width, read the engine tree's CPU instead.
"""

from __future__ import annotations

from collections.abc import Iterable

#: Session-key namespaces of workflow steps (``workflows/agent_pool.py``,
#: ``workflows/agent_exec.py``): a warm pool worker, a cold stage, an unpooled step.
#: And a spawn_run sub-agent (``subagent:``), which also runs one long turn: 100 of
#: them dispatched one after another landed 64 to an engine, and the next ones'
#: MCP servers did not connect within 180-270 s on that engine's node thread.
BUSY_PREFIXES = ("wf-pool:", "wf:", "wf-unpooled:", "subagent:")


def is_busy_key(session_key: str) -> bool:
    """Whether *session_key* is a workflow step's or a sub-agent's, which keeps its engine busy."""
    return bool(session_key) and session_key.startswith(BUSY_PREFIXES)


def busy_count(session_keys: Iterable[str]) -> int:
    return sum(1 for key in session_keys if is_busy_key(key))


#: Steps one engine takes before the next founds another. A step costs its engine
#: about 4 CPU seconds over a 3 s model turn (a test host, 1000 steps at
#: width 16): 4 steps an engine held each node thread at 93-119% and ran 1.05
#: steps/s on 4 engines, against 1.6 on 16 engines with one step each.
BUSY_PER_ENGINE = 2


def busy_per_engine() -> int:
    """:data:`BUSY_PER_ENGINE`, or no limit when the start burst is lifted."""
    from kiro_crew import limits_off

    return limits_off.UNLIMITED if limits_off.lifted(limits_off.START_BURST) else BUSY_PER_ENGINE


def engine_ceiling() -> int:
    """How many engines of one key steps spread over: ``cpus // 4``, at least 2.

    Read from the host directly, not through the start-place switch, which is off
    by default and would make the spread unbounded.
    """
    from kiro_crew.session_start_sizing import host_capacity

    try:
        cpus = host_capacity().cpus or 0
    except Exception:  # noqa: BLE001 - an unreadable host keeps the floor
        cpus = 0
    return max(2, cpus // 4)


def place(loads: list[int], engines: int) -> int | None:
    """Index into *loads* (busy steps per admitting engine) for this step, or ``None`` to found.

    *engines* is how many live engines the key has, admitting or not.
    """
    if not loads:
        return None
    least = min(range(len(loads)), key=loads.__getitem__)
    if loads[least] >= busy_per_engine() and engines < engine_ceiling():
        return None
    return least
