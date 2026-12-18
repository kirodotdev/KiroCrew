"""Run the install-time linger step once for a system service installed before it existed.

A gateway that the system manager runs as a non-root ``User=`` still starts every
agent runtime under that account's ``user@<uid>.service`` (the unit bakes the user
bus, ``linux_unit.render_unit``). With linger off, logind stops that manager when
the account's last login session ends, and every runtime under it dies.
``kirocrew service install`` turns linger on for the account and says how to turn it
off again (``linux_install.enable_service_account_linger``; its decision record
is the one in ``docs/decisions/`` that names this install step).
A unit installed before that step existed never got it.

:func:`catch_up_once` applies that same step to such an install, once: at gateway
start, inside the installed unit, when no record says the step already ran and the
unit file is older than the step. It writes the record whatever happens, so the step
never runs again, and a person who turns linger off afterwards keeps it off.
:func:`note_install_step` writes the same record from the installer. logind lets an
account set its own linger through polkit (``set-self-linger``), so no sudo is
needed where polkit runs; without polkit logind refuses and the refusal is logged.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from kiro_crew.platform_compat import effective_uid, trusted_system_bin
from kiro_crew.service.common import SERVICE_NAME
from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger(__name__)

NOT_APPLICABLE = "not_applicable"
RECORDED = "recorded"
NO_USER_MANAGER = "no_user_manager"
CLAIMED = "claimed"
ALREADY_ON = "on"
INSTALLED_WITH_STEP = "installed_with_step"
TURNED_ON = "turned_on"
REFUSED = "refused"

#: When the install-time linger step reached the main branch. A unit file written
#: before this instant cannot come from an installer that runs the step; one written
#: after it may, so it is left alone.
STEP_SHIPPED_AT = datetime.datetime(2026, 11, 20, 2, 6, 47, tzinfo=datetime.timezone.utc)

#: Bound on the one ``loginctl enable-linger`` call; logind answers at once.
_LOGINCTL_TIMEOUT_SECS = 10

_RECORD_STEM = "service-linger-step"

#: Where systemd keeps the host's own id; the record is named after it.
_MACHINE_ID_PATH = "/etc/machine-id"

#: The home the record lives under instead of the account's real one. The test
#: suite's floor sets it for every test, so an install a test drives never writes
#: the developer's own home; ``None`` everywhere else.
_home_for_tests: Path | None = None


def record_path() -> Path:
    """The account's record that the linger step ran for the installed service.

    Kept in the account's own home from the password database
    (``~/.local/state/kiro-crew/``), not in the data home: linger belongs to the
    account on this host, so a unit pointed at a new data folder, or a ``HOME`` the
    unit sets, still finds the record and leaves linger as the person set it. The
    file is named after the host (:func:`_host_key`), so a home that several hosts
    share holds one record for each host.
    """
    name = f"{_RECORD_STEM}-{_host_key()}.json"
    if _home_for_tests is not None:
        return _home_for_tests / ".local" / "state" / "kiro-crew" / name
    import pwd

    uid = effective_uid()
    if uid is None:
        raise OSError("no POSIX account to keep the linger record for")
    try:
        home = Path(pwd.getpwuid(uid).pw_dir)
    except KeyError as exc:
        raise OSError(f"uid {uid} has no password entry") from exc
    return home / ".local" / "state" / "kiro-crew" / name


def _host_key() -> str:
    """This host's name for the record: its machine id, else its host name.

    A home can be shared by several hosts (an NFS home), and linger is set per host,
    so each host keeps its own record there.
    """
    try:
        with open(_MACHINE_ID_PATH, encoding="ascii") as fh:
            key = fh.read().strip()
    except (OSError, UnicodeDecodeError):
        key = ""
    if not key:
        import socket

        key = socket.gethostname()
    return (
        "".join(ch if (ch.isascii() and ch.isalnum()) or ch in "._-" else "_" for ch in key)
        or "host"
    )


def _write_record(outcome: str, by: str) -> bool:
    """Write the record; ``False`` when it could not be written."""
    from kiro_crew.atomic_write import atomic_write

    body = {
        "outcome": outcome,
        "by": by,
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        atomic_write(record_path(), json.dumps(body) + "\n")
    except OSError:
        logger.warning("could not write the linger step record", exc_info=True)
        return False
    return True


def note_install_step(outcome: str) -> None:
    """Record that ``kirocrew service install`` ran its linger step, so no catch-up runs.

    Skipped as root: root's home is not the service account's, and the fresh unit
    file the install just wrote already keeps the catch-up away.
    """
    if effective_uid() == 0:
        return
    _write_record(outcome, "install")


def _run_by_installed_unit(cgroup_text: str) -> bool:
    """Whether a ``/proc/self/cgroup`` text puts this process in the installed system unit.

    The unit ``kirocrew service install`` writes runs in
    ``/system.slice/kirocrew.service``; any other cgroup is not that install.
    """
    unit_path = f"/system.slice/{SERVICE_NAME}.service"
    for line in cgroup_text.splitlines():
        if line.count(":") < 2:
            continue
        path = line.split(":", 2)[2]
        if path == unit_path or path.startswith(unit_path + "/"):
            return True
    return False


def _self_cgroup() -> str:
    try:
        with open("/proc/self/cgroup", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def _unit_mtime() -> float | None:
    from kiro_crew.service.linux import UNIT_PATH

    try:
        return os.stat(UNIT_PATH).st_mtime
    except OSError:
        return None


def _user_manager_unit(uid: int) -> str | None:
    """The per-user manager unit the install's linger step requires, as it checks it."""
    from kiro_crew.pod.runtime import user_manager_unit

    return user_manager_unit(uid)


