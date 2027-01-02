"""Chain a batch onto the SEL's live log, and keep the chain tip anchored to that file.

Each batch is stamped with the HMAC chain and appended only after the opened file is
checked by descriptor against the one the tip was read from; a log another process
rotated or appended to is re-anchored and the batch chained again, and an append that
cannot be made with a valid link raises ``SelChainContention``. The tip is recovered
from the last complete record, skipping a truncated tail.

Each function here whose first parameter is ``self`` is a ``SecurityEventLog`` method:
the class binds it by name, so it reads and writes the log's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller. Module
names this code reads are patched through ``kiro_crew.sel``, which reaches every member
of the family that binds them (``kiro_crew._facade_mirror``).

Instance fields written: ``_last_hash``, ``_live_seen``, ``_own_end``, ``_tip_unknown``.

Instance fields read: ``_path``.
"""

from __future__ import annotations

import errno
import json
import logging
import os
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.atomic_write import _write_all, text_bytes
from kiro_crew.sel_chain_lock import _on_event_loop

if TYPE_CHECKING:
    from kiro_crew.sel import SecurityEvent, SecurityEventLog

#: The SEL's own logger: this code logs under ``kiro_crew.sel``.
logger = logging.getLogger("kiro_crew.sel")


class _ChainTipBeyondBound(OSError):
    """The chain tip lies past a bounded tail read.

    An OSError subclass so the append path's existing fail-closed handling
    covers it, like any other tip read that fails.
    """


# Re-chain attempts when a concurrent rotation replaces the live log between
# chaining and appending. Each collision is a lost microsecond race; after this
# many the record is written unguarded, because a missing audit record is worse
# than one suspect chain link.
_APPEND_RETRIES = 3


class _LiveLogReplaced(Exception):
    """The live log was swapped by another process between chaining and appending.

    Internal control flow only: raised by ``_append_lines_locked`` BEFORE anything
    is written and handled by ``_append_chained_locked``, which re-anchors and
    chains the batch again. Never escapes the module.
    """


class SelChainContention(OSError):
    """Repeated foreign writes prevented a correctly-chained append.

    Deliberately an ``OSError``: this class already has one answer for an audit
    that cannot be written, and it is not "write it wrong". A ``critical=True``
    caller re-raises and refuses the action it was about to audit (audit-or-deny),
    and the background writer drops the batch with a warning exactly as it does
    for a full disk. Raising the same TYPE those paths already handle keeps that
    behaviour without a new branch at either site.

    Reaching this needs a foreign write to land between our chaining and our open
    on every one of ``_APPEND_RETRIES + 1`` attempts.
    """


# Named by the path callers import them from: a traceback, or a warning logged with
# ``exc_info``, renders each raised class as ``module.qualname``, and that text names
# ``kiro_crew.sel``.
_ChainTipBeyondBound.__module__ = "kiro_crew.sel"
_LiveLogReplaced.__module__ = "kiro_crew.sel"
SelChainContention.__module__ = "kiro_crew.sel"


def _live_log_moved_on(previous: tuple[int, int, int], current: tuple[int, int, int]) -> bool:
    """Whether the live log has moved off the file+position *previous* describes.

    Both arguments are ``(st_dev, st_ino, st_size)``. ONE predicate serves both the
    pre-append check and the post-open guard, because they are asking the same
    question and answering it differently is how a stale tip survives a collision:
    a detector that fires on growth paired with a re-anchor that only reacts to a
    shrink leaves the retry writing the very ``prev_hash`` the collision proved
    wrong.

    Two independent signals:

    * a DIFFERENT inode -- the file was replaced (a rotation). Skipped when either
      inode is 0, which some Windows filesystems report instead of a usable index.
    * a DIFFERENT size -- somebody appended, so the file ends somewhere other than
      where we chained from. This also covers the case no inode comparison can see: a
      rotator anchored on an ABSENT replacement has no inode, and only the size
      reveals that another process already put a record there.

    Our OWN writes never trip this. The anchor is refreshed from the fd's
    post-write ``fstat`` on every append, so a difference means somebody else.
    """
    prev_dev, prev_ino, prev_size = previous
    cur_dev, cur_ino, cur_size = current
    if prev_ino and cur_ino and (prev_ino, prev_dev) != (cur_ino, cur_dev):
        return True
    return prev_size != cur_size


