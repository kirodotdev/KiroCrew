"""Post-exec shim: apply a child's process setup, then ``exec`` the real command.

Spawned as::

    <interpreter> -I -S -c <this file's source> [--rlimits=SPEC] [--oom-bias]
        [--nice=N] [--chdir-fd=N] [--ctty-fd=N] [--group-anchor-fd=N]
        [--start-fd=N] [--unsealed-marker=PATH] -- argv...

and replaces itself with ``argv`` via ``execv``, so the PID, process group,
session, inherited fds, and exit status the caller observes are all the child's
own -- this is a shim, not a supervisor: it never waits on the command, and the
one process it may leave running (``--group-anchor-fd``) holds the group's id and
kills the group if the caller dies without releasing it.
The interpreter is ``supervised_tree.supervisor_interpreter_prefix()``: on Linux the
program the gateway runs, never a virtual environment's ``bin/python``, and under a
dynamic loader that loader with its library options.

Why this exists
---------------
Handing the same ``setrlimit`` calls to ``preexec_fn`` instead makes CPython
``fork()`` the multi-GB, ~118-thread gateway and run Python bytecode in the
child before ``exec``. A lock another thread held at fork time can never be
released there, so the child can deadlock before reaching ``exec`` -- and when it
does, two things follow that a per-command timeout cannot reach:

* ``subprocess.Popen._execute_child`` blocks in an unbounded
  ``os.read(errpipe_read, ...)`` waiting for the child to exec or die. For
  ``asyncio.create_subprocess_exec`` that read happens on the event loop thread,
  with no ``await`` point, so the whole gateway stops.
* ``_posixsubprocess``'s ``child_exec()`` runs ``_close_open_fds()`` *after*
  ``preexec_fn``, so a child wedged in ``preexec_fn`` still holds a duplicate of
  every parent fd -- including the dashboard's listening socket, which then
  survives the gateway it outlived.

Running the limits here instead removes the whole class: the process is
single-threaded post-exec, and with ``preexec_fn=None`` the fork child executes
only async-signal-safe C. Limits set here are inherited by the exec'd image and
all of its descendants, so coverage is unchanged.

Kept stdlib-only and import-light on purpose: it is executed as an immutable
source string captured by the gateway at import time, never imported from the
(agent-writable) package directory at spawn time. ``-S`` is part of that fence --
it skips ``site``, so a ``sitecustomize`` dropped into site-packages cannot run
ahead of this code -- and it also halves interpreter startup.
"""

from __future__ import annotations

import errno
import os
import sys
import time

try:
    import resource as _resource
except ImportError:  # pragma: no cover - Windows has no POSIX rlimits
    _resource = None  # type: ignore[assignment]

_RLIMIT_FLAG = "--rlimits="
_OOM_BIAS_FLAG = "--oom-bias"
_NICE_FLAG = "--nice="
_CHDIR_FD_FLAG = "--chdir-fd="
_CTTY_FD_FLAG = "--ctty-fd="
_GROUP_ANCHOR_FD_FLAG = "--group-anchor-fd="
_START_FD_FLAG = "--start-fd="
# The anchor's reader. The caller writes lines on the anchor's pipe: a probe is an
# empty line, which the loop skips, and the line ``release``, written once the run
# sends no more signals, makes it leave quietly. End of file with no release line
# means every holder of the write end is gone, the caller included (SIGKILL,
# ``os._exit``, an OOM kill), so nothing will enforce the command's deadline: the
# anchor then kills the process group it shares with the command, itself included.
_GROUP_ANCHOR_SCRIPT = 'while IFS= read -r line; do [ "$line" = release ] && exit 0; done'
# The three jobs ``Popen`` does in a forked child, done here instead when the
# parent started this shim with ``posix_spawn`` (no fork, so no copy of the
# gateway's memory): ``start_new_session``, ``cwd`` and ``close_fds``.
_SETSID_FLAG = "--setsid"
_CHDIR_FLAG = "--chdir="
_CLOSE_FDS_FLAG = "--close-fds"
_ARGV_SEPARATOR = "--"
# The sticky marker a command started outside Kiro Crew's seal leaves, written here, once
# this launcher runs and before the command does (``sandbox_wrap.UnsealedLaunch``).
_UNSEALED_MARKER_FLAG = "--unsealed-marker="
# Shell convention for "command found but could not be executed", so a caller
# that only sees the exit status can still tell an exec failure from the
# command's own nonzero exit.
_EXEC_FAILED = 127
# A target that raises these from ``execv`` is transiently absent, not broken:
# the Kiro CLI replaces its own executable during an update, and a spawn landing
# inside that rename window sees ENOENT or ETXTBSY until the replacement settles.
_EXECV_RETRYABLE_ERRNOS = (errno.ENOENT, errno.ETXTBSY)
# Six tries over two seconds ride out that window. Reporting it as exit 127
# instead would make the parent mark the runtime dead with no retry.
_EXECV_RETRY_ATTEMPTS = 6
_EXECV_RETRY_DELAY_S = 0.4
# Matches sandbox.session_host_preexec: raise NOFILE to the inherited hard cap,
# or to this floor when the kernel reports no ceiling at all.
_UNLIMITED_NOFILE_FLOOR = 65536


