"""Which of the gateway's memory and concurrency limits the runtime fabric lifts.

Every limit named here exists to keep a host from running out of memory. With chat
processes shared, several are redundant, so the fabric lifts them by default
(:data:`OFF_BY_DEFAULT`, :data:`START_OFF_BY_DEFAULT`). The runtime fabric preview
switch (``edition_locks.runtime_fabric_on``) is the only switch: there is no
environment variable or setting of its own.

With the runtime fabric preview off every name reads as main does: a limit main has
stays in force, and one the fabric adds (:data:`FABRIC_ONLY`) reads as lifted, since
main has none.

A session arriving on a backend whose chats do not share (a Bot pinned to Claude, a
``spawn_run backend=codex`` child, a crewmate pin) keeps main's limits even on a
gateway whose chats share: :func:`arriving` names its backend for the guards it
passes, and that can only take a default lift away (:func:`_arrival_keeps`). So does a
session its placement refused to share (``fabric_session_verdict.JOIN_REFUSALS``): it
runs one engine alone, which is what main's limits were sized for.
A limit sized for the whole gateway reads :func:`gateway_lifted`.

Only memory and concurrency limits are here. The cgroup layer's soft memory ceilings
are among them: while :data:`HOST_MEMORY` is lifted the agents slice gets
``MemoryHigh=infinity`` and an agent scope no automatic ``MemoryHigh``; a stored
``resource_limits.scope_memory_high_pct`` is kept
(``sandbox_slice._desired_slice_memory_high``, ``sandbox_cgroup._scope_memory_high_mb``).
No name here lifts a hard ``MemoryMax`` ceiling, which stays at main's value or lower.
Which sessions may share a process (``acp.chat_runtime_sharing_fabric``),
approvals, every seal, mask, bind and namespace of the sandbox, and every other
security rule are untouched by it.
"""

from __future__ import annotations

import contextlib
import contextvars
import sys
import threading
from typing import Final, Iterator