def _live_log_replaced(previous: tuple[int, int, int], current: tuple[int, int, int]) -> bool:
    """Whether a move :func:`_live_log_moved_on` reports was a replacement, not an append.

    It only picks a log line. Every process sharing the data home appends to this
    log, so a foreign append is the routine case and is not logged. A replaced file
    (a new inode, or a smaller size: the log is append-only) is what a rotation
    leaves, and is logged. shortcut: where the filesystem reports inode 0, a
    replacement that already grew past ``previous`` reads as an append.
    """
    prev_dev, prev_ino, prev_size = previous
    cur_dev, cur_ino, cur_size = current
    if prev_ino and cur_ino and (prev_ino, prev_dev) != (cur_ino, cur_dev):
        return True
    return cur_size < prev_size


def _identity_changed(expect: tuple[int, int, int], actual: os.stat_result) -> bool:
    """Whether an opened fd has diverged from the file+position *expect* describes.

    Thin adapter over :func:`_live_log_moved_on` so the guard and the pre-append
    check cannot drift apart.
    """
    return _live_log_moved_on(expect, (actual.st_dev, actual.st_ino, actual.st_size))


def _append_chained_locked(self: SecurityEventLog, events: list[SecurityEvent]) -> None:
    """Chain *events* onto the live log, re-chaining if it moves under us.

    Caller holds the cross-process chain lock AND ``_lock``. The tip is
    rolled back on any failure so a record never chains off a hash that was
    not persisted.

    The retry survives under the chain lock because the lock orders sibling
    APPENDS, not everything that can move the file: this instance's cached
    tip is stale when a sibling appended before we took the lock, and a
    sibling's ROTATION — serialized by the rotation lock, not this one —
    can rename the file between our chaining and our open. In both cases
    the append VALIDATES the file it opened and re-chains — see
    :meth:`_append_lines_locked`.

    EVERY attempt is validated, including the last. When the retries are
    exhausted the batch is NOT written; :class:`SelChainContention` is raised.

    An earlier revision wrote the final attempt unguarded, reasoning that a
    missing audit record is worse than one suspect chain link. That was wrong
    twice over. A knowingly-broken link does not read as "one imperfect
    record" -- it makes ``security verify`` report the log as COMPROMISED, and
    an investigator cannot tell that false signal apart from real tampering.
    This PR already deleted the rotation record's predecessor-hash claim on
    exactly that principle (a check that can fire on a benign cause is worse
    than no check); writing a bad link is the same mistake with the sign
    flipped. And it invented a third behaviour: this class already answers an
    unwritable audit by DENYING the action (``critical=True``, audit-or-deny)
    or by dropping the batch with a warning (best-effort) -- never by writing
    something it knows to be corrupt.

    Raising an ``OSError`` subclass is what routes it correctly with no new
    plumbing: a critical caller re-raises and refuses the action it was about
    to audit, and the background writer treats it exactly as it already treats
    a full disk.
    """
    if self._tip_unknown:
        self._reanchor_now()  # construction could not read the tip; raises if it still cannot
    for attempt in range(_APPEND_RETRIES + 1):
        prev_last_hash = self._last_hash
        lines = self._chain_locked(events)
        try:
            self._append_lines_locked(lines, expect=self._live_seen)
            return
        except _LiveLogReplaced:
            # The guard proved the file moved on between our chaining and our
            # open, and the records were never written. Roll the tip back, then
            # re-anchor UNCONDITIONALLY -- the question the predicate would ask
            # has already been answered by the collision itself.
            self._last_hash = prev_last_hash
            seen = self._live_seen
            self._reanchor_now()
            current = self._live_seen
            # A sibling's append between our chaining and our open is routine;
            # only a replaced file earns the line (see _live_log_replaced).
            if seen is None or current is None or _live_log_replaced(seen, current):
                logger.info(
                    "SEL live log moved on mid-append; re-chaining this batch (attempt %d of %d)",
                    attempt + 1,
                    _APPEND_RETRIES + 1,
                )
        except OSError:
            self._last_hash = prev_last_hash  # nothing persisted — roll back
            raise
    raise SelChainContention(
        f"could not append {len(events)} SEL event(s) with a valid chain link "
        f"after {_APPEND_RETRIES + 1} attempts: another process kept writing to "
        "the live log between chaining and appending"
    )


