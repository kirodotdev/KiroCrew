"""Ending a child and its tree, and listing a process's descendants.

Ported from Kiro Crew's ``kiro_crew.platform_compat_kill`` (``kill_and_reap``,
``kill_process_tree``, ``kill_popen_tree``, ``stdlib_run_killing_tree_on_timeout``) and
``kiro_crew.platform_compat_descendants`` (``process_descendants``). Standard library
only.

Two departures from the host, neither of which changes what a caller of these names
can observe:

* On macOS the host reads an ``EPERM`` from ``killpg`` on a group whose members are
  all zombies as ``ProcessLookupError``. Here that ``EPERM`` stays a
  ``PermissionError``. Both are ``OSError``, and :func:`kill_and_reap` suppresses both
  and falls back to the pid-scoped ``kill``, as the host does.
* The host runs the Windows ``taskkill`` of the async kill on its own subprocess pool;
  here it runs on ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
import os
import subprocess
from ctypes import wintypes
from typing import Any, Coroutine

from ._native import (
    IS_POSIX,
    IS_WINDOWS,
    SIGKILL,
    SIGTERM,
    SUBPROCESS_NO_WINDOW,
    ProcessEntry32,
    own_pgid,
    windows_last_error,
)
from .tools import trusted_system_bin

__all__ = [
    "REAP_TIMEOUT_SECS",
    "kill_and_reap",
    "kill_popen_tree",
    "kill_process_tree",
    "kill_process_tree_async",
    "process_descendants",
    "run_killing_tree_on_timeout",
]

logger = logging.getLogger("kirocrew_client.host_local")

#: Ceiling on waiting for a killed tree, so a descendant that ignores the signal cannot
#: turn cleanup (often on a shutdown path) into a hang.
REAP_TIMEOUT_SECS: float = 10

#: How long a timed-out run waits for its killed tree's last output.
_POST_KILL_DRAIN_SECS: float = 5

#: The stdlib's own ``subprocess.run``, bound at import, so a caller's test stub for
#: ``subprocess.run`` does not answer a helper's spawn.
_STDLIB_RUN = subprocess.run

#: Toolhelp lists every process on the host; an incomplete snapshot cannot prove a tree
#: empty, so a larger one is refused.
_WINDOWS_SNAPSHOT_LIMIT = 65536


# ── descendants ──


def _descendants_from_parent_map(root_pid: int, parent_map: dict[int, int]) -> list[int]:
    """A breadth-first descendant list from a ``pid -> ppid`` snapshot, siblings ascending."""
    result: list[int] = []
    frontier = [root_pid]
    seen = {root_pid}
    while frontier:
        parents = set(frontier)
        frontier = []
        for child_pid, parent_pid in sorted(parent_map.items()):
            if parent_pid in parents and child_pid not in seen:
                seen.add(child_pid)
                result.append(child_pid)
                frontier.append(child_pid)
    return result


def _posix_process_parent_map() -> dict[int, int]:
    """``pid -> ppid`` from one trusted ``ps`` snapshot; ``{}`` when it cannot be read.

    ``ps`` is resolved from the fixed system folders, never ``PATH``. A malformed row is
    skipped, never fatal.
    """
    if IS_WINDOWS:
        return {}
    ps_bin = trusted_system_bin("ps")
    if ps_bin is None:
        return {}
    try:
        output = subprocess.check_output(
            [ps_bin, "-A", "-o", "pid=", "-o", "ppid="],
            timeout=5,
            stderr=subprocess.DEVNULL,
        ).decode(errors="replace")
    except (OSError, subprocess.SubprocessError):
        return {}
    parents: dict[int, int] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            process_pid = int(parts[0])
            parent_pid = int(parts[1])
        except ValueError:
            continue
        if process_pid <= 0 or parent_pid < 0:
            continue
        parents[process_pid] = parent_pid
    return parents


def _windows_process_parent_map() -> dict[int, int]:  # pragma: no cover - Windows
    """One Toolhelp ``pid -> ppid`` snapshot; raises ``OSError`` when enumeration fails."""
    if not IS_WINDOWS:
        return {}
    try:
        th32cs_snapprocess = 0x00000002
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        entry_ptr = ctypes.POINTER(ProcessEntry32)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32First.argtypes = [wintypes.HANDLE, entry_ptr]
        kernel32.Process32First.restype = wintypes.BOOL
        kernel32.Process32Next.argtypes = [wintypes.HANDLE, entry_ptr]
        kernel32.Process32Next.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        set_last_error = getattr(kernel32, "SetLastError", None)
        get_last_error = getattr(kernel32, "GetLastError", None)
        snapshot = kernel32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            raise OSError("Windows process snapshot creation failed")
        try:
            entry = ProcessEntry32()
            entry.dwSize = ctypes.sizeof(ProcessEntry32)
            if not kernel32.Process32First(snapshot, ctypes.byref(entry)):
                raise OSError("Windows first process enumeration failed")
            result: dict[int, int] = {}
            while True:
                if len(result) >= _WINDOWS_SNAPSHOT_LIMIT:
                    raise OSError("Windows process snapshot capacity exceeded")
                result[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                if callable(set_last_error):
                    set_last_error(0)
                if not kernel32.Process32Next(snapshot, ctypes.byref(entry)):
                    error = (
                        int(get_last_error()) if callable(get_last_error) else windows_last_error()
                    )
                    if error not in (0, 18):  # ERROR_NO_MORE_FILES
                        raise OSError(error, "Windows process enumeration failed")
                    return result
        finally:
            kernel32.CloseHandle(snapshot)
    except OSError:
        raise
    except Exception as exc:
        raise OSError("Windows process enumeration failed") from exc


def process_descendants(pid: int) -> list[int]:
    """*pid*'s descendants, breadth-first, from ONE snapshot of the process table.

    Take it BEFORE killing anything: a kill reparents the survivors to init and erases
    the parent links that identify them, so a snapshot after the kill cannot find the
    processes that still need stopping. Best effort: a pid that is not an ``int`` above
    1, or a table that cannot be read, answers ``[]``, so the caller's primary kill
    still runs.
    """
    if type(pid) is not int or pid <= 1:
        return []
    try:
        parent_map = _windows_process_parent_map() if IS_WINDOWS else _posix_process_parent_map()
    except Exception:  # noqa: BLE001 - introspection must never break a kill path
        return []
    return _descendants_from_parent_map(pid, parent_map)


# ── kills ──


def _raise_taskkill_error(pid: int, rc: int, stderr: bytes) -> None:
    """Raise the POSIX-shaped error for a ``taskkill`` exit code.

    128 is "not found" (``ProcessLookupError``), 1 and 5 "access denied"
    (``PermissionError``), anything else ``OSError``, so ``except`` clauses written for
    POSIX fire on Windows too.
    """
    msg = (stderr or b"").decode("utf-8", "replace").strip() or f"taskkill rc={rc}"
    exc: OSError
    if rc == 128:
        exc = ProcessLookupError(f"[taskkill rc=128] {msg}")
    elif rc in (1, 5):
        exc = PermissionError(f"[taskkill rc={rc}] {msg}")
    else:
        exc = OSError(f"[taskkill rc={rc}] {msg}")
    exc.taskkill_exit = rc  # type: ignore[attr-defined]
    raise exc


def kill_process_tree(pid: int, sig: int = SIGTERM, *, timeout: float = 5) -> bool:
    """Signal *pid*'s process group (POSIX) or end its tree (Windows); ``True`` on success.

    POSIX: ``os.killpg(os.getpgid(pid), sig)``, letting ``ProcessLookupError`` and the
    other ``OSError``\\ s propagate. The broadcast guard: ``killpg(1, sig)`` is
    ``kill(-1, sig)``, a signal to every process this user owns, so a pid that is not an
    ``int`` or is <= 1 raises ``ValueError``, and a group id <= 1 or this process's own
    group degrades to a pid-scoped ``os.kill`` of *pid* alone.

    Windows: ``taskkill /T /F`` from the fixed system folder (never ``PATH``), bounded by
    *timeout*; a non-zero exit raises the POSIX-shaped error, and a run past *timeout*
    raises ``TimeoutError``.
    """
    if IS_POSIX:
        if type(pid) is not int or pid <= 1:
            raise ValueError(f"kill_process_tree: refusing non-int/reserved pid {pid!r}")
        pgid = os.getpgid(pid)
        if pgid <= 1 or pgid == own_pgid():
            logger.error(
                "kill_process_tree: refusing broadcast/self pgid %d for pid %d; "
                "falling back to pid-scoped kill",
                pgid,
                pid,
            )
            os.kill(pid, sig)
            return True
        os.killpg(pgid, sig)
        return True
    taskkill_bin = trusted_system_bin("taskkill")
    if taskkill_bin is None:
        raise OSError("taskkill not found in the trusted system directories")
    try:
        r = subprocess.run(
            [taskkill_bin, "/T", "/F", "/PID", str(pid)],
            check=False,
            capture_output=True,
            timeout=timeout,
            creationflags=SUBPROCESS_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"taskkill /T did not finish within {timeout:g}s") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"taskkill /T invocation failed: {exc}") from exc
    if r.returncode != 0:
        _raise_taskkill_error(pid, r.returncode, r.stderr or r.stdout)
    return True


async def kill_process_tree_async(pid: int, sig: int = SIGTERM) -> bool:
    """:func:`kill_process_tree` for an event loop: inline on POSIX, ``taskkill`` off it."""
    if IS_POSIX:
        return kill_process_tree(pid, sig)
    return await asyncio.to_thread(kill_process_tree, pid, sig)


def _shares_own_process_group(pid: int) -> bool:
    """True when *pid* runs in this process's own group (spawned without a new session).

    Such a child has no tree of its own to signal. Every probe failure answers
    ``False``: the tree kill it gates is best effort and keeps its own guard.
    """
    if not IS_POSIX:
        return False
    try:
        return os.getpgid(pid) == own_pgid()
    except Exception:
        return False


async def _run_cleanup_shielded(coro: Coroutine[Any, Any, None]) -> None:
    """Run a kill-and-reap *coro* to the end even when the caller is cancelled.

    A cancellation, or a repeated one, landing mid-cleanup must not abandon the kill or
    leave the child unreaped. It is absorbed until the cleanup has finished and then
    raised once, as ``CancelledError``: an error the cleanup itself met (a
    ``ProcessLookupError`` from a child that already exited) never takes its place.
    """
    cleanup = asyncio.ensure_future(coro)
    cancelled = False
    while True:
        try:
            await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError:
            cancelled = True
            if cleanup.done():
                break
    if cancelled:
        raise asyncio.CancelledError


async def kill_and_reap(proc: asyncio.subprocess.Process, *, timeout: float | None = None) -> None:
    """Kill *proc* and its descendants, then wait for it under a bound. Never raises
    except to re-deliver a cancellation.

    The cleanup for a PIPE-stdio child whose ``communicate()`` was abandoned on a
    timeout or a cancellation. Spawn it with ``start_new_session=True`` (POSIX) so its
    descendants share its group; Windows ends the whole tree with ``taskkill /T``.

    * The group is signalled only while asyncio has not reaped the child
      (``proc.returncode is None``): once reaped its pid may name an unrelated process.
    * A child in this process's own group is not group-killed; the pid-scoped
      ``proc.kill()`` covers it.
    * ``proc.kill()`` runs only when the tree kill did not, since after a successful
      group SIGKILL it would race asyncio's child watcher for the reap.
    * The reap is ``communicate()``, which drains the pipes (a killed child blocked on a
      full pipe would hang a bare ``wait()``), bounded by *timeout* (default
      :data:`REAP_TIMEOUT_SECS`).
    * Every step is best effort, and the whole runs shielded: a cancellation of the
      caller is re-delivered once the cleanup has finished, never replaced by an error
      from the kill.
    """

    async def _cleanup() -> None:
        tree_killed = False
        if proc.returncode is None and not _shares_own_process_group(proc.pid):
            with contextlib.suppress(Exception):
                await kill_process_tree_async(proc.pid, SIGKILL)
                tree_killed = True
        if not tree_killed:
            with contextlib.suppress(Exception):
                proc.kill()
        with contextlib.suppress(Exception, asyncio.TimeoutError):
            await asyncio.wait_for(
                proc.communicate(),
                timeout=REAP_TIMEOUT_SECS if timeout is None else timeout,
            )

    await _run_cleanup_shielded(_cleanup())


def kill_popen_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill a ``Popen`` child started in its own group, and its descendants; never raises.

    The group is signalled only while *proc* is unreaped (its pid, also its group id,
    cannot be reused before ``waitpid``); POSIX refuses a group id <= 1 or this
    process's own. The direct ``kill`` after it covers a tree walk that failed.
    """
    if proc.returncode is None:
        if IS_POSIX:
            pgid = proc.pid
            if type(pgid) is int and pgid > 1 and pgid != own_pgid():
                with contextlib.suppress(OSError):
                    os.killpg(pgid, SIGKILL)
        else:
            with contextlib.suppress(Exception):
                kill_process_tree(proc.pid)
    with contextlib.suppress(OSError):
        proc.kill()