#: Sessions one shared chat process may serve
#: (``agent.chat_runtime_sharing_max_sessions``).
SESSION_CAP: Final = "session_cap"
#: The process-wide agent budget (``agent_budget``).
AGENT_BUDGET: Final = "agent_budget"
#: The sub-agent count cap, start stagger and in-startup cap.
SUBAGENT_QUEUE: Final = "subagent_queue"
#: The sub-agent memory floor, lane share and the macOS memory-pressure hold.
MEMORY_GATE: Final = "memory_gate"
#: The per-caller session-create window (``dashboard.create_rate_limit``, 20 per
#: 5 minutes): a conductor dispatching more workers than that at once. Folders,
#: tags and titles keep their own windows.
CREATE_RATE: Final = "create_rate"
#: The work ledger's refusal of a create while host memory is critical, and with it
#: :data:`LEDGER_ITEMS`. A goal's own ``concurrency_cap`` is the user's and stays.
WORK_LEDGER: Final = "work_ledger"
#: The work ledger's store cap on a conductor's open items
#: (``MAX_ITEMS_PER_CONDUCTOR``) and the default goal ``concurrency_cap``.
LEDGER_ITEMS: Final = "ledger_items"
#: The live sessions one creator may hold (``session.max_per_creator``): a
#: conductor dispatching more workers than that at once.
SESSIONS_PER_CREATOR: Final = "sessions_per_creator"
#: The live sessions the whole gateway may hold (``dashboard.state.MAX_LIVE_SLOTS``).
LIVE_SLOTS: Final = "live_slots"
#: The session-start build lane (``cpu_lane.to_thread``), which orders a person's
#: start before background ones, and the pace of automated worker starts.
CPU_LANE: Final = "cpu_lane"
#: What a host memory reading (``/proc/meminfo``, the cgroup, macOS ``vm_stat`` and
#: its pressure level) refuses, defers or sizes: the critical-posture admission
#: (``resource_status.admission_check``: scheduled cron firings, auto-nudge ticks,
#: task-runner steps, workflow agent calls, background helper turns, work-ledger
#: creates), the pre-warm allowance, the agent budget's width where no reading comes
#: back (the machine's size; a Mac's reading is never taken, lifted or not, and a
#: Linux or Windows reading still sizes it), the recall child's
#: free-memory refusal, the adaptive controller's memory signal, the loop boot
#: pacer's posture and the automatic xdist worker cap seeded into an agent's children
#: (a stored ``resource_limits.xdist_auto_cap`` is kept). macOS reports little "available" memory while its
#: compressor and file cache still have room, so these held work back on a Mac with
#: memory to spare. Windows keeps it (:data:`HOST_MEMORY_LIFTS`).
HOST_MEMORY: Final = "host_memory"
#: Whether :data:`HOST_MEMORY` is lifted on this platform. Not on Windows: an
#: allocation past the commit limit fails there in whichever process asks next, the
#: gateway included, and no slice over all agents stands behind these readings.
HOST_MEMORY_LIFTS: Final = sys.platform != "win32"
#: The per-agent-scope task ceiling (cgroup ``TasksMax``, 8192 by default): one KAS
#: process serving about 100 sessions, each with its MCP servers, passes it.
PROCESS_CAP: Final = "process_cap"
#: The task runner's memory-sized cap on a run's parallel steps
#: (``taskrunner.max_parallel_steps`` auto, ``compute_memory_sized_parallel_cap``).
#: An explicit setting stays.
TASK_STEPS: Final = "task_steps"
#: The cap on concurrent unattended app turns (``dashboard.max_background_turns``).
BACKGROUND_TURNS: Final = "background_turns"
#: The three start queues: the ``session/new`` gate (``agent.session_start_concurrency``
#: and the ``_bg`` runtime's gate of 1), the cold-start permits
#: (``agent.cold_start_concurrency``) and the runtime spawn admission
#: (``agent.runtime_spawn_concurrency``).
START_GATES: Final = "start_gates"
#: How many processes of one key a burst spreads over before a start waits for a
#: place (``runtime_ownership.burst_processes``). Lifted, a burst founds a process
#: per ``START_BURST`` arrivals instead of waiting; ``START_BURST`` itself stays.
START_PLACES: Final = "start_places"
#: How many starts one shared process takes at once: ``runtime_ownership.START_BURST``
#: and the per-process ``session/new`` gate (``runtime_start.runtime_session_start_gate``).
START_BURST: Final = "start_burst"
#: New session starts waiting while the loop-stall watchdog sees the gateway paging
#: (``start_pause``).
START_PAUSE: Final = "start_pause"
#: Main's bound on the ``spawn_run`` sub-agents one KAS chat's own process hosts
#: for it (``run_start.KAS_SHARED_CHILDREN_PER_PARENT``, 8). Read in one place,
#: ``kas_subagent_sharing.parent_places_capped``. Lifted, every one of them shares
#: that process; with it on, the ninth gets a process of its own. Workflow steps
#: keep main's ``shared_nodes`` bound either way: a ninth step takes the dedicated
#: path, which on this line is pooled and may place it on any process of the
#: pool, the chat's own included.
PARENT_PLACES: Final = "parent_places"

NAMES: Final = frozenset(
    {
        SESSION_CAP,
        AGENT_BUDGET,
        SUBAGENT_QUEUE,
        MEMORY_GATE,
        CREATE_RATE,
        WORK_LEDGER,
        LEDGER_ITEMS,
        PROCESS_CAP,
        SESSIONS_PER_CREATOR,
        LIVE_SLOTS,
        CPU_LANE,
        HOST_MEMORY,
        START_GATES,
        START_PLACES,
        START_BURST,
        START_PAUSE,
        PARENT_PLACES,
        TASK_STEPS,
        BACKGROUND_TURNS,
    }
)

#: Limits that only keep a host from running out of memory and that sharing made
#: redundant: one more session on a shared process costs megabytes, not the
#: gigabytes these were sized for, and the agent budget already admits active work
#: by free memory. Lifted wherever chats share processes. The
#: agent budget, the cgroup memory and task ceilings and the host memory guard,
#: which keep a host up, are not in it.
#:
#: The session and open-item counts are here too (one conductor
#: runs 1000 workers and more, none refused). A live session that is not running a
#: turn costs megabytes, a ledger item is one file, and what a running turn costs is
#: admitted by the agent budget. The per-creator cap existed so one creator could not
#: take the global ceiling from everyone else; with both lifted there is no shared
#: count to exhaust, and the create-rate window still slows a runaway loop.
#:
#: :data:`PARENT_PLACES` is here as well: with chats sharing processes, a ninth
#: sub-agent past main's bound of 8 has no shared process to go to and starts an
#: engine of its own, so a 64-way fan-out was 57 engines.
OFF_BY_DEFAULT: Final = frozenset(
    {
        MEMORY_GATE,
        TASK_STEPS,
        LEDGER_ITEMS,
        SESSIONS_PER_CREATOR,
        LIVE_SLOTS,
        HOST_MEMORY,
        PARENT_PLACES,
    }
)

