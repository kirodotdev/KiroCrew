"""Keep a POSIX setup subprocess group anchored until all descendants exit.

Also applies the caller's resource limits. This runs AFTER ``exec``, in a
single-threaded process, which is the whole point: applying them via
``preexec_fn`` instead forced CPython to ``fork()`` the multi-GB, ~118-thread
gateway and run Python in the child before ``exec``. Locks other threads held at
fork time are unreleasable there, so the child deadlocked in a futex, never
exec'd, and never exited -- while pinning every fd it inherited (see the
gateway.lock reclaim fix). Limits set here are inherited by the exec'd child and
all of its descendants, so coverage is unchanged.
"""

from __future__ import annotations

import ctypes
import os
import select
import signal
import stat
import sys
import time
from pathlib import Path

try:
    import resource as _resource
except ImportError:  # pragma: no cover - Windows has no POSIX rlimits
    _resource = None  # type: ignore[assignment]

_POLL_SECONDS = 0.05
_RLIMIT_FLAG = "--rlimits="
_REAP_SURVIVORS_FLAG = "--reap-survivors"
_REAP_GRACE_SECONDS = 1.0
#: ``--control-fd=<n>``: the read end of a pipe whose write end only the owner holds.
#: The read end turning readable (the owner closed its end, or exited) ends the group.
_CONTROL_FD_FLAG = "--control-fd="
#: ``--stop-grace=<seconds>``: how long members get between SIGTERM and SIGKILL when
#: the group is ended, at most :data:`_MAX_STOP_GRACE_SECONDS`.
_STOP_GRACE_FLAG = "--stop-grace="
_MAX_STOP_GRACE_SECONDS = 30.0
#: ``--exec-path=<absolute path>``: the program to exec, so the command keeps its own
#: ``argv[0]`` (a bare name, say) while no ``PATH`` lookup decides what runs. That
#: ``argv[0]`` may then be any name, one starting with ``--`` included, so the options
#: must end with :data:`_END_OF_OPTIONS`, and the name must not be empty.
_EXEC_PATH_FLAG = "--exec-path="
#: ``--``: the end of the options; every argument after it is the command's own.
_END_OF_OPTIONS = "--"
#: ``--parent-death-signal``: the command gets SIGKILL when this supervisor dies (Linux).
#: The command alone, not what it started, and only while its credentials stay as they
#: were: the kernel drops the tie when they change, as when it execs a set-user-ID,
#: set-group-ID or file-capability program.
_PARENT_DEATH_FLAG = "--parent-death-signal"
#: ``prctl(2)`` option, the same number on every Linux architecture.
_PR_SET_PDEATHSIG = 1


def _apply_rlimits(spec: str) -> None:
    """Apply ``RLIMIT_NAME:value`` pairs from *spec* to this process.

    Mirrors ``kiro_crew.security.apply_resource_limits``'s clamp rules -- take
    the min of the request and the inherited hard limit, set soft AND hard so the
    child cannot raise its own ceiling back up, and skip anything the kernel or
    platform rejects rather than failing the spawn. Duplicated rather than
    imported on purpose: this file is executed as an immutable ``python -I -S -c``
    source string, so it must stay stdlib-only.

    The ``resource`` import is guarded because this module is also imported
    directly by the test suite, including on Windows, where the supervisor itself
    is never spawned.
    """
    if _resource is None:
        return
    res = _resource
    for item in spec.split(","):
        name, _, raw = item.partition(":")
        try:
            res_id = getattr(res, name)
            requested = int(raw)
        except (AttributeError, ValueError):
            continue
        try:
            _soft, hard = res.getrlimit(res_id)
            if hard != res.RLIM_INFINITY:
                requested = min(requested, hard)
            res.setrlimit(res_id, (requested, requested))
        except (ValueError, OSError):
            continue