def _enable_linger(uid: str) -> tuple[bool, str]:
    loginctl = trusted_system_bin("loginctl")
    if loginctl is None:
        return False, "loginctl not found in a trusted system directory"
    try:
        res = subprocess.run(
            [loginctl, "enable-linger", uid],
            capture_output=True,
            timeout=_LOGINCTL_TIMEOUT_SECS,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if res.returncode == 0:
        return True, ""
    return False, (res.stderr or res.stdout).strip() or f"exit {res.returncode}"


def catch_up_once() -> str:
    """Run the install-time linger step once for an install that predates it.

    Acts only for the account this process runs as, and only inside the system unit
    ``kirocrew service install`` wrote; :data:`NOT_APPLICABLE` off Linux, as root, or
    outside that unit. :data:`RECORDED` when the record exists: the step already ran
    (here or at install) and nothing is done again. Otherwise the record is written
    with the outcome: :data:`ALREADY_ON` (linger on, untouched),
    :data:`INSTALLED_WITH_STEP` (the unit file is not older than the step, or cannot
    be read, so its installer may have run the step and the person's choice since
    stands), :data:`NO_USER_MANAGER` (the host has no per-user manager for the uid,
    which the install skips too), :data:`TURNED_ON` or :data:`REFUSED`. A claim is
    written before ``loginctl`` runs, so a record that cannot be written leaves
    linger alone (:data:`CLAIMED`) instead of risking a second run.
    """
    own_uid = effective_uid() if sys.platform == "linux" else None
    if own_uid is None or own_uid == 0:
        return NOT_APPLICABLE
    if not _run_by_installed_unit(_self_cgroup()):
        return NOT_APPLICABLE
    if record_path().exists():
        return RECORDED
    # Deferred: the Linux service facade, loaded only on this path.
    from kiro_crew.service.linux import _linger_enabled

    uid = str(own_uid)
    if _linger_enabled(uid) is True:
        outcome = ALREADY_ON
    else:
        mtime = _unit_mtime()
        if mtime is None or mtime >= STEP_SHIPPED_AT.timestamp():
            outcome = INSTALLED_WITH_STEP
        elif _user_manager_unit(own_uid) is None:
            outcome = NO_USER_MANAGER
        elif not _write_record(CLAIMED, "gateway"):
            # No record means the step could run again later: leave linger alone.
            return CLAIMED
        else:
            ok, detail = _enable_linger(uid)
            outcome = TURNED_ON if ok else REFUSED
            if ok:
                # WARNING, not INFO: it changes a setting on the host, and the
                # gateway's default log level would hide an INFO line.
                logger.warning(
                    "linger turned on once for uid %s, as the service install does, because "
                    "this install predates that step; agent runtimes now keep running after "
                    "the account's last logout. To turn it off: sudo loginctl disable-linger %s",
                    uid,
                    uid,
                )
            else:
                logger.warning(
                    "linger is off for uid %s and could not be turned on (%s): agent "
                    "runtimes stop at the account's last logout. "
                    "`sudo loginctl enable-linger %s` keeps them.",
                    uid,
                    detail,
                    uid,
                )
    _write_record(outcome, "gateway")
    return outcome
