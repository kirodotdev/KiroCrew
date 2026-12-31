"""The processes a stopped KAS background job may have left running in a session of their own.

KAS stops a job by signalling the process group of its command. A process the command
put in a session of its own (``setsid``, or a double fork through one) is in another
group, so it outlives the stop while KAS still answers ``confirmed: true``. Kiro Crew
stops none of them: a command that detaches a process may mean it to stay (a server),
and nothing tells Kiro Crew which job started it. It says that one is left instead.

What counts as left (:func:`find_left`), read from ``/proc`` on Linux only:

* the process belongs to the gateway's user and has not finished running;
* its environment carries ``KIRO_SESSION_ID=<the job's session>``, which KAS puts in
  the commands it runs for that session (and a child inherits), and no
  ``KIROCREW_HOOK_EVENT``: Kiro Crew sets the session id on its own hook processes
  too (``hook_runtime.script_hooks``), and those are not the job's;
* it is outside the engine's process tree, where a still running command's own
  processes are; a stopped command's detached child has been reparented out of it;
* it started no earlier than the job's command did (:func:`job_call_start`), so a
  server an earlier job or turn left is not named again.

A process another command of the same chat detached while the job ran meets all four
and is named too: the answer says "may", and over-reporting is the safe side.

Off Linux nothing is read and callers keep the engine's answer (:func:`find_left`
answers None). On Linux a check that cannot run answers ``checked=False``, and a
caller then claims no confirmed stop.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew import platform_compat

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.background_tasks import BackgroundTask, BackgroundTaskStore

logger = logging.getLogger(__name__)

#: The variable KAS sets on the commands it runs to the ACP id of the session.
SESSION_ENV = "KIRO_SESSION_ID"

#: Set on every hook process Kiro Crew starts (``hook_runtime.script_hooks``), which
#: carries the session id as well; such a process is Kiro Crew's own, never a job's.
_HOOK_ENV_PREFIX = b"KIROCREW_HOOK_EVENT="

#: KAS moves a call still running after this long to the background, and names that
#: moment as the job's start: its command started this much earlier.
KAS_AUTO_MOVE_SECS = 60.0

#: A process start read from ``/proc`` and a job start read from the engine's clock
#: may differ by this much; a process this close before the job's start is named.
_START_SLACK_SECS = 1.0

#: Most processes one answer names; the count says how many there were.
MAX_NAMED = 10
_CMD_MAX = 64


class Leftover(NamedTuple):
    """One process left running: its pid, its program (not arguments), when it started (epoch s)."""

    pid: int
    cmd: str
    started: float


class LeftCheck(NamedTuple):
    """What :func:`find_left` found: whether it could look, and what is left."""

    checked: bool
    left: tuple[Leftover, ...] = ()

    def since(self, started: float | None) -> "LeftCheck":
        """This check narrowed to the processes that started at or after *started*."""
        if not self.checked or started is None:
            return LeftCheck(False) if self.checked else self
        floor = started - _START_SLACK_SECS
        return LeftCheck(True, tuple(p for p in self.left if p.started >= floor))


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def job_call_start(store: "BackgroundTaskStore", task: "BackgroundTask") -> float | None:
    """When *task*'s command began, in epoch seconds; None when nothing says.

    The earliest of what is known: the end KAS reported (its ``durationMs`` counts from
    the call's start), a person's move (``background_job_moves``), the start of the
    call Kiro Crew saw. Only when none is known, use KAS's job start less
    :data:`KAS_AUTO_MOVE_SECS` (KAS names the move as the start).
    """
    from kiro_crew.agent_sdk import background_job_moves

    starts: list[float] = []
    ended = _epoch(task.ended_at)
    if ended is not None and task.duration_ms is not None:
        starts.append(ended - task.duration_ms / 1000.0)
    move = background_job_moves.move_of(store, task)
    if move is not None and move.began is not None:
        starts.append(move.began)
    seen = store.calls_running.get(task.tool_call_id or "")
    if seen is not None:
        starts.append(seen)
    if starts:
        return min(starts)
    moved = _epoch(task.started_at)
    return moved - KAS_AUTO_MOVE_SECS if moved is not None else None


def engine_pid(provider: Any) -> int | None:
    """The pid of the engine process that runs *provider*'s session, or None."""
    from kiro_crew.agent_sdk.background_tasks import _session_client

    try:
        client = _session_client(provider)
        pid = getattr(getattr(client, "_runtime", None), "pid", None)
    except Exception:  # noqa: BLE001 -- unknown: no tree is left out
        return None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 else None


def checks_here() -> bool:
    """Whether this host reads what a job left (Linux only)."""
    return platform_compat.IS_LINUX


def find_left(
    session_id: str,
    since: float | None,
    engine: int | None,
    *,
    proc_root: Path | None = None,
) -> LeftCheck | None:
    """The processes of *session_id* left running outside the engine *engine*'s tree.

    None off Linux (and with no *proc_root* fixture). ``checked=False`` when *since* or
    the process table is unknown. Never raises.
    """
    if proc_root is None and not checks_here():
        return None
    if not session_id or since is None:
        return LeftCheck(False)
    try:
        return _scan(session_id, engine, proc_root or Path("/proc")).since(since)
    except Exception:  # noqa: BLE001 -- unknown: the caller claims nothing
        logger.warning("background job: could not read what its stop left", exc_info=True)
        return LeftCheck(False)


def check_jobs(
    provider: Any,
    session_id: str,
    tasks: "Iterable[BackgroundTask]",
    *,
    proc_root: Path | None = None,
) -> "dict[str, LeftCheck] | None":
    """:func:`find_left` for each of *tasks* of *session_id*, from one read of ``/proc``.

    Keyed by job id. None off Linux. Blocking: call it off the event loop.
    """
    from kiro_crew.agent_sdk import background_tasks as bt

    jobs = list(tasks)
    starts = {t.id: job_call_start(bt.STORE, t) for t in jobs}
    known = [s for s in starts.values() if s is not None]
    found = find_left(
        session_id, min(known) if known else None, engine_pid(provider), proc_root=proc_root
    )
    if found is None:
        return None
    return {job_id: found.since(start) for job_id, start in starts.items()}


def _pids(proc_root: Path) -> Iterable[int]:
    for entry in os.scandir(proc_root):
        if entry.name.isdigit():
            yield int(entry.name)


def _scan(session_id: str, engine: int | None, proc_root: Path) -> LeftCheck:
    marker = f"{SESSION_ENV}={session_id}".encode()
    # The gateway's own user, from its own /proc entry (Linux only, as the scan is).
    uid = Path("/proc/self").stat().st_uid
    parents: dict[int, int] = {}
    found: list[tuple[int, int]] = []
    for pid in _pids(proc_root):
        stat = platform_compat.read_proc_stat(pid, proc_root=proc_root)
        if stat is None or stat.ppid is None:
            continue
        parents[pid] = stat.ppid
        if stat.state in ("Z", "X", "x") or stat.start_ticks is None:
            continue
        try:
            if (proc_root / str(pid)).stat().st_uid != uid:
                continue
            environ = (proc_root / str(pid) / "environ").read_bytes()
        except OSError:  # gone, or not the gateway's to read
            continue
        entries = environ.split(b"\0")
        if marker in entries and not any(e.startswith(_HOOK_ENV_PREFIX) for e in entries):
            found.append((pid, stat.start_ticks))
    if not parents:
        return LeftCheck(False)
    in_tree = _tree(engine, parents)
    now = time.time()
    left: list[Leftover] = []
    for pid, ticks in sorted(found):
        if pid in in_tree:
            continue
        name = _program(proc_root, pid, ticks)
        if name is None:  # the process exited before its program could be read
            continue
        age = platform_compat.process_age_secs(ticks)
        if age is None:
            return LeftCheck(False)
        left.append(Leftover(pid, name, now - age))
    return LeftCheck(True, tuple(left))


def _tree(root: int | None, parents: dict[int, int]) -> set[int]:
    """*root* and every process under it in *parents*; empty for no root."""
    if root is None or root not in parents:
        return set()
    children: dict[int, list[int]] = {}
    for pid, ppid in parents.items():
        children.setdefault(ppid, []).append(pid)
    tree, todo = {root}, [root]
    while todo:
        for child in children.get(todo.pop(), ()):
            if child not in tree:
                tree.add(child)
                todo.append(child)
    return tree


def _program(proc_root: Path, pid: int, start_ticks: int) -> str | None:
    """The executable basename, never the command line, which may hold credentials."""
    from kiro_crew.agent_sdk import background_tasks as bt

    try:
        target = os.readlink(proc_root / str(pid) / "exe")
    except OSError:
        stat = platform_compat.read_proc_stat(pid, proc_root=proc_root)
        if stat is None or stat.state in ("Z", "X", "x") or stat.start_ticks != start_ticks:
            return None
        return ""
    name = os.path.basename(target.removesuffix(" (deleted)"))
    return bt.one_line(name, _CMD_MAX)


def to_wire(left: Iterable[Leftover]) -> list[dict[str, Any]]:
    """The processes as an answer lists them, at most :data:`MAX_NAMED`."""
    return [{"pid": p.pid, "cmd": p.cmd} for p in list(left)[:MAX_NAMED]]


def wire_fields(left: tuple[Leftover, ...]) -> dict[str, Any]:
    """The bounded process list together with its full count."""
    return {"left_running": to_wire(left), "left_running_total": len(left)}


def named(left: tuple[Leftover, ...]) -> str:
    """*left* in a sentence: ``pid 12 (sleep), pid 14 (python3)``."""
    shown = ", ".join(f"pid {p.pid}" + (f" ({p.cmd})" if p.cmd else "") for p in left[:MAX_NAMED])
    more = len(left) - MAX_NAMED
    return f"{shown} and {more} more" if more > 0 else shown


__all__ = [
    "KAS_AUTO_MOVE_SECS",
    "LeftCheck",
    "Leftover",
    "MAX_NAMED",
    "SESSION_ENV",
    "check_jobs",
    "checks_here",
    "engine_pid",
    "find_left",
    "job_call_start",
    "named",
    "to_wire",
    "wire_fields",
]
