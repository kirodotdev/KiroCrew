"""The out-of-band record of a gatewayd's pooled backends, and its reap.

Pooled backends are session leaders (``start_new_session=True``), so they
outlive a ``gatewayd`` that dies without draining them. The daemon therefore
publishes its live backends beside its socket in ``<socket>.backends`` on every
heartbeat, and whoever finds that record left behind by a dead generation reaps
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
can already stop, and whose processes it can already signal, itself. The record is also written as soon as a copy
starts (:func:`publish`), not only on the heartbeat, so a gatewayd that dies
within a minute of a copy's start still leaves its unit on disk; a copy whose
write failed is not started. Known limit: a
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
import stat
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from kiro_crew import platform_compat, process_identity
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)


def record_path(socket_path: str | Path) -> Path:
    """Where the daemon serving *socket_path* records its backends."""
    return Path(f"{socket_path}.backends")


def detach(path: Path) -> list[Path]:
    """Move a dead generation's record out of the heartbeat's way, unread.

    The next heartbeat writes *path* afresh, so a boot reap that has not
    finished by then would lose the list it is working from. The record is
    therefore RENAMED (``os.replace``, atomic, no bytes rewritten) to a name of
    its own, ``<path>.reaping.<pid>.<ns>``, and the kills run off the startup
    path. Nothing here writes file contents, so no failure can truncate a
    record: a rename that fails leaves *path* exactly as it was. Every
    ``.reaping.*`` file present is returned, so one an interrupted earlier boot
    left behind is reaped again rather than forgotten.
    """
    if path.exists():
        target = path.with_name(f"{path.name}.reaping.{os.getpid()}.{time.time_ns()}")
        # Propagates. A record that cannot be moved aside is still at the path
        # this daemon's heartbeat writes and its clean shutdown unlinks, so a
        # daemon that went on to serve would destroy the only list of the
        # previous generation's backends. The caller refuses to start instead.
        os.replace(path, target)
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
#: Where this daemon's record is written from outside the heartbeat (:func:`publish`).
_TARGET: dict[str, Any] = {}
_PUBLISH_LOCK: Optional[asyncio.Lock] = None


def render(
    identities: Iterable[tuple[int, Optional[str]]],
    scopes: Iterable[tuple[int, Optional[str], str]] = (),
) -> str:
    """Render the record for ``(pid, start_id)`` pairs.

    The start id is the one each backend captured at spawn
    (``Backend.start_id``), never read here: a read at heartbeat time can meet a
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


def write(path: Path, record: str) -> None:
    """Replace *path* with *record* atomically: a temp file beside it, then a rename.

    The rename is ``atomic_write.replace_with_retry``: ``os.replace`` on POSIX, and
    on Windows the same call retried through a scanner's sharing-violation window.

    The one writer of the record (the heartbeat and a copy start through
    :func:`publish`, a clean stop directly), so a kill mid-write leaves the old
    record or the new one, never an empty or half one. Blocking: off the loop.

    The record keeps its mode, as main's in-place ``write_text`` did: the temp file
    is born at that mode under the umask (never wider), then set to it exactly. An
    absent record gets ``0o666`` under the umask, as ``write_text`` gives. On Windows
    ``os.stat`` reports only the read-only flag, ``os.open`` carries it and
    ``fchmod_safe`` is a no-op.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        try:
            mode: Optional[int] = stat.S_IMODE(os.stat(path).st_mode)
        except FileNotFoundError:
            mode = None
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if mode is not None:
                platform_compat.fchmod_safe(handle.fileno(), mode)
            handle.write(record)
        replace_with_retry(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def set_target(path: Optional[Path], pool: Any) -> None:
    """Where :func:`publish` writes this daemon's record, and the pool it lists."""
    if path is None:
        _TARGET.clear()
    else:
        _TARGET.update(path=path, pool=pool)


async def publish() -> bool:
    """Write this daemon's record now: its live backends and its copies' scope units.

    ``True`` once it is on disk. ``False`` when the write failed, so the old record
    stands, or with no target (before ``run_gatewayd`` sets it, or once a stop
    has cleared it), where nothing is written.
    """
    global _PUBLISH_LOCK
    path, pool = _TARGET.get("path"), _TARGET.get("pool")
    if path is None or pool is None or not runtime_fabric_on():
        return False
    from kiro_crew.mcp_gateway import per_chat_copy  # noqa: PLC0415 -- on only

    if _PUBLISH_LOCK is None:
        _PUBLISH_LOCK = asyncio.Lock()
    async with _PUBLISH_LOCK:
        record = render(pool.live_backend_identities(), per_chat_copy.live_scopes())
        # Held until the thread ends, even when cancelled: an older record written
        # beside a newer publish could otherwise land last. A future, not a task,
        # so no teardown that cancels every task can end this wait early.
        thread = asyncio.get_running_loop().run_in_executor(None, write, path, record)
        cancelled: Optional[BaseException] = None
        while not thread.done():
            try:
                await asyncio.wait((thread,))
            except asyncio.CancelledError as exc:
                cancelled = exc
        failed = thread.exception()
    if cancelled is not None:
        raise cancelled
    if failed is not None and not isinstance(failed, OSError):
        raise failed
    return failed is None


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


async def reap(path: Path, *, reason: str) -> int:
    """SIGKILL the process tree of every identity-confirmed backend in *path*.

    Best-effort and never raises. The record is removed afterwards whatever
    happened to each entry: it describes a generation that is gone, and leaving
    it would only let a later reap read it again. The summary line lists every
    entry it did not kill under its outcome, so a backend that may still be
    running is told apart from one the reap found nothing under. Returns how
    many trees were signalled.
    """
    try:
        raw = await asyncio.to_thread(path.read_text, encoding="utf-8")
    except OSError:
        return 0
    killed = 0
    left: dict[str, list[int]] = {}
    for pid, recorded in parse(raw):
        # A line without a start id names no backend this record can vouch for.
        outcome = "no_identity" if recorded is None else await _kill_pinned(pid, recorded)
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
        for unit in units:
            if await per_chat_copy.stop_scope(unit):
                stopped += 1
            else:
                failed.append(unit)
    else:
        units = parse_units(raw)  # a dead on daemon's copies; main's records name none
        for unit in units:
            from kiro_crew import session_scope_reap  # noqa: PLC0415 -- main's module

            if await asyncio.to_thread(session_scope_reap._systemctl_stop, unit):
                stopped += 1
            else:
                failed.append(unit)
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