def _parse_rlimits(spec: str) -> list[tuple[int, int | None]]:
    """Resolve ``RLIMIT_NAME:value`` pairs into ``(rlimit id, value)`` tuples.

    ``value`` is ``None`` for the literal token ``hard``, which means "raise the
    soft limit to the inherited hard limit" rather than a numeric request.
    Unknown names and unparseable values are skipped rather than failing the
    spawn, matching ``security.apply_resource_limits``.

    Called BEFORE :func:`_apply_rlimits` so every allocation this parse needs
    happens while the process still has its inherited budget.
    """
    if _resource is None or not spec:
        return []
    parsed: list[tuple[int, int | None]] = []
    for item in spec.split(","):
        name, _, raw = item.partition(":")
        res_id = getattr(_resource, name, None)
        if not isinstance(res_id, int):
            continue
        if raw == "hard":
            parsed.append((res_id, None))
            continue
        try:
            parsed.append((res_id, int(raw)))
        except ValueError:
            continue
    return parsed


def _apply_rlimits(pairs: list[tuple[int, int | None]]) -> None:
    """Apply pre-parsed limits to this process.

    Mirrors ``security.apply_resource_limits``: clamp a numeric request DOWN to
    the inherited hard limit (never try to raise a ceiling), set soft AND hard so
    the child cannot lift its own cap back up, and swallow per-limit failures so
    an rlimit this platform lacks never blocks the spawn. The ``hard`` token is
    the one case that raises the SOFT limit -- it leaves the hard limit alone, so
    a trusted session host gets headroom without losing its ceiling.
    """
    if _resource is None:
        return
    res = _resource
    for res_id, requested in pairs:
        try:
            soft, hard = res.getrlimit(res_id)
            if requested is None:
                if hard == res.RLIM_INFINITY:
                    res.setrlimit(res_id, (max(soft, _UNLIMITED_NOFILE_FLOOR), hard))
                else:
                    res.setrlimit(res_id, (hard, hard))
                continue
            if hard != res.RLIM_INFINITY:
                requested = min(requested, hard)
            res.setrlimit(res_id, (requested, requested))
        except (ValueError, OSError):
            continue


def _bias_oom_score() -> None:
    """Bias the kernel OOM killer toward this process tree (``oom_score_adj``=1000).

    So a memory-ballooning tool is killed before the cgroup ``memory.max``
    ceiling takes out the whole agent scope. Inherited across ``exec`` and by
    descendants. Linux-only, unprivileged, best-effort -- never raises.

    Requested explicitly with ``--oom-bias`` rather than implied by the presence
    of limits, because the callers do not agree: the tool and build preexec paths
    this replaces biased every child, while the session-host path never did, and
    an interactive terminal must not be a preferred kill target at all.
    """
    if sys.platform != "linux":
        return
    try:
        fd = os.open("/proc/self/oom_score_adj", os.O_WRONLY)
        try:
            os.write(fd, b"1000")
        finally:
            os.close(fd)
    except OSError:
        pass


def _lower_cpu_priority(increment: int) -> None:
    """Raise this process's nice value by *increment* (``os.nice``).

    So a busy agent tree yields CPU to the gateway under contention when no
    cgroup ``CPUWeight`` covers it. Inherited across ``exec`` and by
    descendants. Unprivileged (only lowering priority), best-effort -- never
    raises.
    """
    lower = getattr(os, "nice", None)
    if lower is None or increment <= 0:
        return
    try:
        lower(increment)
    except OSError:
        pass