#: The start limit that made a chat WAIT for a place on the shared processes. Off by
#: default: no chat start waits for another. :data:`START_BURST`
#: is not in it: it makes no start wait either, it sends the fifth concurrent start
#: on one engine to a new one. With it off, 100 chats started on 4 engines, about 25
#: at once each, and one node thread connecting 25 sessions' MCP servers took
#: 50 s (s20: first token p50 83 s against 69 s with it on), and engines that
#: busy were the ones declared dead.
START_OFF_BY_DEFAULT: Final = frozenset({START_PLACES})

#: The limits the runtime fabric adds and main does not have. With the fabric off they
#: read as lifted, which is main's behaviour: no such limit.
FABRIC_ONLY: Final = frozenset({AGENT_BUDGET, CPU_LANE, START_PLACES, START_BURST, START_PAUSE})

#: What a lifted count limit reads as: larger than anything a host can run.
UNLIMITED: Final = 1_000_000

_reentry = threading.local()


#: The backend and join refusal of the session arriving here, in a list emptied when its
#: :func:`arriving` block ends, so a copy a task, timer or thread took inside reads
#: nothing afterwards.
_ARRIVING = contextvars.ContextVar[list | None]("limits_off_arriving", default=None)


@contextlib.contextmanager
def arriving(backend: str | None, refusal: str = "") -> Iterator[None]:
    """Judge the default lifts read inside this block for a session on *backend*
    (``None``: unknown, which keeps main's limits). *refusal*: the code that keeps the
    session on an engine of its own, ``""`` for one that shares or is not placed yet; a
    refused session keeps main's limits too.

    Every caller's block is synchronous or awaits only a thread hop, so nothing else
    runs inside it; a task or timer it starts runs after it has closed and reads the
    gateway's answer. It can only take a lift away, never add one the gateway does not
    make. With the runtime fabric off nothing is set: every limit reads as main's.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    arrival = [backend, refusal]
    token = _ARRIVING.set(arrival if runtime_fabric_on() else None)
    try:
        yield
    finally:
        arrival.clear()
        _ARRIVING.reset(token)


def _arrival_keeps() -> bool:
    """Whether the session arriving here, if any, may take the gateway's default lifts:
    none is arriving, or its backend is one whose chats share by default (KAS, by
    positive identity, ``chat_runtime_sharing.SHARING_ON_BY_DEFAULT``) and no refusal
    keeps it on an engine of its own."""
    from kiro_crew.agent_sdk.chat_runtime_sharing import SHARING_ON_BY_DEFAULT

    arrival = _ARRIVING.get()
    return not arrival or (arrival[0] in SHARING_ON_BY_DEFAULT and not arrival[1])


def gateway_lifted(name: str, dotted_key: str = "") -> bool:
    """:func:`lifted` for a limit sized for the whole gateway (the agent budget's width,
    the pre-warm allowance, the cached admission verdict), whatever session arrives;
    :func:`lifted_unless_set` with *dotted_key*."""
    context = contextvars.copy_context()
    context.run(_ARRIVING.set, None)
    run = context.run
    return run(lifted_unless_set, name, dotted_key) if dotted_key else run(lifted, name)


def _default_backend() -> str | None:
    """The runtime id this gateway's chats start on (``agent.acp_backend``), or ``None``.

    Read off the adopted config; ``None`` while that read is under way on this
    thread (a check made from inside the config load) or fails, which keeps the
    limits on. With the runtime fabric off: ``None``, read from nothing.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on() or getattr(_reentry, "active", False):
        return None
    _reentry.active = True
    try:
        from kiro_crew.config import live

        backend = getattr(getattr(live.adopted(), "agent", None), "acp_backend", None)
        return backend if isinstance(backend, str) else None
    except Exception:  # noqa: BLE001 - an unreadable config keeps main's limits
        return None
    finally:
        _reentry.active = False


