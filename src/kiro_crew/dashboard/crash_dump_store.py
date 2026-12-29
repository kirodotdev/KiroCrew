"""Crash-dump store — dedicated file routing for loop-stall watchdog dumps.

The existing loop_watchdog.py captures thread stacks on
event-loop wedge via faulthandler.  However, those dumps land in raw stderr
(interleaved with all other output in journal/terminal) and are effectively
undiscoverable.

This module provides:

1. A DEDICATED crash-dump file opened at gateway startup that faulthandler writes
   to directly (faulthandler needs a stable fd for process lifetime).
2. Rotation: keeps last N dumps, removes oldest on startup.
3. Newest-dump detection for doctor/startup surfacing.
4. A clean-exit marker an orderly shutdown leaves beside its dump, so a
   header-only dump tells a clean exit from a gateway that died some other way.

Dump directory: ``<data home>/logs/crash-dumps/`` (data home = ``config_dir()``,
i.e. ``~/.kiro/crew`` or ``$KIROCREW_HOME``)
Filename pattern: ``loopstall-<ISO timestamp>.txt``, marker ``<that name>.clean``

**fd lifetime guarantee:**

``faulthandler.dump_traceback_later`` captures a raw C file descriptor at arm
time and writes to it on its own C thread when the timer fires.  If the fd is
invalidated (closed, reassigned, or GC'd) between arm and fire, the dump writes
to nothing — or worse, to a recycled fd — and the crash file contains only the
header written at open time.

To prevent this, :func:`open_dump_file` obtains the fd via :func:`os.open`
(lowest-level, no Python buffering layer that could close/dup the fd behind our
back), wraps it in a *non-closing* Python file object for the header write, and
returns a :class:`DumpFile` that exposes ``.fileno()`` (what faulthandler needs)
while guaranteeing the underlying fd is never closed until the process exits.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import re
import socket
import stat
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kiro_crew import install_liveness, platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import config_dir
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.platform_compat import pid_exists

logger = logging.getLogger(__name__)

_DEFAULT_MAX_DUMPS = 10
_DUMP_DIR_NAME = "crash-dumps"
DUMP_PREFIX = "loopstall-"
DUMP_SUFFIX = ".txt"
#: Appended to a dump's name for its empty clean-exit marker. The result does
#: not end in ``DUMP_SUFFIX``, so no dump listing or body reader ever sees it.
CLEAN_EXIT_SUFFIX = ".clean"
#: Left by a planned exit before any record (:func:`mark_planned_exit`), and once a
#: start's restore ended (:func:`restore_step_ended`). Removed with the dump.
PLANNED_EXIT_SUFFIX, RESTORED_SUFFIX, USED_SUFFIX = ".stopping", ".restored", ".used"
MARKER_SUFFIXES = (CLEAN_EXIT_SUFFIX, PLANNED_EXIT_SUFFIX, RESTORED_SUFFIX, USED_SUFFIX)
#: Written into a dump's first header line by a build that leaves the clean-exit marker. A
#: header-only dump without it predates the marker, so a missing marker says nothing about
#: how that gateway ended and it reads as the clean exit earlier builds took it for.
_CLEAN_EXIT_AWARE_TOKEN = "[orderly exit leaves .clean]"

# Module-level reference to the open dump file — kept alive for process lifetime
# because faulthandler requires the fd to remain valid.
_active_dump_file: "DumpFile | None" = None


class DumpFile:
    """Thin wrapper around a raw OS file descriptor for faulthandler.

    faulthandler's C code calls ``fileno()`` on the file object we pass it and
    then uses that integer fd for all subsequent writes.  A regular Python
    ``open()`` returns a buffered text wrapper whose ``close()`` invalidates the
    fd — and the GC, a stray ``with`` block, or even internal ``io`` layer
    reshuffling can trigger that ``close()`` unexpectedly.

    This class:
    * Holds the fd obtained from :func:`os.open` directly.
    * Exposes ``fileno()`` so faulthandler can extract the fd.
    * Exposes ``write()`` and ``flush()`` so :func:`_default_dump` (which calls
      ``faulthandler.dump_traceback(file=...)`` ) and the header write work.
    * Never closes the fd (the OS reclaims it on process exit).
    """

    def __init__(self, fd: int, path: Path, due_offset: int | None = None) -> None:
        self._fd = fd
        self._path = path
        # Byte offset of the header's fixed-width ``alarm-due=`` value, which
        # :func:`record_alarm_due` overwrites in place. None: no such field.
        self._due_offset = due_offset

    def fileno(self) -> int:
        return self._fd

    @property
    def path(self) -> Path:
        return self._path

    @property
    def closed(self) -> bool:
        """Return True only if the fd has been explicitly closed (never, in normal use)."""
        try:
            os.fstat(self._fd)
            return False
        except OSError:
            return True

    def write(self, data: str) -> int:
        """Write a string to the fd (UTF-8 encoded, unbuffered)."""
        encoded = data.encode("utf-8")
        return os.write(self._fd, encoded)

    def flush(self) -> None:
        """Flush the fd to disk (fsync is too aggressive; fdatasync where available)."""
        # os.write is unbuffered at the Python level; the kernel buffer is
        # flushed on its own schedule.  An explicit fsync here would hurt
        # latency on every beat() for no diagnostic gain — the dump content
        # that matters is written by faulthandler's C thread moments before
        # _exit(), and the kernel flushes dirty pages on exit.  No-op by design.
        pass

    def close(self) -> None:
        """Intentional no-op.  The fd lives until process exit.

        This exists so code that expects a file-like interface (e.g. a
        ``finally: f.close()`` in tests) does not raise AttributeError.
        The fd is *not* closed — faulthandler's C timer may fire at any moment.
        """
        pass

    if sys.platform == "win32":

        @property
        def name(self) -> str:
            """Provide the file path as ``name`` for diagnostics."""
            return str(self._path)

    else:

        @property
        def name(self) -> str:
            return str(self._path)


def get_dumps_dir() -> Path:
    """Resolve the crash-dumps directory under the data home's ``logs/``.

    ``config_dir()`` resolves to ``~/.kiro/crew`` (or ``$KIROCREW_HOME`` when
    set), so dumps land in ``<data home>/logs/crash-dumps/``.
    """
    d = config_dir() / "logs" / _DUMP_DIR_NAME
    mkdirs_owner_only(d)  # logs/ and crash-dumps/ are born 0700
    return d


def _list_dumps(dumps_dir: Path | None = None) -> list[Path]:
    """Return existing dump files sorted oldest-first.

    A concurrent gateway on the same data home (isolated pod, overlapping
    restart) can unlink a dump between ``iterdir()`` and ``stat()``. Vanished
    entries are skipped instead of letting ``FileNotFoundError`` propagate —
    the startup sweep runs on every boot, so that raise would abort gateway
    startup.
    """
    d = dumps_dir or get_dumps_dir()
    if not d.is_dir():
        return []
    entries: list[tuple[float, Path]] = []
    for f in d.iterdir():
        if not (f.name.startswith(DUMP_PREFIX) and f.suffix == DUMP_SUFFIX):
            continue
        try:
            entries.append((f.stat().st_mtime, f))
        except OSError:
            continue  # vanished mid-listing — a concurrent sweep got it first
    entries.sort(key=lambda t: t[0])
    return [p for _, p in entries]


# The header written by open_dump_file() is 3 comment lines + 1 blank line.
# Anything beyond that is real faulthandler stack content.
_HEADER_LINES = 4

_PID_LINE_RE = re.compile(r"^# PID: (\d+)(?: @ (\S+))?(?: start=(\S+))?\s*$", re.MULTILINE)

# Ceiling for a plausible PID. Linux pid_max tops out at 2**22; Windows and
# macOS stay far below 2**31-1. Anything above this is a corrupt header, not a
# process — and values past the C int range would overflow ``os.kill``.
_PID_MAX = 2**31 - 1


# A real header is 4 short lines (~200 bytes); anything the sweep needs to see
# — header-only-ness, the ``# PID:`` line — sits comfortably inside this bound.
_HEADER_SCAN_BYTES = 8192


def _read_dump_head(dump_path: Path) -> tuple[str, bool]:
    """Read at most ``_HEADER_SCAN_BYTES`` bytes of a REGULAR dump file.

    Returns ``(text, truncated)`` — ``truncated`` is computed on BYTES before
    decoding (multibyte characters shrink the decoded length, so a character
    count cannot detect the cut). The open refuses a symbolic link at the
    name with ``ELOOP`` on every OS (a Windows junction included), is
    non-blocking on POSIX (a FIFO's open returns instead of waiting for a
    writer), and the fd must be a regular file, so a ``loopstall-*.txt``
    symlinked at another file or ``/dev/zero``, or a FIFO, is never read.
    Raises ``OSError`` on refusal or read failure — callers already treat that
    as "leave the file alone".
    """
    return _read_dump_bytes(dump_path, _HEADER_SCAN_BYTES)


#: The most of a dump any reader takes. faulthandler writes a few KB per
#: thread; a gateway with a saturated executor writes tens of KB. The dump
#: directory is not agent-fenced, so a reader that trusted the file's size
#: could be handed an arbitrarily large one on the startup path.
_DUMP_READ_MAX_BYTES = 4 * 1024 * 1024


def _read_dump_bytes(dump_path: Path, max_bytes: int) -> tuple[str, bool]:
    """``(text, truncated)`` for at most *max_bytes* of a REGULAR dump file;
    see :func:`_read_dump_head` for the refusals."""
    fd = platform_compat.open_file_no_reparse(dump_path, nonblocking=True, links_only=True)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"not a regular file: {dump_path}")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    truncated = len(data) > max_bytes
    return data[:max_bytes].decode("utf-8", errors="replace"), truncated


def _read_dump_lines(dump_path: Path) -> list[str]:
    """Every line of a dump, read through the size bound. Raises ``OSError``."""
    return _read_dump_bytes(dump_path, _DUMP_READ_MAX_BYTES)[0].splitlines()


def _is_header_only(dump_path: Path) -> bool:
    """True iff *dump_path* contains only the startup header (no thread stacks).

    A header-only dump means faulthandler never fired into it — the file was
    pre-created at startup (faulthandler needs a stable fd for the process
    lifetime). It does NOT say the session ended cleanly: that is
    :func:`_exited_cleanly`.  Raises ``OSError`` through to the caller on read
    failure so callers can choose their own conservative fallback.
    """
    content, truncated = _read_dump_head(dump_path)
    if truncated:
        return False  # far larger than any header — has stack content
    return len(content.splitlines()) <= _HEADER_LINES


def _clean_exit_marker(dump_path: Path) -> Path:
    return dump_path.with_name(dump_path.name + CLEAN_EXIT_SUFFIX)


def _exited_cleanly(dump_path: Path) -> bool:
    """True iff the gateway that wrote *dump_path* left its clean-exit marker, or predates it.

    See :func:`record_clean_exit`. A header without ``_CLEAN_EXIT_AWARE_TOKEN``
    comes from a build that never left the marker. Raises ``OSError`` when the
    header cannot be read.
    """
    if os.path.lexists(_clean_exit_marker(dump_path)):
        return True
    return _CLEAN_EXIT_AWARE_TOKEN not in _read_dump_head(dump_path)[0]


def _unlink_clean_exit_marker(dump_path: Path) -> None:
    """Remove *dump_path*'s markers once the dump itself is gone."""
    for suffix in MARKER_SUFFIXES:
        try:
            dump_path.with_name(dump_path.name + suffix).unlink(missing_ok=True)
        except OSError:
            logger.debug("could not remove marker %s of %s", suffix, dump_path, exc_info=True)