def _enter_bound_directory(fd: int) -> bool:
    """``fchdir`` into an inherited directory descriptor, then close it.

    The caller verified that directory's IDENTITY, not its name, so entering it
    by descriptor is the whole point: a pathname re-resolved here could have been
    retargeted since the check. Handing the spawn ``cwd="/dev/fd/<n>"`` instead
    only works on Linux, where those entries are symlinks to the target; macOS
    refuses ``chdir()`` on them outright -- reported as ``EACCES`` on one host and
    ``ENOTDIR`` on macOS 26, so the errno is not the thing to key on.

    The descriptor is closed once this process stands in the directory, so the
    command and its descendants do not inherit a handle that outlives the check.

    Returns False rather than exec'ing from the inherited cwd: a silent fallback
    would run the command in a workspace nobody authorized.
    """
    try:
        os.fchdir(fd)
    except OSError as exc:
        sys.stderr.write(f"spawn shim: cannot enter bound directory fd {fd}: {exc.strerror}\n")
        return False
    try:
        os.close(fd)
    except OSError:
        pass
    return True


def _acquire_controlling_tty(fd: int) -> bool:
    """Make the terminal on *fd* the controlling terminal of this session.

    ``TIOCSCTTY`` is the reason an interactive shell can be interrupted at all:
    without a controlling terminal the kernel has no foreground process group to
    deliver Ctrl+C to, so ``SIGINT`` reaches nothing. Inheriting an already-open
    terminal descriptor does not confer it -- it has to be claimed, after
    ``setsid()``, by the session leader itself.

    Claimed HERE rather than in a ``preexec_fn`` for the reason this whole module
    exists: a ``preexec_fn`` would run this in a fork of the multi-threaded
    gateway, and the ioctl is not what costs -- the fork is. Post-exec this
    process is single-threaded, so the same ioctl carries none of that risk.

    ``os.login_tty`` rather than a bare ``ioctl``: it is the libc primitive for
    exactly this step, so the platform-correct ``TIOCSCTTY`` value comes from libc
    instead of a hardcoded constant that differs between Linux and the BSDs. It
    also calls ``setsid()`` first -- harmless when the spawn already asked for a
    new session, because both glibc and the BSD libcs ignore that call's result --
    and redirects stdin, stdout and stderr onto *fd*, which is what asking for a
    controlling terminal means.

    Returns False rather than exec'ing without one: a shell with no controlling
    terminal looks like a working terminal until the user presses Ctrl+C and
    nothing happens, and that silent substitution is the same failure class
    :func:`_enter_bound_directory` refuses for a directory.
    """
    login_tty = getattr(os, "login_tty", None)
    if login_tty is None:  # pragma: no cover - POSIX-only flag, POSIX-only callers
        sys.stderr.write("spawn shim: os.login_tty unavailable on this platform\n")
        return False
    try:
        login_tty(fd)
    except OSError as exc:
        sys.stderr.write(
            f"spawn shim: cannot acquire controlling terminal on fd {fd}: {exc.strerror}\n"
        )
        return False
    return True


def _wait_for_start(fd: int) -> bool:
    """Hold the command until the caller lets it run. False when it never will.

    *fd* is the read end of a pipe whose write end the caller alone keeps. One
    byte says the caller has this process on record. End of file says the caller
    let go of it, or died, before that: nothing would ever stop the command then,
    so it is not started.
    """
    try:
        go = os.read(fd, 1)
    except OSError:
        go = b""
    try:
        os.close(fd)
    except OSError:
        pass
    return bool(go)


def _close_inherited_fds() -> None:
    """Close every descriptor above stderr, as ``Popen(close_fds=True)`` would.

    A ``posix_spawn`` start cannot close them on macOS, so the child arrives
    holding every INHERITABLE descriptor of the parent (Python opens its own as
    non-inheritable, so these are few). Listing ``/dev/fd`` (``/proc/self/fd`` on
    Linux) visits only the open ones; ``closerange`` up to the soft limit is the
    fallback.
    """
    for fd_dir in ("/proc/self/fd", "/dev/fd"):
        try:
            names = os.listdir(fd_dir)
        except OSError:
            continue
        for name in names:
            try:
                fd = int(name)
            except ValueError:
                continue
            if fd > 2:
                try:
                    os.close(fd)
                except OSError:
                    pass
        return
    limit = 65536
    if _resource is not None:
        soft = _resource.getrlimit(_resource.RLIMIT_NOFILE)[0]
        if soft != _resource.RLIM_INFINITY:
            limit = soft
    os.closerange(3, limit)


