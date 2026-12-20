"""A command under the process-group supervisor, owned by the one process that started it.

The supervisor (:mod:`kiro_crew._process_group_supervisor`) runs as ``python -I -S -c``
with the source captured here once, at import, as :data:`SUPERVISOR_CODE`: loading it from
the package path at spawn time would let a same-user process rewrite it in between. Every
tree started here runs that one copy. ``-S`` skips the site module, so no ``.pth`` file in
the interpreter's site folders, which the account can write in a virtual environment it
owns, runs in the supervisor; it imports the standard library only. The interpreter is
:func:`supervisor_interpreter`, on Linux the program this process runs rather than the
path it was started from, for the same reason: that path can be the environment's
``bin/python``. A start that another program execs in turn takes
:func:`running_interpreter_path` instead, the same program by its own path, or by
``/proc/<pid>/exe`` once that path names another file.

In control mode (:func:`supervisor_argv`) the supervisor leads a session of its own and
holds the read end of a pipe whose write end only the starter keeps. The starter closing
that end, or exiting for any reason, SIGKILL included, makes the supervisor end every
member of its group, each pinned by a pidfd before it is signalled, and once the command
exits it ends what the command left in the group. The starter itself signals nothing.
Two opt-in flags tie the command closer to it:

* ``parent_death``: the command gets SIGKILL when its supervisor dies (``PR_SET_PDEATHSIG``,
  set in the supervisor's forked child before it execs; Linux only). It reaches the command
  alone, not what the command started, and the kernel drops it when the command's
  credentials change, as when it execs a set-user-ID, set-group-ID or file-capability
  program: such a command outlives a killed supervisor.
* ``exec_path``: the supervisor execs that absolute program while the command keeps its own
  ``argv[0]``, so a bare name stays a bare name without a ``PATH`` lookup. The options then
  end with ``--``, so an ``argv[0]`` that starts with ``--`` is still the command's own.

:func:`spawn_supervised` starts such a tree; :func:`can_stop_a_tree` says whether this host
can (POSIX with Linux pidfd, and the source captured). A host that cannot is refused,
never given a tree it could only stop by number.
"""

from __future__ import annotations

import errno
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import IO, Any

from kiro_crew import _process_group_supervisor

__all__ = [
    "STOP_GRACE_SECS",
    "SUPERVISOR_CODE",
    "can_stop_a_tree",
    "is_dynamic_loader_name",
    "running_interpreter_path",
    "spawn_supervised",
    "supervisor_argv",
    "supervisor_interpreter",
]

try:
    SUPERVISOR_CODE = Path(_process_group_supervisor.__file__).read_text(encoding="utf-8")
except OSError:  # pragma: no cover - only if the install is truncated
    SUPERVISOR_CODE = ""

#: Between SIGTERM and SIGKILL when a tree :func:`spawn_supervised` started is ended.
STOP_GRACE_SECS = 2.0

#: Linux's name for the program this process runs, the file itself, not a path to it.
_RUNNING_PROGRAM = "/proc/self/exe"

#: The file names of a Linux dynamic loader: ``ld-linux-x86-64.so.2``,
#: ``ld-linux-aarch64.so.1``, ``ld-musl-x86_64.so.1``, ``ld-2.26.so``, ``ld.so``.
_LOADER_NAME = re.compile(r"ld(?:[-.][\w.-]*)?\.so(?:\.\d+)*")


def is_dynamic_loader_name(name: str) -> bool:
    """Whether the file name *name* (no folder) is a Linux dynamic loader's."""
    return _LOADER_NAME.fullmatch(name) is not None


def _runs_under_a_loader() -> bool:
    """Whether this process's program is the dynamic loader, not the interpreter.

    A runtime that starts Python as ``ld-linux-x86-64.so.2 --library-path ... python``
    (a relocatable runtime that ships its own shared libraries can) runs the loader as
    its program, so ``/proc/self/exe`` names the loader. Started with ``-I -S -c ...``
    the loader reads ``-I`` as the program to load and fails with ``error while
    loading shared libraries: -I``, so every start that takes it would fail. A loader
    an update replaced while this process runs still counts: the kernel then gives
    its old path with `` (deleted)`` after it.
    """
    try:
        target = os.readlink(_RUNNING_PROGRAM)
    except OSError:
        return False
    return is_dynamic_loader_name(os.path.basename(target.removesuffix(" (deleted)")))


def can_stop_a_tree() -> bool:
    """Whether the supervisor is here and can pin a member before it signals one (POSIX)."""
    return bool(SUPERVISOR_CODE) and _process_group_supervisor.can_reap()


