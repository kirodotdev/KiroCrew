"""Whether a gateway the service manager does not run already serves the service's data home.

``kirocrew service install`` asks this before it writes anything: one gateway holds
``gateway.lock`` per data home, so a service started beside another exits at once.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path

from kiro_crew.config.paths import CONFIG_DIR_LEAF, KIRO_BASE_DIR_NAME, _is_unsafe_home
from kiro_crew.gateway_lock import LockProbeError, lock_holder
from kiro_crew.instances.run_marker import RUN_DIR_NAME, pid_start_token, read_pid_record_path
from kiro_crew.service.common import SERVICE_NAME, service_environment


def service_data_home(home: str) -> Path:
    """The data home a service installed now uses, for an account whose home is *home*.

    Not ``config_dir()``: under ``sudo`` that is root's, not the service account's.
    """
    # The unit keeps a leading "~" as typed, and expands it against *home*.
    crew_home = service_environment(home).get("KIROCREW_HOME", "")
    if crew_home == "~" or crew_home.startswith("~/"):
        crew_home = home + crew_home[1:]
    path = Path(os.path.expanduser(crew_home or home)).resolve()
    # The gateway ignores a system directory and uses the default home (``config_dir``).
    if not crew_home or _is_unsafe_home(path):
        return Path(home) / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF
    return path


def in_system_unit(pid: int) -> bool:
    """Whether restarting the installed system unit ends *pid*: it is in the unit's cgroup.

    In any slice, but not under a per-user manager (``user@<uid>.service``). Also True
    when the cgroup cannot be read: only a gateway known to be outside is refused.
    """
    from kiro_crew.gateway_cutover.service import _read_cgroup  # circular import

    text = _read_cgroup(str(pid))
    in_unit = rf"^(?!.*/user@).*/{re.escape(SERVICE_NAME)}\.service(/|$)"
    return not text or re.search(in_unit, text, re.MULTILINE) is not None


def _port_of(data_home: Path, pid: int) -> str:
    """The port that gateway *pid* recorded in *data_home*, or ``<port>`` when it has not yet."""
    # A killed gateway leaves its record, and its pid can be used again: the start must match too.
    start = pid_start_token(pid)
    for path in sorted((data_home / RUN_DIR_NAME).glob("gateway-*.pid")):
        port = path.stem.removeprefix("gateway-")
        # Digits only, as in ``run_marker.marker_ports``: the name goes into a command to copy.
        if start and port.isdigit() and read_pid_record_path(path) == (pid, start):
            return port
    return "<port>"


def refusal(home: str, is_service: Callable[[int], bool], *, account: str = "") -> str | None:
    """Why the install must stop, or ``None`` when it can go on.

    *is_service* says whether a pid is the service's own gateway, which a
    re-install replaces. A lock whose holder cannot be named does not refuse.
    """
    data_home = service_data_home(home)
    try:
        pid = lock_holder(data_home).pid
    except (LockProbeError, OSError):
        return None
    if pid is None or is_service(pid):
        return None
    who = f" as {account} (not under sudo)" if account else ""
    return (
        f"Kiro Crew is already running for {data_home} (pid {pid}).\n"
        f"   Only one gateway can run per data home, so the service would exit as soon as\n"
        f"   it started. Nothing was written. If that process is still filling the data home\n"
        f"   (`--seed`), let it finish: stopping it leaves the home incomplete.\n"
        f"   Once it is a running gateway, stop it: quit the desktop app if it runs it,\n"
        f"   press Ctrl+C in its terminal, or run this{who}, with its port:\n\n"
        f"     kirocrew stop --port {_port_of(data_home, pid)}\n\n"
        f"   Then run `kirocrew service install` again."
    )
