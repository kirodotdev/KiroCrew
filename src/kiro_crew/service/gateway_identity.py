"""Whether the running kirocrew service is THIS gateway, asked of the service manager.

The generated service definition sets ``KIROCREW_SERVICE_MANAGED=1``
(:func:`kiro_crew.config.loader.launched_as_managed_service`). A unit installed
before that marker existed runs without it, and nothing rewrites it on update,
so a missing marker says nothing about who launched this process. The restart
idle check asks the manager directly: the main pid of each loaded kirocrew unit
against this process (or the launcher that ``exec``-ed or spawned it, the pair
:mod:`kiro_crew.gateway_restart` matches too).

The answer is ``"other"`` when any running unit a service restart reaches runs
a different process (that restart would stop work nobody checked),
``"service"`` when every one read runs this process, and ``"unknown"`` when
none could be read. Only ``"other"`` refuses.
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path
from typing import Literal

from kiro_crew import platform_compat
from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger(__name__)

Identity = Literal["service", "other", "unknown"]

#: Bound on each ``launchctl print``; the handler runs this off the event loop.
_LAUNCHCTL_TIMEOUT_SECS = 3.0

#: A user's systemd manager keeps ``<uid>/systemd`` here. Never ``XDG_RUNTIME_DIR``: a
#: wrong value there is one reason the manager cannot be reached.
_USER_RUNTIME_ROOT = Path("/run/user")


def service_identity() -> Identity:
    """Whether a loaded kirocrew unit runs this process, from the manager's own answer."""
    return _identity(selected=False)


def restart_hits_another_gateway() -> bool:
    """Whether ``kirocrew restart`` would restart a unit not shown to run this gateway.

    Judges every unit that restart selects by :func:`is_this_gateway`. One with no
    readable main pid (a crash loop, a query that failed) counts as another's, where
    :func:`service_identity` skips it.
    """
    return _identity(selected=True) == "other"


def _identity(*, selected: bool) -> Identity:
    from kiro_crew.service import common

    plat = common.current_platform()
    try:
        if plat == common.Platform.SYSTEMD:
            pids = _systemd_main_pids(selected)
        elif plat == common.Platform.LAUNCHD:
            pids = _launchd_pids(selected)
        else:
            return "unknown"
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("Service identity unknown: the service manager query failed (%s)", exc)
        return "unknown"
    if selected:
        return judge(pids, {pid for pid in pids if pid and is_this_gateway(pid)})
    return judge(pids, {os.getpid(), os.getppid()})


def service_runs_pid(pid: int) -> bool:
    """Whether every running kirocrew unit's main pid is *pid* or its launcher.

    ``service_identity`` for another process: the proof ``service disable`` asks
    that the gateway whose data home it marks is the one it stops. Anything not
    proven (no unit pid read, a query that failed) is False.
    """
    from kiro_crew.service import common

    plat = common.current_platform()
    try:
        if plat == common.Platform.SYSTEMD:
            pids = _systemd_main_pids(False)
        elif plat == common.Platform.LAUNCHD:
            pids = _launchd_pids(every_domain=True)
        else:
            return False
    except (OSError, subprocess.SubprocessError):
        return False
    return judge(pids, {pid, platform_compat.get_ppid(pid)}) == "service"


def is_this_gateway(main_pid: int) -> bool:
    """Whether a unit or agent whose main process is *main_pid* runs this gateway.

    Make live's rule (``gateway_cutover.service``), stricter than
    :func:`service_identity`, which counts any direct parent. The main process must
    be this one, or the Toolbox launcher that runs it as its child: two gateways can
    share any other ancestor. Reads the process tree, so call it off the event loop.
    """
    if main_pid == os.getpid():
        return True
    exe = platform_compat.process_executable_path(main_pid) or ""
    return os.path.basename(
        exe
    ) == "toolbox-exec" and platform_compat.is_exec_supervisor_of_this_process(main_pid)


def judge(pids: list[int], mine: set[int]) -> Identity:
    """The verdict for the main *pids* of every running unit a service restart reaches.

    Any of them that is not this process means the restart would stop a gateway
    whose work was never checked: ``"other"``. Otherwise one that is this
    process is ``"service"``, and nothing read is ``"unknown"``.
    """
    if any(pid not in mine for pid in pids):
        return "other"
    if pids:
        return "service"
    return "unknown"