def _bias_oom_score() -> None:
    """Bias the OOM killer toward this process tree (inherited by descendants).

    Mirrors ``kiro_crew.security._bias_child_oom_score``: a memory-ballooning
    tool subprocess should be killed before the cgroup ceiling takes out the
    whole agent scope. Linux-only, unprivileged, best-effort.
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


def _proc_stat_group_member(raw: bytes, pgid: int) -> bool:
    """Return whether one raw Linux stat record is a live member of *pgid*.

    BYTES, never decoded: the command name is whatever bytes the process gave
    itself, and a text read raises ``UnicodeDecodeError`` on a name that is not
    UTF-8 (a multibyte name cut at the kernel's 15 bytes is enough). Its own
    copy of ``platform_compat.read_proc_stat``'s parse, because this file runs
    as ``python -I -S -c`` and must stay stdlib-only. A record with no ``)`` is not
    in kernel form and is no member.
    """

    _comm, rparen, after = raw.rpartition(b")")
    if not rparen:
        return False
    fields = after.split()
    # After the command name: state, ppid, pgrp. Zombies can remain visible
    # indefinitely under a PID 1 that does not reap promptly, but they cannot
    # retain pipes or execute work and therefore must not hold this supervisor.
    return len(fields) >= 3 and fields[0] != b"Z" and fields[2].isdigit() and int(fields[2]) == pgid


def _parse_ps_group_members(output: str, pgid: int, ps_pid: int) -> set[int]:
    """Parse ``ps pid,pgid,state`` output, excluding zombies and ps itself."""

    members: set[int] = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        try:
            pid = int(fields[0])
            candidate_pgid = int(fields[1])
        except ValueError:
            continue
        if candidate_pgid == pgid and pid != ps_pid and not fields[2].startswith("Z"):
            members.add(pid)
    return members


def _linux_group_members(pgid: int) -> set[int]:
    members: set[int] = set()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "stat").read_bytes()
        except OSError:
            continue
        if _proc_stat_group_member(raw, pgid):
            members.add(int(entry.name))
    return members


def _ps_group_members(pgid: int) -> set[int]:
    read_fd, write_fd = os.pipe()
    ps_pid = os.fork()
    if ps_pid == 0:
        try:
            os.close(read_fd)
            os.dup2(write_fd, 1)
            os.close(write_fd)
            os.execv("/bin/ps", ["ps", "-axo", "pid=,pgid=,state="])
        except OSError:
            os._exit(127)
    os.close(write_fd)
    chunks: list[bytes] = []
    try:
        while True:
            chunk = os.read(read_fd, 64 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(read_fd)
        os.waitpid(ps_pid, 0)
    return _parse_ps_group_members(
        b"".join(chunks).decode("utf-8", "replace"),
        pgid,
        ps_pid,
    )


def _group_members(pgid: int) -> set[int]:
    if sys.platform.startswith("linux") and Path("/proc").is_dir():
        return _linux_group_members(pgid)
    return _ps_group_members(pgid)


# pidfd_open(2) and pidfd_send_signal(2) each have one syscall number that is
# the same on every Linux architecture (they postdate the per-arch tables).
# Used through ctypes when the interpreter was built without the ``os`` /
# ``signal`` wrappers: the python-build-standalone CPython 3.12 that uv and mise
# install has neither, and it is what runs Kiro Crew on the host that hit this.
_SYS_PIDFD_SEND_SIGNAL = 424
_SYS_PIDFD_OPEN = 434
_libc: object = None


def _libc_handle() -> object:
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
    return _libc


def _checked(result: int) -> int:
    if result < 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    return int(result)


def _syscall(number: int, *args: object) -> int:
    return _checked(_libc_handle().syscall(number, *args))  # type: ignore[attr-defined]


def _pidfd_open(pid: int) -> int:
    opener = getattr(os, "pidfd_open", None)
    if opener is not None:
        return int(opener(pid))
    return _syscall(_SYS_PIDFD_OPEN, pid, 0)


def _pidfd_send_signal(fd: int, sig: int) -> None:
    sender = getattr(signal, "pidfd_send_signal", None)
    if sender is not None:
        sender(fd, sig)
        return
    _syscall(_SYS_PIDFD_SEND_SIGNAL, fd, sig, None, 0)


#: The link text of the initial PID namespace, whose inode number every kernel fixes.
_INITIAL_PID_NAMESPACE = "pid:[4026531836]"


def _proc_numbers_own_namespace() -> bool:
    """Whether ``/proc`` and this process's own syscalls give a pid the same meaning.

    False on Linux when ``/proc`` belongs to another PID namespace: a pid, parent or
    group read there then says nothing about the process a syscall reaches under that
    number, even where one process happens to have the same number in both. ``NSpid:``
    lists this process's number in each namespace from ``/proc``'s down to its own, so
    one entry means they are the same one. A kernel before 4.1 has no ``NSpid:``; there
    this process must be in the initial namespace, which has no ancestor, or in that of
    ``/proc``'s own pid 1. Linux 3.8 added the ``ns/pid`` and ``ns/mnt`` links together,
    so ``ns/mnt`` alone means a kernel built without PID namespaces, and neither link
    means an older kernel that cannot tell. A host with no Linux ``/proc`` has no such split.
    """
    if not sys.platform.startswith("linux"):
        return True
    try:
        status = Path("/proc/self/status").read_bytes()
    except OSError:
        return False
    for line in status.splitlines():
        if line.startswith(b"NSpid:"):
            return len(line.split()) == 2
    if not os.path.lexists("/proc/self/ns/pid"):
        return os.path.lexists("/proc/self/ns/mnt")
    try:
        own = os.readlink("/proc/self/ns/pid")
        return own == _INITIAL_PID_NAMESPACE or own == os.readlink("/proc/1/ns/pid")
    except OSError:
        return False


def can_reap() -> bool:
    """Whether a group member can be pinned before it is signalled (Linux pidfd)."""
    if not sys.platform.startswith("linux") or not Path("/proc").is_dir():
        return False
    try:
        os.close(_pidfd_open(os.getpid()))
    except (OSError, AttributeError):
        return False
    return True


def _die_with_parent(parent: int) -> None:
    """In the forked command, before it execs: SIGKILL once *parent* is gone.

    The kernel sends it when the THREAD that forked this process exits, and the
    supervisor is single-threaded, so that is the supervisor itself. A supervisor that
    died before the ``prctl`` took effect has already handed this process to another
    parent, and that death sends no signal, so a parent other than *parent* raises.
    """
    try:
        prctl = _libc_handle().prctl  # type: ignore[attr-defined]
    except AttributeError as exc:
        raise OSError("the C library has no prctl") from exc
    unused = ctypes.c_ulong(0)
    _checked(prctl(_PR_SET_PDEATHSIG, ctypes.c_ulong(int(signal.SIGKILL)), unused, unused, unused))
    if os.getppid() != parent:
        raise OSError(f"the supervisor {parent} ended before the command was tied to it")


def _signal_member(pid: int, pgid: int, sig: int) -> bool:
    """Signal *pid* only if it is provably still a member of *pgid*.

    A bare ``os.kill`` after listing the group could reach a stranger: the
    listed member may exit and its pid be reissued before the signal lands. So
    the process is pinned with a pidfd first, and membership is re-read AFTER
    the pin. If the pinned process is still alive, that re-read describes it; if
    it has exited, the pidfd signal fails with ESRCH and reaches nobody. Joining
    this group is impossible from outside this session, so a member read back
    here is always this command's own descendant.
    """
    try:
        fd = _pidfd_open(pid)
    except OSError:
        return False
    try:
        try:
            raw = Path(f"/proc/{pid}/stat").read_bytes()
        except OSError:
            return False
        if not _proc_stat_group_member(raw, pgid) or not _proc_numbers_own_namespace():
            return False
        try:
            _pidfd_send_signal(fd, sig)
        except OSError:
            return False
        return True
    finally:
        os.close(fd)


def _signal_members(pgid: int, own_pid: int, sig: int) -> set[int]:
    """Send *sig* to every live member of *pgid* except this process.

    Per member rather than ``killpg``: this leader ignores SIGTERM but not
    SIGKILL, and it has to outlive the members to keep the group id anchored.
    Returns the members that were found.
    """
    members = _group_members(pgid) - {own_pid}
    for pid in members:
        _signal_member(pid, pgid, sig)
    return members


def _terminate_survivors(pgid: int, own_pid: int, grace: float = _REAP_GRACE_SECONDS) -> None:
    """End the descendants a finished command left in this group.

    Seen in the wild: a kiro-cli launcher wrapper starts a credential helper
    (about 140 threads) for each call and does not stop it when the call
    returns. Reparented to a subreaper rather than pid 1, the helper never
    notices it is orphaned, so every call left one running until the agent's
    cgroup ran out of pids. SIGTERM first, SIGKILL after *grace* seconds.
    """
    try:
        if not _signal_members(pgid, own_pid, signal.SIGTERM):
            return
    except OSError:
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        try:
            if not (_group_members(pgid) - {own_pid}):
                return
        except OSError:
            pass
        time.sleep(_POLL_SECONDS)
    _kill_stragglers(pgid, own_pid)


def _kill_stragglers(pgid: int, own_pid: int) -> None:
    """A pinned SIGKILL of every member still in the group.

    The last step of :func:`_terminate_survivors`. A member can fork between a sweep's
    listing and its signal (from a SIGTERM handler, say), so once the owner has let go
    of a control pipe the supervisor repeats this on every poll until the group is
    empty, rather than waiting on a member nothing will signal.
    """
    try:
        _signal_members(pgid, own_pid, signal.SIGKILL)
    except OSError:
        pass


def _control_released(control_fd: int) -> bool:
    """Whether the owner let go of the control pipe, waiting at most one poll interval.

    ``poll`` rather than ``select``, which cannot watch a descriptor numbered 1024 or
    more. The read end turns readable at end of file, when the owner closed its end or
    exited, and a channel poll cannot watch is read as the owner gone.
    """
    try:
        watcher = select.poll()
        watcher.register(control_fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        return bool(watcher.poll(int(_POLL_SECONDS * 1000)))
    except (OSError, ValueError):
        return True


def _wait_under_control(
    child_pid: int, pgid: int, own_pid: int, control_fd: int, grace: float
) -> tuple[int, bool]:
    """Wait for the command; end the whole group once the owner lets go of it.

    The owner holds the only write end of *control_fd*. It closes that end to stop
    the command, and the kernel closes it when the owner exits for any reason, a
    SIGKILL included. Either way the group is ended the way survivors are
    (:func:`_terminate_survivors`: SIGTERM, *grace*, SIGKILL, each member pinned by a
    pidfd before it is signalled). The owner itself signals nothing. Returns the
    command's wait status and whether the owner had let go; :func:`main` keeps
    watching the pipe while anything the command left is still in the group.
    """
    released = False
    while True:
        pid, status = os.waitpid(child_pid, os.WNOHANG)
        if pid == child_pid:
            return status, released
        if released:
            _kill_stragglers(pgid, own_pid)
            time.sleep(_POLL_SECONDS)
        elif _control_released(control_fd):
            released = True
            _terminate_survivors(pgid, own_pid, grace)


def _parse_control_fd(raw: str) -> int:
    """The inherited read end the owner named, refused unless it is an open pipe."""
    if not raw.isdigit() or int(raw) <= 2:
        raise SystemExit(127)
    try:
        if not stat.S_ISFIFO(os.fstat(int(raw)).st_mode):
            raise SystemExit(127)
    except OSError:
        raise SystemExit(127) from None
    return int(raw)


def _parse_stop_grace(raw: str) -> float:
    try:
        grace = float(raw)
    except ValueError:
        raise SystemExit(127) from None
    if not 0.0 <= grace <= _MAX_STOP_GRACE_SECONDS:
        raise SystemExit(127)
    return grace


def _parse_exec_path(raw: str) -> str:
    """The program the owner named, refused unless it is an absolute path."""
    if not Path(raw).is_absolute():
        raise SystemExit(127)
    return raw


def _exit_code(status: int) -> int:
    if os.WIFEXITED(status):
        return os.WEXITSTATUS(status)
    if os.WIFSIGNALED(status):
        return 128 + os.WTERMSIG(status)
    return 1


def main() -> None:
    argv = sys.argv[1:]
    # Bias the OOM killer FIRST and unconditionally. It is an independent control
    # from the rlimits, so gating it on the presence of ``--rlimits=`` would
    # silently drop it for an operator who disables every limit. Inherited by the
    # exec'd child and its descendants.
    _bias_oom_score()
    # Optional leading --rlimits=NAME:value,... from the spawning gateway. Applied
    # before the fork below so the exec'd child and every descendant inherit the
    # ceiling.
    #
    # Optional leading --reap-survivors: once the command exits, end whatever it
    # left running in this group instead of waiting for it. Without it the wait
    # below lasts as long as the longest-lived descendant, which is what a caller
    # that owns the whole tree's lifetime (``_run_process``) wants.
    #
    # Optional leading --control-fd=<n> (with --stop-grace=<seconds>): the owner's
    # stop channel, see :func:`_wait_under_control`. It runs only where this process
    # leads its own group and can pin a member before signalling it, under this PID
    # namespace's own /proc, so a refused host exits 127 before the command is started.
    #
    # Optional leading --exec-path=<absolute path>: exec that program while the
    # command keeps its own argv[0], which may then be a bare name. That name can be
    # anything, one starting with "--" included, so the options must then end with
    # "--", and an empty name (execve refuses one) exits 127 before the fork.
    #
    # Optional "--": the end of the options; every argument after it is the command.
    #
    # Optional leading --parent-death-signal: the command is tied to this process with
    # PR_SET_PDEATHSIG before it execs, so it gets SIGKILL when this supervisor dies,
    # SIGKILL included. The tie holds the command alone, not what it starts, and the
    # kernel drops it when the command's credentials change, as on an exec of a
    # set-user-ID, set-group-ID or file-capability program. Linux only; elsewhere it
    # exits 127 before the command starts.
    reap_survivors = False
    control_fd: int | None = None
    grace = _REAP_GRACE_SECONDS
    exec_path: str | None = None
    parent_death = False
    options_ended = False
    while argv and argv[0].startswith("--"):
        if argv[0].startswith(_RLIMIT_FLAG):
            _apply_rlimits(argv[0][len(_RLIMIT_FLAG) :])
        elif argv[0] == _REAP_SURVIVORS_FLAG:
            reap_survivors = True
        elif argv[0].startswith(_CONTROL_FD_FLAG):
            control_fd = _parse_control_fd(argv[0][len(_CONTROL_FD_FLAG) :])
        elif argv[0].startswith(_STOP_GRACE_FLAG):
            grace = _parse_stop_grace(argv[0][len(_STOP_GRACE_FLAG) :])
        elif argv[0].startswith(_EXEC_PATH_FLAG):
            exec_path = _parse_exec_path(argv[0][len(_EXEC_PATH_FLAG) :])
        elif argv[0] == _PARENT_DEATH_FLAG:
            parent_death = True
        elif argv[0] == _END_OF_OPTIONS:
            options_ended = True
            argv = argv[1:]
            break
        else:
            raise SystemExit(127)
        argv = argv[1:]
    if not argv or (exec_path is None and not Path(argv[0]).is_absolute()):
        raise SystemExit(127)
    if exec_path is not None and not (options_ended and argv[0]):
        raise SystemExit(127)
    if control_fd is not None and not (
        os.getpgrp() == os.getpid() and can_reap() and _proc_numbers_own_namespace()
    ):
        raise SystemExit(127)
    if parent_death and not sys.platform.startswith("linux"):
        raise SystemExit(127)

    # The gateway sends TERM to the whole session, then escalates to KILL.
    # Keeping this leader alive through TERM prevents a numeric PGID-reuse race
    # while a pipe-holding descendant is still running.
    signal.signal(signal.SIGTERM, lambda _signum, _frame: None)

    supervisor_pid = os.getpid() if parent_death else 0
    child_pid = os.fork()
    if child_pid == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            for sig in (signal.SIGPIPE, signal.SIGXFSZ):
                signal.signal(sig, signal.SIG_DFL)
            if control_fd is not None:
                # The stop channel is this supervisor's alone: a command holding the
                # read end could keep the owner's end of file from ever arriving here.
                os.close(control_fd)
            if parent_death:
                _die_with_parent(supervisor_pid)
            # The program is an absolute path (argv[0], or --exec-path), refused
            # above otherwise, so no PATH lookup picks what runs. The arguments are
            # the owner's command as the owner built it, and need not be fixed: an
            # App Kit child's are the app's own. Keep the environment the owner
            # handed over, scrubbed or named in full.
            os.execve(  # nosemgrep: python.lang.security.audit.dangerous-os-exec-tainted-env-args.dangerous-os-exec-tainted-env-args
                argv[0] if exec_path is None else exec_path,
                argv,
                os.environ,
            )
        except OSError:
            os._exit(127)

    own_pid = os.getpid()
    pgid = os.getpgrp()
    released = False
    if control_fd is not None:
        status, released = _wait_under_control(child_pid, pgid, own_pid, control_fd, grace)
    else:
        _, status = os.waitpid(child_pid, 0)
    ending = released
    if reap_survivors and pgid == own_pid and can_reap():
        # Only while this process LEADS its own group: the caller spawned it with
        # start_new_session=True, so every member is something this command
        # started. Without that guarantee the group could be the caller's own,
        # and signalling it would take the caller down with it. Where a member
        # cannot be pinned (no pidfd), nothing is signalled and the wait below
        # behaves as it does without the flag.
        _terminate_survivors(pgid, own_pid, grace)
        # Under a control pipe the sweep repeats until the group is empty; the plain
        # --reap-survivors wait is unchanged.
        ending = ending or control_fd is not None
    while True:
        try:
            if not (_group_members(pgid) - {own_pid}):
                break
        except OSError:
            # Unknown membership must not release the identity anchor.
            pass
        if ending:
            _kill_stragglers(pgid, own_pid)
            time.sleep(_POLL_SECONDS)
        elif control_fd is not None:
            if _control_released(control_fd):
                # The owner let go while the command's leftovers are still in the
                # group, which never outlives it either.
                ending = True
                _terminate_survivors(pgid, own_pid, grace)
        else:
            time.sleep(_POLL_SECONDS)
    raise SystemExit(_exit_code(status))


if __name__ == "__main__":
    main()