def _chain_locked(self: SecurityEventLog, events: list[SecurityEvent]) -> list[str]:
    """Stamp the HMAC chain onto *events* and return their JSONL lines.

    Advances ``_last_hash`` to the last event's hash once every line is built,
    so an event the hash step cannot take (metadata json cannot write) leaves
    the tip on the last record written, not on a hash of this batch that never
    reaches the file. Caller holds ``_lock`` and is responsible for rolling
    the tip back if the write does not land.
    """
    lines: list[str] = []
    tip = self._last_hash
    for event in events:
        event.prev_hash = tip
        event.entry_hash = tip = self._compute_hash(event)
        lines.append(json.dumps(asdict(event)) + "\n")
    self._last_hash = tip
    return lines


def _append_lines_locked(
    self: SecurityEventLog, lines: list[str], *, expect: tuple[int, int, int] | None = None
) -> None:
    """Append already-chained JSONL *lines* to the live log. Caller holds ``_lock``.

    ``expect`` is the identity of the file whose tip *lines* were chained from.
    When given, the file actually opened is validated BY FD before anything is
    written, and :class:`_LiveLogReplaced` is raised if it is a different file.

    This is what makes a lock-free append safe against a concurrent rotation,
    and why the check is on the FD rather than on the path. Two outcomes, both
    correct:

    * the rename has NOT happened yet -- we hold the old inode, the identity
      matches, we write, and the winner's rename carries our record into the
      segment still correctly chained off the tip we used;
    * the rename HAS happened -- ``O_CREAT`` gave us a brand-new file with a
      different inode, we notice before writing, and the caller re-anchors and
      re-chains instead of leaving a record whose ``prev_hash`` lives in
      another file.

    A path ``stat`` cannot do this: whatever it observed may be replaced before
    the ``open`` that follows it.
    """
    # Use os.open with explicit 0o600 mode to prevent other users
    # from reading the security audit log.
    # O_BINARY: the bytes below already carry os.linesep (text_bytes).
    flags = os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    try:
        # The gateway also reads the last entry it knows through it (``audit_end``).
        fd = os.open(self._path, flags | (os.O_RDWR if self._end else os.O_WRONLY), 0o600)
    except PermissionError:
        if self._end is None:
            raise
        fd = os.open(self._path, flags | os.O_WRONLY, 0o600)  # the event matters more
    # Owner-only before any byte is written, re-asserted on every append so a log
    # that pre-existed with a wider mode or DACL is repaired too. Calling-thread
    # rule of ``write_config_atomically``: on the event loop on Windows a
    # non-local volume skips the DACL, as the write would stall on SMB.
    lock_down = True
    if not platform_compat.IS_POSIX and _on_event_loop():
        try:
            lock_down = platform_compat.windows_acl.volume_is_local(self._path)
        except Exception:  # noqa: BLE001 - an unknown volume is not a local one
            lock_down = False
        if not lock_down:
            logger.warning(
                "SEL audit log %s is on a non-local volume and this append ran on "
                "the event loop, so the owner-only DACL was skipped",
                self._path,
            )
    if lock_down:
        try:
            platform_compat.restrict_to_owner(self._path)
        except OSError:
            logger.warning(
                "SECURITY: Failed to make SEL audit log %s owner-only", self._path, exc_info=True
            )
    try:
        actual = os.fstat(fd)
        if expect is not None and _identity_changed(expect, actual):
            raise _LiveLogReplaced("live log was replaced between chaining and appending")
        if self._end is not None:
            self._end.before_append(fd)
        # If a crash mid-append left a truncated tail line WITHOUT a
        # trailing newline, writing directly (O_APPEND) would glue
        # this record onto the corrupt fragment, forming a single
        # unparseable line. _read_last_hash() recovers the correct
        # prev_hash from the last complete record, but that glued
        # line stays unreadable by verify_integrity — so the new
        # event, though correctly chained, is orphaned from every
        # parseable record. Insert a newline boundary first so the
        # new record starts on a fresh, parseable line. We do NOT
        # truncate the corrupt fragment: the SEL log is append-only
        # forensic evidence, and the fragment is preserved as its
        # own (skipped) line.
        #
        # A log that is as this instance's own last append left it ends in the
        # newline that append wrote, so its last byte is not read: on Windows
        # every open after a write is a new antivirus scan of the whole log.
        text = "".join(lines)
        untouched = bool(actual.st_ino) and self._own_end == _end_identity(actual)
        if not untouched and self._ends_without_newline():
            text = "\n" + text
        # A full disk keeps the bytes a failed write already accepted, and the
        # caller reports the batch as failed (critical deny / best-effort drop).
        # Left in place, that fragment is an unparseable line that makes every
        # later ``security verify`` answer COMPROMISED for a cause that is not
        # tampering. So take back exactly the bytes THIS call wrote: ``size`` is
        # read after the fd is open, so a fragment a crash left before this
        # append is kept. The truncate is safe because the caller holds the
        # cross-process chain lock, so no sibling appended after ``size``. The
        # bytes are the ones the text-mode open this replaced wrote (UTF-8,
        # ``\n`` as ``os.linesep``); raw ``os.write`` avoids a buffered wrapper
        # whose close retries a failed flush after we would have truncated.
        size = actual.st_size
        data = text_bytes(text)
        try:
            _write_all(fd, data, self._path)
        except BaseException:
            try:
                os.ftruncate(fd, size)
            except OSError:
                logger.warning(
                    "SEL could not take back a failed append to %s", self._path, exc_info=True
                )
            raise
        # Record what we wrote to from the FD, not the path: if a rotation
        # renames the path immediately after this write, the file we actually
        # appended to is the one we must remember, so the NEXT append's guard
        # can see that it has moved on.
        written = os.fstat(fd)
        if self._end is not None:
            self._end.after_append(text_bytes(lines[-1]), size + len(data))
    finally:
        os.close(fd)
    self._live_seen = (written.st_dev, written.st_ino, written.st_size)
    self._own_end = _end_identity(written) if written.st_size == size + len(data) else None


