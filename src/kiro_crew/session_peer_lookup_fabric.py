"""Which sessions a process hosts, with Runtime Fabric on: a caller's chain of processes, or one.

The answer is the one ``companions.runtime_pids`` gives about the same process numbers,
found in the other order. ``runtime_pids`` asks the OS about every session's process before
a reader compares numbers; here a session's recorded number is compared with the chain
first, and the OS is asked only about a process the chain names. A process whose recorded
number is not on the chain cannot be in the answer, because the check that follows either
keeps that number or drops it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from kiro_crew.session_allocation_parts.companions import _live_runtime_pid, _pid_field

if TYPE_CHECKING:
    from kiro_crew.session import SessionManager


def session_keys_on_chain(sessions: SessionManager, chain: Sequence[int]) -> frozenset[str]:
    """The sessions on the first process of *chain* that hosts any; empty when none does.

    A process is asked about once, however many sessions share it.
    """
    on_chain = set(chain)
    hosts: dict[int, tuple[Any, str, set[str]]] = {}  # by id(): a process may not hash
    for key, session in sessions._sessions.items():
        client = getattr(session.provider, "_client", None)
        if client is None:
            client = session.provider
        runtime = getattr(client, "_runtime", None)
        # A client with no shared runtime runs a process of its own.
        process, attr = (client, "_pid") if runtime is None else (runtime, "pid")
        if _pid_field(process, attr) in on_chain and isinstance(key, str) and key:
            hosts.setdefault(id(process), (process, attr, set()))[2].add(key)
    on_pid: dict[int, set[str]] = {}
    for process, attr, keys in hosts.values():
        pid = _live_runtime_pid(process, attr)
        if pid is not None:
            on_pid.setdefault(pid, set()).update(keys)
    for pid in chain:
        if pid in on_pid:
            return frozenset(on_pid[pid])
    return frozenset()


def session_rows_on_pid(sessions: SessionManager, pid: int) -> list[dict[str, object]]:
    """The session rows of ``runtime_pids`` for process *pid*, in the session table's order.

    A row has the three fields ``messaging.identity`` reads; that ``sid`` is there says the
    row is a session's.
    """
    on_pid = session_keys_on_chain(sessions, (pid,))
    return [{"key": key, "pid": pid, "sid": None} for key in sessions._sessions if key in on_pid]