#: A dashboard chat slot's key: the default worker the placement is asked about.
_DEFAULT_WORKER_KEY: Final = "chat-0-0"


#: Placement refusals (``chat_sharing_ineligible_reason``) that are the gateway's
#: structure, not the operator's switch: every session gets an engine of its own, the
#: agent budget prices each so and queues them, and the count limits stay lifted.
STRUCTURAL_REFUSALS: Final = frozenset({"mcp_registry_governed", "kas_engine_not_shareable"})
#: Every refusal that leaves a KAS session on an engine of its own, the operator's
#: switches (``sharing_disabled``, ``harness_switched_off``) aside.
OWN_ENGINE_REFUSALS: Final = STRUCTURAL_REFUSALS | {
    "session_environment",
    "session_workspace",
    "memory_mode_not_shareable",
    "origin_not_dashboard",
    "member_session",
}
#: The count limits a structural refusal leaves lifted: none of them sizes memory.
COUNT_LIFTS: Final = frozenset({SESSIONS_PER_CREATOR, LIVE_SLOTS, LEDGER_ITEMS, TASK_STEPS})


def _backend_shares(backend: str) -> bool:
    """Whether *backend*'s chats share processes on this gateway (:func:`_backend_refusal`)."""
    return _backend_refusal(backend) == ""


