"""Start a prepared sandboxed child under a resource ceiling, and stop its tree (level 75).

:func:`spawn_limited` starts the plan :func:`~kiro_crew.apps.backend_sdk.spawn.\
sandboxed_argv_async` returned, through ``kiro_crew.sandbox.create_subprocess_limited``,
so the child runs in the plan's sandbox with one of the gateway's own resource-limit
profiles applied after ``exec``, and hands back the ``asyncio.subprocess.Process`` for
an app that streams the child's output itself. It is the limited form of running the
plan with a plain ``asyncio.create_subprocess_exec``, which drops every ceiling.

**Only a plan the chokepoint issued.** ``sandboxed_argv_async`` wraps the chokepoint's
``(argv, env, cleanup)`` in a :class:`SandboxedPlan` and records it in this module's
private registry, keyed by a private token the plan carries. The plan is accepted by
the identity of that token and of the plan itself, never by its value, and the child
is started from the registry's own copy of what the chokepoint returned, never from the
plan's fields. So a value an app builds cannot pass: a list, a plain tuple, the sync
``sandboxed_argv`` result or a plan constructed by hand carries no registered token; a
subclass is refused by its type; ``copy.copy`` keeps the token but is not the plan the
token names; ``copy.deepcopy`` and a pickle round trip carry a new, unregistered token.
A plan whose list or dict was changed since it was issued is refused, and so is a plan
already started once: a plan is one point-in-time preparation (on Linux its cleanup path
may hold the governance ceilings as they were when it was prepared), so a second child
prepares again.

**Stopping the tree.** ``kill_and_reap(proc, tree=True)`` accepts only a ``Process``
:func:`spawn_limited` or :func:`~kiro_crew.apps.backend_sdk.python_spawn.spawn_python`
(level 87) returned, never a pid or another handle. Each start reads the child's start id
as soon as the child starts (:func:`_record_spawned`), and the tree is read only from
that process. On POSIX, while the child is still unreaped, it reads the child's
descendants first, before any signal reparents one, each as a ``(pid, start id)`` pair
bound to the parent it was listed under (``platform_compat.pinned_descendants``). The
walk counts only when the child's pid still carries that start id after it, so a root
pid handed to another process before or during the walk signals nothing of that
process's tree. Then it kills each descendant, leaves first, only while its pid still
names that process: through a held pidfd on Linux, by a fresh
start-id read just before the signal on macOS. No group is signalled by a descendant's
number. Last, ``platform_compat.kill_and_reap`` kills the child and its group and reaps
it. A POSIX child already reaped is only reaped again, since its pid may name another
process by now. On Windows the tree is drained through exact process handles
(``platform_compat.terminate_windows_asyncio_tree``), which pin the child and each member
it reaches, so no pid there can have been reused either, and the child is then reaped.
Nothing here probes a pid with a signal.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import weakref
from typing import NamedTuple

from kiro_crew import platform_compat, sandbox

#: The resource-limit profiles a plan may run under: ``tool``, the ceiling of every
#: agent-influenced spawn, and ``build``, the same with the open-file ceiling a build
#: needs. Every other profile is the gateway's own (a session host, the document
#: extractor) or lifts the limits (``none``), so it is refused.
SPAWN_PROFILES = (sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD)

_PIPE = asyncio.subprocess.PIPE
_DEVNULL = asyncio.subprocess.DEVNULL
_STDOUT = asyncio.subprocess.STDOUT


class SandboxedPlan(tuple[list[str], dict[str, str], str | None]):
    """``(wrapped argv, scrubbed environment, cleanup path)`` as the chokepoint issued it.

    A tuple, so unpacking and comparing it work as before. Only
    :func:`issue_sandboxed_plan` makes one :func:`spawn_limited` accepts.
    """


class _Token:
    """The private proof that one :class:`SandboxedPlan` was issued.

    It names its plan, so a token moved onto another plan does not vouch for it.
    """

    __slots__ = ("plan", "__weakref__")

    def __init__(self, plan: SandboxedPlan) -> None:
        self.plan = plan


class _Issued(NamedTuple):
    """The registry's own copy of what the chokepoint returned for one plan."""

    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    cleanup: str | None


