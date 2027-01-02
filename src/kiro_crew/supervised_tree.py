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
``/proc/<pid>/exe`` once that path names another file. Under a dynamic loader each
start repeats the loader's start instead (:func:`supervisor_interpreter_prefix`,
:func:`running_interpreter_prefix`), so the helper finds the shared libraries the
loader's options name.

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
    "pidfd_refused_by_policy",
    "running_interpreter_path",
    "running_interpreter_prefix",
    "spawn_supervised",
    "supervisor_argv",
    "supervisor_interpreter",
    "supervisor_interpreter_prefix",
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
#: ``ld-linux-aarch64.so.1``, ``ld-musl-x86_64.so.1``, ``ld-2.26.so``, ``ld.so``, and
#: ``ld64.so.2`` / ``ld64.so.1`` (ppc64, s390x).
_LOADER_NAME = re.compile(r"ld(?:[-.][\w.-]*|64)?\.so(?:\.\d+)*")


#: The glibc dynamic loader's options (``ld.so --help``) that can stand between the
#: loader and the program it runs: those that take a value, and the one that takes none.
_LOADER_VALUE_OPTIONS = frozenset(
    {
        "--argv0",
        "--audit",
        "--glibc-hwcaps-mask",
        "--glibc-hwcaps-prepend",
        "--inhibit-rpath",
        "--library-path",
        "--preload",
    }
)
_LOADER_FLAG_OPTIONS = frozenset({"--inhibit-cache"})

#: The loader options a helper never repeats: each names a library its loader would run
#: in the helper before Python, and no runtime needs one to find its own libraries.
_LOADER_UNREPEATED_OPTIONS = frozenset({"--audit", "--preload"})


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


#: The first Linux with ``pidfd_open``.
_PIDFD_KERNEL = (5, 3)


def pidfd_refused_by_policy() -> bool:
    """Whether ``pidfd_open`` exists here but a syscall filter (seccomp) refuses it.

    A filter answers EPERM or EACCES, or ENOSYS on a kernel new enough to have the
    call. Any other answer (ENOSYS before 5.3, another errno, no Linux) is not read as
    a filter. False too when :func:`can_stop_a_tree` has another reason to fail (no
    supervisor source, no ``/proc``), since allowing the call would not clear it."""
    if not sys.platform.startswith("linux") or not SUPERVISOR_CODE:
        return False
    if not Path("/proc").is_dir():
        return False
    try:
        os.close(_process_group_supervisor._pidfd_open(os.getpid()))
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EACCES):
            return True
        return exc.errno == errno.ENOSYS and _kernel_at_least(_PIDFD_KERNEL)
    except AttributeError:
        return False
    return False


def _kernel_at_least(version: tuple[int, int]) -> bool:
    """Whether the running kernel's ``major.minor`` is at least *version*."""
    try:
        major, minor = os.uname().release.split("-", 1)[0].split(".")[:2]
        return (int(major), int(minor)) >= version
    except ValueError:
        return False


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


def _may_repeat(paths: list[str], program: str) -> bool:
    """Whether a helper's loader may open the library folders *paths*.

    True when *program* is this account's own file: the account can change that file
    itself, so a path it can change adds nothing. Else each path must be root-owned down
    its whole path (``platform_compat_trust._is_root_owned_path``). False when *program*
    cannot be read.
    """
    from kiro_crew import platform_compat

    try:
        if os.stat(program).st_uid == platform_compat.effective_uid():
            return True
    except OSError:
        return False
    from kiro_crew.platform_compat_trust import _is_root_owned_path

    return all(_is_root_owned_path(path) for path in paths)


#: ``sys.executable`` and the trusted path it resolves to (``""`` for none), both read
#: once when this module is imported, before the gateway starts any agent. A symlink
#: the sandbox can rewrite later (a virtual environment's ``bin/python``) is never
#: resolved again, and a ``pyvenv.cfg`` the sandbox removes later never makes a
#: rejected copy eligible. Under a dynamic loader the helpers start from
#: :data:`_LOADER_START` instead; this is their program when that is ``None``.
_EXECUTABLE_AT_IMPORT = (sys.executable, _trusted_resolved(sys.executable))


