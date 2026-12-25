"""Which gateway ``kirocrew stop`` and ``kirocrew restart`` act on without ``--port``.

Without ``--port`` both go to the installed service first. A shell that exports
``KIROCREW_PORT`` or ``KIROCREW_HOME`` (the Dev Mode shell in the getting-started
guide) names a gateway of its own, which is often not the service's: sending
that shell's stop to the service takes the main gateway down and leaves the dev
one running.

:func:`shell_targeted_port` decides from live facts, never from the service's
definition (an override file and the home's ``.env`` can both change what the
unit runs): the main pid of each running unit, the holder of the shell's
``gateway.lock`` and the listener on the shell's port. Those two must be one
process. The service stays the target only when every unit a service stop or
restart reaches runs it. A shell gateway no unit runs is the target, exactly as
``--port`` would make it. Anything in between is refused before anything is
signalled.
"""

from __future__ import annotations

import os
import sys

from kiro_crew import gateway_lock, platform_compat, port_resolution
from kiro_crew.config import loader
from kiro_crew.sel import sel
from kiro_crew.service import gateway_identity

#: Bound on the ancestry walk; a real launcher chain is a few levels deep.
_MAX_LINEAGE = 32


def _lineage(pid: int, service_pids: list[int]) -> "set[int] | None":
    """*pid* and the launcher chain above it, or ``None`` when a parent cannot be read.

    The walk climbs only through Kiro Crew processes and ends at a unit's main
    pid. A gateway started from a shell under the service (its dashboard
    terminal, an agent's shell) has that shell as its parent, so the walk stops
    there and the service is not counted as this gateway's launcher.
    """
    seen = {pid}
    for _ in range(_MAX_LINEAGE):
        if pid in service_pids:
            return seen
        parent = platform_compat.get_ppid(pid)
        if parent < 0:
            return None
        if parent <= 1 or parent in seen:
            return seen
        if parent not in service_pids and not port_resolution._is_kirocrew_process(parent):
            return seen
        seen.add(parent)
        pid = parent
    return None


def _decide(cli_port: int | None) -> "tuple[int | None, str]":
    """``(port to pass on, reason)``: ``None`` keeps the service path, a reason refuses."""
    if cli_port is not None:
        return cli_port, ""
    port, source = port_resolution.resolve_client_port_src(None)
    if source != "env" and not os.environ.get("KIROCREW_HOME", "").strip():
        return None, ""
    service_pids = gateway_identity.service_main_pids()
    if service_pids == []:
        # No running service to mistake for the shell's gateway: unchanged.
        return None, ""
    if service_pids is None:
        return None, "the service manager did not answer for every scope"
    try:
        holder = gateway_lock.lock_holder(loader.config_dir()).pid
    except gateway_lock.LockProbeError:
        return None, "this shell's gateway.lock could not be read"
    listeners, complete = platform_compat.probe_port_listeners(port)
    if not complete:
        return None, f"the listener on port {port} could not be looked up"
    listening = {entry.pid for entry in listeners}
    if holder is None and not listening:
        # The shell's own gateway is not running, and the service's runs elsewhere.
        return port, ""
    # The lock and the listener must name the same one process; either alone
    # could be another home's gateway, or the service on a port it does not use.
    if holder is None or listening != {holder}:
        return None, f"KIROCREW_HOME and port {port} do not name one running gateway"
    # The unit's main pid is the gateway, or one of the launchers above it.
    lineage = _lineage(holder, service_pids)
    if lineage is None:
        return None, f"the parents of the gateway on port {port} could not be read"
    runs_it = {pid for pid in service_pids if pid in lineage}
    if runs_it == set(service_pids):
        # Every unit a service stop or restart reaches runs this gateway.
        return None, ""
    if not runs_it:
        return port, ""
    return None, "a service stop or restart would also reach a unit that runs another gateway"


def shell_targeted_port(cli_port: int | None, operation: str) -> int | None:
    """The ``--port`` value *operation* (``gateway_stop`` / ``gateway_restart``) acts as if given.

    *cli_port* itself when ``--port`` was passed. ``None`` (go to the service
    first, as before) when the shell names no gateway, no service runs, or the
    gateway it names is the service's. The shell's port when it names another
    gateway. Exits 1 with one audit record, signalling nothing, when it cannot
    tell which.
    """
    port, reason = _decide(cli_port)
    if not reason:
        return port
    sel().log_api_access(
        caller="cli",
        operation=operation,
        outcome="denied",
        source="cli",
        resources="reason=environment_target_unclear",
    )
    verb = "stopped" if operation == "gateway_stop" else "restarted"
    print(
        f"❌ Nothing {verb}: this shell sets KIROCREW_PORT or KIROCREW_HOME, and it is not "
        f"clear whether they name the running kirocrew service's gateway ({reason}).\n"
        "   Pass --port to act on the gateway on that port, or unset KIROCREW_PORT and "
        "KIROCREW_HOME to act on the service."
    )
    sys.exit(1)
