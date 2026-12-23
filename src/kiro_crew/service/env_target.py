"""Whether this shell's ``KIROCREW_HOME`` / ``KIROCREW_PORT`` name the installed service.

``kirocrew stop`` and ``kirocrew restart`` go to the service manager first, but a Dev
Mode shell exports those two variables to name another gateway. This asks which running
process holds that data home's lock and that port, so the commands act on the gateway the
shell names. A shell that sets neither names no other gateway.
"""

from __future__ import annotations

import os
import subprocess
from typing import Literal

from kiro_crew import platform_compat
from kiro_crew.config import loader
from kiro_crew.gateway_lock import LockProbeError, lock_holder
from kiro_crew.service import gateway_identity, linux
from kiro_crew.service.common import SERVICE_NAME, Platform, current_platform

#: ``service``: the installed service, or nothing to compare. ``other``: another gateway.
#: ``unclear``: either path could end a gateway this shell does not name.
EnvTarget = Literal["service", "other", "unclear"]


def env_target(port: int) -> EnvTarget:
    """Which gateway this shell's environment names; *port* is the resolved client port.

    Only running processes are compared: a service's definition can be edited after it
    started, and does not show every way to set a port.
    """
    home_set = bool(os.environ.get("KIROCREW_HOME"))
    port_set = bool(os.environ.get("KIROCREW_PORT"))
    if not (home_set or port_set):
        return "service"
    services = _installed_services()
    if services is None:
        return "unclear"
    # With no service running, only a gateway proven to be the named one skips the manager.
    unproven: EnvTarget = "unclear" if services else "service"
    found, completed = platform_compat.probe_port_listeners(port)
    if not completed:
        return unproven
    listeners: "set[int | None]" = {entry.pid for entry in found}
    try:
        holder = lock_holder(loader.config_dir().resolve()).pid
    except LockProbeError:
        return unproven
    if not home_set:
        named = listeners if len(listeners) == 1 else set()  # a shared port names neither
    elif not port_set and not listeners:
        named = {holder}  # one gateway a home, so the home names it whatever its port
    else:
        named = listeners & {holder}
    # A service verb reaches every running scope, so each has to be the one named.
    reached = {pid for pid, ours in services.items() if ours}
    if reached and named.issuperset(reached):
        return "service"
    # The port path signals every listener but cleans up and starts again in the shell's
    # home, so that home's gateway must be the only one. A service that is its parent may
    # be a launcher that spawned it, or a gateway that started another.
    if holder is None or listeners != {holder}:
        return unproven
    own = {holder, platform_compat.get_ppid(holder)}
    return "other" if own.isdisjoint(services) else "unclear"


def _installed_services() -> "dict[int, bool] | None":
    """The main pid of each running kirocrew service, 0 for one between two processes.

    True when a service verb reaches it: never for a unit ``kirocrew.service`` is only an
    alias of. ``None`` when a manager could not be asked, so a service may run unseen.
    """
    plat = current_platform()
    if plat == Platform.LAUNCHD:
        try:
            return dict.fromkeys(gateway_identity._launchd_pids(), True)
        except (OSError, subprocess.SubprocessError):
            return None
    if plat != Platform.SYSTEMD:
        return {}
    # Deferred, as gateway_identity does: the CLI imports this before the gateway's own.
    from kiro_crew import gateway_restart

    pids: dict[int, bool] = {}
    for user in (False, True):
        if user and linux._user_scope_unreachable_reason() is not None:
            continue
        try:
            props = gateway_restart._systemd_show(user)
        except (gateway_restart._Inconclusive, OSError, subprocess.SubprocessError):
            props = {}
        active = props.get("ActiveState", [""])[0]
        if not active:
            # No answer (a headless host has no user bus): only a unit file tells installed.
            if (linux.user_unit_file_path() if user else linux.UNIT_PATH).exists():
                return None
        elif active not in ("inactive", "failed"):
            pid = gateway_identity._as_pid(props.get("MainPID", [""])[0])
            pids[pid] = props.get("Id") == [f"{SERVICE_NAME}.service"]
    return pids
