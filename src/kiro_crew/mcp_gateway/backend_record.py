"""The out-of-band record of a gatewayd's pooled backends, and its reap.

Pooled backends are session leaders (``start_new_session=True``), so they
outlive a ``gatewayd`` that dies without draining them. The daemon therefore
publishes its live backends beside its socket in ``<socket>.backends`` as its
pool changes, and whoever finds that record left behind by a dead generation reaps
it: the supervising manager after it force-kills a wedged daemon, and the next
daemon at boot once it holds the singleton lock -- which is what covers a crash,
an OOM-kill or an outside SIGKILL, where no supervisor ever kills anything.

One line per backend: ``<pid> <start-id>``, the start id being
:func:`platform_compat.get_process_start_id` read once right after spawn
(``Backend.start_id``). A reap signals a recorded pid only while the live process under
that pid still carries the same start id, so a pid recycled onto an unrelated
process (or its group) is never signalled. A line with no start id -- the bare
``<pid>`` a daemon from before this format wrote -- is unknown identity and is
left alone rather than killed.

A per-chat copy's line carries a third field, the name of the copy's own scope
unit (``kirocrew-pc-<16 hex>.scope``, ``per_chat_copy.wrap_argv_for_copy``). A
reap stops that unit (``per_chat_copy.stop_scope``) whatever became of the
recorded pid: a browser the copy's server started in a session of its own is
outside the copy's process group and outlives it, never its scope. The unit is
its own identity: a random name only the gatewayd that wrote this record gave a
scope, under this socket, so for a record nobody else changed a reap stops no
other gatewayd's copy, no engine's scope and nothing of another home. The reap
checks the name's shape only, and a chat's sandbox can write this file: a
rewritten row can name any same-user copy-shaped unit, which a same-user process
can already stop, and whose processes it can already signal, itself. With the
runtime fabric on the daemon's one record writer (``daemon/sweepers._backend_record_writer``,
through :func:`write_loop`) also writes the copies' units, and a copy's start asks it
for a write and waits for it (:func:`publish`) before its scope exists, so a gatewayd
that dies at any point after leaves the unit on disk; a copy whose write failed is not
started. Known limit: a
unit whose stop fails at a reap is logged by name at warning and not tried
again (the record is removed), and a live gatewayd does not retry a failed stop
either; the unit is only written on, for a later gatewayd's boot reap.
"""

from __future__ import annotations

import asyncio
import contextlib
import glob
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Optional

from kiro_crew import atomic_write, platform_compat, process_identity
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger(__name__)


def record_path(socket_path: str | Path) -> Path:
    """Where the daemon serving *socket_path* records its backends."""
    return Path(f"{socket_path}.backends")


def detach(path: Path) -> list[Path]:
    """Move a dead generation's record out of the record writer's way, unread.

    The record writer writes *path* afresh, so a boot reap that has not
    finished by then would lose the list it is working from. The record is
    therefore RENAMED (``atomic_write.replace_with_retry``, atomic, no bytes
    rewritten) to a name of its own, ``<path>.reaping.<pid>.<ns>``, and the
    kills run off the startup path. On Windows the rename is retried through
    the brief window in which another handle (a scanner, an inherited handle)
    holds the record open; the caller runs this in a worker thread, where that
    retry applies. Nothing here writes file contents, so no failure can
    truncate a record: a rename that fails leaves *path* exactly as it was. Every
    ``.reaping.*`` file present is returned, so one an interrupted earlier boot
    left behind is reaped again rather than forgotten.
    """
    if path.exists():
        target = path.with_name(f"{path.name}.reaping.{os.getpid()}.{time.time_ns()}")
        # Propagates. A record that cannot be moved aside is still at the path
        # this daemon's record writer writes and its clean shutdown unlinks, so a
        # daemon that went on to serve would destroy the only list of the
        # previous generation's backends. The caller refuses to start instead.
        atomic_write.replace_with_retry(path, target)
    try:
        return sorted(path.parent.glob(f"{glob.escape(path.name)}.reaping.*"))
    except OSError:
        return []


async def reap_all(paths: Iterable[Path], *, reason: str) -> int:
    """:func:`reap` each of *paths* in turn; the total trees signalled."""
    killed = 0
    for one in paths:
        killed += await reap(one, reason=reason)
    return killed