#: ``sys.executable`` and its resolved path, read once when this module is imported,
#: before the gateway starts any agent: a symlink the sandbox can rewrite later (a
#: virtual environment's ``bin/python``) is never resolved again.
def _trusted_resolved(executable: str) -> str:
    """*executable* with its symlinks resolved, or ``""`` when no trusted path is left.

    ``""`` when *executable* is empty (``realpath("")`` would name the working folder),
    and when the resolved file sits in a virtual environment (``<env>/bin/python``
    beside ``<env>/pyvenv.cfg``): only an environment made with copies resolves there,
    and its copy is a file the sandbox can replace.
    """
    if not executable:
        return ""
    resolved = os.path.realpath(executable)
    if os.path.exists(os.path.join(os.path.dirname(os.path.dirname(resolved)), "pyvenv.cfg")):
        return ""
    return resolved


#: ``sys.executable`` and the trusted path it resolves to (``""`` for none), both read
#: once when this module is imported, before the gateway starts any agent. A symlink
#: the sandbox can rewrite later (a virtual environment's ``bin/python``) is never
#: resolved again, and a ``pyvenv.cfg`` the sandbox removes later never makes a
#: rejected copy eligible.
_EXECUTABLE_AT_IMPORT = (sys.executable, _trusted_resolved(sys.executable))


def _resolved_executable() -> str:
    """The trusted resolved path of ``sys.executable`` as decided at import, or ``""``.

    The caller then keeps ``/proc/self/exe``, so a start fails closed instead of
    running an untrusted path.
    """
    path, resolved = _EXECUTABLE_AT_IMPORT
    if sys.executable != path:
        # Only a caller that replaced sys.executable (a test) reaches this.
        return _trusted_resolved(sys.executable)
    return resolved


def supervisor_interpreter() -> str:
    """The interpreter the supervisor runs: on Linux, the program this process runs.

    ``sys.executable`` is only the path this process was started from. In a virtual
    environment the account owns it is the environment's ``bin/python``, which the
    agent's sandbox leaves writable (``sandbox_tiers.install_root_targets_for``), so a
    program put there would run, outside the sandbox, as the next supervisor.
    ``/proc/self/exe`` names the file the kernel runs for this process, so the supervisor
    runs that same file whatever is at the path by then. Started by that name, it also
    reads no environment's ``pyvenv.cfg``, which the account can write too and which names
    the folder the standard library comes from, and with ``-I -S`` no site folder: it runs
    the standard library of that program's own runtime. Where there is no ``/proc``
    (macOS, Windows, a Linux without it mounted) it is ``sys.executable``.

    Where ``/proc/self/exe`` names the dynamic loader that started this interpreter
    (:func:`_runs_under_a_loader`), that name would start the loader, not Python, so it
    is ``sys.executable`` with every symlink resolved, once, at import
    (:data:`_EXECUTABLE_AT_IMPORT`): that runtime's own start script
    or interpreter, which loads the interpreter the same way. In a virtual environment
    made with symlinks that is the runtime the environment was made from, never the
    environment's ``bin/python``, and no ``pyvenv.cfg`` sits beside it, as for
    :func:`running_interpreter_path`.

    Not covered: a runtime the account owns (a standalone or uv-managed Python), whose
    standard library and shared library the sandbox leaves writable as for every start of
    the gateway, the same install-root scope. Under a loader with no trusted path (an
    environment made with copies, ``venv --copies``, or an empty ``sys.executable``) it
    stays ``/proc/self/exe``, and those starts fail rather than run that copy
    (:func:`_resolved_executable`).
    """
    if sys.platform == "linux" and os.path.exists(_RUNNING_PROGRAM):
        if _runs_under_a_loader():
            resolved = _resolved_executable()
            if resolved:
                return resolved
        return _RUNNING_PROGRAM
    return sys.executable