def _systemd_main_pids(selected: bool) -> list[int]:
    """Main pid of OUR running unit in each scope this process can ask.

    Through ``gateway_restart._systemd_show``, the one ``systemctl show`` reader
    for this unit. A scope counts only when its canonical ``Id`` is
    ``kirocrew.service``: an alias answers for another unit, and the service
    restart never selects it (``linux._UnitState.acts_on``). A scope that does
    not answer adds nothing. With *selected*, every unit the restart selects counts
    (``acts_on``: any load state, not stopped), 0 standing for a pid that is not known.
    A scope this process cannot reach is a 0 too, whatever the other shows: the owner's
    shell may reach both. Not so where no manager runs: systemd leaves a directory for each.
    """
    from kiro_crew import gateway_restart
    from kiro_crew.service import common, linux

    pids: list[int] = []
    unread = [0] if selected else []
    for user in (False, True):
        manager_dir = linux._SYSTEMD_BOOTED_DIR
        if user and linux._user_scope_unreachable_reason() is not None:
            pids += unread if manager_dir.is_dir() else []
            continue
        try:
            props = gateway_restart._systemd_show(user)
        except gateway_restart._Inconclusive:
            return pids + unread
        except (OSError, subprocess.SubprocessError) as exc:
            # This scope adds nothing, and what another scope already showed stands.
            logger.info("Service identity: a systemd scope did not answer (%s)", exc)
            pids += unread
            continue
        if not props.get("LoadState"):  # no manager answered (``linux._unit_state``)
            if user:
                manager_dir = _USER_RUNTIME_ROOT / f"{platform_compat.effective_uid()}/systemd"
            pids += unread if manager_dir.is_dir() else []
            continue
        if props.get("Id") != [f"{common.SERVICE_NAME}.service"]:
            continue
        pid = _as_pid(props.get("MainPID", [""])[0])
        if selected:
            if props.get("ActiveState", [""])[0] not in linux._STOPPED_STATES:
                pids.append(pid)
        elif pid and props.get("LoadState") == ["loaded"]:
            pids.append(pid)
    return pids


def _launchd_pids(selected: bool = False, *, every_domain: bool = False) -> list[int]:
    """``pid`` of the agent in the one domain ``macos.restart()`` would kickstart.

    The same walk as that restart: the domains in its order, skipping one that
    holds no job or does not exist, and stopping at the first other answer.
    A job in a later domain is never restarted, so it does not count. A domain
    whose ``print`` fails ends the walk with nothing read, as ``restart()``
    would refuse there. With *selected*, an agent whose pid is not read is a 0.

    ``every_domain`` reads every domain ``service disable`` boots out instead:
    a loaded job with no ``pid`` (a ``gui/<uid>`` copy that exited beside a
    running ``user/<uid>`` one) does not end the walk.
    """
    from kiro_crew.pod import launchd as pod_launchd
    from kiro_crew.service import macos

    if not macos.PLIST_PATH.exists():
        return []
    unread = [0] if selected else []
    # From the fixed system directories only, as ``_systemd_show`` resolves
    # ``systemctl``: this runs inside the gateway, whose ``PATH`` can lead with a
    # directory an agent can write to.
    launchctl = platform_compat.trusted_system_bin("launchctl")
    if launchctl is None:
        return unread
    pids: list[int] = []
    for domain in macos._legacy_domains():
        try:
            res = subprocess.run(
                [launchctl, "print", f"{domain}/{macos.LAUNCHD_LABEL}"],
                capture_output=True,
                check=False,
                timeout=_LAUNCHCTL_TIMEOUT_SECS,
                **UTF8_TEXT,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.info("Service identity: launchd domain %s did not answer (%s)", domain, exc)
            return unread
        if pod_launchd._service_absent(res) or macos._domain_unavailable(res):
            continue
        if res.returncode != 0:
            return unread
        pid = _as_pid(macos._launchctl_print_value(res.stdout or "", "pid") or "")
        if not every_domain:
            return [pid] if pid else unread
        if pid:
            pids.append(pid)
    return pids


def _as_pid(raw: str) -> int:
    """A positive pid from the manager's text, else 0 (not running, or unreadable)."""
    text = raw.strip()
    return int(text) if text.isdigit() and int(text) > 0 else 0