#: A copy's scope unit as :func:`per_chat_copy.wrap_argv_for_copy` names it; any other
#: third field is ignored, so a reap never stops a unit it did not name.
_COPY_UNIT = re.compile(r"\Akirocrew-pc-[0-9a-f]{16}\.scope\Z")
#: The record and the pool :func:`publish` asks the writer for (``set_target``).
_TARGET: dict[str, Any] = {}
#: The running :func:`write_loop` task (``task``), ``ended`` once it has ended for the
#: current target, and the asks it has not answered yet.
_WRITER: dict[str, Any] = {}
_ASKS: list["asyncio.Future[bool]"] = []
#: Longest :func:`publish` waits in all, for a writer that has not started yet and
#: then for its answer, before it reads as not written; past this the copy is refused.
PUBLISH_WAIT_SECS = 10.0


def render(
    identities: Iterable[tuple[int, Optional[str]]],
    scopes: Iterable[tuple[int, Optional[str], str]] = (),
) -> str:
    """Render the record for ``(pid, start_id)`` pairs.

    The start id is the one each backend captured at spawn
    (``Backend.start_id``), never read here: a read at write time can meet a
    backend that has since exited and had its pid recycled, and would publish
    the stranger's identity as the backend's. A pair with no start id is
    written as a bare pid and will therefore never be reaped from this record.
    """
    # One line per unit, never keyed by pid: the unit names the copy on its own,
    # so two copies still starting (both pid 0) and a start id that differs or is
    # unknown each keep their unit on the record.
    pending = list(scopes)
    lines = []
    for pid, start in identities:
        match = next((s for s in pending if start and s[0] == pid and s[1] == start), None)
        if match is not None:
            pending.remove(match)
            lines.append(f"{pid} {start} {match[2]}")
        else:
            lines.append(f"{pid} {start}" if start else str(pid))
    # A copy not in the pool yet, or whose identity the pool does not confirm, is
    # recorded by its unit alone as ``- - <unit>``, which :func:`parse` drops and
    # :func:`parse_units` reads, so its scope is on disk before systemd-run makes it.
    lines.extend(f"- - {unit}" for _pid, _start, unit in pending)
    return "\n".join(lines)


def render_units(units: Iterable[str]) -> str:
    """A record of copy scope units alone (``- - <unit>`` each), for a reap to stop."""
    return "\n".join(f"- - {unit}" for unit in units)


def parse_units(raw: str) -> list[str]:
    """The copy scope units the record names, in its order (a third field only).

    A third field that is not a copy's unit name is skipped and logged: the reap
    stops nothing it did not name.
    """
    units = []
    skipped = 0
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        if _COPY_UNIT.match(fields[2]):
            units.append(fields[2])
        else:
            skipped += 1
    if skipped:
        logger.warning(
            "mcp-gateway: skipped %d backend record row(s) whose third field is not a "
            "per-chat copy's scope unit",
            skipped,
        )
    return units


def set_target(path: Optional[Path], pool: Any) -> None:
    """Where :func:`publish` writes this daemon's record, and the pool it lists."""
    if path is None:
        _TARGET.clear()
    else:
        _TARGET.update(path=path, pool=pool)
        _WRITER.pop("ended", None)


async def publish() -> bool:
    """Ask the record writer to write this daemon's record now, and wait for it.

    ``True`` once a record that names every copy's scope unit live at the ask is on
    disk. ``False``, so the copy is not started, at once with no target or once the
    writer has ended, and after a failed write, a writer that ended before it
    answered, or no answer within :data:`PUBLISH_WAIT_SECS`. A writer that has not
    started yet (``run_gatewayd`` starts it after the front) answers the ask when it
    does, inside that one bound. Runtime Fabric only.
    """
    pool: Any = _TARGET.get("pool")
    if _TARGET.get("path") is None or _WRITER.get("ended") or not runtime_fabric_on():
        return False
    answer: "asyncio.Future[bool]" = asyncio.get_running_loop().create_future()
    _ASKS.append(answer)
    pool.live_set_changed.set()
    try:
        return await asyncio.wait_for(asyncio.shield(answer), PUBLISH_WAIT_SECS)
    except asyncio.TimeoutError:
        return False
    finally:
        if answer in _ASKS:
            _ASKS.remove(answer)


def _answer(asks: list["asyncio.Future[bool]"], ok: bool) -> None:
    for ask in asks:
        if not ask.done():
            ask.set_result(ok)


