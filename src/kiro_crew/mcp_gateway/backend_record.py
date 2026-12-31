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
"""

from __future__ import annotations

import asyncio
import contextlib
import glob
import logging
import os
import time
from pathlib import Path
from typing import Iterable, Optional

from kiro_crew import atomic_write, platform_compat, process_identity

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


def render(identities: Iterable[tuple[int, Optional[str]]]) -> str:
    """Render the record for ``(pid, start_id)`` pairs.

    The start id is the one each backend captured at spawn
    (``Backend.start_id``), never read here: a read at write time can meet a
    backend that has since exited and had its pid recycled, and would publish
    the stranger's identity as the backend's. A pair with no start id is
    written as a bare pid and will therefore never be reaped from this record.
    """
    return "\n".join(f"{pid} {start}" if start else str(pid) for pid, start in identities)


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
    with contextlib.suppress(OSError):
        path.unlink()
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