def _start_group_anchor(fd: int) -> None:
    """Leave a process in this process group until the pipe on *fd* reads EOF.

    The caller keeps the pipe's write end and may signal the group by its id
    after the command, its leader, has exited and been reaped. A member that
    stays keeps the kernel from handing that id to another group until the
    caller closes its end. It is forked twice, so it is no child of the
    command; it holds none of the command's descriptors or arguments, ignores
    the signals a command sends its own group, and is ``/bin/sh`` reading the
    pipe line by line.

    It also ties the group to the caller's life. The release line
    (``release``) makes it exit and leave the group alone. End of
    file without that line means the caller died abruptly, so it SIGKILLs the
    group, itself included: a hook cannot outlive a dead gateway, which cannot
    enforce its timeout. Only when this process leads its own group (a new
    session or group was made for the command): the group of a command that
    shares its caller's group is the caller's own, and is not this anchor's to
    kill.

    Best effort: when it cannot be forked, or ``/bin/sh`` cannot run, the
    command still runs, and the caller can tell because nothing reads the pipe.
    This process's copy of *fd* is closed either way, so the command never
    inherits it.
    """
    import signal

    fork = getattr(os, "fork", None)  # looked up like ``os.setsid`` in main()
    if fork is None:  # pragma: no cover - POSIX-only flag, POSIX-only callers
        os.close(fd)
        return
    script = _GROUP_ANCHOR_SCRIPT
    if os.getpgrp() == os.getpid():
        script += "; kill -9 0"
    try:
        child = fork()
    except OSError:
        child = -1
    if child == 0:
        try:
            for name in ("SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM"):
                signal.signal(getattr(signal, name), signal.SIG_IGN)
            os.dup2(fd, 0)
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, 1)
            os.dup2(null, 2)
            # Ahead of main()'s --close-fds and --chdir-fd= steps, so the anchor
            # closes what it inherited itself, *fd* and the null device's own
            # descriptor included.
            _close_inherited_fds()
            if fork() == 0:
                # The reader is a fixed ``sh`` script: a copy of this process
                # would carry the command's argv, which process sweeps match on.
                # An ignored signal stays ignored across the exec.
                os.execv("/bin/sh", ["sh", "-c", script])
        finally:
            os._exit(0)
    if child > 0:
        try:
            os.waitpid(child, 0)
        except OSError:
            pass
    try:
        os.close(fd)
    except OSError:
        pass


def _default_ignored_signals() -> list[int]:
    """Give the terminal session the default dispositions a login would.

    ``SIG_IGN`` survives ``exec`` where a handler does not, so every signal the
    gateway process inherited as ignored -- a launcher that backgrounds it from
    a script sets SIGINT and SIGQUIT to ignore, ``nohup`` sets SIGHUP, and this
    interpreter itself ignores SIGPIPE on startup -- would otherwise reach the
    shell as ignored. An interactive shell keeps a signal that was ignored on
    entry ignored in every command it runs, so the user would get a terminal
    where Ctrl+C never interrupts the foreground job and a closed terminal never
    hangs it up, with nothing in the shell's own state to say why. ``login``
    and ``sshd`` hand the shell defaults; so does this.

    Only dispositions that are ``SIG_IGN`` are touched: handlers reset on
    ``exec`` by themselves, and the two signals that cannot be changed are
    skipped by the ``OSError`` the kernel raises for them. Returns the signals
    it changed so a failed ``exec`` can put them back: the shim then reports
    through the stderr it was given, and must not die of a SIGPIPE it had been
    told to ignore while doing so.
    """
    import signal

    changed: list[int] = []
    for signum in signal.valid_signals():
        try:
            if signal.getsignal(signum) is signal.SIG_IGN:
                signal.signal(signum, signal.SIG_DFL)
                changed.append(signum)
        except (OSError, ValueError, RuntimeError):
            continue
    return changed


def _default_startup_ignores() -> list[int]:
    """Set SIGPIPE and SIGXFSZ to the default, as ``subprocess`` does in a child it starts.

    This interpreter ignored both at startup, and an ignore survives ``exec``. Read through
    ``_signal``, the builtin ``signal`` wraps: importing ``signal`` loads ``enum`` on every
    spawn. Returns the two for :func:`_reignore_signals`.
    """
    import _signal

    startup_ignores = [_signal.SIGPIPE, _signal.SIGXFSZ]
    for signum in startup_ignores:
        _signal.signal(signum, _signal.SIG_DFL)
    return startup_ignores