def _parse_loader_start(
    cmdline: bytes, loader: str
) -> tuple[str, tuple[str, ...], str, str] | None:
    """The loader start a helper repeats, read from this process's ``/proc/self/cmdline``.

    ``(loader, options, program, given)``: *loader* as given, the loader options a helper
    needs again, the program with its symlinks resolved (:func:`_trusted_resolved`), and
    the program as the command line names it, before any symlink is resolved. The
    command line is read as the loader reads it: token 0 is the loader, then its options
    up to an exact ``--``, then the program. ``--argv0`` is dropped, since the helper is
    named by the program's own path. Every other option is carried in the order given,
    an empty value included, so the helper's loader keeps the same last value.
    ``--library-path`` keeps its absolute entries without the empty ones, which glibc
    reads as the working folder. ``None`` for an option this does not know, a
    ``--preload`` or ``--audit`` option (:data:`_LOADER_UNREPEATED_OPTIONS`), a relative
    library path, a library folder not root-owned down its whole path while the program
    is not this account's own file (:func:`_may_repeat`), a
    ``--glibc-hwcaps-prepend`` name with a ``/`` (glibc joins it under each library
    folder), a missing or relative program, a program with no trusted path, or a carried
    value or resolved program with a ``$`` (from version 258 ``systemd-run --scope``
    expands it before the loader reads it): the starts then stay as they are off a
    loader's options.
    """
    tokens = [os.fsdecode(token) for token in cmdline.split(b"\0")]
    if tokens and tokens[-1] == "":
        tokens.pop()  # the NUL after the last argument; an empty argument stays
    carried: list[str] = []
    checked: list[str] = []
    index = 1
    while index < len(tokens) and tokens[index].startswith("--"):
        option = tokens[index]
        if option == "--":
            index += 1
            break
        if option in _LOADER_FLAG_OPTIONS:
            carried.append(option)
            index += 1
            continue
        if option not in _LOADER_VALUE_OPTIONS or index + 1 >= len(tokens):
            return None
        value = tokens[index + 1]
        index += 2
        if option in _LOADER_UNREPEATED_OPTIONS:
            return None
        if option == "--argv0":
            continue
        if option == "--library-path":
            # glibc splits a library path on ``;`` as well as ``:``.
            entries = [entry for entry in value.replace(";", ":").split(":") if entry]
            if not all(os.path.isabs(entry) for entry in entries):
                return None
            carried += [option, ":".join(entries)]
            checked += entries
        elif option == "--glibc-hwcaps-prepend" and "/" in value:
            return None
        else:
            carried += [option, value]
    if index >= len(tokens) or not os.path.isabs(tokens[index]):
        return None
    program = _trusted_resolved(tokens[index])
    if not program or any("$" in token for token in (*carried, program)):
        return None
    if not _may_repeat(checked, program):
        return None
    return loader, tuple(carried), program, tokens[index]


def _read_loader_start() -> tuple[str, tuple[str, ...], str, str] | None:
    """:func:`_parse_loader_start` of this process, or ``None`` off a Linux loader."""
    if sys.platform != "linux" or not _runs_under_a_loader():
        return None
    try:
        loader = os.readlink(_RUNNING_PROGRAM)
        with open("/proc/self/cmdline", "rb") as cmdline:
            raw = cmdline.read()
    except OSError:
        return None
    return _parse_loader_start(raw, loader)


#: How the dynamic loader started this process, read once at import: the loader's path
#: as the kernel gave it, the options a helper needs again, the resolved program and the
#: program as given (:func:`_parse_loader_start`). ``None`` off Linux, off a loader, or
#: when the start carries a value or program a helper does not repeat.
_LOADER_START = _read_loader_start()