def run_killing_tree_on_timeout(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """The stdlib's ``subprocess.run``, except that a timeout also ends the child's tree.

    CPython's Windows timeout kills only the direct child and then waits, unbounded, for
    a descendant that holds the pipes (the real ``git.exe`` behind Git for Windows'
    ``cmd\\git.exe``); its POSIX timeout leaves a ``start_new_session`` child's group
    running. Here, on Windows with a piped output, or on POSIX with
    ``start_new_session=True``, a timeout kills the tree (:func:`kill_popen_tree`),
    drains what was written for a short bound, and raises the stdlib's
    ``TimeoutExpired``. Otherwise it IS the stdlib's ``run``, bound at import.
    """
    timeout = kwargs.get("timeout")
    capture_output = kwargs.get("capture_output", False)
    piped = capture_output or subprocess.PIPE in (kwargs.get("stdout"), kwargs.get("stderr"))
    own_group = IS_POSIX and bool(kwargs.get("start_new_session"))
    tree_arm = (IS_WINDOWS and piped) or own_group
    if not tree_arm or timeout is None:
        return _STDLIB_RUN(args, **kwargs)
    del kwargs["timeout"]
    stdin_input = kwargs.pop("input", None)
    check = kwargs.pop("check", False)
    kwargs.pop("capture_output", None)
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
            logger.warning(
                "run_killing_tree_on_timeout: output of pid %s not drained within %ss "
                "after its tree was killed",
                proc.pid,
                _POST_KILL_DRAIN_SECS,
            )
        except ValueError as undecodable:
            # Text mode, and the kill cut a character in half: the caller still gets the
            # timeout, with the output captured before it.
            logger.warning(
                "run_killing_tree_on_timeout: output of pid %s not decoded after its tree "
                "was killed: %s",
                proc.pid,
                undecodable,
            )
        proc.poll()
        raise
    except BaseException:
        kill_popen_tree(proc)
        # Reap the killed child before the interrupt goes on, bounded, so it does not
        # stay a zombie in the app until a later subprocess call collects it.
        with contextlib.suppress(Exception):
            proc.wait(timeout=_POST_KILL_DRAIN_SECS)
        raise
    retcode = proc.wait()
    if check and retcode:
        raise subprocess.CalledProcessError(retcode, proc.args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(proc.args, retcode, stdout, stderr)