def _reignore_signals(signums: list[int]) -> None:
    """Undo a reset to the default dispositions on the path where ``exec`` did not happen."""
    import signal

    for signum in signums:
        try:
            signal.signal(signum, signal.SIG_IGN)
        except (OSError, ValueError, RuntimeError):
            continue


def _write_unsealed_marker(path: str) -> None:
    """Create the marker at *path*, never through a link nor truncating one; a failure is
    reported and the command still runs, as the gateway's own write does."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.close(os.open(path, flags, 0o600))
        except FileExistsError:
            pass
    except OSError as exc:
        sys.stderr.write(f"spawn shim: could not write {path!r}: {exc.strerror}\n")


def main(argv: list[str] | None = None) -> int:
    """Parse the shim's own options, then ``exec`` the command after ``--``.

    Returns an exit code only on a usage or exec failure; on success it does not
    return at all.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    spec = ""
    want_oom_bias = False
    nice_increment = 0
    chdir_fd: int | None = None
    ctty_fd: int | None = None
    anchor_fd: int | None = None
    start_fd: int | None = None
    want_setsid = False
    chdir_path: str | None = None
    want_close_fds = False
    unsealed_marker: str | None = None
    while args and args[0] != _ARGV_SEPARATOR:
        item = args.pop(0)
        if item.startswith(_RLIMIT_FLAG):
            spec = item[len(_RLIMIT_FLAG) :]
        elif item == _OOM_BIAS_FLAG:
            want_oom_bias = True
        elif item.startswith(_NICE_FLAG):
            raw_nice = item[len(_NICE_FLAG) :]
            try:
                nice_increment = int(raw_nice)
            except ValueError:
                nice_increment = -1
            if nice_increment < 0:
                # Fail closed like the other valued flags: a malformed value
                # means the caller and this shim disagree about the contract.
                sys.stderr.write(f"spawn shim: bad {_NICE_FLAG}{raw_nice!r}\n")
                return _EXEC_FAILED
        elif item == _SETSID_FLAG:
            want_setsid = True
        elif item == _CLOSE_FDS_FLAG:
            want_close_fds = True
        elif item.startswith(_CHDIR_FLAG):
            chdir_path = item[len(_CHDIR_FLAG) :]
        elif item.startswith(_UNSEALED_MARKER_FLAG) and len(item) > len(_UNSEALED_MARKER_FLAG):
            unsealed_marker = item[len(_UNSEALED_MARKER_FLAG) :]
        elif item.startswith(_CTTY_FD_FLAG):
            raw_fd = item[len(_CTTY_FD_FLAG) :]
            try:
                ctty_fd = int(raw_fd)
            except ValueError:
                ctty_fd = -1
            if ctty_fd < 0:
                # Fail closed, as for the other descriptor flag: exec'ing a shell
                # with no controlling terminal yields a terminal whose Ctrl+C is
                # silently dead, which is worse than not opening one.
                sys.stderr.write(f"spawn shim: bad {_CTTY_FD_FLAG}{raw_fd!r}\n")
                return _EXEC_FAILED
        elif item.startswith(_GROUP_ANCHOR_FD_FLAG):
            raw_fd = item[len(_GROUP_ANCHOR_FD_FLAG) :]
            try:
                anchor_fd = int(raw_fd)
            except ValueError:
                anchor_fd = -1
            if anchor_fd < 0:
                sys.stderr.write(f"spawn shim: bad {_GROUP_ANCHOR_FD_FLAG}{raw_fd!r}\n")
                return _EXEC_FAILED
        elif item.startswith(_START_FD_FLAG):
            raw_fd = item[len(_START_FD_FLAG) :]
            try:
                start_fd = int(raw_fd)
            except ValueError:
                start_fd = -1
            if start_fd < 0:
                sys.stderr.write(f"spawn shim: bad {_START_FD_FLAG}{raw_fd!r}\n")
                return _EXEC_FAILED
        elif item.startswith(_CHDIR_FD_FLAG):
            raw_fd = item[len(_CHDIR_FD_FLAG) :]
            try:
                chdir_fd = int(raw_fd)
            except ValueError:
                chdir_fd = -1
            if chdir_fd < 0:
                # Fail closed for the same reason an unknown option does: the
                # caller asked for one exact directory, and running in whatever
                # cwd was inherited would substitute a different one silently.
                sys.stderr.write(f"spawn shim: bad {_CHDIR_FD_FLAG}{raw_fd!r}\n")
                return _EXEC_FAILED
        else:
            # Fail closed. A stray token here means the caller and this shim
            # disagree about the argv contract, and guessing which side the
            # command starts on could exec the wrong thing.
            sys.stderr.write(f"spawn shim: unknown option {item!r}\n")
            return _EXEC_FAILED
    if not args:
        sys.stderr.write(f"spawn shim: missing {_ARGV_SEPARATOR!r} argv separator\n")
        return _EXEC_FAILED
    args.pop(0)  # the separator itself
    if not args:
        sys.stderr.write("spawn shim: no command to execute\n")
        return _EXEC_FAILED

    # Everything that allocates happens before the limits go on, so a tight
    # RLIMIT_AS cannot make the shim fail between setrlimit and execv. Encoding
    # argv here leaves execv with only its own C-level argument array to build.
    pairs = _parse_rlimits(spec)
    try:
        encoded = [os.fsencode(item) for item in args]
    except (UnicodeEncodeError, ValueError):
        sys.stderr.write("spawn shim: command argv is not encodable\n")
        return _EXEC_FAILED

    if start_fd is not None and not _wait_for_start(start_fd):
        return _EXEC_FAILED

    # The posix_spawn start's stand-ins for Popen's child-side setup, in Popen's
    # order: new session, then the working directory, then the descriptors.
    # Looked up like ``os.login_tty`` above: the shim only ever runs on POSIX.
    new_session = getattr(os, "setsid", None)
    if want_setsid and new_session is not None:
        try:
            new_session()
        except OSError:
            pass  # already a session leader: what was asked for already holds
    # After the session step, so the anchor joins the group this process leads.
    if anchor_fd is not None:
        _start_group_anchor(anchor_fd)
    if chdir_path is not None:
        try:
            os.chdir(chdir_path)
        except OSError as exc:
            # Fail closed: Popen's own cwd failure fails the spawn too.
            sys.stderr.write(f"spawn shim: cannot enter {chdir_path!r}: {exc.strerror}\n")
            return _EXEC_FAILED
    if want_close_fds:
        _close_inherited_fds()

    # Ahead of the limits, like every other allocating step: the failure path
    # here writes to stderr, and a tight RLIMIT_AS must not be what breaks it.
    if chdir_fd is not None and not _enter_bound_directory(chdir_fd):
        return _EXEC_FAILED
    if ctty_fd is not None and not _acquire_controlling_tty(ctty_fd):
        return _EXEC_FAILED

    if unsealed_marker is not None:
        _write_unsealed_marker(unsealed_marker)
    _apply_rlimits(pairs)
    if want_oom_bias:
        _bias_oom_score()
    if nice_increment:
        _lower_cpu_priority(nice_increment)
    # execv, not execve: the environment this process was given IS the
    # environment the caller built for the command, and passing it through
    # untouched avoids rebuilding the whole mapping under the new limits.
    # No PATH search -- the caller resolves argv[0] in the parent, so a target
    # that was already missing at resolve time failed the spawn there.
    # The retry rides out the CLI self-update rename window, which the
    # runtime spawn path owns. A terminal (--ctty-fd) command that is already
    # missing must fail fast instead of stalling the shell for the budget.
    attempts = 1 if ctty_fd is not None else _EXECV_RETRY_ATTEMPTS
    # A terminal session starts from default signal dispositions, as it would
    # from login; any other command gets back the two this interpreter ignored.
    # Done last, so the shim's own failure reports above still run under the
    # dispositions it was given, and undone if exec does not happen.
    reset_signals = (
        _default_ignored_signals() if ctty_fd is not None else _default_startup_ignores()
    )
    try:
        for attempt in range(attempts):
            try:
                os.execv(encoded[0], encoded)
            except OSError as exc:
                if exc.errno in _EXECV_RETRYABLE_ERRNOS and attempt < attempts - 1:
                    time.sleep(_EXECV_RETRY_DELAY_S)
                    continue
                _reignore_signals(reset_signals)
                sys.stderr.write(f"spawn shim: cannot execute {args[0]!r}: {exc.strerror}\n")
                return _EXEC_FAILED
            return _EXEC_FAILED  # pragma: no cover - execv does not return on success
    finally:
        _reignore_signals(reset_signals)
    return _EXEC_FAILED  # pragma: no cover - the loop returns on every attempt


if __name__ == "__main__":  # pragma: no cover - exercised as a spawned process
    sys.exit(main())