async def write_loop(
    pool: Any, path: Path, interval: float, write: Optional[Callable[[Path, str], Any]] = None
) -> None:
    """``sweepers._backend_record_writer`` with the runtime fabric on: main's loop, and
    the record also names each per-chat copy's scope unit, and every :func:`publish`
    asked before a write is answered by it. Each ask left when the loop ends is
    answered ``False``, so no copy start waits on a writer that is gone. *write* is
    the writer's own ``atomic_write``, so a patch of it reaches both modes."""
    from kiro_crew.atomic_write import atomic_write  # noqa: PLC0415 -- on only
    from kiro_crew.mcp_gateway import per_chat_copy  # noqa: PLC0415 -- on only

    write = write or atomic_write
    written: Optional[str] = None
    _WRITER["task"] = asyncio.current_task()
    asks: list["asyncio.Future[bool]"] = []
    try:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(pool.live_set_changed.wait(), timeout=interval)
            pool.live_set_changed.clear()
            asks, _ASKS[:] = list(_ASKS), []
            record = render(pool.live_backend_identities(), per_chat_copy.live_scopes())
            if record != written:
                # RuntimeError: no thread could be started; the next pass tries again.
                with contextlib.suppress(OSError, RuntimeError):
                    await asyncio.to_thread(write, path, record)
                    written = record
            _answer(asks, record == written)
    except asyncio.CancelledError:
        pass
    finally:
        _WRITER.pop("task", None)
        _WRITER["ended"] = True
        _answer(asks + _ASKS, False)


def parse(raw: str) -> list[tuple[int, Optional[str]]]:
    """``(pid, start_id)`` per line; ``start_id`` is ``None`` on a bare pid.

    Junk lines and pids that are not ``> 1`` are dropped: pid 1 and the
    broadcast values are never anyone's backend.
    """
    records: list[tuple[int, Optional[str]]] = []
    for line in raw.splitlines():
        fields = line.split()
        if not fields:
            continue
        try:
            pid = int(fields[0])
        except ValueError:
            continue
        if pid <= 1:
            continue
        records.append((pid, fields[1] if len(fields) > 1 else None))
    return records


async def _kill_pinned(pid: int, recorded: str) -> str:
    """SIGKILL *pid*'s tree only while it is still the process *recorded* names.

    The repository's own identity-pinned kills, not a compare followed by a
    pid-addressed kill: on POSIX :func:`process_identity.isolated_group_of`
    reads the start id on both sides of the group lookup and the group is then
    signalled by id; on Windows :func:`platform_compat.kill_process_tree_pinned`
    holds the verified handle across the terminate, so the pid ``taskkill``
    resolves cannot have been recycled in between. SIGKILL because a wrapper that
    ignores stdin EOF commonly ignores SIGTERM too.

    Returns the outcome: ``killed``; ``refused:<exception class>`` when the kill
    raised; ``not_found`` when the kill or a fresh identity read finds nothing
    under *pid*; otherwise, from that read, ``identity_mismatch`` (another
    process) or ``unconfirmed`` (the pid still reads as the recorded process,
    but no kill of its tree was confirmed).
    """
    try:
        if platform_compat.IS_WINDOWS:
            signalled = await asyncio.to_thread(
                platform_compat.kill_process_tree_pinned, pid, recorded, platform_compat.SIGKILL
            )
        else:
            pgid = process_identity.isolated_group_of(pid, recorded)
            signalled = pgid is not None and platform_compat.kill_process_group(
                pgid, platform_compat.SIGKILL
            )
    except ProcessLookupError:
        return "not_found"
    except (OSError, ValueError) as exc:
        return f"refused:{type(exc).__name__}"
    if signalled:
        return "killed"
    current = platform_compat.get_process_start_id(pid)
    if current is None:
        return "not_found"
    return "unconfirmed" if current == recorded else "identity_mismatch"


#: Copy scopes stopped at once: each waits on a ``systemctl`` child, up to its bound.
_SCOPE_STOPS_AT_ONCE = 16


async def _stop_scopes(units: list[str], stop: Callable[[str], Awaitable[bool]]) -> list[bool]:
    """Whether each of *units* is gone, stopped side by side: a start waits for them all."""
    room = asyncio.Semaphore(_SCOPE_STOPS_AT_ONCE)

    async def one(unit: str) -> bool:
        async with room:
            return await stop(unit)

    return list(await asyncio.gather(*(one(unit) for unit in units)))


