"""The owner's login ``PATH`` folders, appended to the ``PATH`` of the attach lane's ssh.

An ssh destination the owner reaches through a ``ProxyCommand`` or ``ProxyJump`` runs that
helper under the ssh child's ``PATH``. A gateway not started from a login shell (a desktop
launcher, a service) has a short ``PATH``, so a helper the owner installed with a per-user
tool is "not found" there while their own terminal finds it. The attach lane's ssh children
(``cloud/ssh_pod_transport._spawn``) therefore get the folders of the owner's login
``PATH`` added AFTER the ``PATH`` they already have (:func:`appended`), and no other child
of the gateway does.

Appending only: a name that resolves today resolves to the same program, because every
folder it was found in comes first. Only a name that resolves nowhere today can now be
found, in one of the owner's own login folders.

The login ``PATH`` is read once a process (:func:`login_dirs`) the way the host job reads a
host's (``cloud/host_pod_job_env.read_login_path``): the owner's login shell
(``$SHELL``, else ``/bin/sh``) printing its ``PATH``, with no terminal (standard input is the
null device, in a session of its own), within :data:`LOGIN_SECS`. :data:`LOGIN_PATH_ENV`,
when set, stands in for that read (the test floor sets it empty).
"""

from __future__ import annotations

import os
import subprocess

#: Seconds the owner's login shell has to print its ``PATH``.
LOGIN_SECS = 10
#: When set, the login ``PATH`` to use instead of starting the login shell (may be empty).
LOGIN_PATH_ENV = "KIROCREW_OWNER_LOGIN_PATH"
#: The line the login shell prints its ``PATH`` on.
_MARK = "KC-OWNER-PATH:"
#: The most characters of the login shell's output read.
_MAX_OUTPUT = 65536

#: What this process read: ``{"dirs": [...]}``, once.
_READ: dict = {}


def _shell() -> str:
    """The owner's login shell: ``$SHELL`` when it is an absolute executable, else ``/bin/sh``."""
    shell = os.environ.get("SHELL", "")
    if os.path.isabs(shell) and os.access(shell, os.X_OK):
        return shell
    return "/bin/sh"


def read_login_path() -> str:
    """The owner's login shell's ``PATH``, or ``""`` when it cannot say in time."""
    try:
        done = subprocess.run(
            [_shell(), "-l", "-c", 'printf "%s%s\\n" "' + _MARK + '" "$PATH"'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=LOGIN_SECS,
            cwd=os.path.expanduser("~"),
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = [ln for ln in done.stdout[-_MAX_OUTPUT:].splitlines() if ln.startswith(_MARK)]
    return lines[-1][len(_MARK) :] if lines else ""


def _dirs(value: str) -> list[str]:
    """The absolute folders of a ``PATH`` *value* that exist, each once, in order."""
    found: list[str] = []
    for part in value.split(os.pathsep):
        if os.path.isabs(part) and os.path.isdir(part) and part not in found:
            found.append(part)
    return found


def login_dirs() -> list[str]:
    """The folders of the owner's login ``PATH``, read once a process. Blocking."""
    if "dirs" not in _READ:
        value = os.environ.get(LOGIN_PATH_ENV)
        if value is None:
            value = read_login_path()
        _READ["dirs"] = _dirs(value)
    return list(_READ["dirs"])


def _refused(folder: str, refused: frozenset[str]) -> bool:
    """Whether *folder*, as spelled or as its links resolve, is one of *refused*."""
    spellings = {folder, os.path.realpath(folder)}
    return any(os.path.normcase(os.path.normpath(s)) in refused for s in spellings)


def appended(path: str) -> str:
    """*path* with the owner's login folders it lacks added at its end, never before it.

    A login folder the gateway's tool trust check left off a child's ``PATH``
    (``deploy.engine.untrusted_aws_bin_dirs``, read after ``ssh_spawn_argv_env`` ran that
    check) is not added: a helper ssh's proxy runs by name must not come from a folder
    whose copy of it was refused. Blocking (resolves links).
    """
    from kiro_crew.deploy.engine import untrusted_aws_bin_dirs

    refused = untrusted_aws_bin_dirs()
    refused |= {os.path.normcase(os.path.realpath(d)) for d in refused}
    parts = [p for p in path.split(os.pathsep) if p]
    extra = [d for d in login_dirs() if d not in parts and not _refused(d, refused)]
    return os.pathsep.join([*parts, *extra])


__all__ = ["LOGIN_PATH_ENV", "LOGIN_SECS", "appended", "login_dirs", "read_login_path"]