def running_interpreter_path() -> str:
    """The program :func:`supervisor_interpreter` names, by a path any program can exec.

    ``/proc/self/exe`` names this process's program only to the process that execs it.
    A start that another program execs in turn (the sandbox launcher, which ``env``,
    ``systemd-run`` or a supervisor execs) would reach that program's own file by it, so
    such a start takes the path the kernel gives for this process's program, while that
    path still names the same file. In a virtual environment that is the runtime the
    environment was made from, never the environment's ``bin/python``, and no
    environment's ``pyvenv.cfg`` sits beside it.

    When that path names another file or none (the runtime was upgraded or removed since
    this process started, so the kernel gives ``<path> (deleted)``), or cannot be read,
    it is ``/proc/<this pid>/exe``: the same program, which a program of this account in
    this process's user namespace can exec while this process runs, as every start made
    from it does. Never ``sys.executable`` there, which in a virtual environment is its
    ``bin/python``. CPython started by that name looks for its standard library from the
    folder of the path the kernel gives, then at its build's own prefix, and reads a
    ``pyvenv.cfg`` only beside ``/proc/<pid>``: it starts while that runtime's standard
    library is in place and fails to start when it is gone. Where
    :func:`supervisor_interpreter` names a path rather than ``/proc/self/exe`` (no
    ``/proc``, or a dynamic loader), it is that same path.

    Not covered, beyond :func:`supervisor_interpreter`'s scope: an environment made with
    copies (``venv --copies``) runs its own copy of the program, so this path is inside
    the environment, and that environment's ``pyvenv.cfg`` names the standard library.
    """
    interpreter = supervisor_interpreter()
    if interpreter != _RUNNING_PROGRAM:
        return interpreter
    try:
        path = os.readlink(_RUNNING_PROGRAM)
        if os.path.isabs(path) and os.path.samefile(path, _RUNNING_PROGRAM):
            return path
    except OSError:
        pass
    return f"/proc/{os.getpid()}/exe"


def supervisor_argv(
    command: Sequence[str],
    *,
    control_fd: int,
    stop_grace: float,
    exec_path: str | None = None,
    parent_death: bool = False,
) -> list[str]:
    """The supervisor in control mode around *command*, reading the pipe end *control_fd*.

    With *exec_path* the options end with ``--``: ``command[0]`` is then only a name, and
    one that starts with ``--`` must not be read as an option.
    """
    return [
        supervisor_interpreter(),
        "-I",
        "-S",
        "-c",
        SUPERVISOR_CODE,
        "--reap-survivors",
        f"--control-fd={control_fd}",
        f"--stop-grace={stop_grace:g}",
        *(["--parent-death-signal"] if parent_death else []),
        *([f"--exec-path={exec_path}", "--"] if exec_path is not None else []),
        *command,
    ]


def spawn_supervised(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    pass_fds: Sequence[int],
    log: int | IO[Any],
    exec_path: str | None = None,
    parent_death: bool = False,
    cwd: str | None = None,
) -> tuple[subprocess.Popen[bytes], int]:
    """Start *argv* under the supervisor; ``(supervisor process, control write end)``.

    Blocking (a fork and an exec): call it off the event loop. *env* is the whole
    environment of the supervisor and the command, never this process's own one, and
    *pass_fds* are the descriptors the command inherits besides the control pipe. The
    supervisor holds them open too, for as long as it runs, so end of file on a pipe
    passed this way arrives only once the supervisor has exited as well. Its stdin is
    the null device, and stdout and stderr both go to *log* (a descriptor, a file, or
    ``subprocess.DEVNULL``). The program is *exec_path* when given, else ``argv[0]``;
    either must be absolute. With *exec_path*, ``argv[0]`` is only the command's name
    and may be any non-empty string. The supervisor and the command start in *cwd*,
    which must be absolute when given; ``None`` keeps this process's own.

    The caller owns the returned write end: closing it ends the tree within
    :data:`STOP_GRACE_SECS` and a poll, and so does this process exiting. The caller
    also reaps the supervisor through the returned ``Popen``.

    Raises ``OSError`` (``ENOTSUP``) where :func:`can_stop_a_tree` is False, and
    ``ValueError`` for an empty *argv* or ``argv[0]``, or a program or *cwd* that is
    not absolute.
    """
    command = list(argv)
    if not command or not command[0]:
        raise ValueError("a supervised tree needs a command")
    program = command[0] if exec_path is None else exec_path
    if not os.path.isabs(program):
        raise ValueError("a supervised tree's program must be an absolute path")
    if cwd is not None and not os.path.isabs(cwd):
        raise ValueError("a supervised tree's folder must be an absolute path")
    if not can_stop_a_tree():
        raise OSError(errno.ENOTSUP, "this host cannot stop a supervised tree")
    read_end, write_end = os.pipe()
    try:
        proc = subprocess.Popen(
            supervisor_argv(
                command,
                control_fd=read_end,
                stop_grace=STOP_GRACE_SECS,
                exec_path=exec_path,
                parent_death=parent_death,
            ),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            env=dict(env),
            cwd=cwd,
            pass_fds=(*pass_fds, read_end),
            close_fds=True,
            start_new_session=True,
        )
    except BaseException:
        os.close(write_end)
        raise
    finally:
        os.close(read_end)
    return proc, write_end