#: Marks a plan a child was already started from.
_SPENT = object()

_LOCK = threading.Lock()
#: Token -> what its plan may start, or :data:`_SPENT`. Weak, so a dropped plan
#: takes its entry with it.
_ISSUED: weakref.WeakKeyDictionary[_Token, _Issued | object] = weakref.WeakKeyDictionary()
#: Every ``Process`` :func:`spawn_limited` or ``spawn_python`` returned, for
#: ``kill_and_reap(tree=True)``, with the start id its pid carried as it started (``None``
#: when it could not be read). :func:`_record_spawned` is its one writer.
_SPAWNED: weakref.WeakKeyDictionary[asyncio.subprocess.Process, str | None] = (
    weakref.WeakKeyDictionary()
)


def issue_sandboxed_plan(
    argv: list[str], env: dict[str, str], cleanup: str | None
) -> SandboxedPlan:
    """Wrap what ``sandbox.sandboxed_spawn_argv_async`` returned as a plan.

    Called only by ``sandboxed_argv_async``, with the chokepoint's own result.
    """
    issued = _Issued(tuple(argv), tuple(env.items()), cleanup)
    plan = SandboxedPlan((argv, env, cleanup))
    token = _Token(plan)
    plan.__dict__["_token"] = token
    with _LOCK:
        _ISSUED[token] = issued
    return plan


def _unchanged(plan: SandboxedPlan, issued: _Issued) -> bool:
    """Whether the plan's list and dict still hold exactly what was issued."""
    argv, env, _cleanup = plan
    if type(argv) is not list or type(env) is not dict or len(argv) != len(issued.argv):
        return False
    if not all(type(arg) is str and str.__eq__(arg, want) for arg, want in zip(argv, issued.argv)):
        return False
    items = list(env.items())
    if len(items) != len(issued.env):
        return False
    if not all(type(key) is str and type(value) is str for key, value in items):
        return False
    return dict(items) == dict(issued.env)


def redeem_sandboxed_plan(plan: object) -> _Issued:
    """What *plan* may start, once: ``TypeError`` for a plan that was not issued.

    ``ValueError`` for an issued plan changed since, or one already started.
    """
    if type(plan) is not SandboxedPlan:
        raise TypeError(
            "spawn_limited takes only the plan sandboxed_argv_async returned, "
            f"not {type(plan).__name__}"
        )
    token = plan.__dict__.get("_token")
    if type(token) is not _Token or token.plan is not plan:
        raise TypeError("spawn_limited takes only the plan sandboxed_argv_async returned")
    with _LOCK:
        issued = _ISSUED.get(token)
        if issued is None:
            raise TypeError("spawn_limited takes only the plan sandboxed_argv_async returned")
        if not isinstance(issued, _Issued):
            raise ValueError("this plan already started a child; prepare another")
        if not _unchanged(plan, issued):
            raise ValueError("this plan was changed after sandboxed_argv_async returned it")
        _ISSUED[token] = _SPENT
    return issued


def _checked_profile(profile: object) -> str:
    """The accepted literal *profile* name, compared by ``str.__eq__``."""
    if not isinstance(profile, str):
        raise TypeError(f"profile must be a str, not {type(profile).__name__}")
    for accepted in SPAWN_PROFILES:
        if str.__eq__(profile, accepted):
            return str(accepted)
    raise ValueError(f"profile must be one of {SPAWN_PROFILES}, not {profile!r}")


def _checked_stdio(name: str, value: object, accepted: tuple[int | None, ...]) -> int | None:
    """*value* when it is one of the *accepted* stdio constants, or ``TypeError``.

    A descriptor or a file is refused: the child would reach whatever it names past
    the plan's sandbox.
    """
    if value is None and None in accepted:
        return None
    if type(value) is int and value in accepted:
        return value
    raise TypeError(f"{name} must be one of {_stdio_names(accepted)}, not {value!r}")


