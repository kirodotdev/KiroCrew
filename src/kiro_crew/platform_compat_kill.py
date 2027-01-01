"""Ending processes.

Signalling a pid, a process group or a tree (``taskkill`` on Windows), the pinned
variants that act only while the target's identity is held open, and kill-and-reap
and terminate-and-reap for children this process spawned.

Every public kill or reap helper of the family lives here, and so does every call to
``os.killpg``, ``kill_pid`` or ``kill_process_tree`` (pinned or not), the signal-0
group probe ``pgroup_exists`` included: ``test/test_kill_chokepoint_ratchet.py``
exempts this one file, so such a call in another owner counts as a new kill site.

One of the owners ``kiro_crew.platform_compat`` is split into: every name here stays
readable and patchable as ``kiro_crew.platform_compat.<name>``.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import subprocess
import threading
import time
import weakref
from typing import Any, Coroutine, Sequence

from kiro_crew.executors import subprocess_executor
from kiro_crew.platform_compat_descendants import pinned_descendants
from kiro_crew.platform_compat_identity import (
    _windows_process_handle_identity,
    get_ppid,
    get_process_start_id,
)
from kiro_crew.platform_compat_liveness import pgroup_of, pid_exists
from kiro_crew.platform_compat_native import (
    _OWN_PGID,
    _SUBPROCESS_NO_WINDOW,
    _WINDOWS_PID_MAX,
    IS_LINUX,
    IS_MACOS,
    IS_POSIX,
    IS_WINDOWS,
    SIGKILL,
    SIGTERM,
    _close_process_handle,
    _open_process_query_handle,
)
from kiro_crew.platform_compat_proctable import darwin_pgroup_members
from kiro_crew.platform_compat_trust import trusted_system_bin
from kiro_crew.platform_compat_winproc import (
    _open_process_termination_handle,
    close_process_handle,
    open_process_termination_handle,
    open_windows_tree_job,
    resume_process_main_thread,
)
from kiro_crew.platform_compat_wintree import (
    _PENDING_WINDOWS_TREE_CLEANUPS,
    _PENDING_WINDOWS_TREE_CLEANUPS_LOCK,
    _WINDOWS_TREE_REAP_POLL_SECS,
    _WINDOWS_TREE_REAP_TIMEOUT_SECS,
    WindowsTreeDrainPending,
    _advance_owned_windows_tree,
    _drain_windows_process_tree,
    _PendingWindowsTreeCleanup,
    _pinned_admission,
    _terminate_windows_tree_job,
    adopt_windows_tree_job,
    process_handle_active,
    release_windows_tree_reservation,
    reserve_windows_tree_cleanup,
)

# The whole compatibility layer logs under one name, which operator log filters and
# the tests' caplog scopes key on.
logger = logging.getLogger("kiro_crew.platform_compat")


def pgroup_exists(pgid: int) -> bool:
    """Return True iff any member of process GROUP ``pgid`` is alive (best-effort).

    The tree-faithful liveness probe for a child spawned with
    ``start_new_session=True``: the launcher's pid doubles as the group id and
    ordinary descendants keep it after the launcher exits, so the group
    outlives the launcher exactly as long as any member does. A descendant
    that ``setsid()``s out of the group evades this probe precisely as it
    evades ``kill_process_tree`` -- callers that must catch those use the
    escaped-children reapers, not this.

    POSIX: ``os.killpg(pgid, 0)`` -- conservative on EPERM and on an integer
    outside the native ``pid_t`` range (both read as alive/unknown), except
    that on macOS an EPERM is settled by ``darwin_pgroup_members``: a group
    whose listed members are all zombies is empty. Windows:
    process groups in this sense do not exist and ``kill_process_tree`` already
    walks the whole child tree via ``taskkill /T``, so the group id (== the
    launcher pid) is probed as a plain pid via :func:`pid_exists`. A value wider
    than the Win32 DWORD PID boundary also reads as alive/unknown rather than
    being truncated into a different identity.
    """
    if pgid <= 0:
        return False
    if not IS_POSIX:
        if pgid > _WINDOWS_PID_MAX:
            return True
        return pid_exists(pgid)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except OverflowError:
        # Persisted owner markers can be syntactically numeric without fitting
        # pid_t. Unknown identity is not proof that cleanup is safe.
        return True
    except PermissionError:
        # macOS answers EPERM, not ESRCH, for a group whose only members are
        # zombies (an exited leader not yet reaped). The kernel's group listing
        # tells that apart from a running member; an unreadable listing stays
        # alive/unknown.
        if not IS_MACOS:
            return True
        members = darwin_pgroup_members(pgid)
        return members is None or any(not member.zombie for member in members)
    except OSError:
        return True  # exists but we can't signal it
    return True


def _taskkill_encoding() -> str:
    """The codec taskkill writes its redirected error output with (OEM on Windows)."""
    return "oem" if IS_WINDOWS else "utf-8"


def _raise_taskkill_error(pid: int, rc: int, stderr: bytes) -> None:
    """Translate a Windows taskkill non-zero rc into ProcessLookupError /
    PermissionError / OSError so callers' POSIX-style ``except`` guards
    (``except (ProcessLookupError, OSError)``, ``except PermissionError``)
    fire on Windows too, matching the POSIX raise semantics.

    taskkill exit codes: 128 = process not found (rebadge as
    ProcessLookupError, POSIX analog of ESRCH); 1/5 = access denied
    (PermissionError, POSIX analog of EPERM); anything else = generic
    OSError with the stderr blob.
    """
    msg = (stderr or b"").decode(_taskkill_encoding(), "replace").strip() or f"taskkill rc={rc}"
    exc: OSError
    if rc == 128:
        exc = ProcessLookupError(f"[taskkill rc=128] {msg}")
    elif rc in (1, 5):
        exc = PermissionError(f"[taskkill rc={rc}] {msg}")
    else:
        exc = OSError(f"[taskkill rc={rc}] {msg}")
    # The exit code as data, so an audit row records it without reading it
    # back out of the message.
    exc.taskkill_exit = rc  # type: ignore[attr-defined]
    raise exc


def kill_pid(pid: int, sig: int = SIGTERM) -> bool:
    """Send *sig* to *pid*. Returns True on success.

    POSIX: delegates to ``os.kill`` and **lets exceptions propagate**
    (``ProcessLookupError``, ``PermissionError``, ``OSError``) so callers
    can branch on them.
    Windows: uses ``taskkill /F`` and raises the same exception types on
    non-zero rc (mapped from taskkill's exit codes — see
    :func:`_raise_taskkill_error`) so ``except (ProcessLookupError,
    OSError)`` handlers written for POSIX fire uniformly. Returns True
    on success on both platforms.
    """
    if IS_POSIX:
        os.kill(pid, sig)
        return True
    taskkill_bin = trusted_system_bin("taskkill")
    if taskkill_bin is None:
        raise OSError("taskkill not found in the trusted system directories")
    try:
        r = subprocess.run(
            [taskkill_bin, "/F", "/PID", str(pid)],
            check=False,
            capture_output=True,
            timeout=5,
            creationflags=_SUBPROCESS_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"taskkill invocation failed: {exc}") from exc
    if r.returncode != 0:
        _raise_taskkill_error(pid, r.returncode, r.stderr or r.stdout)
    return True


def kill_process_group(pgid: int, sig: int = SIGTERM) -> bool:
    """Signal the POSIX process group *pgid* -- an id the CALLER captured and verified.

    The group-addressed sibling of :func:`kill_process_tree`, for a caller that
    holds a group id it read while the group's leader was alive and identity-
    checked (:func:`kiro_crew.process_identity.isolated_group_of`) and must not
    resolve anything from a pid at signal time: ``os.getpgid(pid)`` of a pid the
    kernel has since handed to another process names that process's group.
    ``os.killpg(pgid, sig)`` in-process, **letting exceptions propagate**
    (``ProcessLookupError`` when the group has emptied, ``PermissionError``
    when a member is unsignalable).

    Carries the same broadcast guard as :func:`kill_process_tree`, refusing
    with ``ValueError`` instead of degrading: ``killpg(1, sig)`` is ``kill(-1,
    sig)`` in libc -- a signal to every process this uid owns -- so a non-int
    id, an id <= 1, or our own group is never signalled, and there is no pid to
    fall back to here. POSIX only: Windows has no process groups in this sense
    (``OSError``); its trees are terminated through pinned handles
    (:func:`kill_process_tree_pinned`).
    """
    if not IS_POSIX:
        raise OSError("kill_process_group: no POSIX process groups on this platform")
    if type(pgid) is not int or pgid <= 1 or pgid == _OWN_PGID:
        raise ValueError(f"kill_process_group: refusing broadcast/self process group {pgid!r}")
    _killpg(pgid, sig)
    return True


def _killpg(pgid: int, sig: int) -> None:
    """``os.killpg``, reading macOS's EPERM for an all-zombie group as an emptied one.

    macOS answers EPERM, not ESRCH, when every member of the group is a zombie
    (an exited leader not yet reaped). That group is gone in every sense a
    signal can reach, so it raises ``ProcessLookupError`` like an empty group.
    A running member, or a listing that cannot be read, keeps the EPERM.
    """
    try:
        os.killpg(pgid, sig)
    except PermissionError:
        if IS_MACOS:
            members = darwin_pgroup_members(pgid)
            if members is not None and all(member.zombie for member in members):
                raise ProcessLookupError(errno.ESRCH, "process group holds only zombies") from None
        raise


def kill_process_tree(pid: int, sig: int = SIGTERM, *, timeout: float = 5) -> bool:
    """Kill *pid* and all descendants. Returns True on success.

    *timeout* bounds the Windows ``taskkill /T`` run. It walks the whole tree,
    so a gateway with about 1,500 descendants took 11.9 s; a caller that stops
    one large tree on purpose passes a longer bound.

    POSIX: ``os.killpg(os.getpgid(pid), sig)``; **lets exceptions
    propagate** (``ProcessLookupError`` if already dead, etc.).
    Windows: ``taskkill /T /F`` and raises the same exception types on
    non-zero rc (via :func:`_raise_taskkill_error`) so ``except
    (ProcessLookupError, OSError)`` handlers written for POSIX fire
    uniformly and callers' fallback / escalation branches execute on a
    genuine Windows failure (protected descendant, transient
    access-denied) instead of the shim silently returning False.
    Returns True on success on both platforms. On Windows the root's handle is
    opened and its identity read before taskkill; when both succeed, then after
    taskkill (exit 0, and also no such process: a root that already exited) the
    exact-handle drain ends the descendants taskkill's one snapshot missed, or
    raises ``OSError`` saying what it could not confirm (a ``TimeoutError``
    while the root itself still runs). With ``/T``, exit 128 also names a member
    elsewhere in the tree that was gone or could not be ended, so it returns True
    when the root ran as taskkill started and that drain confirmed it gone; it
    still raises ``ProcessLookupError`` for a root that had already exited or
    that no drain could confirm. An exited root opens
    only while another handle still holds its process object. A process whose
    parent below the root exited before the call names no member as its parent,
    so only a tree Job reaches it: when *pid* is a child :func:`start_in_tree_job`
    put in one, that Job is ended after taskkill and the drain, in a ``finally``
    (whatever they answered or raised, a timeout included), but only while a
    handle taken before taskkill holds the pid (it keeps the pid from naming
    another process): the root's, or that of an admitted tree that pinned it.
    When no registered Job was ended, the Job kept by the
    admitted, unretired tree that pinned *pid* before taskkill, such as the one a
    failed :func:`kill_process_tree_pinned` drain hands it, is ended at the same
    point, with or without the root's handle, since the tree's own handle holds the
    pid: after any pass draining or handing over that tree, and only while the same
    tree is still unretired; while that tree keeps no Job, the registered Job is
    ended instead. When no tree pinned *pid* before taskkill and the root's handle
    is held, a tree admitted during the call is covered the same way. A Job that
    cannot be ended is logged.

    POSIX broadcast guard: ``killpg(1, sig)`` is ``kill(-1, sig)`` in
    libc — a signal to EVERY process this uid owns (systemd --user
    manager, SSH, the gateway itself). A non-int pid (e.g. a mocked
    ``Popen``'s ``MagicMock`` pid coerces to 1 via ``__index__``),
    pid <= 1, pgid <= 1, or our own process group is therefore refused
    for the *group* signal and degrades to a pid-scoped ``os.kill``
    (or raises ``ValueError`` for a non-int pid).
    """
    if IS_POSIX:
        if type(pid) is not int or pid <= 1:
            raise ValueError(f"kill_process_tree: refusing non-int/reserved pid {pid!r}")
        pgid = os.getpgid(pid)
        if pgid <= 1 or pgid == _OWN_PGID:
            logger.error(
                "kill_process_tree: refusing broadcast/self pgid %d for pid %d; "
                "falling back to pid-scoped kill",
                pgid,
                pid,
            )
            os.kill(pid, sig)
            return True
        _killpg(pgid, sig)
        return True
    taskkill_bin = trusted_system_bin("taskkill")
    if taskkill_bin is None:
        raise OSError("taskkill not found in the trusted system directories")
    # Held across taskkill, so the pid names the same process for the walk after it.
    root = _open_process_termination_handle(pid)
    admitted = _pinned_admission(pid)
    try:
        identity = None if root is None else _windows_process_handle_identity(root)
        try:
            r = subprocess.run(
                [taskkill_bin, "/T", "/F", "/PID", str(pid)],
                check=False,
                capture_output=True,
                timeout=timeout,
                creationflags=_SUBPROCESS_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            # An OSError still, so every ``except OSError`` caller is unchanged; a
            # caller that can say "still stopping" catches it first.
            raise TimeoutError(f"taskkill /T did not finish within {timeout:g}s") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise OSError(f"taskkill /T invocation failed: {exc}") from exc
        if r.returncode != 0:
            try:
                _raise_taskkill_error(pid, r.returncode, r.stderr or r.stdout)
            except ProcessLookupError:
                # Also what a root that had already exited answers; its children may run.
                drained = _end_windows_tree_survivors(pid, root, identity)
                # With /T, 128 also names a member elsewhere in the tree that was gone
                # or could not be ended. A root that ran when taskkill started (no exit
                # time on the held handle) and that the drain confirmed gone, with every
                # member it reached, is the stop the caller asked for.
                if drained and identity is not None and identity[2] is None:
                    return True
                raise
        _end_windows_tree_survivors(pid, root, identity)
    finally:
        # A registered Job is ended only while a handle taken before taskkill holds
        # the pid, the root's or an admitted tree's: without one the pid may now
        # name a newer child, and the Job kept under it would be that child's.
        if root is not None:
            # After the drain: a member the Job end killed first would drop out of
            # the walk's snapshot, and with it a child of it that broke away from
            # the Job. Before the close, so the root's handle still holds the pid.
            try:
                if not _end_tree_job(pid):
                    _end_pending_tree_job(
                        pid, admitted if admitted is not None else _pinned_admission(pid)
                    )
            finally:
                close_process_handle(root)
        else:
            _end_pending_tree_job(pid, admitted)
    return True


def _end_windows_tree_survivors(
    pid: int, root: int | None, identity: tuple[int, int, int | None] | None
) -> bool:
    """End what ``taskkill /T`` left of the tree whose root *root* holds open.

    Returns True once the drain confirmed every member it held gone, the root
    included; False when there was no held root to drain from.

    taskkill follows parent links in one snapshot, so a child the root starts
    after it, and every child of a root that had already exited, outlive it. The
    exact-handle drain walks again from each member it holds until every member
    has exited, checking each edge against creation and exit times, so a reused
    pid is never followed. *identity* is the root's, read before taskkill ended
    it. Nothing is kept for a later sweep: a tree that does not drain within the
    drain's bound raises ``OSError`` giving the count of members the drain had
    not confirmed gone (with the error of the last walk that failed before it,
    if one did) or the error of a walk that failed past the bound, then the
    members still running; ``TimeoutError`` while the root itself still runs.
    """
    if root is None or identity is None or identity[0] != pid:
        return False
    state = _PendingWindowsTreeCleanup(root, identity)
    deadline = time.monotonic() + _WINDOWS_TREE_REAP_TIMEOUT_SECS
    walk_error: OSError | ValueError | None = None
    try:
        while True:
            try:
                # Every attempt shares the one deadline, so retries do not extend it.
                _drain_windows_process_tree(state, deadline=deadline)
                return True
            except (OSError, ValueError) as exc:
                # Members taskkill just ended are still leaving the process table,
                # so a walk can fail on one; a later walk reads a settled table. The
                # drain checks the deadline before it walks each member it has not
                # confirmed, so a retry that starts past it walks none and ends at once.
                if isinstance(exc, WindowsTreeDrainPending) or time.monotonic() >= deadline:
                    running = sorted(
                        member
                        for member, handle in state.handles.items()
                        if process_handle_active(handle)
                    )
                    if not isinstance(exc, WindowsTreeDrainPending):
                        why = f"the walk failed: {exc}"
                    elif walk_error is None:
                        why = f"{exc.pending} not confirmed gone"
                    else:
                        # A walk that kept failing can reach the deadline on the retry
                        # after its sleep, so its error is the reason to keep.
                        why = f"{exc.pending} not confirmed gone after a walk failed: {walk_error}"
                    detail = f"{why}; {len(running)} still running {running[:3]}"
                    # A root still running is a stop still under way, not a refusal.
                    error = TimeoutError if pid in running else OSError
                    raise error(
                        f"taskkill /T left the tree of pid {pid} unconfirmed: {detail}"
                    ) from exc
                walk_error = exc
            time.sleep(_WINDOWS_TREE_REAP_POLL_SECS)
    finally:
        for member, handle in state.handles.items():
            if member != pid:
                close_process_handle(handle)


def kill_process_tree_pinned(
    pid: int, expected_start_time: str, sig: int = SIGTERM, *, app_tracking: bool = False
) -> bool:
    """Drain *pid*'s Windows tree only after pinning its creation identity.

    Returns False without signalling when the original object cannot be opened
    or its creation time does not match. On Windows an exited root may still
    anchor surviving descendants; the exact-handle drain verifies their full
    lifetime chains and confirms exit, raising on unknown or incomplete cleanup.
    SIGTERM and SIGKILL both use Windows hard termination, as with taskkill /F.
    The tree Job :func:`start_in_tree_job` put *pid* in, if it did, is ended after
    a drain that retired the tree, and only when it is still the registration read
    under the state's lock while the pin held; a state already retired when called
    ends none. After a drain that left the tree pending, the pending tree keeps the
    Job and the pass that completes the drain ends it, so a launcher the failed pass
    did not hold stays alive for a later pass to walk to the descendants it started
    outside the Job; until then, or until :func:`kill_process_tree` on *pid* ends it,
    the Job's members keep running. The Job is ended at once instead when the tree
    needs manual handling, the drain is interrupted by a ``BaseException`` that is
    not an ``Exception``, or its pending state refuses the Job (it keeps another
    one, or does not hold the root). POSIX continues to delegate to
    kill_process_tree unchanged.
    """
    if not IS_WINDOWS:
        return kill_process_tree(pid, sig)
    state = _pin_windows_tree_root(pid, expected_start_time)
    if state is None:
        return False
    with state.lock:
        if state.retired:
            return state.root_pid > 0
        state.retire_app_tracking |= app_tracking
        with _PENDING_WINDOWS_TREE_CLEANUPS_LOCK:
            _PENDING_WINDOWS_TREE_CLEANUPS[state.key] = state
        # Read while the pin holds the pid, so the entry is this root's.
        with _TREE_JOBS_LOCK:
            tree_job = _TREE_JOBS.get(pid)
    interrupted = False
    try:
        drained, _ = _advance_owned_windows_tree(state)
    except BaseException as exc:
        interrupted = not isinstance(exc, Exception)
        raise
    finally:
        # After the drain: a member the Job end killed first would drop out of the
        # walk's snapshot, and with it a child of it that broke away from the Job.
        # The drain may retire the state and close its pin; the entry's own pin
        # holds the pid for as long as the entry is the one read above.
        if tree_job is not None:
            with state.lock:
                with _TREE_JOBS_LOCK:
                    taken = (
                        not interrupted
                        and not state.retired
                        and not state.manual_required
                        and _TREE_JOBS.get(pid) is tree_job
                    )
                    if taken:
                        _TREE_JOBS.pop(pid, None)
                kept = taken and adopt_windows_tree_job(pid, tree_job[0])
            if not taken:
                _end_tree_job(pid, expected=tree_job)
            elif not kept:
                try:
                    _terminate_windows_tree_job(tree_job[0])
                except OSError as exc:
                    logger.warning("Could not end the tree Job of pid %d: %s", pid, exc)
                close_process_handle(tree_job[0])
            if taken:
                close_process_handle(tree_job[1])
    return drained


def pin_windows_process_tree(pid: int, expected_start_time: str) -> bool:
    """Admit *pid*'s Windows tree for cleanup with its root pinned, signalling nothing.

    For a root that is still running: the admitted tree is what a Job handed to
    ``apply_job_limits`` or ``assign_windows_tree_job`` is kept by, so a later
    :func:`kill_process_tree_pinned` on the same identity reuses this pin and ends
    the Job after its drain. The tree is NOT queued for maintenance retry, which
    would drain a live root, and takes no slot of the cleanup limit until it is
    drained, so callers bound how many they pin. Returns False on POSIX, when the
    identity cannot be pinned, or when the cleanup reservation is refused (never
    raises for those).
    """
    if not IS_WINDOWS:
        return False
    try:
        state = _pin_windows_tree_root(pid, expected_start_time, live=True)
    except OSError as exc:  # WindowsCleanupCapacityError included
        logger.warning("pid %d tree not admitted for cleanup: %s", pid, exc)
        return False
    return state is not None and not state.retired


def _pin_windows_tree_root(pid: int, expected_start_time: str, *, live: bool = False) -> Any:
    """Return the admitted cleanup state for *pid* with its root handle pinned, or None."""
    try:
        key = (pid, int(expected_start_time))
    except (TypeError, ValueError):
        return None
    state = reserve_windows_tree_cleanup(key, live=live)
    with state.lock:
        if state.retired or state.handles:
            return state
        try:
            handle = open_process_termination_handle(pid, expected_start_time)
        except BaseException:
            release_windows_tree_reservation(state)
            raise
        if handle is None:
            release_windows_tree_reservation(state)
            return None
        state.root_pid = pid
        state.handles[pid] = handle
    return state


#: The tree Job of each child :func:`start_in_tree_job` put in one, by pid, with a
#: query handle that keeps the pid from naming another process while the entry
#: lives. Normally the entry and both handles go when the child's ``Popen`` does. A
#: :func:`kill_process_tree_pinned` whose drain leaves the tree pending, on a tree
#: not marked for manual handling, removes the entry and closes the query handle,
#: and the Job handle goes to the pending tree, or is ended and closed when that
#: tree refuses it. The lock is re-entrant because that finalizer can run inside a
#: garbage collection that the lock's own holder set off.
_TREE_JOBS: dict[int, tuple[int, int]] = {}  # process-cache-ok: entries go with a Popen or kill
_TREE_JOBS_LOCK = threading.RLock()


def start_in_tree_job(proc: subprocess.Popen[Any] | asyncio.subprocess.Process) -> None:
    """Put *proc*, started with ``CREATE_SUSPENDED``, in a tree Job, then resume it.

    ``taskkill /T`` and the drain after it follow parent links, so a process whose
    own parent below the root exited first is out of their reach. A Job member's
    descendants join its Job unless they ask to break away, and
    :func:`kill_process_tree` on ``proc.pid`` ends that Job after taskkill and the
    drain, while the root's handle opened before taskkill holds the pid
    (:func:`kill_process_tree_pinned` after a drain that retires the tree, for the
    registration it read while its pin held, else in most cases the pass that
    completes the pending drain), which reaches it.
    ``KILL_ON_JOB_CLOSE`` stays unset and the Job's handle is closed with *proc*
    (or by the pending tree it was handed to, or by a pinned kill whose pending
    tree refused it),
    so a tree nothing stops runs on as before. Without a Job the child is resumed
    and runs as before. Nothing is suspended on POSIX, so there it does nothing,
    and an object with no ``pid`` is left as is.

    As in ``acp.client_spawn_env.finish_suspended_spawn``, the Job and the kill of
    a child that cannot be resumed act only on a confirmed child of this process,
    never on a pid that names another; the resume is not gated, since it does
    nothing to a thread that is not suspended. A child that is not confirmed and
    cannot be resumed stays suspended until its caller's timeout ends it.
    """
    pid = getattr(proc, "pid", None)
    if not IS_WINDOWS or pid is None:
        return
    owned = get_ppid(pid) == os.getpid()
    # The pin first: a Job that is opened is never left without a holder.
    pin = _open_process_query_handle(pid) if owned else None
    job = None if pin is None else open_windows_tree_job(pid)
    if job is not None and pin is not None:
        with _TREE_JOBS_LOCK:
            _TREE_JOBS[pid] = (job, pin)
        weakref.finalize(proc, _close_tree_job, pid)
    elif owned:
        if pin is not None:
            close_process_handle(pin)
        logger.warning(
            "pid %d has no tree Job; a process whose parent exits first may outlive its stop",
            pid,
        )
    if not resume_process_main_thread(pid) and owned:
        logger.error("Could not resume suspended pid %d; killing it", pid)
        with contextlib.suppress(OSError):
            proc.kill()


def _close_tree_job(pid: int) -> None:
    """Forget *pid*'s tree Job and close its handles. Never raises."""
    with _TREE_JOBS_LOCK:
        held = _TREE_JOBS.pop(pid, None)
    for handle in held or ():
        close_process_handle(handle)


def _end_tree_job(pid: int, *, expected: tuple[int, int] | None = None) -> bool:
    """End the tree Job :func:`start_in_tree_job` put *pid* in, if it did. Never raises.

    With *expected*, only while *pid*'s entry is that same object: an entry and its
    handles go together, and a later registration for a reused pid is a new one.
    True when the Job was ended.
    """
    with _TREE_JOBS_LOCK:
        held = _TREE_JOBS.get(pid)
        if held is None or (expected is not None and held is not expected):
            return False
        try:
            _terminate_windows_tree_job(held[0])
        except OSError as exc:
            logger.warning("Could not end the tree Job of pid %d: %s", pid, exc)
            return False
        return True


def _end_pending_tree_job(pid: int, state: _PendingWindowsTreeCleanup | None) -> bool:
    if state is None:
        return False
    with state.lock:
        with _PENDING_WINDOWS_TREE_CLEANUPS_LOCK:
            if _pinned_admission(pid) is not state:
                return False
            if state.job is None:
                return _end_tree_job(pid)
            try:
                _terminate_windows_tree_job(state.job)
            except OSError as exc:
                logger.warning("Could not end the pending tree Job of pid %d: %s", pid, exc)
                return False
    return True


def kill_pid_pinned(pid: int, expected_start_time: str, sig: int = SIGTERM) -> bool:
    """Kill *pid* only while its verified identity is PINNED OPEN.

    Single-process variant of :func:`kill_process_tree_pinned` — same Windows
    guarantee (the query handle that verified the creation time stays open
    across the terminate, so the PID ``taskkill`` resolves cannot have been
    recycled between the check and the signal), delegating to :func:`kill_pid`
    instead of tearing down the tree. Returns ``False`` — without signalling —
    when the handle cannot be opened or the identity does not match; callers
    treat that as "identity unconfirmed, do not kill". On a match it delegates
    to :func:`kill_pid` and propagates its exceptions unchanged.

    POSIX delegates straight through: ``os.kill`` is issued in-process by the
    same interpreter that did the check and there is no handle to hold; the
    residual probe-to-signal window there is the pre-existing one callers
    mitigate by re-confirming identity before destructive escalation.
    """
    if not IS_WINDOWS:
        return kill_pid(pid, sig)
    handle = _open_process_query_handle(pid)
    if handle is None:
        return False
    try:
        identity = _windows_process_handle_identity(handle)
        # (pid, creation_time, exit_time) -- the creation half is the identity.
        if identity is None or str(identity[1]) != expected_start_time:
            return False
        # The handle stays open for the whole call: taskkill resolves the PID
        # while this process object is still referenced, so the PID cannot have
        # been recycled onto a different process in between.
        return kill_pid(pid, sig)
    finally:
        _close_process_handle(handle)


def _pidfd_signal_pinned(pid: int, start_id: str, sig: int) -> bool | None:
    """Send *sig* to *pid* through a pidfd held across the check that it is *start_id*.

    True when *sig* was delivered, None when the target is gone, False when refused or
    when the host has no pidfd (every host but Linux).
    """
    if not IS_LINUX:
        return False
    # Imported here: a module-level binding would become a name the facade serves.
    from kiro_crew import _process_group_supervisor

    try:
        fd = _process_group_supervisor._pidfd_open(pid)
    except ProcessLookupError:
        return None
    except OSError:
        return False
    try:
        if get_process_start_id(pid) != start_id:
            return None
        try:
            _process_group_supervisor._pidfd_send_signal(fd, sig)
        except ProcessLookupError:
            return None
        except OSError:
            return False
        return True
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def signal_pid_pinned(pid: int, start_id: str, sig: int) -> bool | None:
    """Send one *sig* to *pid* while a pidfd pins it as the process *start_id* names.

    For a caller that owns its own wait between signals (a service stop that gives a
    gateway its shutdown budget, then SIGKILL), which :func:`terminate_pids_pinned`
    bundles. True when delivered, None when the target is gone or is another process
    now, False when refused or when the host has no pidfd (every host but Linux).
    """
    if type(pid) is not int or pid <= 1 or pid == os.getpid() or not start_id:
        return False
    return _pidfd_signal_pinned(pid, start_id, sig)


def terminate_pids_pinned(
    targets: list[tuple[int, str]],
    *,
    protected_pids: tuple[int, ...] = (),
    grace_secs: float = 3.0,
) -> int:
    """Terminate identity-bound *targets* in their supplied order.

    The caller supplies leaf-first ``(pid, start_id)`` pairs. Each signal pins
    the process object before re-identifying it: Linux uses pidfds, through the
    raw ``pidfd_open`` and ``pidfd_send_signal`` syscalls when the interpreter
    lacks the ``os`` and ``signal`` wrappers; every other host signals nothing.
    A target that cannot be pinned is never signalled by PID. ``protected_pids``
    is defense in depth for a shared runtime or another process the caller must
    never end. A call that delivered no SIGTERM returns 0 at once, with no grace
    wait and no SIGKILL. Otherwise it returns the number of distinct identities
    that either disappeared after SIGTERM (the SIGKILL attempt finding it gone
    included) or accepted SIGKILL; a survivor for which escalation is refused
    is not reported as terminated.
    """
    poll_secs = 0.05  # how often the grace re-reads the targets
    protected = {pid for pid in protected_pids if type(pid) is int and pid > 0}
    protected.add(os.getpid())
    ordered: list[tuple[int, str]] = []
    seen: set[int] = set()
    for pid, start_id in targets:
        if (
            type(pid) is not int
            or pid <= 1
            or pid in protected
            or pid in seen
            or not isinstance(start_id, str)
            or not start_id
        ):
            continue
        seen.add(pid)
        ordered.append((pid, start_id))

    term_sent: set[tuple[int, str]] = set()
    terminated: set[tuple[int, str]] = set()

    for pid, start_id in ordered:
        if _pidfd_signal_pinned(pid, start_id, SIGTERM) is True:
            term_sent.add((pid, start_id))
    if not term_sent:
        return 0

    deadline = time.monotonic() + max(0.0, grace_secs)
    while time.monotonic() < deadline:
        if not any(get_process_start_id(pid) == start_id for pid, start_id in ordered):
            break
        time.sleep(min(poll_secs, max(0.0, deadline - time.monotonic())))

    for pid, start_id in ordered:
        identity = (pid, start_id)
        if get_process_start_id(pid) != start_id:
            if identity in term_sent:
                terminated.add(identity)
            continue
        # An exited target its parent has not reaped yet still reads as alive
        # above; the SIGKILL then finds it gone, which counts as ended after a SIGTERM.
        killed = _pidfd_signal_pinned(pid, start_id, SIGKILL)
        if killed or (killed is None and identity in term_sent):
            terminated.add(identity)
    return len(terminated)


async def kill_pid_async(pid: int, sig: int = SIGTERM) -> bool:
    """Async variant of :func:`kill_pid` — offloads Windows ``taskkill`` off the loop.

    Windows kills spawn a ``taskkill.exe`` subprocess (``subprocess.run`` with a
    5s timeout) — a blocking spawn that stalls the asyncio event loop when
    called from an ``async def`` coroutine. Offload to
    :func:`kiro_crew.executors.subprocess_executor` (the same bounded pool the
    ACP client already uses for its ``ps``/``pgrep`` + ``os.close`` teardown
    work) so the loop keeps running while ``taskkill`` waits for the target to
    exit. POSIX ``os.kill`` is a non-blocking syscall — we still call
    :func:`kill_pid` inline (no executor hop) so the async signature is
    consistent across platforms AND existing test suites that monkeypatch
    :func:`kill_pid` continue to intercept the call. Raises the same exception
    types as :func:`kill_pid` (``ProcessLookupError`` / ``PermissionError`` /
    ``OSError``).
    """
    if IS_POSIX:
        # Inline dispatch to sync kill_pid: POSIX os.kill is non-blocking, and
        # keeping this in-process (rather than a to-thread hop) preserves the
        # exception frame + lets existing tests that patch kill_pid observe it.
        return kill_pid(pid, sig)
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(subprocess_executor(), kill_pid, pid, sig)


async def kill_process_tree_async(pid: int, sig: int = SIGTERM) -> bool:
    """Async variant of :func:`kill_process_tree` — offloads Windows ``taskkill /T``.

    See :func:`kill_pid_async` for the offload rationale. POSIX
    ``os.killpg`` is non-blocking so this dispatches inline to
    :func:`kill_process_tree`; the Windows branch spawns ``taskkill /T /F``
    off the loop via :func:`kiro_crew.executors.subprocess_executor`. Raises
    the same exceptions as :func:`kill_process_tree`.
    """
    if IS_POSIX:
        return kill_process_tree(pid, sig)
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(subprocess_executor(), kill_process_tree, pid, sig)


#: Ceiling on waiting for a killed process tree. A descendant that ignores the
#: signal must not turn cleanup into a hang while the caller is already
#: handling a timeout or a cancellation — often on the shutdown path, where an
#: unbounded reap would wedge the whole teardown.
REAP_TIMEOUT_SECS: float = 10


def _shares_own_process_group(pid: int) -> bool:
    """True when *pid* runs in the gateway's OWN process group.

    Such a child was spawned without ``start_new_session``, so it has no tree
    of its own to signal — see :func:`kill_and_reap`, whose group kill this
    gates. Fail-closed (``False``) on every probe failure: the pid may be gone
    or unreadable, and the tree kill it guards is itself best-effort and
    protected by :func:`kill_process_tree`'s own broadcast/self-group guard.

    This is a named seam on purpose. The probe reads the LIVE process table,
    so a test handing :func:`kill_and_reap` a synthetic pid was at the mercy
    of whichever real process happened to own that pid: when it landed inside
    the runner's own group the skip fired and the expected tree kill never
    happened. The rootdir ``conftest`` pins this one function instead of the
    shared ``_OWN_PGID`` — pinning that would also disarm
    :func:`kill_process_tree`'s self-group refusal, the guard that keeps a
    test from broadcasting a signal to the whole pytest run.
    """

    if not IS_POSIX:
        return False
    try:
        return os.getpgid(pid) == _OWN_PGID
    except Exception:
        return False


def kill_popen_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill a ``Popen`` child and its descendants; never raises.

    The synchronous counterpart of :func:`kill_and_reap`'s kill step, for a child
    started in its own process group (``start_new_session`` on POSIX, a new
    process group on Windows). The group is signalled only while *proc* is
    unreaped: its pid (also its group id) cannot be reused before ``waitpid``,
    so the signal cannot land on an unrelated group. The direct ``kill``
    afterwards covers a platform where the tree walk failed. That ``kill`` polls
    first (``Popen.send_signal``), so it may reap a child that already exited:
    the caller collects through ``Popen.wait()``/``poll()`` (which then report the
    status) and must tolerate ``ChildProcessError`` from any lower-level wait.
    """
    if proc.returncode is None:
        if IS_POSIX:
            with contextlib.suppress(OSError, ValueError):
                kill_process_group(proc.pid, SIGKILL)
        else:
            with contextlib.suppress(Exception):
                kill_process_tree(proc.pid)
    with contextlib.suppress(OSError):
        proc.kill()


def _signal_pinned_pid(pid: int, start_id: str, sig: int) -> None:
    """Send *sig* to *pid* only while it is still the process *start_id* names.

    shortcut: the start id is read, then the pid is signalled, the probe-to-signal
    window :func:`kill_pid_pinned` carries on POSIX too. It is the route for macOS,
    which has no pidfd, and for a Linux host where :func:`terminate_pids_pinned`
    could deliver nothing; a macOS equivalent of the held pidfd would retire it.
    """
    if get_process_start_id(pid) != start_id:
        return
    # Gone between the read and the signal, or not ours to signal: either way done.
    with contextlib.suppress(OSError):
        kill_pid(pid, sig)


def terminate_popen_tree_pinned(proc: subprocess.Popen[Any], *, grace_secs: float = 5) -> None:
    """SIGTERM a POSIX ``Popen`` child and the descendants it has now; SIGKILL the survivors.

    For a child that shares the caller's process group, where :func:`kill_popen_tree`'s
    group signal would reach the caller's own siblings: this signals only pids read
    from the child's own tree (:func:`pinned_descendants`), each one only while its
    start id still matches, never a group. The child gets ``terminate()`` and the
    descendants SIGTERM; *grace_secs* bounds the wait for all of them together, then
    an unexited child gets ``kill()`` and a descendant whose start id still matches
    gets SIGKILL. On Linux the descendants go through :func:`terminate_pids_pinned`,
    which holds a pidfd across each identity check and signal, so a pid recycled in
    between is never hit; a descendant that still matches its start id after that
    route (it could not be pinned: no pidfd), and every one on macOS, is signalled
    by pid right after its start id is re-read. A child already reaped is not inspected because
    its pid may now name an unrelated process. A descendant read that fails or
    raises stops the direct child alone, as a plain ``terminate()``/``kill()``
    would. Raises what ``Popen.wait`` raises, ``TimeoutExpired`` for a child that has
    not ended :data:`REAP_TIMEOUT_SECS` after its ``kill()`` included. POSIX only; a
    Windows caller uses :func:`kill_popen_tree`.
    """
    poll_secs = 0.05  # how often the grace re-reads the descendants' start ids
    try:
        descendants = None if proc.returncode is not None else pinned_descendants(proc.pid)
    except Exception:  # noqa: BLE001 - introspection must never break a kill path
        descendants = None
    deadline = time.monotonic() + grace_secs
    wait_secs = grace_secs
    proc.terminate()
    if descendants and IS_LINUX:
        # Leaf first, as that helper takes them; it waits only while one survives,
        # and what it waited is taken off the child's own grace.
        terminate_pids_pinned(list(reversed(descendants)), grace_secs=grace_secs)
        wait_secs = max(0.0, deadline - time.monotonic())
        # Whatever it could not pin (no pidfd, or one it could not open) still matches.
        descendants = [(p, s) for p, s in descendants if get_process_start_id(p) == s]
    for pid, start_id in descendants or ():
        _signal_pinned_pid(pid, start_id, SIGTERM)
    try:
        proc.wait(timeout=wait_secs)
    except subprocess.TimeoutExpired:
        proc.kill()
        for pid, start_id in descendants or ():  # their grace is over, and the wait may raise
            _signal_pinned_pid(pid, start_id, SIGKILL)
        proc.wait(timeout=REAP_TIMEOUT_SECS)
    if not descendants:
        return
    while time.monotonic() < deadline and any(
        get_process_start_id(pid) == start_id for pid, start_id in descendants
    ):
        time.sleep(min(poll_secs, max(0.0, deadline - time.monotonic())))
    for pid, start_id in descendants:
        _signal_pinned_pid(pid, start_id, SIGKILL)


#: Bound on collecting a timed-out child's output once its tree is killed. The same
#: bound as ``cloud/aws.py``'s ``_POST_KILL_DRAIN_SECS`` and the cron drain.
_POST_KILL_DRAIN_SECS: float = 5

#: The stdlib's own ``subprocess.run``, read once at import. The tree-killing arm below
#: replaces only this function's timeout handling; a ``subprocess.run`` someone has
#: since replaced is called as given instead.
_STDLIB_RUN = subprocess.run


def run_killing_tree_on_timeout(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """``subprocess.run``, except that a timeout also ends the child's tree where it can.

    On a timeout CPython's Windows ``subprocess.run`` kills only the direct child
    and then calls ``communicate()`` with no timeout. A descendant that inherited
    the stdout or stderr pipe (the real ``git.exe`` behind Git for Windows'
    ``cmd\\git.exe`` launcher, a ``.cmd`` shim's child) keeps them open, so the
    call returns only when that descendant exits. This
    arm instead kills the whole tree with :func:`kill_popen_tree` (``taskkill /T``
    walks the tree by parent pid, so no process group is needed), collects what
    was written within :data:`_POST_KILL_DRAIN_SECS`, and raises the same
    ``TimeoutExpired`` the stdlib raises, with its ``cmd`` and ``timeout``.

    On POSIX a caller that starts the child in its own session
    (``start_new_session=True``) gets the same arm: CPython's POSIX timeout kills
    only the direct child, so whatever it started keeps running. Here the child's
    whole process group is killed while the child is still unreaped, so the group
    id cannot belong to anyone else yet.

    Everywhere else -- on POSIX without ``start_new_session``, and on Windows
    when neither output is a pipe (nothing to wait on) -- and whenever there is
    no timeout, it IS ``subprocess.run``: the POSIX timeout arm only
    ``wait()``s for the direct child and never reads the pipes. It is
    also ``subprocess.run`` whenever that name holds something other than the
    stdlib's function: the test suite stubs ``<module>.subprocess.run`` by name to stand in
    for git and the CLIs (see ``kiro_crew.subprocess_utf8``), and a stub must keep
    intercepting the spawn on Windows too.

    shortcut: a descendant that left the tree before the kill (its launcher had
    already exited) is not reached; the drain bound still returns the call, and
    on Windows the reader threads close the pipes when their reads end.
    """
    if subprocess.run is not _STDLIB_RUN:
        # Forwarded exactly as given, so a stand-in keeps answering the spawn.
        return subprocess.run(args, **kwargs)
    return stdlib_run_killing_tree_on_timeout(args, **kwargs)


def stdlib_run_killing_tree_on_timeout(
    args: Any, **kwargs: Any
) -> subprocess.CompletedProcess[Any]:
    """:func:`run_killing_tree_on_timeout` for a caller that binds the stdlib's own run.

    The same arms, except that a stand-in someone installed for ``subprocess.run``
    is never called: outside the tree arm this is the stdlib's function read at
    import (:data:`_STDLIB_RUN`). It is for a module that binds ``subprocess.run``
    once so another caller's test stub cannot answer its spawn
    (``git_config_hooks``' scan), and that still needs its timeout to bound the
    call on Windows.
    """
    timeout = kwargs.get("timeout")
    capture_output = kwargs.get("capture_output", False)
    piped = capture_output or subprocess.PIPE in (kwargs.get("stdout"), kwargs.get("stderr"))
    own_group = IS_POSIX and bool(kwargs.get("start_new_session"))
    tree_arm = (IS_WINDOWS and piped) or own_group
    if not tree_arm or timeout is None:
        # Forwarded exactly as given, so this arm is the caller's own call.
        return _STDLIB_RUN(args, **kwargs)
    del kwargs["timeout"]
    stdin_input = kwargs.pop("input", None)
    check = kwargs.pop("check", False)
    kwargs.pop("capture_output", None)
    # The stdlib's own argument rules, so a caller sees the same errors either way.
    if stdin_input is not None:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used.")
        kwargs["stdin"] = subprocess.PIPE
    if capture_output:
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    proc = subprocess.Popen(args, **kwargs)
    try:
        stdout, stderr = proc.communicate(stdin_input, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        kill_popen_tree(proc)
        try:
            exc.stdout, exc.stderr = proc.communicate(timeout=_POST_KILL_DRAIN_SECS)
        except subprocess.TimeoutExpired:
            # Something outside the tree still holds a pipe. Its reader thread
            # closes that pipe when the read ends; closing it here would block
            # on the thread's buffer lock.
            logger.warning(
                "run_killing_tree_on_timeout: output of pid %s not drained within %ss "
                "after its tree was killed",
                proc.pid,
                _POST_KILL_DRAIN_SECS,
            )
        proc.poll()
        raise
    except BaseException:
        # The stdlib's own cleanup for any other interruption (a Ctrl-C): the
        # whole tree, as on a timeout, or a grandchild keeps running.
        kill_popen_tree(proc)
        raise
    retcode = proc.wait()  # communicate() already waited; this reads the status
    if check and retcode:
        raise subprocess.CalledProcessError(retcode, proc.args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(proc.args, retcode, stdout, stderr)


#: How often a wait given a ``stop`` event re-reads it.
_STOP_POLL_SECS: float = 0.1


def run_stopping_own_tree_on_timeout(
    args: Any, *, stop: threading.Event | None = None, **kwargs: Any
) -> subprocess.CompletedProcess[Any]:
    """``subprocess.run`` for a child kept in the caller's process group; a timeout ends its tree.

    :func:`run_killing_tree_on_timeout` ends a POSIX tree only for a child in a
    session of its own, and that session cuts the child off from what reaches the
    caller's group: a terminal's Ctrl-C and hang-up, and launchd ending the job's
    group. Here the child stays in the caller's group, so those reach it as they
    reach a ``subprocess.run`` child. On POSIX a timeout, or any other interruption
    of the wait, stops the child and the descendants it has at that moment by pid
    (:func:`terminate_popen_tree_pinned`), never a group, then re-raises; the
    output of a timed-out child is not collected. A set *stop* ends the wait as a
    timeout does, within :data:`_STOP_POLL_SECS`: a caller that gave up on the
    thread running this sets it. ``capture_output`` is taken; ``input`` and
    ``check`` are not. On Windows, and while ``subprocess.run`` is a stand-in, it
    is :func:`run_killing_tree_on_timeout`, and *stop* is not read.
    """
    if not IS_POSIX or subprocess.run is not _STDLIB_RUN:
        return run_killing_tree_on_timeout(args, **kwargs)
    timeout = kwargs.pop("timeout", None)
    if kwargs.pop("capture_output", False):
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE
    with subprocess.Popen(args, **kwargs) as proc:
        try:
            stdout, stderr = _communicate_until_stopped(proc, timeout, stop)
        except BaseException:
            terminate_popen_tree_pinned(proc)
            raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def _communicate_until_stopped(
    proc: subprocess.Popen[Any], timeout: float | None, stop: threading.Event | None
) -> tuple[Any, Any]:
    """``proc.communicate(timeout=timeout)``, which a set *stop* ends as a timeout does."""
    if stop is None:
        return proc.communicate(timeout=timeout)
    deadline = time.monotonic() + (float("inf") if timeout is None else timeout)
    while True:
        slice_secs = min(_STOP_POLL_SECS, max(0.0, deadline - time.monotonic()))
        try:
            return proc.communicate(timeout=slice_secs)
        except subprocess.TimeoutExpired:
            if stop.is_set() or time.monotonic() >= deadline:
                raise


async def kill_and_reap(proc: asyncio.subprocess.Process, *, timeout: float | None = None) -> None:
    """Kill *proc* AND its descendants, then wait for it under a bound.

    The shared cleanup for a PIPE-stdio child whose ``communicate()`` was
    abandoned by ``asyncio.wait_for`` — used on BOTH the timeout and the
    cancellation path. Cancellation matters as much as timeout: a gateway
    shutdown cancels the owning task, and without this the child keeps
    running after the process that started it is gone.

    The whole TREE is signalled, not just the direct child. A spawned command
    is often a shell line (``curl … | sh``, ``pip … | tee log``), so killing
    only the shell leaves the pipeline members running and can leave
    ``communicate()`` waiting on pipes those survivors still hold. A child
    sharing the caller's own process group (spawned without
    ``start_new_session``) has no tree of its own to signal — the group kill
    is skipped for it and the pid-scoped ``kill()`` below covers it, instead
    of tripping :func:`kill_process_tree`'s broadcast guard on every routine
    timeout. Likewise, a child that asyncio has already reaped
    (``proc.returncode is not None``) is skipped: its pid may have been
    recycled onto a different process, and the pid-scoped ``kill()`` below is
    harmless because the handle refers to a child that has already exited.
    The pid-scoped ``kill()`` is only the fallback for a tree kill that was
    skipped or failed; after a successful one it would race asyncio's child
    watcher for the reap (see the comment at the call).

    The reap goes through ``communicate()`` rather than ``wait()`` so the
    pipes are drained: ``wait_for`` already cancelled the original
    ``communicate()``, and a killed child blocked writing into a full pipe
    would make a bare ``wait()`` hang the calling task forever. The reap is
    bounded by *timeout* (default :data:`REAP_TIMEOUT_SECS`). Both the kill
    and the reap are best-effort, since the caller is already handling a
    timeout or a cancellation and must not have it masked by a cleanup error.

    The whole sequence runs in a shielded inner task (see
    :func:`_run_cleanup_shielded`). A child whose own TERM handling matters
    uses :func:`terminate_and_reap` instead.
    """

    async def _cleanup() -> None:
        # Bare-name lookup so a test can pin the probe (see
        # ``_shares_own_process_group``) without reaching into ``os``.
        #
        # ``proc.returncode is None`` guards against a recycled pid: once
        # asyncio has recorded the child's exit, the OS may hand that pid to
        # an unrelated process (even another of our own gateway children, whose
        # parent pid would also be ours), so a pid-addressed group SIGKILL could
        # reach a stranger's tree. A child that has not been reaped yet still
        # owns its pid. This is the same ``reaped=proc.returncode is not None``
        # test ``_isolated_group_of_live_child`` / ``terminate_and_reap`` use.
        tree_killed = False
        if proc.returncode is None and not _shares_own_process_group(proc.pid):
            # Bare-name lookup resolves through this module's namespace at
            # call time, where a patch of ``kiro_crew.platform_compat.
            # kill_process_tree_async`` lands too (``kiro_crew._facade_mirror``),
            # so tests still intercept the tree kill.
            with contextlib.suppress(Exception):
                await kill_process_tree_async(proc.pid, SIGKILL)
                tree_killed = True
        # The pid-scoped kill runs only when the tree kill did not: a group
        # SIGKILL that succeeded already reached the leader. ``proc.kill()``
        # goes through ``Popen.send_signal``, which polls first, and that
        # ``waitpid`` can reap the just-killed child before asyncio's own
        # child watcher does; the watcher then logs "Unknown child process"
        # and reports returncode 255 instead of -SIGKILL.
        if not tree_killed:
            with contextlib.suppress(Exception):
                proc.kill()
        with contextlib.suppress(Exception, asyncio.TimeoutError):
            await asyncio.wait_for(
                proc.communicate(),
                timeout=REAP_TIMEOUT_SECS if timeout is None else timeout,
            )

    await _run_cleanup_shielded(_cleanup())


async def _run_cleanup_shielded(coro: Coroutine[Any, Any, None]) -> None:
    """Run a kill-and-reap *coro* to completion even if the caller is cancelled.

    A (repeat) cancellation of the caller landing mid-cleanup must not abandon
    the kill or leave the child un-reaped: the cancellation is absorbed until
    the cleanup finishes and then re-delivered once.
    """
    cleanup = asyncio.ensure_future(coro)
    cancelled = False
    while True:
        try:
            await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError:
            # Either the CALLER was (re-)cancelled while the shield kept the
            # cleanup running, or the cleanup itself ended cancelled. Absorb
            # until the cleanup has genuinely finished, then re-deliver.
            cancelled = True
            if cleanup.done():
                break
    if cancelled:
        raise asyncio.CancelledError


def _isolated_group_of_live_child(pid: int, *, reaped: bool) -> int | None:
    """The process group a child leads, or ``None`` when it cannot be signalled safely.

    Read only while the caller still holds the child un-reaped (*reaped* is
    False), so its pid cannot have been handed to another process yet, and
    kept only for an isolated leader (``pgid == pid``, which is what
    ``start_new_session=True`` makes it; a child is never init or the leader
    of our own group, so that also rules both out).
    """
    if not IS_POSIX or type(pid) is not int or reaped:
        return None
    try:
        pgid = pgroup_of(pid)
    except (OverflowError, ValueError):
        return None
    return pgid if pgid == pid else None


async def _discard_output_until_exit(proc: asyncio.subprocess.Process) -> None:
    """Drain *proc*'s pipes to EOF, keeping nothing, then wait for it.

    ``communicate()`` would buffer everything a still-running child writes in
    this process's memory; a stopping installer can be chatty.
    """

    async def _discard(stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        while await stream.read(65536):
            pass

    await asyncio.gather(_discard(proc.stdout), _discard(proc.stderr))
    await proc.wait()


async def terminate_and_reap(
    proc: asyncio.subprocess.Process,
    *,
    grace: float,
    reap_timeout: float | None = None,
    pinned: Sequence[tuple[int, str]] = (),
) -> None:
    """Stop *proc*'s process group gracefully: SIGTERM, up to *grace*, then SIGKILL.

    For a child whose own cleanup matters: an installer that moved the install
    aside before rebuilding it restores it from a TERM trap, and the SIGKILL
    :func:`kill_and_reap` sends first skips that trap and strands the install.

    POSIX, for a live child that leads its own group (see
    :func:`_isolated_group_of_live_child`): the group gets SIGTERM, its pipes
    are drained (and discarded) while the GROUP is waited on until it empties or
    *grace* runs out. Pipe EOF alone is not the end of the trap: a member that
    holds neither pipe (``cmd >log 2>&1``, ``cmd | tee``) can still be rolling
    back. Whatever is left then gets SIGKILL, addressed to the group id read
    at the start, which cannot name another group while any member of this
    one is alive; once the group has read empty it is never signalled again. The
    leader is then reaped without resolving anything from its pid again, bounded
    by *reap_timeout* (default :data:`REAP_TIMEOUT_SECS`). A descendant that
    ``setsid()``-ed into a session of its own is outside the group and is
    reached only as a pinned one, by SIGKILL.

    *pinned* is the child's descendants, walked by the caller before the stop, as
    leaf-first ``(pid, start id)`` pairs (:func:`pinned_descendants`): after the
    group's SIGKILL each one still running gets SIGKILL by identity (through a held
    pidfd on Linux where one opens), so one outside the group, or one that left it
    during the grace, still ends; when the stop falls back to :func:`kill_and_reap`
    (below) they get it first.

    Otherwise (Windows, a child already reaped, or one that does not lead its
    own group) this is :func:`kill_and_reap`. Shielded like it: a cancellation
    of the caller is re-delivered after the stop has finished.
    """
    reap = REAP_TIMEOUT_SECS if reap_timeout is None else reap_timeout

    def _signal_each(targets: list[tuple[int, str]], sig: int) -> None:
        for pid, start_id in targets:
            if _pidfd_signal_pinned(pid, start_id, sig) is False:
                _signal_pinned_pid(pid, start_id, sig)

    async def _sigkill_pinned() -> None:
        # Each one reads the process table, so the batch runs off the loop.
        if pinned:
            with contextlib.suppress(Exception):
                await asyncio.get_running_loop().run_in_executor(
                    subprocess_executor(), _signal_each, list(pinned), SIGKILL
                )

    async def _cleanup() -> None:
        pgid = _isolated_group_of_live_child(proc.pid, reaped=proc.returncode is not None)
        if pgid is None:
            await _sigkill_pinned()
            await kill_and_reap(proc, timeout=reap)
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace
        with contextlib.suppress(Exception):
            kill_process_group(pgid, SIGTERM)
        # False from the first read that finds the group empty: its number may name
        # another group after that.
        held = True
        drain = asyncio.ensure_future(_discard_output_until_exit(proc))
        while loop.time() < deadline:
            held = held and pgroup_exists(pgid)
            if drain.done() and not held:
                break
            await asyncio.sleep(0.05)
        if held and pgroup_exists(pgid):
            with contextlib.suppress(Exception):
                kill_process_group(pgid, SIGKILL)
        # By identity, so a descendant outside the group, or one that left it, still ends.
        await _sigkill_pinned()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(reap):
                # The drain fails at once on a pipe another task is already reading.
                with contextlib.suppress(Exception):
                    await drain
                await proc.wait()

    await _run_cleanup_shielded(_cleanup())


def terminate_and_reap_sync(
    proc: subprocess.Popen, *, grace: float, reap_timeout: float | None = None
) -> None:
    """Blocking sibling of :func:`terminate_and_reap`, for a ``Popen`` child.

    Same policy: on POSIX, for a live child that leads its own group
    (``start_new_session=True``), SIGTERM the group, wait for the GROUP to
    empty for up to *grace* seconds, SIGKILL whatever is left (the leader by
    pid too, should the group signal be refused), then reap the leader within
    *reap_timeout* (default :data:`REAP_TIMEOUT_SECS`). For a child with PIPE
    stdio use the async helper, which drains them; this one is for a child
    writing to the caller's own terminal. Otherwise (Windows, a child already
    reaped, or one that does not lead its own group) it is killed outright the
    way :func:`kill_and_reap` kills: its tree, unless it shares our group or
    has already been reaped -- a reaped child's pid may belong to another
    process by now.

    A Ctrl-C landing mid-stop does not abandon it: KeyboardInterrupt is held
    until the stop has finished, then re-raised once.
    """
    reap = REAP_TIMEOUT_SECS if reap_timeout is None else reap_timeout
    interrupted = False

    def _wait(seconds: float) -> None:
        nonlocal interrupted
        deadline = time.monotonic() + seconds
        while True:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                return
            except subprocess.TimeoutExpired:
                return
            except KeyboardInterrupt:
                interrupted = True

    pgid = _isolated_group_of_live_child(proc.pid, reaped=proc.poll() is not None)
    if pgid is not None:
        deadline = time.monotonic() + grace
        with contextlib.suppress(Exception):
            kill_process_group(pgid, SIGTERM)
        _wait(grace)
        while pgroup_exists(pgid) and time.monotonic() < deadline:
            try:
                time.sleep(0.05)
            except KeyboardInterrupt:
                interrupted = True
        if pgroup_exists(pgid):
            with contextlib.suppress(Exception):
                kill_process_group(pgid, SIGKILL)
    else:
        # ``poll()`` reaps an exited child, which frees its pid for reuse, so a
        # pid-addressed tree kill is only safe while it still answers ``None``:
        # a child exiting after that stays an unreaped zombie holding its pid.
        if (
            type(proc.pid) is int
            and proc.poll() is None
            and not _shares_own_process_group(proc.pid)
        ):
            with contextlib.suppress(Exception):
                kill_process_tree(proc.pid, SIGKILL)
    if proc.poll() is None:
        with contextlib.suppress(Exception):
            proc.kill()
    _wait(reap)
    if interrupted:
        raise KeyboardInterrupt