def may_exist(path: Path) -> bool:
    """Whether *path* cannot be ruled out: only a lookup that finds nothing says it is gone."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass
    return True


def _marked(dump_path: Path, suffix: str) -> bool:
    """Whether *dump_path* has the marker *suffix*; one that cannot be read counts."""
    return may_exist(dump_path.with_name(dump_path.name + suffix))


def record_marker(suffix: str, dump_path: Path | None = None) -> bool:
    """Create *suffix* beside *dump_path* or this process's dump; whether it did. Never raises."""
    dump = dump_path or (_active_dump_file.path if _active_dump_file is not None else None)
    if dump is None:
        return False
    marker = dump.with_name(dump.name + suffix)
    try:
        os.close(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:  # already there, or a missing one: the next start acts on less
        logger.debug("could not record marker %s", marker, exc_info=True)
        return False
    return True


async def mark_planned_exit() -> None:
    """:func:`record_marker` of a planned exit, off the loop and bounded at 1 s."""
    await _off_loop_bounded(record_marker, PLANNED_EXIT_SUFFIX)


def current_boot_id() -> str:
    """The name of this start's dump: what a run started here records as its boot."""
    dump = _active_dump_file
    return dump.path.name if dump is not None else ""


#: The steps of a start's restore; :data:`RESTORED_SUFFIX` goes down once each ended.
_RESTORE_STEPS = frozenset({"chats", "sub-agents", "wakes"})
_restore_ended: set[str] = set()
_restore_lock = threading.Lock()


def restore_step_ended(step: str) -> None:
    """Note that *step* of this start's restore ended; the last one leaves the marker off-thread."""
    with _restore_lock:
        _restore_ended.add(step)
        if _restore_ended != _RESTORE_STEPS:
            return
    with contextlib.suppress(RuntimeError):  # no thread can start: the next start acts on none
        threading.Thread(target=record_marker, args=(RESTORED_SUFFIX,), daemon=True).start()


@functools.lru_cache(maxsize=1)
def _pid_domain() -> str:
    """Identify the PID domain this process's PID is meaningful in.

    A PID only names a process within one kernel PID table. The data home can
    be shared across tables — an NFS/network home mounted on several hosts, or
    a container bind-mounting the host's data home into its own PID namespace
    — and there a locally-unknown PID says nothing about the owning gateway's
    liveness. The domain string (hostname, plus the PID-namespace id on Linux)
    is recorded next to the PID at header-write time so later readers can tell
    "this PID is checkable here" from "this PID belongs to a table I cannot
    see".
    """
    host = socket.gethostname() or "unknown-host"
    try:
        # Two containers sharing a bind-mounted data home can report the same
        # hostname while having disjoint PID tables; the namespace id
        # disambiguates. Absent /proc (macOS, Windows), hostname suffices.
        ns = os.readlink("/proc/self/ns/pid")
        host = f"{host}/{ns}"
    except OSError:
        pass
    # The header line is parsed with a whitespace-delimited token; keep the
    # recorded domain one token even if the hostname contains whitespace.
    return re.sub(r"\s+", "-", host)


def _pid_start_id(pid: int) -> str | None:
    """Best-effort start identity of *pid* — distinguishes PID reuse.

    A PID probing alive is necessary but not sufficient for ownership: the
    recorded gateway may have exited and the kernel may have handed its PID to
    an unrelated process. A start identity is fixed for a process's lifetime,
    so a recorded value that differs from the live probe means the owner is
    GONE even though the PID is live.

    The identity comes from :func:`platform_compat.get_process_start_id`, the
    routine this repository already uses wherever a start identity is WRITTEN
    DOWN and compared back later (``mcp_gateway.claim``, ``session_pid``,
    ``metrics.sessions``). It answers in-process on every platform it covers —
    procfs field 22 on Linux, ``libproc`` microsecond start on macOS, and the
    process creation ``FILETIME`` through a query-only handle on Windows — and
    never emits whitespace or ``:``, so the recorded value stays one ``# PID:``
    header token.

    What is NOT consulted is that routine's remaining POSIX leg, ``ps
    -o lstart=``: 1-second, locale- and TZ-rendered, and documented as safe
    precisely because "a format or resolution drift can only make the guard
    decline to act". That is a KILL-guard contract, where a mismatch means do
    nothing. Both readers of this value act ON a mismatch instead —
    :func:`sweep_stale_dumps` UNLINKS the dump while faulthandler still holds
    its fd, and ``cron_inflight.RunningMarker.owner_alive`` reads the same
    identity to conclude a run was abandoned — so a drifted render destroys a
    live gateway's evidence rather than declining to act. Two gateways sharing
    one data home need only differ in ``TZ`` or ``LC_TIME`` to render the same
    instant differently, and 1-second granularity cannot separate two processes
    that started in the same second.

    Returns ``None`` where the identity is unknown — a platform the routine
    does not cover, or a process this one may not introspect. Per that
    routine's own contract a ``None`` must NOT be read as a mismatch: callers
    fall back to plain PID liveness (conservative — protects a possibly-reused
    PID's file rather than risking deletion of a live owner's fd target).
    """
    return platform_compat.get_process_start_id(pid)


#: Shape of a start identity in the CURRENT representation: the digits of a
#: Linux jiffy count or a Windows creation ``FILETIME``, or macOS's
#: ``"<seconds>.<microseconds>"``. Deliberately an ALLOWLIST of what this build
#: writes rather than a denylist of what older ones did: the retired
#: representation was ``ps -o lstart=`` with whitespace collapsed, whose exact
#: text is locale- and TZ-dependent, so no property of it can be relied on.
_CURRENT_START_ID_RE = re.compile(r"\A\d+(?:\.\d+)?\Z")


def _start_ids_comparable(recorded: str, current: str) -> bool:
    """May *recorded* and *current* be compared as the same kind of identity?

    A start identity is only evidence of PID reuse when both sides were
    produced by the same representation. A gateway that wrote its header
    before this build recorded a ``ps``-rendered token, which can never equal
    the value :func:`_pid_start_id` reads now — and every caller acts on a
    mismatch DESTRUCTIVELY (:func:`sweep_stale_dumps` unlinks the dump whose
    fd faulthandler still holds; ``cron_inflight`` declares a run abandoned).
    An overlapping restart across that upgrade is exactly the case
    :func:`sweep_stale_dumps` documents a live PID as protecting.

    So a value that is not in the current representation is "unknown", not
    "different", and the caller falls back to plain PID liveness. It is NOT
    converted: the timezone and locale its writer rendered it under are not
    recoverable, and guessing them would re-introduce the misjudgement this
    exists to prevent.
    """
    return bool(_CURRENT_START_ID_RE.match(recorded) and _CURRENT_START_ID_RE.match(current))


def _dump_owner(dump_path: Path) -> tuple[int, str | None, str | None] | None:
    """Extract ``(pid, pid_domain, start_id)`` from a dump file's header.

    ``pid_domain`` and ``start_id`` are ``None`` for headers written before
    each was recorded. Returns ``None`` outright for anything that cannot be a
    real PID — including digit strings too long to convert or values beyond
    the pid_t ceiling, which would otherwise raise out of ``int()`` or
    overflow the liveness probe's ``os.kill`` — so a corrupt header degrades
    to "leave the file alone" instead of aborting the startup sweep.
    """
    try:
        m = _PID_LINE_RE.search(_read_dump_head(dump_path)[0])
    except OSError:
        return None
    if m is None:
        return None
    try:
        pid = int(m.group(1))
    except ValueError:
        return None
    if not 0 < pid <= _PID_MAX:
        return None
    return pid, m.group(2), m.group(3)


def _is_this_gateways_exec_supervisor(pid: int) -> bool:
    """True when *pid* is the supervisor an in-app restart left as this process's ancestor.

    An in-app restart ``os.execv``s the launcher, and a launcher that runs the
    gateway as a supervised CHILD (``toolbox-exec``) leaves the old pid alive as
    the new gateway's ancestor with its start identity unchanged -- so a dump or
    marker the old image wrote names a PID that is live AND matches its recorded
    start id, and both readers here would call its owner alive for as long as the
    supervisor lives. That owner is this gateway's own previous image, and what
    it held is gone: the dump fd was opened with ``os.open`` and is therefore
    non-inheritable, so the exec closed it, and no cron run survives an exec
    either. The file is a leftover of this gateway's own history, not a live
    process's evidence.

    The proof is :func:`platform_compat.is_exec_supervisor_of_this_process`: a
    live ancestor whose image is not a Python interpreter, with no Python process
    between. A live gateway ancestor still runs Python and keeps its files; an
    unreadable image keeps the conservative verdict both readers already give.
    """
    return platform_compat.is_exec_supervisor_of_this_process(pid)


def _owner_alive(dump_path: Path, is_pid_alive: Callable[[int], bool]) -> bool | None:
    """Best-effort liveness of the gateway that owns *dump_path*.

    Returns ``True`` (owner confirmed alive), ``False`` (owner confirmed
    dead), or ``None`` when ownership cannot be established: no parseable
    ``# PID:`` line, or a PID from a different PID domain (another host
    sharing the data home, another PID namespace) where a local liveness
    probe is meaningless — probing such a PID locally would misread an
    active remote gateway as dead.

    PID reuse: a live PID alone does not prove the OWNER is alive — the
    recorded gateway may have exited and the kernel may have recycled its PID.
    When the header recorded a start ID and the live process's start ID
    differs, the owner is confirmed dead (``False``) despite the live PID.
    When either side lacks a start ID (legacy header, no procfs), plain PID
    liveness stands — conservative, since ``True`` only ever protects a file.

    The same conservative stand applies when the two values are not the same
    KIND of identity: a header written before this build recorded a
    ``ps``-rendered token that can never equal what is read now, and treating
    that as a mismatch would unlink the dump of a gateway that is still alive
    across the upgrade. See :func:`_start_ids_comparable`.

    One live, identity-matching PID is NOT a live owner: the supervisor an
    in-app restart through a supervising launcher leaves behind. See
    :func:`_is_this_gateways_exec_supervisor`.

    Nor is this process's own PID always one: an exec in place keeps the pid and its
    start identity, and each image it replaced marked its dump clean just before the
    exec closed that dump's fd. So an own-PID dump with a marker reads as dead unless
    it is the dump this image opened; one with no marker keeps the conservative answer.
    """
    owner = _dump_owner(dump_path)
    if owner is None:
        return None
    pid, domain, recorded_start = owner
    if domain is None or domain != _pid_domain():
        return None
    if recorded_start is not None:
        # Before the own-PID shortcut, as in pid_identity_alive: a restarted
        # gateway can be handed the crashed one's PID.
        current_start = _pid_start_id(pid)
        if (
            current_start is not None
            and _start_ids_comparable(recorded_start, current_start)
            and current_start != recorded_start
        ):
            return False  # PID recycled: live process is not the owner
    if pid == os.getpid():
        active = _active_dump_file
        if active is not None and active.path == dump_path:
            return True
        return not os.path.lexists(_clean_exit_marker(dump_path))
    if not is_pid_alive(pid):
        return False
    if _is_this_gateways_exec_supervisor(pid):
        return False
    return True


def _owner_foreign(dump_path: Path) -> bool:
    """True iff the dump's header names an owner in a FOREIGN PID domain.

    Distinct from "ownership unknown" (no/corrupt PID line): a foreign-domain
    owner may be a LIVE gateway on another host or namespace sharing the data
    home, whose faulthandler still holds this file's fd — deleting the path
    would send its future stall evidence to an unreachable inode. Files with
    no attributable owner carry no such risk and stay reapable.

    A foreign domain is also what this machine's own old dumps look like after
    a host rename; :func:`rotate_dumps` tells the two apart by
    :data:`FOREIGN_DUMP_KEEP_SECS`.
    """
    owner = _dump_owner(dump_path)
    return owner is not None and owner[1] is not None and owner[1] != _pid_domain()


#: How long a dump that names a foreign PID domain stays out of rotation, by its
#: modification time. A running gateway rewrites its own dump's header whenever
#: its armed stall alarm's deadline moves (:func:`record_alarm_due`), which every
#: heartbeat does, so a foreign dump unchanged for this long almost always has no
#: live owner: it is a host that went away or this machine under an old host name.
#: Without the limit those dumps would stay in the directory for good.
#: shortcut: three rare cases read a live other host's dump as old: this host's
#: clock set more than this far ahead, the other gateway paused (host asleep,
#: frozen) for longer, or its alarm failing to re-arm (the header is then never
#: rewritten). What is lost is that gateway's next stall dump, never user data;
#: upgrade to a liveness file the other host renews if a shared data home hits one.
FOREIGN_DUMP_KEEP_SECS = 7 * 24 * 3600


def _recent(dump_path: Path, now: float) -> bool:
    """True when *dump_path* was written less than :data:`FOREIGN_DUMP_KEEP_SECS` ago.

    A modification time ahead of *now* (a clock moved back) counts as recent,
    and so does a file that vanished meanwhile: both keep the file.
    """
    try:
        mtime = dump_path.stat().st_mtime
    except OSError:
        return True
    return now - mtime < FOREIGN_DUMP_KEEP_SECS


def sweep_stale_dumps(
    dumps_dir: Path | None = None,
    *,
    is_pid_alive: Callable[[int], bool] = pid_exists,
) -> int:
    """Remove header-only dumps left behind by cleanly exited gateway sessions.

    Every gateway startup pre-creates a dump file so faulthandler has a stable
    fd; a session that exits without ever wedging leaves that file behind as a
    4-line header with zero diagnostic content.  Restart the gateway often
    enough and those empty files pile up to the rotation cap — padding the
    diagnostics bundle's per-bundle dump quota and, worse, aging REAL stall
    dumps out of rotation (``rotate_dumps`` removes oldest-first by mtime, so
    nine clean restarts after a wedge would delete the only evidence of it).

    A dump is swept iff ALL of:
    * it is header-only (a dump with stacks is evidence — never touched), and
    * its header carries a parseable ``# PID:`` line from THIS PID domain
      (same host and, on Linux, same PID namespace — a PID recorded by a
      gateway on another host sharing the data home, or in another PID
      namespace, cannot be liveness-checked locally and is left alone), and
    * its owner is confirmed gone by :func:`_owner_alive` (a live PID means a concurrently
      running gateway on this data home still owns the file — e.g. an
      isolated pod or an overlapping restart — so it is left alone), and
    * its owner left the clean-exit marker (:func:`record_clean_exit`), or its
      header predates the marker (:func:`_exited_cleanly`). A dead owner
      without one ended some other way, and its header is the only trace
      of that death: it is kept for ``kirocrew doctor``
      (:func:`unexplained_exits`) and left to rotation.

    Unreadable files, headers without a PID line, and headers whose PID
    belongs to a foreign PID domain are all left alone (conservative:
    rotation will reap them eventually).  A swept dump's marker goes with it.
    Returns the number of dumps removed.
    """
    removed = 0
    for path in _list_dumps(dumps_dir):
        if _owner_alive(path, is_pid_alive) is not False:
            continue  # owner alive, or ownership unknowable — leave it alone
        # Classify only AFTER the owner is confirmed dead: a dead process can
        # no longer append stacks, so the header-only verdict cannot be
        # invalidated between this check and the unlink. The reverse order
        # would race a gateway that wedges (writes stacks) and exits right
        # after classification — deleting fresh evidence.
        try:
            if not _is_header_only(path):
                continue
            if not _exited_cleanly(path):
                continue
        except OSError:
            continue
        try:
            path.unlink()
            removed += 1
        except OSError:
            logger.debug("could not sweep stale dump %s", path, exc_info=True)
            continue
        _unlink_clean_exit_marker(path)
    if removed:
        logger.info("swept %d stale header-only crash dump(s) from prior sessions", removed)
    return removed


def _claim_held(dump: Path, now: float) -> bool:
    """Whether *dump* has a :data:`USED_SUFFIX` claim at most 30 minutes old. Never raises."""
    try:
        return now - dump.with_name(dump.name + USED_SUFFIX).stat().st_mtime <= 30 * 60
    except OSError:
        return False


def rotate_dumps(
    max_dumps: int = _DEFAULT_MAX_DUMPS,
    dumps_dir: Path | None = None,
    *,
    is_pid_alive: Callable[[int], bool] = pid_exists,
    now: Callable[[], float] = time.time,
) -> int:
    """Remove dumps if count exceeds max_dumps.  Returns number removed.

    Header-only dumps (no stack content — the session never wedged) are
    sacrificed first, oldest-first: clean exits and unattributable files, then
    the unexplained exits (:func:`unexplained_exits`); dumps with real stacks
    are only removed once no header-only candidates remain.  This keeps genuine
    stall evidence alive as long as possible when empty startup files share the
    directory. A victim's clean-exit marker goes with it.

    A dump whose ``# PID:`` owner is this running image, or is confirmed alive in
    this PID domain, is never a victim: faulthandler holds that file's fd for
    the owning session's whole lifetime, so unlinking it would send any later
    stall evidence to an unreachable inode. Every live gateway's active dump
    is header-only until it wedges — exactly the class sacrificed first.
    A dump whose header names a FOREIGN-domain owner (another host or PID
    namespace sharing the data home) and that was written within
    :data:`FOREIGN_DUMP_KEEP_SECS` is never a victim and does not count toward
    the cap: its owner may be alive with faulthandler holding the fd, and that
    cannot be checked from here, while counting it would make this host's own
    newest dumps the ones removed. An older foreign dump has no live owner (this
    machine under an old host name, or a host that went away) and is ranked
    like any other dump whose owner is gone. Dumps with NO attributable
    owner (no/corrupt PID line, legacy domain-less headers) stay
    rotation-eligible and are ranked purely by content — under cap pressure
    they are removed just as the pre-sweep rotation removed them, so
    unattributable files cannot pile up unboundedly.
    """
    current = now()
    # A recent foreign-domain dump (another host/namespace sharing the data
    # home) cannot be liveness-checked here, and if its owner IS alive its
    # faulthandler holds this file's fd: unlinking the path would send its
    # future stall evidence to an unreachable inode. It is left out of both the
    # count and the victims, so it cannot push this host's own dumps out either.
    dumps = [p for p in _list_dumps(dumps_dir) if not (_owner_foreign(p) and _recent(p, current))]

    def _sacrifice_order(dumps: list[Path]) -> list[Path]:
        header_only: list[Path] = []
        unexplained: list[Path] = []
        unreadable: list[Path] = []
        stacked: list[Path] = []
        for p in dumps:
            alive = _owner_alive(p, is_pid_alive)
            if alive is True or _claim_held(p, current):
                continue  # a live session still owns this fd, or a start just took this crash
            try:
                if not _is_header_only(p):
                    stacked.append(p)
                elif alive is False and not _exited_cleanly(p):
                    unexplained.append(p)
                else:
                    header_only.append(p)
            except OSError:
                # Unreadable is ambiguous: junk (symlink, wrong type) or real
                # evidence behind a transient read error. Sacrifice it after
                # known header-only files but before confirmed stack evidence.
                unreadable.append(p)
        return header_only + unexplained + unreadable + stacked

    victims = _sacrifice_order(dumps)
    # Compute the excess ONCE and attempt exactly that many victims (keep
    # max_dumps - 1 so there's room for the new one we're about to create).
    # Counting only successful unlinks would let two overlapping rotations
    # each treat the other's deletions as "still excess" and remove twice
    # the intended number of files.
    excess = len(dumps) - (max_dumps - 1)
    removed = 0
    for victim in victims[: max(excess, 0)]:
        try:
            victim.unlink()
            removed += 1
        except OSError:
            continue
        _unlink_clean_exit_marker(victim)
    return removed


def open_dump_file(dumps_dir: Path | None = None) -> DumpFile:
    """Create and open a new dump file for this gateway session.

    The returned :class:`DumpFile` wraps a raw OS fd obtained via :func:`os.open`.
    That fd is never closed by Python — it lives until the process exits — so
    ``faulthandler.dump_traceback_later`` can capture it at arm time and rely on
    it remaining valid when the timer fires seconds (or minutes) later.

    Returns the :class:`DumpFile` (caller stores it to prevent GC of the wrapper,
    though the fd itself is OS-level and not GC'd).
    """
    global _active_dump_file  # noqa: PLW0603
    d = dumps_dir or get_dumps_dir()
    d.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = d / f"{DUMP_PREFIX}{ts}{DUMP_SUFFIX}"

    # Use os.open() for a raw fd that is never wrapped in a closable Python
    # buffered layer.
    # Binary mode preserves the header and faulthandler's bytes without CRT
    # newline translation on Windows, matching the binary dump reader.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL  # a start of the same second takes a new name
    if sys.platform == "win32":
        flags |= os.O_NOINHERIT | os.O_BINARY
    else:
        flags |= os.O_CLOEXEC
    try:
        fd = os.open(str(path), flags, 0o600)  # a dump holds stacks and paths: owner-only
    except FileExistsError:
        path = d / f"{DUMP_PREFIX}{ts}-{os.getpid()}{DUMP_SUFFIX}"
        fd = os.open(str(path), flags & ~os.O_EXCL | os.O_TRUNC, 0o600)
    _unlink_clean_exit_marker(path)  # this session has not exited, whatever the name held

    f = DumpFile(fd, path)
    # Write a header so the file is identifiable even before a dump fires.
    # The PID is qualified with its PID domain (host + PID namespace) so a
    # later sweep only trusts a local liveness probe for PIDs it can see, and
    # with the process start ID so a recycled PID cannot masquerade as the
    # owner (omitted where procfs is unavailable — readers then fall back to
    # plain PID liveness).
    start_id = _pid_start_id(os.getpid())
    start_tok = f" start={start_id}" if start_id is not None else ""
    # The build on the FIRST line, never a line of its own: _is_header_only
    # counts header lines, so a fifth would read as a dump with stacks.
    version, install = install_liveness.BUILD_IDENTITY
    head = (
        f"# KiroCrew loop-stall crash dump — opened {ts} {_CLEAN_EXIT_AWARE_TOKEN}"  # brand-ok
        f" version={version} install={install}\n"
        f"# PID: {os.getpid()} @ {_pid_domain()}{start_tok}\n"
        "# If thread stacks appear below, the event loop wedged and faulthandler fired. "
        f"{_ALARM_DUE_TOKEN}"
    )
    f.write(f"{head}{_ALARM_DUE_UNKNOWN}\n\n")
    f._due_offset = len(head.encode("utf-8"))
    _active_dump_file = f
    return f


#: Header token naming when the armed stall alarm is due, in whole epoch
#: seconds on the wall clock, as a fixed-width value overwritten in place.
_ALARM_DUE_TOKEN = "alarm-due="
_ALARM_DUE_WIDTH = 10
_ALARM_DUE_UNKNOWN = "-" * _ALARM_DUE_WIDTH

#: How much later than its recorded due time an alarm must have fired to say
#: the process was not running when it expired. The watchdog records the due
#: time once per poll and every beat moves it, so a recorded value trails the
#: real deadline by up to one poll plus one heartbeat (5 s each by default).
HOST_PAUSE_MIN_LATE_SECS = 20.0


def record_alarm_due(dump: object, due_epoch: float | None) -> None:
    """Write when the armed stall alarm is due into *dump*'s header, in place.

    ``None`` says no alarm is armed. The value has a fixed width, so the
    header keeps its length and line count (``_is_header_only`` counts lines),
    and the write leaves the file offset faulthandler writes at alone.
    The alarm dump that follows a stall then holds both the time the alarm
    was due and, as the file's modification time, the time it fired.
    Never raises.
    """
    if not isinstance(dump, DumpFile):
        return
    offset = dump._due_offset
    if offset is None:
        return
    value = _ALARM_DUE_UNKNOWN if due_epoch is None else f"{int(due_epoch):0{_ALARM_DUE_WIDTH}d}"
    if len(value) != _ALARM_DUE_WIDTH:
        return
    try:
        _write_at(dump, value.encode("ascii"), offset)
    except OSError:
        logger.debug("could not record the stall alarm's due time", exc_info=True)


def _write_at(dump: DumpFile, data: bytes, offset: int) -> None:
    """Write *data* at *offset* of *dump* without moving its fd's file position.

    Windows has no ``os.pwrite``, and faulthandler's timer thread arms there
    too, so the value goes through a second handle on the same path: it has
    its own position, and the dump's fd keeps the one faulthandler writes at.
    No ``O_CREAT``: a dump removed meanwhile is not brought back.
    """
    if hasattr(os, "pwrite"):
        os.pwrite(dump.fileno(), data, offset)
        return
    flags = os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
    fd = os.open(str(dump.path), flags)
    try:
        os.lseek(fd, offset, os.SEEK_SET)
        os.write(fd, data)
    finally:
        os.close(fd)


def _alarm_due(dump_path: Path) -> int | None:
    """The ``alarm-due=`` epoch seconds in *dump_path*'s header, None when absent or unset."""
    try:
        head = _read_dump_head(dump_path)[0]
    except OSError:
        return None
    for line in head.splitlines()[:_HEADER_LINES]:
        _before, found, rest = line.partition(_ALARM_DUE_TOKEN)
        if found:
            value = rest[:_ALARM_DUE_WIDTH]
            return int(value) if value.isdigit() and value.isascii() else None
    return None


def dump_fired_at(dump_path: Path) -> str:
    """When the dump's stacks were written, as UTC ``YYYY-MM-DDTHH:MM:SSZ``.

    A dump's NAME is the time its gateway started, because the file is opened
    at startup; its modification time is the last write, which for a dump
    with stacks is the alarm firing. Raises ``OSError`` when the file is gone.
    """
    mtime = dump_path.stat().st_mtime
    return datetime.fromtimestamp(mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def dump_host_pause_secs(dump_path: Path) -> float | None:
    """How late the stall alarm fired, when that shows a host-wide pause; else None.

    The kernel delivers an expired alarm only when the process next runs. On a
    wedged event loop the process is still scheduled, so the alarm fires on
    time; when the whole host stopped running the gateway past the deadline
    (memory reclaim, a frozen VM, ``SIGSTOP``), it fires on resume, as late as
    the pause outlasted the budget. Lateness of
    :data:`HOST_PAUSE_MIN_LATE_SECS` or more, between the header's recorded
    due time and the file's modification time, is that pause.

    None for a dump without stacks, a header that records no due time (an
    older build, no alarm armed), or an alarm that fired on time.
    """
    try:
        if _is_header_only(dump_path):
            return None
        fired = dump_path.stat().st_mtime
    except OSError:
        return None
    due = _alarm_due(dump_path)
    if due is None:
        return None
    late = fired - due
    return late if late >= HOST_PAUSE_MIN_LATE_SECS else None


#: Bumped by :func:`withdraw_clean_exit`. A marker write records the value it was
#: started under and leaves no marker once it moved, so a write that outlived its
#: caller's bound cannot vouch for an exit that was withdrawn meanwhile.
_withdrawals = 0


def record_clean_exit(withdrawals: int | None = None) -> None:
    """Mark the dump :func:`open_dump_file` opened as ending in an orderly shutdown.

    Creates an empty ``<dump name>.clean`` beside it and never touches the
    dump's own bytes, so every reader that slices the body after the header
    sees what it always saw. Reached through :func:`mark_clean_exit` as the last
    step of each orderly exit and just before an in-place restart's exec, which
    skips that exit. Earlier would vouch for a teardown that can still wedge
    and be killed.

    With *withdrawals* (the :data:`_withdrawals` value when the write was asked
    for), nothing is left once a withdrawal happened since: checked before the
    create and again after it, so a withdrawal on either side of it wins.

    ``O_EXCL`` creates the name or fails, and never follows a link planted
    there. Never raises: a missing marker reads as an unexplained exit, the
    answer that keeps the evidence.
    """
    dump = _active_dump_file
    if dump is None or (withdrawals is not None and withdrawals != _withdrawals):
        return
    marker = _clean_exit_marker(dump.path)
    try:
        os.close(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        logger.debug("could not record clean-exit marker %s", marker, exc_info=True)
        return
    if withdrawals is not None and withdrawals != _withdrawals:
        _unlink_clean_exit_marker(dump.path)


def withdraw_clean_exit() -> None:
    """Remove the marker :func:`record_clean_exit` left, when the exit it vouched for failed."""
    global _withdrawals
    _withdrawals += 1  # first, so a write still in flight sees it after its create
    if _active_dump_file is not None:
        _unlink_clean_exit_marker(_active_dump_file.path)


async def mark_clean_exit() -> None:
    """Run :func:`record_clean_exit` off the loop, bounded at 1 s.

    On an exit or restart path a stalled data home must hold neither the loop
    nor the exit. Raises only a cancellation, and withdraws the mark first: a
    cancelled caller never reaches the exit the mark would vouch for.
    """
    try:
        await _off_loop_bounded(record_clean_exit, _withdrawals)
    except asyncio.CancelledError:
        await unmark_clean_exit()
        raise


async def unmark_clean_exit() -> None:
    """Withdraw the marker when the exit :func:`mark_clean_exit` vouched for did not happen.

    The bump itself is on the caller's thread, before anything is awaited, so a
    write already in flight cannot outlast it. Never raises.
    """
    global _withdrawals
    _withdrawals += 1
    await _off_loop_bounded(withdraw_clean_exit)


#: How long an exit or restart waits on one marker write or removal.
MARKER_STEP_BOUND_SECS = 1.0


async def _off_loop_bounded(step: Callable[..., object], *args: Any) -> None:
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.to_thread(step, *args), timeout=MARKER_STEP_BOUND_SECS)


def newest_dump(dumps_dir: Path | None = None) -> Path | None:
    """Return the most recent dump file, or None if no dumps exist."""
    dumps = _list_dumps(dumps_dir)
    return dumps[-1] if dumps else None


def newest_dump_with_stacks(dumps_dir: Path | None = None) -> Path | None:
    """Return the newest dump that actually contains thread stacks (not just the header).

    A dump file that only has the 4-line header has no stacks to replay: its
    gateway either exited cleanly or died some other way, which
    :func:`unexplained_exits` tells apart for ``kirocrew doctor``.  Startup
    replay and cautious boot only surface dumps that have real content.
    """
    dumps = _list_dumps(dumps_dir)
    for path in reversed(dumps):
        try:
            if not _is_header_only(path):
                return path
        except OSError:
            continue
    return None


def dumps_with_stacks(dumps_dir: Path | None = None) -> int:
    """How many retained dumps carry thread stacks, i.e. how many stalls are on record.

    Two or more inside the retention window is a gateway wedging repeatedly rather
    than once, which no amount of successful restarting makes historical.
    Unreadable files are not counted: a count is only evidence when it is of
    files confirmed to hold stacks.
    """
    total = 0
    for path in _list_dumps(dumps_dir):
        try:
            if not _is_header_only(path):
                total += 1
        except OSError:
            continue
    return total


def unexplained_exits(
    dumps_dir: Path | None = None,
    *,
    is_pid_alive: Callable[[int], bool] = pid_exists,
) -> list[Path]:
    """Header-only dumps whose owner is confirmed dead with no clean-exit marker, oldest first.

    Each is a gateway that ended with neither an orderly shutdown nor a stall
    dump: killed or crashed without the stall alarm firing.
    :func:`sweep_stale_dumps` keeps them, because the header is the only trace
    that gateway was running. A live, foreign-domain or unattributable owner is
    not one, as for the sweep.
    """
    found = []
    for path in _list_dumps(dumps_dir):
        if _owner_alive(path, is_pid_alive) is not False:
            continue
        try:
            if _is_header_only(path) and not _exited_cleanly(path):
                found.append(path)
        except OSError:
            continue
    return found


def unclean_exit_proven(
    dumps_dir: Path | None = None,
    *,
    now: float | None = None,
    is_pid_alive: Callable[[int], bool] = pid_exists,
) -> str:
    """The boot id of the gateway that ran last, when it crashed after its restore; else "".

    Only the newest dump not this process's own decides: no `.clean` or `.stopping` (an
    unreadable one counts), its owner confirmed dead, ``alarm-due=`` at most
    ``restart_resume._INTENT_MAX_AGE_SECS`` old, and :data:`RESTORED_SUFFIX` (a start that
    crashed before it may hold the last stop's records half acted on). Never raises.
    """
    try:
        from kiro_crew.dashboard.restart_resume import _INTENT_MAX_AGE_SECS

        current = time.time() if now is None else now
        own = _active_dump_file.path if _active_dump_file is not None else None
        for path in reversed([p for p in _list_dumps(dumps_dir) if p != own]):
            if _exited_cleanly(path) or _marked(path, PLANNED_EXIT_SUFFIX):
                return ""
            if _owner_alive(path, is_pid_alive) is not False:
                return ""
            due = _alarm_due(path)
            fresh = due is not None and current - due <= _INTENT_MAX_AGE_SECS
            later = later_boot_reached_healthy(path, dumps_dir) and not dump_owner_reached_healthy(
                path, dumps_dir
            )
            restored = os.path.lexists(f"{path}{RESTORED_SUFFIX}")  # unreadable = absent
            return path.name if fresh and restored and not later else ""
    except Exception:
        logger.warning("Could not tell how the last gateway ended", exc_info=True)
    return ""


#: :func:`unclean_exit_proven` for this start, read once by :func:`crashed_boot_id`.
_boot_unclean_exit: str | None = None
_boot_unclean_exit_lock = threading.Lock()


def crashed_boot_id() -> str:
    """The crashed start whose runs this start continues, or "". BLOCKING on the first call.

    Read once per process, first by the watchdog setup before its dump sweep. One crash
    proves once: only the start that creates its :data:`USED_SUFFIX` marker takes it, so
    a marker already there or one that cannot be written answers "". Never raises.
    """
    global _boot_unclean_exit  # noqa: PLW0603
    with _boot_unclean_exit_lock:
        if _boot_unclean_exit is None:
            boot = unclean_exit_proven()
            used = bool(boot) and record_marker(USED_SUFFIX, get_dumps_dir() / boot)
            _boot_unclean_exit = boot if used else ""
        return _boot_unclean_exit


def dump_superseded(dump_path: Path, dumps_dir: Path | None = None) -> bool:
    """True iff a later LOCAL session's own pre-created file sits after *dump_path*.

    Every gateway start pre-creates a dump file so faulthandler has a stable fd, so
    such a file is the footprint of a session that began after *dump_path* was
    written — and while it is still header-only, that session has not wedged. A
    superseded dump describes a past incident rather than the state of the gateway
    running now, which is the difference between "this is why the gateway is broken"
    and "this is what happened on Tuesday".

    A successor only counts as that evidence when all three hold:

    * it is **header-only** — a newer file that itself carries stacks is a second
      stall, not a session that survived;
    * its header names **this** PID domain — a data home shared with another host
      or PID namespace (the case ``sweep_stale_dumps`` and ``rotate_dumps``
      already model) collects files whose existence says nothing about a local
      restart; and
    * it is **readable** — an unreadable file is not evidence of anything.

    Anything short of that returns ``False`` and keeps the stall visible, because
    every caller acts on ``True`` by downgrading what it reports, and silently
    reclassifying a real stall as history is the expensive direction.
    """
    try:
        anchor = dump_path.stat().st_mtime
    except OSError:
        return False
    for path in reversed(_list_dumps(dumps_dir)):
        if path == dump_path:
            continue
        try:
            if path.stat().st_mtime <= anchor:
                break  # sorted oldest-first, so nothing later remains
        except OSError:
            continue
        owner = _dump_owner(path)
        if owner is None or owner[1] != _pid_domain():
            continue  # unattributable, or another host's file
        try:
            if _is_header_only(path):
                return True
        except OSError:
            continue
    return False


def claim_dump_notification(dump_path: Path, dumps_dir: Path | None = None) -> bool:
    """Claim the right to notify about *dump_path*, once per dump.

    A dump stays on disk for up to a week and is re-detected on every gateway
    start, so notifying unconditionally would turn one stall into a week of
    identical alerts on every restart. The dump's own filename is the natural
    idempotency key. Returns True the first time it is claimed, False after.

    Best-effort: on any I/O failure it returns True (notify rather than go
    silent about a crash), since a duplicate alert is a much cheaper failure
    than a suppressed one.
    """
    try:
        marker = (dumps_dir or get_dumps_dir()) / ".notified"
        already = ""
        if marker.is_file():
            already = marker.read_text(encoding="utf-8", errors="replace").strip()
        if already == dump_path.name:
            return False
        marker.write_text(dump_path.name + "\n", encoding="utf-8")
        return True
    except OSError:
        logger.debug("crash-dump notification marker unavailable", exc_info=True)
        return True


def dump_age_seconds(dump_path: Path) -> float:
    """Return age of a dump file in seconds (never negative).

    ``st_mtime`` and ``time.time()`` are both derived from the wall clock, but a
    just-written file's mtime can round marginally AHEAD of an immediately
    following ``time.time()`` (sub-microsecond float jitter, or higher-resolution
    filesystem timestamps), yielding a tiny negative delta. An age is physically
    never negative, so clamp to 0.0 — otherwise callers comparing/formatting the
    age see a nonsensical negative right after a dump is created.
    """
    return max(0.0, time.time() - dump_path.stat().st_mtime)


#: The most threads, and frames per thread, faulthandler lists in one dump
#: (CPython's ``MAX_NTHREADS`` and ``MAX_FRAME_DEPTH``). Past the thread limit
#: it writes ``...`` and stops; it lists the newest thread first, so the oldest
#: (the main thread, where the event loop runs) is the one it leaves out.
FAULTHANDLER_MAX_THREADS = 100
FAULTHANDLER_MAX_FRAMES = 100

#: Header of the block the loop watchdog writes for the event-loop thread
#: before the alarm's dump, so the dump holds that stack however many threads
#: there are (``loop_watchdog.LoopStallWatchdog._write_loop_stack``).
LOOP_THREAD_HEADER = "Loop thread"

#: The line a reader shows in place of the wedged thread when faulthandler cut
#: the dump at its thread limit and the loop thread's own block is absent.
LOOP_THREAD_MISSING_NOTE = (
    f"(the event-loop thread is not in this dump: faulthandler lists only the newest "
    f"{FAULTHANDLER_MAX_THREADS} threads)"
)

#: How a per-thread stack header starts, e.g.
#: ``Thread 0x00007f72c082b640 (most recent call first):``,
#: ``Current thread 0x... (most recent call first):`` or the watchdog's
#: ``Loop thread 0x... (most recent call first):``.
_THREAD_HEADER_PREFIXES = ("Current thread 0x", "Thread 0x", f"{LOOP_THREAD_HEADER} 0x")


def _is_thread_header(line: str) -> bool:
    """True when *line* opens a thread's block: a known prefix and a hex ident."""
    return line.startswith(_THREAD_HEADER_PREFIXES) and _block_ident([line]) is not None


def _split_stack_content(stack_lines: list[str]) -> tuple[list[str], list[list[str]]]:
    """Split dump stack content into (preamble, per-thread blocks).

    *stack_lines* is the dump content AFTER the file header, empty lines
    removed.  The preamble is anything before the first thread header
    (faulthandler's ``Timeout (0:00:25)!`` marker) and every ``# `` note, so no
    note is lost with the block it follows.  Each block starts with a
    ``Thread 0x...`` / ``Current thread 0x...`` header line and carries that
    thread's frames.
    """
    preamble: list[str] = []
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for ln in stack_lines:
        if _is_thread_header(ln.strip()):
            current = [ln]
            blocks.append(current)
        elif current is None or ln.startswith("# "):  # the watchdog's CPU note follows its block
            preamble.append(ln)
        else:
            current.append(ln)
    return preamble, blocks


def _wedged_thread_block(blocks: list[list[str]]) -> list[str] | None:
    """Return the stack block of the thread the event loop wedged on.

    In order: faulthandler's block (``Current thread`` or ``Thread``) for the
    same thread as the watchdog's ``Loop thread`` block; the ``Loop thread``
    block; a
    ``Current thread`` marker (dumps taken synchronously from Python mark the
    dumping thread); otherwise the last block, because CPython dumps threads newest-first and
    the MAIN thread, where the gateway's asyncio loop runs, comes LAST.  The
    blocks at the top are typically idle thread-pool workers parked in
    ``Queue.get``, useless for diagnosing the stall.

    ``None`` when the dump ends in faulthandler's ``...``: it stopped at
    :data:`FAULTHANDLER_MAX_THREADS` threads, so the last block is the 100th
    newest thread, not the main thread, and naming it would point at the
    wrong stack.
    """
    if not blocks:
        return None
    loop = next((b for b in blocks if b[0].lstrip().startswith(LOOP_THREAD_HEADER)), None)
    current = next((b for b in blocks if b[0].lstrip().startswith("Current thread")), None)
    if loop is not None:
        # faulthandler's own stack of that thread, taken when the dump fired, is
        # newer than the watchdog's. Its label is ``Current thread`` on the
        # alarm path and ``Thread`` on faulthandler's timer path.
        ident = _block_ident(loop)
        fatal = next((b for b in blocks if b is not loop and _block_ident(b) == ident), None)
        return fatal if fatal is not None else loop
    if current is not None:
        return current
    if _cut_at_thread_limit(blocks):
        return None
    return blocks[-1]


def _block_ident(block: list[str]) -> int | None:
    """The thread ident a ``<kind> thread 0x...`` or ``Thread 0x...`` header names."""
    for word in block[0].split():
        if word.startswith("0x"):
            try:
                return int(word, 16)
            except ValueError:
                return None
    return None


def _cut_at_thread_limit(blocks: list[list[str]]) -> bool:
    """True when faulthandler stopped listing threads (its trailing ``...``).

    Only the unindented marker: faulthandler ends a thread whose stack runs
    past its frame limit with an indented ``  ...`` inside that thread's block,
    and that dump still lists every thread.
    """
    return bool(blocks) and blocks[-1][-1].rstrip() == "..."


def dump_first_stack_lines(dump_path: Path, max_lines: int = 5) -> list[str]:
    """Extract the most diagnostic stack lines from a dump file.

    Returns the faulthandler preamble (``Timeout (...)!``) followed by the top
    frames of the WEDGED thread's stack — not merely the first lines of the
    file.  faulthandler writes threads newest-first, so the top of the file is
    typically an idle thread-pool worker; labelling that "stuck at" (as
    ``kirocrew doctor`` does) actively misleads whoever is diagnosing the
    stall, while the actually-wedged main thread sits at the bottom.

    Falls back to the raw top-of-file lines when no thread headers are
    recognizable (malformed or foreign dump content).
    """
    try:
        lines = _read_dump_lines(dump_path)
    except OSError:
        return []
    stack_lines = [ln for ln in lines[_HEADER_LINES:] if ln.strip()]
    preamble, blocks = _split_stack_content(stack_lines)
    wedged = _wedged_thread_block(blocks)
    if wedged is None:
        if _cut_at_thread_limit(blocks):
            return (preamble + [LOOP_THREAD_MISSING_NOTE])[:max_lines]
        return stack_lines[:max_lines]
    return (preamble + wedged)[:max_lines]


def dump_owner_identity(dump_path: Path) -> tuple[int, str | None, str | None] | None:
    """``(pid, pid_domain, start_id)`` of the gateway that wrote *dump_path*.

    The full identity, for a reader that must tell the crashed gateway from a
    later process holding the same PID number: a replacement container is PID 1
    like the one it replaced, and a recycled PID on one host is live while its
    owner is gone. ``pid_domain`` / ``start_id`` are ``None`` where the header
    predates them or procfs was unavailable; a reader then falls back to the
    number alone.
    """
    return _dump_owner(dump_path)


def current_process_identity() -> tuple[str, str | None]:
    """``(pid_domain, start_id)`` of THIS process -- what its dump header
    records, offered so a sibling file written by the same process (a cron
    in-flight marker) carries the same identity and can be joined to it."""
    return _pid_domain(), _pid_start_id(os.getpid())


def pid_identity_alive(pid: int, pid_domain: str | None, start_id: str | None) -> bool | None:
    """Liveness of the process a recorded ``(pid, pid_domain, start_id)`` names.

    The same three-way answer as :func:`_owner_alive`, for a record that is not a
    dump header: ``None`` when the PID belongs to a domain this process cannot
    probe (another host, another PID namespace -- a replacement container's
    PID 1 says nothing about the PID 1 that died), ``False`` when the PID is
    gone or is live under a different start id (recycled), ``True`` when it is
    this process or a live PID whose start id matches (or is unknowable on
    either side, the conservative direction). A record without a domain is
    probed locally like a pre-domain header.

    "Unknowable" includes a recorded value that is not the same KIND of
    identity as the one read now — a marker written before this build carries
    a ``ps``-rendered token, and calling that a mismatch would report a run
    that is still executing as abandoned. See :func:`_start_ids_comparable`.

    The supervisor an in-app restart left as this process's ancestor is ``False``
    too: the run it recorded ended with the exec. See
    :func:`_is_this_gateways_exec_supervisor`.
    """
    if pid_domain is not None and pid_domain != _pid_domain():
        return None
    if start_id is not None:
        # Before the own-PID shortcut: a restarted gateway can be handed the
        # crashed one's PID, and then "this process" is NOT the writer.
        current = _pid_start_id(pid)
        if current is not None and _start_ids_comparable(start_id, current) and current != start_id:
            return False
    if pid == os.getpid():
        return True
    if not pid_exists(pid):
        return False
    return not _is_this_gateways_exec_supervisor(pid)


def dump_wedged_frames(dump_path: Path) -> list[str]:
    """Every frame line of the WEDGED thread's stack (see ``_wedged_thread_block``).

    Unlike :func:`dump_first_stack_lines` this returns the whole block and no
    preamble: the stall attribution walks all of it looking for the frame that
    names the surface (a cron run, a dashboard turn, a channel dispatcher), and
    that frame sits far below the top-of-stack gate frames.
    """
    try:
        lines = _read_dump_lines(dump_path)
    except OSError:
        return []
    stack_lines = [ln for ln in lines[_HEADER_LINES:] if ln.strip()]
    _preamble, blocks = _split_stack_content(stack_lines)
    wedged = _wedged_thread_block(blocks)
    return list(wedged) if wedged is not None else []


def dump_replay_lines(
    dump_path: Path, *, max_lines: int = 120, max_bytes: int = 8192
) -> tuple[list[str], bool]:
    """Read dump stack content for journal replay, respecting size caps.

    Returns (lines, truncated) — up to *max_lines* non-empty stack lines
    totalling at most *max_bytes* of text.  *truncated* is True when the
    dump exceeded either limit.

    The wedged thread's stack (see :func:`_wedged_thread_block`) is replayed
    FIRST, before the other threads, so the one stack that explains the stall
    always survives the caps.  Real dumps routinely exceed them — a gateway
    with a saturated default executor produces 200+ stack lines of idle
    workers, and top-down order truncates the replay before ever reaching the
    main thread, leaving a journal of only ``Queue.get`` workers and
    ``[truncated]``.
    """
    try:
        all_lines = _read_dump_lines(dump_path)
    except OSError:
        return [], False
    stack_lines = [ln for ln in all_lines[_HEADER_LINES:] if ln.strip()]
    preamble, blocks = _split_stack_content(stack_lines)
    wedged = _wedged_thread_block(blocks)
    if wedged is not None:
        others = [ln for block in blocks if block is not wedged for ln in block]
        stack_lines = preamble + wedged + others
    elif _cut_at_thread_limit(blocks):
        stack_lines = [LOOP_THREAD_MISSING_NOTE, *stack_lines]
    result: list[str] = []
    total = 0
    for ln in stack_lines:
        if len(result) >= max_lines or total + len(ln) > max_bytes:
            return result, True
        result.append(ln)
        total += len(ln)
    return result, False


#: Marker recording the identity of the gateway process that last completed
#: startup. Lives beside the dumps because it answers a question only a dump
#: reader asks, and it is swept by the same data-home lifecycle.
HEALTHY_MARKER_NAME = "last-healthy-boot"

#: The marker is one short line. Bounding the read keeps a marker that grew
#: -- or was replaced by something large -- from being pulled into memory on
#: the boot path.
_HEALTHY_MARKER_MAX_BYTES = 256


def _healthy_marker_path(dumps_dir: Path | None = None) -> Path:
    return (dumps_dir or get_dumps_dir()) / HEALTHY_MARKER_NAME


def _read_healthy_marker(dumps_dir: Path | None = None) -> tuple[str, float]:
    """Read the marker and its mtime without letting its path decide how long it takes.

    The marker sits in the data home's dumps directory, which the agent can
    write to. ``read_text`` would FOLLOW a symlink planted at that name and
    BLOCK opening a FIFO, and the caller's ``except`` cannot catch a hang --
    cautious boot would wait forever on a file whose whole purpose is to make
    boots faster, on the boot path, with no recovery.

    The open refuses a symbolic link at the name with ``ELOOP`` on every OS (a
    Windows junction included; a link in a parent directory is still
    followed) and is non-blocking on POSIX, so a FIFO's open returns instead
    of waiting for a writer. Anything else that is not a regular file reads
    as absent, the same conservative answer a missing marker gives.
    """
    fd = platform_compat.open_file_no_reparse(
        _healthy_marker_path(dumps_dir), nonblocking=True, links_only=True
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return "", 0.0
        return os.read(fd, _HEALTHY_MARKER_MAX_BYTES).decode("utf-8", "replace"), info.st_mtime
    finally:
        os.close(fd)


def record_healthy_boot(dumps_dir: Path | None = None) -> None:
    """Record that THIS process finished its start.

    Written once (``_dispatch_healthy_boot_marker``): by the API-only server at
    ready, and by the dashboard, later than ready, when every saved chat is back,
    the enabled apps have started and the boot MCP probe is over. The
    content is this process's own ``(pid, domain, start_id)`` — the same
    identity triple a dump header carries — so a later boot can ask whether
    the instance that wrote a given dump had ever finished starting up.

    Never raises: the marker is an optimisation for the NEXT boot, and a data
    home that cannot take the write must not fail a gateway that is otherwise
    healthy. A missing marker reads as "did not reach healthy", which is the
    conservative answer.
    """
    try:
        pid = os.getpid()
        line = f"{pid} {_pid_domain()} {_pid_start_id(pid) or '-'}" + chr(10)
        # Through atomic_write for its UNIQUE O_EXCL temp file, not just for
        # the rename. A temp name derived from the PID is fully predictable and
        # this directory is agent-writable, so a symlink planted at that name
        # would be FOLLOWED by a plain write and would truncate whatever it
        # points at, with no recovery -- the same reasoning as the read side's
        # refusal of a link. newline= keeps the byte on disk the one the reader
        # splits on.
        atomic_write(_healthy_marker_path(dumps_dir), line, newline="")
    except Exception:  # noqa: BLE001 - never fail a healthy boot over a hint
        logger.debug("could not record healthy-boot marker", exc_info=True)


def dump_owner_reached_healthy(dump_path: Path, dumps_dir: Path | None = None) -> bool:
    """Did the gateway that wrote *dump_path* ever finish starting up?

    True only when the marker names the SAME process as the dump header: same
    PID, same PID domain, and a start identity present and equal on both
    sides. Anything less is False.

    The asymmetry is deliberate. A false True says "the startup battery is
    exonerated" and removes the stagger, which is exactly how a host that
    wedges during startup re-wedges; a false False only costs a slower boot,
    which is the behaviour that exists today. So a missing marker, a missing
    start identity on either side (a platform
    :func:`platform_compat.get_process_start_id` does not cover), a recycled
    PID, or a marker from another host all answer False.
    """
    try:
        owner = _dump_owner(dump_path)
        if owner is None:
            return False
        pid, domain, start_id = owner
        if domain is None or start_id is None:
            return False
        raw = _read_healthy_marker(dumps_dir)[0].strip()
        parts = raw.split()
        if len(parts) != 3:
            return False
        m_pid, m_domain, m_start = parts
        if m_start == "-":
            return False
        return m_pid == str(pid) and m_domain == domain and m_start == start_id
    except Exception:  # noqa: BLE001 - unreadable marker means "not healthy"
        return False


def later_boot_reached_healthy(dump_path: Path, dumps_dir: Path | None = None) -> bool:
    """Did a gateway in the dump's PID domain finish starting up after *dump_path*'s stall?

    The marker holds only the newest gateway that finished its start, so
    once a recovery boot comes up healthy it names that boot, not the dump's
    own writer. A marker written after the dump's last write (the stall) says a
    whole startup battery ran in that PID domain since. Same asymmetry as
    :func:`dump_owner_reached_healthy`: a dump header without a PID domain, a
    marker from another domain, or a marker not strictly newer answer False.
    """
    try:
        owner = _dump_owner(dump_path)
        if owner is None or owner[1] is None:
            return False
        raw, marker_mtime = _read_healthy_marker(dumps_dir)
        parts = raw.split()
        return len(parts) == 3 and parts[1] == owner[1] and marker_mtime > dump_path.stat().st_mtime
    except Exception:  # noqa: BLE001 - unreadable marker means "not healthy"
        return False