def _stdio_names(accepted: tuple[int | None, ...]) -> str:
    names = {None: "None", _PIPE: "PIPE", _DEVNULL: "DEVNULL", _STDOUT: "STDOUT"}
    return ", ".join(names[value] for value in accepted)


def _checked_cwd(cwd: object) -> str | None:
    if cwd is None:
        return None
    if isinstance(cwd, (str, os.PathLike)):
        path = os.fspath(cwd)
        if isinstance(path, str):
            return path
    raise TypeError(f"cwd must be None, a str or a path, not {type(cwd).__name__}")


async def spawn_limited(
    plan: SandboxedPlan,
    *,
    profile: str = sandbox.RLIMIT_PROFILE_TOOL,
    stdin: int | None = _DEVNULL,
    stdout: int | None = None,
    stderr: int | None = None,
    cwd: str | os.PathLike[str] | None = None,
    start_new_session: bool = True,
) -> asyncio.subprocess.Process:
    """Start the child *plan* prepared, under the resource-limit *profile*.

    *plan* is what ``sandboxed_argv_async`` returned, unchanged and not started before;
    anything else raises ``TypeError`` (a value that is not that plan) or ``ValueError``
    (that plan changed, or already used), and nothing starts. *profile* is ``"tool"``
    or ``"build"``; the shim never raises a limit above the one this process holds.
    *stdin* is ``DEVNULL`` (the default), ``PIPE`` or ``None`` (this process's own);
    *stdout* and *stderr* are ``None``, ``PIPE`` or ``DEVNULL``, and *stderr* may be
    ``STDOUT``. *start_new_session* starts the child in a process group of its own
    (a new session on POSIX, a new process group on Windows), which
    ``kill_and_reap(proc, tree=True)`` needs. Every argument is checked before the
    plan is used, so a refused call leaves it usable. The caller removes the plan's
    cleanup path, when it is not ``None``, once the child has exited.
    """
    checked_profile = _checked_profile(profile)
    checked_stdin = _checked_stdio("stdin", stdin, (_DEVNULL, _PIPE, None))
    checked_stdout = _checked_stdio("stdout", stdout, (None, _PIPE, _DEVNULL))
    checked_stderr = _checked_stdio("stderr", stderr, (None, _PIPE, _DEVNULL, _STDOUT))
    checked_cwd = _checked_cwd(cwd)
    if type(start_new_session) is not bool:
        raise TypeError("start_new_session must be a bool")
    issued = redeem_sandboxed_plan(plan)
    proc = await sandbox.create_subprocess_limited(
        *issued.argv,
        profile=checked_profile,
        env=dict(issued.env),
        stdin=checked_stdin,
        stdout=checked_stdout,
        stderr=checked_stderr,
        cwd=checked_cwd,
        start_new_session=start_new_session and platform_compat.IS_POSIX,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP if start_new_session else 0,
    )
    _record_spawned(proc)
    return proc


def _record_spawned(proc: asyncio.subprocess.Process) -> None:
    """Record *proc*, just started here, with its start id, for ``kill_and_reap(tree=True)``.

    Called by each start right after its spawn returns, before the start yields again,
    so the pid is still the child just started. The read is in-process and does not
    block.
    """
    start_id = platform_compat.get_process_start_id(proc.pid)
    with _LOCK:
        _SPAWNED[proc] = start_id


def _spawned_here(proc: object) -> bool:
    if type(proc) is not asyncio.subprocess.Process:
        return False
    with _LOCK:
        return proc in _SPAWNED