def _scope_absent(unit: str) -> bool:
    """Whether systemd says it knows no *unit*, as for a scope that emptied by itself.

    Anything short of that answer (no user manager, a failed query) leaves the unit
    owed: the rule ``per_chat_copy.stop_scope`` goes by with the fabric on.
    """
    systemctl = platform_compat.trusted_system_bin_quiet("systemctl")
    if systemctl is None:
        return False
    try:
        out = subprocess.run(
            [systemctl, "--user", "show", "-p", "LoadState", "--value", unit],
            capture_output=True,
            timeout=5,
            **UTF8_TEXT,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and out.stdout.strip() == "not-found"


def _keep_units(path: Path, units: list[str]) -> bool:
    """Leave *units* on a record of their own for the next start's :func:`detach`; whether kept.

    A scope whose stop failed (no user manager yet) still runs what the copy started,
    and its unit name is the only way back to it.
    """
    from kiro_crew.atomic_write import atomic_write  # noqa: PLC0415 -- a failed stop only

    base = path.name.partition(".reaping.")[0]
    stamp = time.time_ns()
    # Never *path* itself, which :func:`reap` removes next: on Windows the clock stands
    # still for up to 16 ms, so the stamp can be the one the detached record has.
    while (kept := path.with_name(f"{base}.reaping.{os.getpid()}.{stamp}")).exists():
        stamp += 1
    try:
        atomic_write(kept, render_units(units))
    except OSError:
        return False
    logger.warning("mcp-gateway: copy scope(s) not stopped, kept for the next start: %s", units)
    return True


async def reap(path: Path, *, reason: str) -> int:
    """SIGKILL the process tree of every identity-confirmed backend in *path*.

    Best-effort and never raises. The record is removed afterwards whatever
    happened to each entry: it describes a generation that is gone, and leaving
    it would only let a later reap read it again. On Windows the trees are
    stopped together, as many at a time as the loop's default executor runs,
    not one after another: each stop is a tree walk on a worker thread. A reap
    of more trees still takes longer, and the gain is smaller for trees of
    several processes. On POSIX each stop is one synchronous group kill, so
    they still run in record order. On Windows, a stop refused for want of a
    cleanup admission, which the stops beside it may have held, is tried once
    more on its own after they have all finished, one entry at a time in record
    order. The summary line lists every entry it did not kill under its outcome,
    in record order, so a backend that may still be running is told apart from
    one the reap found nothing under. Returns how many trees were signalled.
    """
    try:
        raw = await asyncio.to_thread(path.read_text, encoding="utf-8")
    except OSError:
        return 0
    entries = parse(raw)
    pinned = iter(
        await asyncio.gather(
            *(_kill_pinned(pid, recorded) for pid, recorded in entries if recorded is not None)
        )
    )
    killed = 0
    left: dict[str, list[int]] = {}
    for pid, recorded in entries:
        # A line without a start id names no backend this record can vouch for.
        outcome = "no_identity" if recorded is None else next(pinned)
        if recorded is not None and outcome == "refused:WindowsCleanupCapacityError":
            # The stops started beside it may have held the last cleanup
            # admissions; every one of them has finished by now.
            outcome = await _kill_pinned(pid, recorded)
        if outcome == "killed":
            killed += 1
        else:
            left.setdefault(outcome, []).append(pid)
    units: list[str] = []
    stopped = 0
    failed: list[str] = []
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import per_chat_copy  # noqa: PLC0415 -- on only

        units = parse_units(raw)
        gone = await _stop_scopes(units, per_chat_copy.stop_scope)
        stopped = sum(gone)
        failed = [unit for unit, ended in zip(units, gone) if not ended]
    else:
        units = parse_units(raw)  # a dead on daemon's copies; main's records name none
        for unit in units:
            from kiro_crew import session_scope_reap  # noqa: PLC0415 -- main's module

            if await asyncio.to_thread(session_scope_reap._systemctl_stop, unit):
                stopped += 1
            elif not await asyncio.to_thread(_scope_absent, unit):
                failed.append(unit)
    if failed:
        if not await asyncio.to_thread(_keep_units, path, failed):
            return killed  # its own record stays: the only one that names them
        failed = []
    with contextlib.suppress(OSError):
        path.unlink()
    if units:
        logger.warning(
            "mcp-gateway: stopped %d of %d per-chat copy scope(s) from %s (%s); "
            "not stopped and not tried again: %s",
            stopped,
            len(units),
            path,
            reason,
            failed,
        )
    if killed or left:
        logger.warning(
            "mcp-gateway: reaped %d orphaned backend tree(s) from %s (%s); left %d entr(ies): %s",
            killed,
            path,
            reason,
            sum(len(pids) for pids in left.values()),
            " ".join(f"{outcome}={pids}" for outcome, pids in left.items()) or "none",
        )
    return killed