def _backend_refusal(backend: str, unknown_ready: bool = True, pin: str = "") -> str | None:
    """Why the placement keeps a default worker off shared processes, ``""`` when it shares.

    ``None`` for a backend outside ``chat_runtime_sharing.SHARING_ON_BY_DEFAULT`` (KAS,
    by positive identity) or an unreadable config. Otherwise the placement's answer
    (``chat_sharing_ineligible_reason``) for a persistent dashboard chat with no Bot,
    run here, on the engine the last KAS start found (none yet counts as sharing,
    unless *unknown_ready* is False).
    The limits lifted by default exist because one process per session made each chat
    cost hundreds of megabytes; a refused gateway still runs that way. With the
    runtime fabric off: ``None``, read from nothing.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on() or getattr(_reentry, "active", False):
        return None
    _reentry.active = True
    try:
        from kiro_crew import fabric_session_verdict
        from kiro_crew.agent_sdk.chat_runtime_sharing import (
            SHARING_ON_BY_DEFAULT,
            chat_runtime_sharing_enabled,
            chat_runtime_sharing_harness_enabled,
            chat_sharing_ineligible_reason,
            last_kas_ready,
        )
        from kiro_crew.config import live

        if backend not in SHARING_ON_BY_DEFAULT:
            return None
        cfg = live.adopted()
        if fabric_session_verdict.hard_limits_in_memory():
            # Shared Crew's hard mode places every chat alone, on main's limits.
            return "shared_crew_hard_limits"
        ready = last_kas_ready(pin)
        return chat_sharing_ineligible_reason(
            session_key=_DEFAULT_WORKER_KEY,
            memory_mode="persistent",
            sharing_enabled=chat_runtime_sharing_enabled(cfg),
            backend=backend,
            member_context=False,
            kas_engine_ready=unknown_ready if ready is None else ready,
            harness_enabled=chat_runtime_sharing_harness_enabled(cfg, backend),
        )
    except Exception:  # noqa: BLE001 - unknown means main's limits
        return None
    finally:
        _reentry.active = False


def refused_by_structure(backend: str, unknown_ready: bool = True, pin: str = "") -> bool:
    """Whether the placement keeps *backend*'s chats apart by the gateway's structure
    (:data:`STRUCTURAL_REFUSALS`, read by :func:`_backend_refusal`). A price passes
    *unknown_ready* False: before any KAS start it charges an engine, never less."""
    return _backend_refusal(backend, unknown_ready, pin) in STRUCTURAL_REFUSALS


def _refused_by_structure() -> bool:
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False
    backend = _default_backend()
    return backend is not None and refused_by_structure(backend) and _arrival_keeps()


def unless_unshared(dotted_key: str | None, value: int, unshared: int) -> int:
    """*value*, the runtime fabric's raised default, on a gateway with the fabric on
    whose chats share processes (or are kept apart only by its structure) and whose
    owner stored no number of their own under *dotted_key*; otherwise *unshared*, the
    number main reads (the configured value, or main's default when nothing is stored).
    A raised default never overrides a number someone wrote in ``config.json``, and
    *unshared* other than main's default is always that number."""
    if not (_shares() or _refused_by_structure()):
        return unshared
    if dotted_key is None:
        return value
    chosen = unshared != _default(dotted_key) or _stored(dotted_key)
    return unshared if chosen else value


def _shares() -> bool:
    """Whether chats share processes here: never with the runtime fabric off, whatever
    ``chat_runtime_sharing`` holds (``chat_runtime_sharing_enabled`` follows the fabric)."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return False
    backend = _default_backend()
    return backend is not None and _backend_shares(backend) and _arrival_keeps()


def shares_processes() -> bool:
    """Whether this gateway's chats share processes (:func:`_backend_shares`), for the
    session arriving here, if any (:func:`arriving`)."""
    return _shares()


#: The shipped defaults :func:`_stored` compares a stored value with, built once.
_DEFAULTS: object = None


def _shipped_defaults() -> object:
    global _DEFAULTS
    if _DEFAULTS is None:
        from kiro_crew.config.loader import KiroCrewConfig

        _DEFAULTS = KiroCrewConfig()
    return _DEFAULTS


def _default(dotted_key: str) -> object:
    """The shipped default of *dotted_key*; ``None`` for a key the config does not have
    or an unreadable default, which reads every number as the owner's (main's)."""
    try:
        node: object = _shipped_defaults()
    except Exception:  # noqa: BLE001 - unknown means main's number
        return None
    for part in dotted_key.split("."):
        node = getattr(node, part, None)
    return node


def _stored(dotted_key: str) -> bool:
    """Whether config.json or config.local.json holds *dotted_key* as the owner's choice.

    A stored value equal to today's default is not a choice: every home holds the whole
    default set it was written with (earlier ones retire: ``config.superseded_defaults``).
    With the runtime fabric on and the live watcher armed, its snapshot answers, so the
    gateway loop reads no file and a live edit counts once the watcher applies it.
    """
    if getattr(_reentry, "active", False):
        return False
    _reentry.active = True
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader_pipeline import read_config_document
        from kiro_crew.edition_locks import runtime_fabric_on

        if (snap := live.snapshot() if runtime_fabric_on() else None) is not None:
            loaded: object = snap
            for part in dotted_key.split("."):
                if not hasattr(loaded, part):
                    return False
                loaded = getattr(loaded, part)
            return bool(loaded != _default(dotted_key))
        node: object = read_config_document().data
        default: object = _shipped_defaults()
        for part in dotted_key.split("."):
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
            default = getattr(default, part, None)
        return bool(node != default)
    except Exception:  # noqa: BLE001 - an unreadable file holds no explicit value
        return False
    finally:
        _reentry.active = False


def lifted_unless_set(name: str, dotted_key: str) -> bool:
    """:func:`lifted`, except that a DEFAULT lift yields to a value the owner set.

    For a limit with a setting of its own: the new defaults never override a number
    someone wrote in ``config.json``.
    """
    return lifted(name) and not _stored(dotted_key)


def lifted(name: str) -> bool:
    """Whether the limit *name* (one of :data:`NAMES`) is lifted for this process.

    The defaults (:data:`OFF_BY_DEFAULT`, :data:`START_OFF_BY_DEFAULT`) lift only on
    a gateway whose chats share processes (:func:`_backend_shares`); a gateway on
    Kiro CLI, Claude, Codex or any other process-per-session backend keeps main's
    limits. With the runtime fabric off: :data:`FABRIC_ONLY` lifted, everything else
    in force, as on main. :data:`HOST_MEMORY` stays in force on Windows.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return name in FABRIC_ONLY
    if name == HOST_MEMORY and not HOST_MEMORY_LIFTS:
        return False
    if name in OFF_BY_DEFAULT and (_shares() or (name in COUNT_LIFTS and _refused_by_structure())):
        return True
    return name in START_OFF_BY_DEFAULT and _shares()