#: ``sys.executable`` at import, when a loader start is recorded, it is not the path that
#: start gives for the program, and it names a file; else ``""``. Under
#: ``ld.so --argv0 <label>``, ``sys.executable`` is the label made absolute, or for a bare
#: name its match on ``PATH`` or ``""``, so it need not name a file.
_ARGV0_FILE = (
    sys.executable
    if _LOADER_START is not None
    and sys.executable
    and sys.executable != _LOADER_START[3]
    and os.path.exists(sys.executable)
    else ""
)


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

    A start this process execs itself takes :func:`supervisor_interpreter_prefix`, which
    under a loader repeats the loader start instead, so a runtime that needs the loader's
    library options gets them in its helpers too. This path is what is left when that
    start carries a value or program a helper does not repeat.

    Not covered: a runtime the account owns (a standalone or uv-managed Python), whose
    standard library and shared library the sandbox leaves writable as for every start of
    the gateway, the same install-root scope. A helper repeats a loader start's library
    folders the account can change only for such a runtime, whose program the account
    can change too (:func:`_may_repeat`). A start with a preload or audit library is
    never repeated. Under a loader with no trusted path (an environment made with copies,
    ``venv --copies``, or an empty ``sys.executable``) it stays ``/proc/self/exe``, and
    those starts fail rather than run that copy (:func:`_resolved_executable`).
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

    Under a loader the starts take :func:`running_interpreter_prefix`, which repeats the
    loader start.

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


def supervisor_interpreter_prefix() -> list[str]:
    """The argv head of a helper this process execs itself (the shim, the supervisors).

    Under a dynamic loader (:data:`_LOADER_START`) it is the loader this process runs, by
    ``/proc/self/exe``, its library options and the program resolved at import, so the
    helper finds the same shared libraries the gateway does. Else
    ``[supervisor_interpreter()]``.
    """
    if _LOADER_START is not None:
        _, options, program, _ = _LOADER_START
        return [_RUNNING_PROGRAM, *options, program]
    return [supervisor_interpreter()]


def running_interpreter_prefix() -> list[str]:
    """The argv head of a helper another program execs in turn (the namespace launcher).

    Under a dynamic loader (:data:`_LOADER_START`) it is the loader this process runs, by
    ``/proc/<this pid>/exe``, with its library options and the program resolved at import:
    a program of this account in this process's user namespace can exec that name while
    this process runs, and it names the file this process runs whatever is at the loader's
    path by then. Else ``[running_interpreter_path()]``.
    """
    if _LOADER_START is not None:
        _, options, program, _ = _LOADER_START
        return [f"/proc/{os.getpid()}/exe", *options, program]
    return [running_interpreter_path()]


def _started_from() -> tuple[str, ...]:
    """The paths whose removal reads as a removed install.

    ``(sys.executable,)`` when no loader start is recorded (:data:`_LOADER_START`). Else the
    program that start names, as given and as resolved (the file a helper's loader opens),
    then :data:`_ARGV0_FILE` when that is set.
    """
    if _LOADER_START is None:
        return (sys.executable,)
    _, _, program, given = _LOADER_START
    return tuple(dict.fromkeys(path for path in (given, program, _ARGV0_FILE) if path))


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
        *supervisor_interpreter_prefix(),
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
    stdout: int | IO[Any] | None = None,
) -> tuple[subprocess.Popen[bytes], int]:
    """Start *argv* under the supervisor; ``(supervisor process, control write end)``.

    Blocking (a fork and an exec): call it off the event loop. *env* is the whole
    environment of the supervisor and the command, never this process's own one, and
    *pass_fds* are the descriptors the command inherits besides the control pipe. The
    supervisor holds them open too, for as long as it runs, so end of file on a pipe
    passed this way arrives only once the supervisor has exited as well. Its stdin is
    the null device, and stdout and stderr both go to *log* (a descriptor, a file, or
    ``subprocess.DEVNULL``), stdout to *stdout* instead when given (``subprocess.PIPE``
    reads it from the returned process; end of file comes once the supervisor exited,
    so after what the command left is ended). The program is *exec_path* when given, else ``argv[0]``;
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
            stdout=log if stdout is None else stdout,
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
