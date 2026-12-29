"""The agents this process started without a cgroup scope, while they still run.

``cgroup_scope_argv`` hands back the argv unwrapped while the systemd user manager is
unreachable or ``systemd-run`` is untrusted, so that agent runs in this process's own
cgroup. Once scopes come back, the memory walk would leave this process's own levels
out of the agent figure while that agent still runs under them
(``subagent_parts.host_memory._cgroup_level_readings``). The ACP agent launch and the
knowledge pool's CLI worker record each such child here; one-off tool subprocesses are
not recorded, so a short-lived one never holds those levels in the figure.
"""

from __future__ import annotations

import logging
import sys
import threading

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: pid -> start id of each recorded agent; an entry whose process is gone or replaced is dropped.
_UNSCOPED_AGENTS: dict[int, str] = {}
_UNSCOPED_AGENTS_LOCK = threading.Lock()


def remember_unscoped_agent(pid: int) -> None:
    """Record agent *pid*, started without a cgroup scope. Linux only: nothing is scoped elsewhere.

    Never raises, as ``sandbox.remember_namespace_launcher`` beside it in the launch does not:
    a spawn must not fail on bookkeeping, and a stand-in process may carry no int pid.
    """
    try:
        if sys.platform != "linux" or type(pid) is not int:
            return
        start = platform_compat.get_process_start_id(pid)
        if not start:
            return
        with _UNSCOPED_AGENTS_LOCK:
            _drop_gone()
            _UNSCOPED_AGENTS[pid] = start
    except Exception:  # noqa: BLE001 -- unrecorded reads as before this record existed
        logger.debug("could not record unscoped agent pid %s", pid, exc_info=True)


def unscoped_agent_running() -> bool:
    """Whether a recorded agent still runs, after dropping every one that does not."""
    with _UNSCOPED_AGENTS_LOCK:
        _drop_gone()
        return bool(_UNSCOPED_AGENTS)


def _drop_gone() -> None:
    for pid, start in list(_UNSCOPED_AGENTS.items()):
        if platform_compat.get_process_start_id(pid) != start:
            del _UNSCOPED_AGENTS[pid]
