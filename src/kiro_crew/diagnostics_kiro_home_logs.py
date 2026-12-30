"""kiro-cli 3.x's per-process protocol logs, ``<kiro home>/logs/<stamp>-<pid>/``.

kiro-cli 3.x writes each process's logs to a folder of its own under the Kiro home
(``<stamp>-<pid>``; earlier 3.x builds name it ``<stamp>`` alone, and any name is
read), which none of the shared ``kiro-log`` folders ``diagnostics._kiro_log_dirs``
lists reaches, so a host can hold an empty ``kiro-log`` copy of ``mcp.log`` while the
populated one sits here. :func:`protocol_logs` adds these to
``diagnostics._kiro_cli_extra_logs``, the one source list behind both the
``kiro_cli_logs`` tool and the bundle, so every guard that list's readers apply
covers them unchanged. Only ``mcp.log`` is taken; nothing else a folder holds
(``kiro.log``, ``powers.log``) is ever returned. Every folder's log has the same name,
so :func:`folder_of` gives each one its folder's name to be labelled by. Its lines are
JSON events, and :func:`json_event_timestamp` reads the timestamp that makes one a log
record.

Each start of the engine deletes all but its newest few folders, so a runtime's own
folder can be gone soon after the runtime exits. Its descendant passes :func:`hold` the
``mcp.log`` of each folder its verified processes write, and its exit copies each one
through that descriptor under the data home's ``logs/`` (:func:`keep_exited`), looking
nothing up. :func:`protocol_logs` reads those copies after the live folders.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import BinaryIO

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, pinned_parent_replace_supported
from kiro_crew.config.paths import config_dir, kiro_home

logger = logging.getLogger(__name__)

#: How many per-process folders are read, newest first: the last few processes
#: are the ones a failure report is about, and the tool's response budget is
#: divided among its sources. The kept copies are counted apart from the live folders.
MAX_FOLDERS = 3

#: A kept copy is swept once its log is older than this, or once it and the newer
#: copies would hold more than :data:`KEEP_MAX_BYTES`; each copy holds at most the newest
#: :data:`KEEP_LOG_BYTES` of its log, and a longer log's copy the tail reader's
#: truncation marker (under 64 bytes) on top.
KEEP_SECS = 24 * 3600
KEEP_MAX_BYTES = 4 * 1024 * 1024
KEEP_LOG_BYTES = 1024 * 1024

#: FAT stores an mtime to 2 s and HFS+ to 1 s, so a log written just after the
#: spawn can read as written before it.
MTIME_SLACK_SECS = 2.0

#: Serializes :func:`hold` and :func:`keep_exited` across this process's workers, so one
#: thread at a time changes the kept root or a held map.
_KEEP_LOCK = threading.Lock()


def _root() -> Path:
    return kiro_home() / "logs"


def _kept_root() -> Path:
    return config_dir() / "logs" / "exited-runtimes"


def _pid_of(name: str) -> int | None:
    """The pid a folder name ends in (``-<pid>``); None for a name without one."""
    owner = name.rpartition("-")[2]
    return int(owner) if owner.isascii() and owner.isdigit() else None


def _newest(
    root: Path, *, with_empty: bool = False, pids: Collection[int] | None = None
) -> list[tuple[float, str, Path]]:
    """Each folder of *root* holding a non-empty ``mcp.log``, newest log first.

    With *with_empty* an empty ``mcp.log`` counts too: the engine writes one at its
    start and fills it only after a session starts. With *pids* only the folders named
    for one of them are looked at, so the rest cost no file access.

    The root and each folder must pass ``diagnostics._usable_dir`` and each log
    ``diagnostics._usable_log``, so a linked (symlink or junction) root, folder or log
    is never followed.
    """
    # Imported here: diagnostics imports this module, and the guards stay one definition.
    from kiro_crew.diagnostics import _usable_dir, _usable_log

    try:
        # Inside the try: on Python 3.12 `is_dir()` raises for an unsearchable Kiro home.
        if not _usable_dir(root):
            return []
        children = list(root.iterdir())
    except OSError:
        return []
    found: list[tuple[float, str, Path]] = []
    for child in children:
        if pids is not None and _pid_of(child.name) not in pids:
            continue
        try:
            log = child / "mcp.log"
            if _usable_dir(child) and _usable_log(log) and (with_empty or log.stat().st_size):
                found.append((log.stat().st_mtime, child.name, log))
        except OSError:
            continue
    found.sort(reverse=True)
    return found


def protocol_logs(*, every_kept: bool = False) -> list[Path]:
    """The non-empty ``mcp.log`` of the :data:`MAX_FOLDERS` newest folders, then the kept copies.

    A folder counts only when it holds one, and the newest is the one whose
    ``mcp.log`` was written last. A kept copy follows, newest first, unless its
    folder is one of those already listed or it is past :data:`KEEP_SECS` (the sweep
    runs only at a runtime exit); the :data:`MAX_FOLDERS` newest are taken, or all of
    them with *every_kept* (the bundle, which the size cap bounds). None is taken
    through a linked ``logs`` or ``logs/exited-runtimes``.
    """
    live = _newest(_root())[:MAX_FOLDERS]
    listed = {name for _, name, _ in live}
    now = time.time()
    root = _kept_root()
    linked = any(platform_compat.is_link_or_junction(p) for p in (root.parent, root))
    kept = [
        log
        for mtime, name, log in ([] if linked else _newest(root))
        if name not in listed and now - mtime <= KEEP_SECS
    ]
    return [log for _, _, log in live] + (kept if every_kept else kept[:MAX_FOLDERS])


def hold(
    held: dict[str, BinaryIO], ids: Mapping[int, str | None], spawned_at: float | None
) -> None:
    """Open into *held* the ``mcp.log`` of each folder one of a runtime's processes wrote.

    *ids* maps each pid of the runtime to the start id recorded for it. A folder whose name
    ends in ``-<pid>`` for one of them is taken when its log was written at or after
    *spawned_at* (the spawn by ``time.time()``, less :data:`MTIME_SLACK_SECS`; None bounds
    nothing) and the pid's start id, read after the listing, is the one recorded: each pid's
    newest, none of a pid *held* holds, even while empty, past the live reader's
    sensitive-path check, link guards and checked open. Event-loop callers: :func:`off_loop`.

    Every runtime's passes wait here for one lock, each on a thread of the shared pool, so
    only what may be opened is read: no other runtime's folder, and no start id of a
    process without a folder to take.
    """
    from kiro_crew.diagnostics import _open_log_checked, is_sensitive_path

    since = 0.0 if spawned_at is None else spawned_at - MTIME_SLACK_SECS
    with _KEEP_LOCK:
        # The newest folder of each pid: a process writes one, so the holds stay one per pid.
        taken = {_pid_of(name) for name in held}
        wanted = {pid for pid, start in ids.items() if start is not None and pid not in taken}
        if not wanted:
            return
        for mtime, name, log in _newest(_root(), with_empty=True, pids=wanted):
            pid = _pid_of(name)
            if mtime < since or pid is None or pid not in wanted:
                continue
            # After the listing, so no folder listed is a later holder's of the number.
            if platform_compat.get_process_start_id(pid) != ids[pid]:
                continue
            try:
                # The live reader's check, applied as it applies it: a log it refuses is never held.
                if is_sensitive_path(str(log)):
                    continue
            except OSError:
                continue
            if (fd := _open_log_checked(log)) is not None:
                # A file object: one held after the runtime's last copy (a pass already past its
                # refusal when the root exited), or by a runtime that reaches no exit path, closes
                # when collected.
                held[name] = os.fdopen(fd, "rb")
                wanted.discard(pid)


def keep_exited(held: dict[str, BinaryIO]) -> None:
    """Copy each log *held* holds through its descriptor, close it and empty *held*, then sweep.

    Each copy keeps the folder's name and the newest :data:`KEEP_LOG_BYTES` of the log (the
    tail reader's marker on top when it is longer); a folder copied already is left as it is.
    The sweep drops a copy past :data:`KEEP_SECS`, then the oldest once the newer ones hold
    :data:`KEEP_MAX_BYTES`. A copy is written and swept only through ``logs``,
    ``exited-runtimes`` and its folder, each opened without following a link. Event-loop
    callers: :func:`off_loop`.
    """
    from kiro_crew.diagnostics import _tail_fd

    kept_root = _kept_root()
    # One exit at a time: no other exit may change the ranking a sweep deletes by.
    with _KEEP_LOCK:
        taken = list(held.items())
        held.clear()
        try:
            copies = [(name, _tail_fd(log.fileno(), KEEP_LOG_BYTES)) for name, log in taken]
        finally:
            for _, log in taken:
                log.close()
        try:
            # Nothing is made for an exit with nothing to copy.
            if copying := any(raw for _, raw in copies):
                # By path: the data home itself is not checked, only `logs` and below.
                kept_root.parent.mkdir(parents=True, exist_ok=True)
            with platform_compat.pinned_directory(kept_root.parent, links_only=True) as logs:
                if copying:
                    with contextlib.suppress(FileExistsError):
                        _mkdir_in(logs, kept_root.name)
                with logs.child(kept_root.name) as kept:
                    for name, raw in copies:
                        if raw:
                            _copy(kept, name, raw)
                    _sweep(kept)
        except OSError:
            logger.debug("exited-runtime logs not kept", exc_info=True)


def _mkdir_in(pin: platform_compat.PinnedDirectory, name: str) -> None:
    if platform_compat.IS_POSIX:
        os.mkdir(name, 0o700, dir_fd=pin.fileno())
    else:
        os.mkdir(os.path.join(pin.path, name))


def _copy(kept: platform_compat.PinnedDirectory, name: str, raw: bytes) -> None:
    try:
        _mkdir_in(kept, name)
    except OSError:
        return  # FileExistsError: copied once already.
    try:
        with kept.child(name) as dest:
            dir_fd = dest.fileno() if pinned_parent_replace_supported() else None
            atomic_write(Path(dest.path) / "mcp.log", raw, parent_dir_fd=dir_fd)
    except OSError:
        # Only the empty folder this attempt made goes, once its own pin is closed.
        with contextlib.suppress(OSError):
            kept.rmdir(name)


def _sweep(kept: platform_compat.PinnedDirectory) -> None:
    ranked: list[tuple[float, str, int]] = []
    for name in kept.names():
        with contextlib.suppress(OSError), kept.child(name) as sub:
            st = sub._lstat("mcp.log")
            if st is not None and stat.S_ISREG(st.st_mode):
                ranked.append((st.st_mtime, name, st.st_size))
    total, now = 0, time.time()
    for mtime, name, size in sorted(ranked, reverse=True):
        total += size
        if now - mtime > KEEP_SECS or total > KEEP_MAX_BYTES:
            with contextlib.suppress(OSError):
                with kept.child(name) as sub:
                    sub.unlink("mcp.log")
                kept.rmdir(name)


async def off_loop(work: Callable[..., None], *args: object) -> None:
    """``work(*args)`` on a worker thread; a failure is logged at debug, never raised."""
    try:
        await asyncio.to_thread(work, *args)
    except Exception:
        logger.debug("%r failed", work, exc_info=True)


def json_event_timestamp(line: str) -> str | None:
    """The ``timestamp`` of a line that is one whole kiro-cli 3.x JSON event; else None.

    3.x's ``mcp.log`` writes one JSON object per line, ``{"timestamp": ...}`` first, so
    such a line starts a record exactly as a date-led text line does. It counts only
    when ``{`` is the line's first character (an indented object is nested in a
    frame) and the WHOLE line parses as an object whose ``timestamp`` is a string
    ``diagnostics._RECORD_START`` matches: a pretty-printed frame's ``{`` or
    ``"key": {`` line does not parse alone, and a JSON-RPC envelope has no such field.
    """
    from kiro_crew.diagnostics import _RECORD_START

    if not line.startswith("{"):
        return None
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        # RecursionError: a planted line of deep nesting must read as a continuation.
        return None
    stamp = event.get("timestamp") if isinstance(event, dict) else None
    return stamp if isinstance(stamp, str) and _RECORD_START.match(stamp) else None


def folder_of(log: Path) -> str | None:
    """The folder name of a log :func:`protocol_logs` returned; None for any other log."""
    return log.parent.name if log.parent.parent in (_root(), _kept_root()) else None