def _end_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    """What says the log still ends as an append left it: the file, its size and its write
    time. A byte changed in place moves the time alone."""
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _live_size(self: SecurityEventLog) -> int:
    """Size of the live log on disk, or 0 when it is absent/unreadable."""
    try:
        return self._path.stat().st_size
    except OSError:
        return 0


def _live_identity(self: SecurityEventLog) -> tuple[int, int, int]:
    """``(st_dev, st_ino, st_size)`` of the live log, zeros when absent."""
    try:
        st = self._path.stat()
    except OSError:
        return (0, 0, 0)
    return (st.st_dev, st.st_ino, st.st_size)


def _probe_live(self: SecurityEventLog) -> tuple[int, int, int] | None:
    """:meth:`_live_identity`, but ``None`` when a failed stat leaves it unknown."""
    try:
        st = self._path.stat()
    except OSError as exc:
        return (0, 0, 0) if exc.errno == errno.ENOENT else None
    return (st.st_dev, st.st_ino, st.st_size)


def _reanchor_if_replaced(self: SecurityEventLog) -> int:
    """Refresh the cached chain tip if the live log was replaced. Returns its size.

    Caller holds ``_lock``. This is the ONE stat the rotation check already
    needed, so detecting a foreign rotation is free.

    Why it is needed: several processes share one data home and append to this
    file, each caching its own tip in ``_last_hash`` and never re-reading it.
    When ANOTHER process rotates, this process's next append usually does not
    see the cap at all (the live log is small and fresh), so it never enters
    the rotation window — and it would chain its record off a tip that now
    lives inside the closed segment. Unlike the pre-existing interleaving
    race, which needs two appends to actually collide, that break is
    GUARANTEED for every process after every foreign rotation, so rotation
    must not leave it standing.

    Detection needs no lock and no extra syscall. The live log is append-only,
    so it can never shrink: a smaller size than we last wrote means the file
    was replaced. ``st_ino`` catches the same event where the filesystem
    reports it (a fresh file gets a new inode), and is skipped when either
    side reports 0 — some Windows filesystems do not supply a file index.

    The residual after this is a rotation landing
    between this stat and our append. Closing THAT means holding a
    cross-process lock across every audit write, a hot-path cost,
    so it stays measured rather than paid for here.
    """
    identity = self._live_identity()
    previous = self._live_seen
    if previous is not None and _live_log_moved_on(previous, identity):
        if _live_log_replaced(previous, identity):
            logger.info(
                "SEL live log moved on since our last write (the file was "
                "replaced, as a rotation does); re-reading the chain tip before appending"
            )
        # Bounded on the event-loop thread for the same reason as
        # _reanchor_now: only an already-corrupt multi-kilobyte tail needs
        # more than one tail chunk, and scanning it under a loop-side
        # critical audit would stall every session the loop serves.
        # Exhausting the bound raises (an OSError), failing the audit
        # closed instead of chaining from a guessed tip.
        self._last_hash = self._read_last_hash(max_chunks=1 if _on_event_loop() else None)
    # Only after the read: one that raised keeps the old identity, so the next
    # append still sees the move and reads the tip again.
    self._live_seen = identity
    return identity[2]