def _descendants_of(pid: int, start_id: str | None) -> list[tuple[int, str]] | None:
    """The tree under the child a start of this module's map recorded as *pid*, or ``None``.

    The walk counts only when *pid* still carries *start_id* after it. A pid is not
    handed on while its process is unreaped, and a start id never recurs, so the root
    the walk read was that child and every descendant it found is bound to it.
    Otherwise the child is gone and its pid may name another process, whose tree is
    never signalled. A start id that could not be read when the child started walks
    nothing.
    """
    if start_id is None:
        return None
    descendants = platform_compat.pinned_descendants(pid)
    if platform_compat.get_process_start_id(pid) != start_id:
        return None
    return descendants


def _kill_pinned(descendants: list[tuple[int, str]]) -> None:
    """SIGKILL each ``(pid, start id)`` only while that pid is still the process it names.

    Leaf first. On Linux each signal goes through a pidfd held across the identity
    check (``platform_compat.terminate_pids_pinned``), so a pid freed and handed to
    another process since the read is never hit; one that route could not pin, and
    every one on macOS, is signalled right after its start id is read again, the
    same route ``platform_compat.terminate_popen_tree_pinned`` takes. No group is
    signalled by a descendant's number.
    """
    leaf_first = list(reversed(descendants))
    if platform_compat.IS_LINUX:
        platform_compat.terminate_pids_pinned(leaf_first, grace_secs=0)
        leaf_first = [
            (pid, start_id)
            for pid, start_id in leaf_first
            if platform_compat.get_process_start_id(pid) == start_id
        ]
    for pid, start_id in leaf_first:
        platform_compat._signal_pinned_pid(pid, start_id, platform_compat.SIGKILL)


async def kill_tree_and_reap(
    proc: asyncio.subprocess.Process, *, timeout: float | None, grace: float | None = None
) -> None:
    """``kill_and_reap(proc, tree=True)``: refuse a handle no start of this module recorded.

    Only a ``Process`` :func:`spawn_limited` or ``spawn_python`` returned is taken. The
    refusal comes before anything is signalled. The kills and the reap run shielded, so
    a cancelled caller still leaves no child behind.

    With *grace* (seconds), on POSIX, for a child that leads its own group: the group is
    read before the descendants, while the child is unreaped, and
    ``platform_compat.terminate_and_reap`` stops the group and the descendants with
    SIGTERM, waits up to *grace* for all of them, then sends SIGKILL to what is left.
    Otherwise *grace* changes nothing.
    """
    if not _spawned_here(proc):
        raise TypeError(
            "kill_and_reap(tree=True) takes only a Process spawn_limited or spawn_python "
            f"returned, not {type(proc).__name__}"
        )
    with _LOCK:
        start_id = _SPAWNED.get(proc)

    async def _cleanup() -> None:
        if platform_compat.IS_WINDOWS:
            # Exact process handles pin the child and every member it reaches, so no
            # pid here can have been handed to another process; it reaches the tree
            # after the child exited, too. A drain left pending stays with the sweep.
            with contextlib.suppress(Exception):
                await platform_compat.terminate_windows_asyncio_tree(proc)
        elif proc.returncode is None:
            # Read before the walk yields, while the child is unreaped, so the group is
            # still this child's when the leader ends inside the grace.
            group = None
            if grace is not None:
                group = platform_compat._isolated_group_of_live_child(proc.pid, reaped=False)
            descendants: list[tuple[int, str]] | None = None
            with contextlib.suppress(Exception):
                descendants = await asyncio.to_thread(_descendants_of, proc.pid, start_id)
            if grace is not None and group is not None:
                await platform_compat.terminate_and_reap(
                    proc,
                    grace=grace,
                    reap_timeout=timeout,
                    pgid=group,
                    pinned=list(reversed(descendants or ())),
                )
                return
            if descendants:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(_kill_pinned, descendants)
        # The child and, while it is unreaped, the group it leads; then the reap.
        await platform_compat.kill_and_reap(proc, timeout=timeout)

    await platform_compat._run_cleanup_shielded(_cleanup())


__all__ = ["spawn_limited"]