def _reanchor_now(self: SecurityEventLog) -> None:
    """Re-read the chain tip and the live log's identity unconditionally; clear ``_tip_unknown``.

    For the collision path, where the append guard has ALREADY proved the file
    moved on. There is nothing left to decide there, so this must not route
    through :meth:`_reanchor_if_replaced`'s predicate: an earlier revision did,
    and because that predicate reacted only to a shrink while the guard fired
    on growth too, a foreign APPEND was detected and then not corrected -- the
    retry re-chained from the same tip the collision had just invalidated and
    wrote it. Both now share one predicate, and this path skips it entirely.
    """
    identity = self._live_identity()
    # Bounded on the event-loop thread: a normal log yields the tip from a
    # single tail read, so only an already-corrupt multi-kilobyte tail could
    # walk further, and an unbounded backward scan there would stall chat and
    # the heartbeat for every session the loop serves. Exhausting the bound
    # raises (_ChainTipBeyondBound is an OSError), so a critical audit fails
    # closed instead of chaining from a guessed tip; callers off the loop
    # recover as far back as needed.
    self._last_hash = self._read_last_hash(max_chunks=1 if _on_event_loop() else None)
    # Only after the read: one that raised keeps the old identity, so the next
    # append's guard still sees the move and re-anchors again.
    self._live_seen = identity
    self._tip_unknown = False


def _ends_without_newline(self: SecurityEventLog) -> bool:
    """True if the log's final byte is not a newline.

    A trailing byte other than ``\\n`` means the previous append was
    truncated (crash / partial write) and left an unterminated fragment.
    The writer uses this to insert a newline boundary before the next
    record so the new line stays independently parseable (see
    _flush_batch). Fail-soft: on any read error assume no separator is
    needed rather than crashing the writer.
    """
    try:
        with open(self._path, "rb") as f:
            f.seek(0, 2)
            if f.tell() == 0:
                return False
            f.seek(-1, 2)
            return f.read(1) != b"\n"
    except OSError:
        return False


def _read_last_hash(
    self: SecurityEventLog, path: Path | None = None, *, max_chunks: int | None = None
) -> str:
    """Return the entry_hash of the last COMPLETE record, or "" if none.

    Reads the live log by default; *path* names a closed segment instead
    (rotation reads the tip of the file it just renamed, which is immutable
    and therefore race-free).

    A crash mid-append can leave a truncated/partial final line. The old
    implementation wrapped the parse in a blanket ``except: return ""``, so
    one corrupt tail line silently restarted the HMAC chain from genesis —
    severing the tamper-evidence link and masking exactly the corruption
    the chain exists to detect. Instead we scan backward and skip an
    unparseable trailing line to chain from the last COMPLETE valid record;
    we only return "" when the log is genuinely empty/absent or contains no
    parseable record at all (nothing to chain from). Skipped corrupt tail
    lines are logged so the integrity concern is surfaced, not hidden.

    A log that is present but cannot be read raises ``OSError``: its tip is
    unknown, not genesis, and chaining from "" would put a genesis link in the
    middle of the file.
    """
    target = path or self._path
    if not target.exists():
        return ""
    try:
        with open(target, "rb") as f:
            f.seek(0, 2)
            pos = f.tell()
            if pos == 0:
                return ""
            # Scan backward in chunks. ``buf`` holds bytes not yet split
            # into complete lines; while pos > 0 its first split element is
            # a possibly-partial line whose start lies in an earlier chunk,
            # so we hold it back until more is read (or we reach the file
            # start). This lets us walk past a truncated tail line to find
            # the last complete record.
            buf = b""
            skipped_corrupt = False
            chunks_read = 0
            while pos > 0:
                # ``max_chunks`` bounds how far back the scan may walk. The
                # append path passes 1 on the event-loop thread: a normal log
                # yields the tip from a single tail read, so only an already
                # corrupt multi-kilobyte tail could walk further, and doing
                # that on the loop would stall chat and the heartbeat.
                # Exhausting the bound raises rather than returning a guessed
                # tip, so the caller fails closed instead of chaining from the
                # wrong record. Callers off the loop pass None and recover as
                # far back as needed.
                if max_chunks is not None and chunks_read >= max_chunks:
                    raise _ChainTipBeyondBound(
                        "SEL chain tip lies beyond the bounded tail read "
                        "(corrupt tail); refusing to scan further here"
                    )
                read_start = max(pos - 4096, 0)
                f.seek(read_start)
                buf = f.read(pos - read_start) + buf
                pos = read_start
                chunks_read += 1
                parts = buf.split(b"\n")
                if pos > 0:
                    # First element may be incomplete — defer it.
                    buf = parts[0]
                    complete = parts[1:]
                else:
                    # Reached the file start: every element is complete.
                    buf = b""
                    complete = parts
                for line in reversed(complete):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        # Truncated/corrupt line — skip backward to the last
                        # complete record rather than resetting the chain to
                        # genesis. Flag it so the corruption is not hidden.
                        skipped_corrupt = True
                        logger.warning(
                            "SEL: skipping unparseable audit-log line while "
                            "resolving chain tip in %s; chaining from the last "
                            "complete record instead of resetting to genesis",
                            target,
                        )
                        continue
                    if not isinstance(data, dict):
                        # Parseable JSON but not a record object — treat as
                        # corrupt and keep scanning backward.
                        skipped_corrupt = True
                        logger.warning(
                            "SEL: skipping non-object audit-log line while "
                            "resolving chain tip in %s",
                            target,
                        )
                        continue
                    if skipped_corrupt:
                        logger.warning(
                            "SEL: recovered chain tip from an earlier complete "
                            "record after a corrupt/truncated tail in %s",
                            target,
                        )
                    return data.get("entry_hash", "")
        # No parseable record anywhere in the file — nothing to chain from.
        return ""
    except FileNotFoundError:
        return ""  # removed after the exists() check: an absent log is genesis
