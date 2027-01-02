"""Where the security log ends, as the gateway last saw it.

The log's own chain cannot show that its newest entries were removed: what is left is a
shorter chain that still verifies. So the gateway remembers the last entry it saw, and
that entry must still be somewhere in the log. Later entries are fine, because other
processes append to the log too: the record may lag, and a record that lags is still true.

The gateway process keeps the entry in memory, and on disk for its next start. The file is
under ``crew-log/``, which every agent sandbox hides, and sandboxes that an earlier release
started hide it too. ``trust/`` is not such a place: sandboxes keep it read-write. The log
reaches the disk before the record that names its entry does, so a crash or a power loss
leaves a record that is old, never one that is ahead of the log.

Only the process that holds the gateway lock writes the record (:func:`start`). Any other
process only reads it, and leaves the person's answer beside it (:func:`confirm`).

Nothing here may stop an append or an action: every failure is one line in the gateway log.
What this cannot see: an entry another process wrote that is gone before the gateway looked
(:data:`_EVERY_SECS`), and a change by a process that runs without the sandbox, which can
rewrite the record as well.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import stat
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.atomic_write import atomic_write, fsync_dir, replace_with_retry
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.sandbox_launch_mark import launched_in_sandbox
from kiro_crew.sel_reader import _open_segment_dir, _parse_timestamp
from kiro_crew.sel_rotation import (
    _RETENTION_DAYS,
    _SEGMENT_NAME_RE,
    _SEGMENT_SCAN_CAP,
    _segment_seq,
)

if TYPE_CHECKING:
    from kiro_crew.sel import SecurityEventLog

logger = logging.getLogger("kiro_crew.sel")

TITLE = "The end of the security log is missing"
UNSURE = "Whether the end of the security log is missing could not be checked."
NOT_CHECKED = (
    "Whether the end of the security log is missing was not checked: an agent's sandbox hides "
    "the record of it. Run this outside the sandbox to check that too."
)

_FOLDER = ("crew-log", "audit-end")
_RECORD = "end.json"
_MOUNTINFO = "/proc/self/mountinfo"
#: The fields of an entry that the record keeps.
_KEPT = ("hash", "time", "digest", "seen")
_ANSWER = "confirmed-"
#: How often the gateway looks for what other processes wrote, and writes the record.
_EVERY_SECS = 10.0
#: How far back from the end one look reads for an entry this install signed.
_TAIL_BYTES = 1024 * 1024
#: The longest line, and the most bytes in all, that one search of the log reads.
_LINE_BYTES = 32 * 1024 * 1024
_SEARCH_BYTES = 4 * 1024**3
#: An entry is taken as the end at most this long after the date it carries.
_LATE_DAYS = 1
#: Entries waiting to be looked for. One more than that is told as a loss.
_MAX_DOUBTS = 32


@dataclass(frozen=True)
class Entry:
    """One log entry. ``digest`` is of its line without the line end, so the entry is known
    again after the signing key changed or the log was rewritten. ``start`` and ``length``
    place it in the live log. ``seen`` is when the gateway took the entry in, by its own
    clock: ``time`` is what the line says."""

    hash: str
    time: str
    digest: str
    seen: float = 0.0
    start: int = 0
    length: int = 0

    def in_place(self, fd: int) -> bool:
        return _digest(_read_at(fd, self.start, self.length)) == self.digest


def _digest(line: bytes) -> str:
    return hashlib.sha256(line.strip()).hexdigest()


@dataclass(frozen=True)
class _Record:
    """``entry`` is the end, ``doubts`` the earlier ends that are still looked for."""

    entry: Entry | None = None
    missing: Entry | None = None
    doubts: tuple[Entry, ...] = ()


def _read_at(fd: int, start: int, length: int) -> bytes:
    os.lseek(fd, start, os.SEEK_SET)
    data = b""
    while len(data) < length and (part := os.read(fd, length - len(data))):
        data += part
    return data


def _folder(log: SecurityEventLog) -> Path:
    return log._dir.joinpath(*_FOLDER)


def _entry_from(raw: Any) -> Entry | None:
    if not isinstance(raw, dict):
        return None
    hash_, when, digest, seen = (raw.get(k) for k in _KEPT)
    if not (isinstance(hash_, str) and isinstance(when, str) and isinstance(digest, str)):
        return None
    if not isinstance(seen, (int, float)):
        return None
    return Entry(hash_, when, digest, seen)


def _load(log: SecurityEventLog) -> _Record:
    """The record on disk, empty when there is none yet.

    Raises ``OSError`` when it is there and cannot be read now, and ``ValueError`` when it is
    damaged: it may hold a loss that nobody confirmed, so it is not taken for a first start.
    """
    try:
        raw = json.loads((_folder(log) / _RECORD).read_bytes())
    except FileNotFoundError:
        return _Record()
    if not isinstance(raw, dict) or not raw.keys() >= {"entry", "missing", "doubts"}:
        raise ValueError("the record is not whole")
    entry, missing = _entry_from(raw["entry"]), _entry_from(raw["missing"])
    if (entry is None) != (raw["entry"] is None) or (missing is None) != (raw["missing"] is None):
        raise ValueError("the record holds an entry that makes no sense")
    doubts = raw["doubts"] if isinstance(raw["doubts"], list) else [None]
    known = tuple(d for d in map(_entry_from, doubts) if d is not None)
    if len(known) != len(doubts):
        raise ValueError("the record holds an entry that makes no sense")
    return _Record(entry, missing, known)


def _answer(log: SecurityEventLog, entry: Entry) -> Path:
    """The file that says a person confirmed the loss of *entry*. One per loss, so that an
    answer is never taken for another loss, nor removed with the answer before it."""
    return _folder(log) / (_ANSWER + hashlib.sha256(entry.hash.encode()).hexdigest()[:32])


def _signed(log: SecurityEventLog, line: bytes) -> dict | None:
    try:
        data = json.loads(line)
        return data if isinstance(data, dict) and log._record_signature_matches(data) else None
    except Exception:  # whatever a line holds, it must not end the search for the others
        return None


def _fresh(when: str) -> bool:
    """Whether an entry dated *when* may be taken as the end: not one from long ago.

    So the log's clean-up by age, which goes by the date in the line, takes no entry that
    the gateway took in less than :data:`_RETENTION_DAYS` less :data:`_LATE_DAYS` ago.
    """
    written = _parse_timestamp(when)
    return written is None or written > datetime.now(tz=timezone.utc) - timedelta(days=_LATE_DAYS)


def _last_entry(log: SecurityEventLog, fd: int, size: int, known: Entry | None) -> Entry | None:
    """The last entry this install signed, from the last :data:`_TAIL_BYTES` of the log.

    One dated more than :data:`_LATE_DAYS` ago is passed over (:func:`_fresh`), unless it is
    *known*, which keeps its age.
    """
    reach = 16 * 1024
    while True:
        start = max(size - reach, 0)
        lines = _read_at(fd, start, size - start).splitlines(keepends=True)
        end = size
        for line in reversed(lines[1:] if start else lines):
            data = _signed(log, line)
            when = str(data.get("timestamp", "")) if data is not None else ""
            old = known if known and known.digest == _digest(line) else None
            if data is not None and (old or _fresh(when)):
                seen, start = old.seen if old else time.time(), end - len(line)
                return Entry(data["entry_hash"], when, _digest(line), seen, start, len(line))
            end -= len(line)
        if not start or reach >= _TAIL_BYTES:
            return None
        reach *= 4


def _in_file(handle: Any, entry: Entry, budget: list[int]) -> bool:
    needle = entry.hash.encode()
    while line := handle.readline(_LINE_BYTES):
        budget[0] -= len(line)
        if budget[0] < 0:
            raise OSError("the log is too large to search")
        # The next entry names this hash too, as the one before it.
        if needle in line and _digest(line) == entry.digest:
            return True
    return False


def _in_log(log: SecurityEventLog, entry: Entry) -> bool | None:
    """Whether *entry* is anywhere in the log; ``None`` when part of it cannot be read now.

    The live log first: a rotation during the search moves the entry to a segment, and the
    segments are listed after.
    """
    unread = False
    budget = [_SEARCH_BYTES]
    try:
        handle = log._reader_handle(log._path, binary=True)
        if handle is not None:
            with handle:
                if _in_file(handle, entry, budget):
                    return True
        else:
            unread = os.path.lexists(log._path) or not log._dir.is_dir()
        pin, absent = _open_segment_dir(log._segment_dir)
        if pin is None:
            return None if unread or not absent else False
        try:
            # Not the readers' own listing: that one does not say when it stopped at the cap
            # or failed, and an entry it left out would be told as a loss.
            with os.scandir(log._segment_dir if pin.fd is None else pin.fd) as scan:
                listed = [item.name for item in islice(scan, _SEGMENT_SCAN_CAP + 1)]
            unread = unread or len(listed) > _SEGMENT_SCAN_CAP
            names = [name for name in listed if _SEGMENT_NAME_RE.fullmatch(name)]
            for path in sorted((log._segment_dir / n for n in names), key=_segment_seq)[::-1]:
                handle = log._reader_handle(path, binary=True, pin=pin)
                if handle is None:
                    with contextlib.suppress(FileNotFoundError):
                        unread = unread or stat.S_ISREG(os.lstat(path).st_mode)
                    continue
                with handle:
                    if _in_file(handle, entry, budget):
                        # On disk too before the record names it. Windows refuses this here.
                        with contextlib.suppress(OSError):
                            os.fsync(handle.fileno())
                        return True
        finally:
            pin.close()
    except OSError:
        return None
    return None if unread else False


def _retention_took(entry: Entry) -> bool:
    """Whether the log's own clean-up accounts for *entry* being gone: by its age alone.

    The age counts from when the gateway took the entry in. A log that fills every segment
    it keeps while no gateway looks is told as a loss, and the person confirms it.
    """
    return time.time() - entry.seen > (_RETENTION_DAYS - _LATE_DAYS) * 86400


def _is_gone(log: SecurityEventLog, entry: Entry) -> bool | None:
    found = _in_log(log, entry)
    return found if found is None else not found and not _retention_took(entry)


class EndWatch:
    """The gateway's memory of where its log ends. :meth:`look` runs on one thread."""

    def __init__(self, log: SecurityEventLog) -> None:
        self._log = log
        try:
            self._saved = _load(log)
        except ValueError:
            damaged = _folder(log) / _RECORD
            kept = f"{damaged}.damaged-{time.time_ns()}"
            logger.warning("SEL: the record of the log's end is damaged; kept as %s", kept)
            replace_with_retry(damaged, kept)
            self._saved = _Record()
        self.missing = self._saved.missing
        # Guarded by the log's own ``_lock``, as the append path uses them.
        self._last: Entry | None = None
        self._doubts = list(self._saved.doubts)
        if self._saved.entry:
            self._doubts.append(self._saved.entry)
        self._seen: tuple[int, ...] | None = None  # no look yet; () is a log not there
        self._look_lock = threading.Lock()
        self.looked = False  # until the first look ends, ``missing`` may not say all
        self.sure = False  # the last look could read all it needed to answer
        self.closed = False  # once the gateway lock is let go, another gateway may write
        self._warned = False

    def _warn(self) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("SEL: the end of the log could not be recorded", exc_info=True)

    def before_append(self, fd: int) -> None:
        """The log is about to grow: is the last entry we know where it was?"""
        try:
            self._check(fd)
        except Exception:
            self._warn()

    def after_append(self, line: bytes, end: int) -> None:
        """*line* was just written and ends at byte *end*."""
        try:
            data = json.loads(line)
            hash_, when, start = data["entry_hash"], data["timestamp"], end - len(line)
            # Not one too long for a search to know again.
            if len(line) < _LINE_BYTES and _fresh(when):
                self._last = Entry(hash_, when, _digest(line), time.time(), start, len(line))
        except Exception:
            self._warn()

    def _check(self, fd: int | None) -> None:
        last = self._last
        try:
            moved = last is not None and (fd is None or not last.in_place(fd))
        except OSError:  # not readable through this handle: look for it instead
            moved = True
        if last is not None and moved:
            self._last = None
            if len(self._doubts) < _MAX_DOUBTS:
                self._doubts.append(last)
            else:  # let go in silence, no later look or start could know of it
                self.missing = last

    def look(self) -> None:
        """Take in what other processes wrote, look for what moved, and save the record."""
        with self._look_lock:
            try:
                self._look()
                self.looked = True
                self._warned = False
            except Exception:
                self.sure = False
                self._warn()

    def _look(self) -> None:
        log = self._log
        idle = self.sure and not self._doubts and self._seen == self._identity()
        if idle and not (self.missing and _answer(log, self.missing).exists()):
            return
        fd: int | None = None
        try:
            with log._chain_lock(), log._lock:
                seen = self._identity()
                try:
                    flags = os.O_RDWR | os.O_APPEND | getattr(os, "O_BINARY", 0)
                    fd = os.open(log._path, flags)
                except FileNotFoundError:
                    pass
                self._check(fd)
                if fd is not None:
                    size = os.fstat(fd).st_size
                    last = self._last
                    if last is None or last.start + last.length != size:
                        known = last or self._saved.entry
                        self._last = _last_entry(log, fd, size, known) or last
                entry = self._last
                doubts = list(self._doubts)
            if fd is not None:
                # The log first, and outside its locks: a slow disk holds no writer. Before
                # the search, because on Windows this handle keeps the log from rotating.
                os.fsync(fd)
                fsync_dir(log._dir)
        finally:
            if fd is not None:
                os.close(fd)
        unsure, still_last = [], []
        for doubt in doubts:
            found = _in_log(log, doubt)
            if found is None:
                unsure.append(doubt)
            elif found and entry is None:  # as when the live log was just closed
                still_last.append(doubt)
            elif not found and not _retention_took(doubt):
                self.missing = doubt
                logger.warning("SEL: the entry written at %s is gone", doubt.time)
        with log._lock:  # only now: a look that failed on the way looks for them again
            self._doubts = unsure + still_last + self._doubts[len(doubts) :]
        self.sure = not unsure
        missing = self.missing
        answer = _answer(log, missing) if missing else None
        # Not once closed: nothing is saved then, and the answer is for the next gateway.
        confirmed = answer is not None and not self.closed and answer.exists()
        self._save(_Record(entry, None if confirmed else missing, (*unsure, *still_last)))
        if confirmed and answer is not None:
            self.missing = None  # once that is saved, so a failed write asks again
            answer.unlink(missing_ok=True)
            log.log_api_access(
                caller="cli", operation="sel.end.confirm", outcome="confirmed", source="cli"
            )
        self._seen = seen

    def _identity(self) -> tuple[int, ...]:
        try:
            st = os.stat(self._log._path)
        except FileNotFoundError:
            return ()
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def _save(self, record: _Record) -> None:
        if record == self._saved or self.closed:
            return

        def kept(entry: Entry | None) -> dict | None:
            return {k: v for k, v in asdict(entry).items() if k in _KEPT} if entry else None

        body = {
            "entry": kept(record.entry),
            "missing": kept(record.missing),
            "doubts": [kept(doubt) for doubt in record.doubts],
        }
        folder = _folder(self._log)
        mkdirs_owner_only(folder)
        atomic_write(folder / _RECORD, json.dumps(body) + "\n", fsync=True, mode=0o600)
        fsync_dir(folder)
        self._saved = record


_wake = threading.Event()
_stop = threading.Event()
_looked = threading.Condition()
_looks = 0
_failed = False  # no thread, or its last look gave no sure answer
_thread: threading.Thread | None = None


def start() -> None:
    """Keep the record until :func:`stop`, for the process that holds the gateway lock."""
    global _thread, _failed
    _stop.clear()
    _failed = False
    thread = threading.Thread(target=_run, name="sel-end", daemon=True)
    try:
        thread.start()
    except RuntimeError:  # no thread to be had: the gateway serves without the record
        logger.warning("SEL: the end of the log is not recorded", exc_info=True)
        _failed = True
        return
    _thread = thread


def stop() -> bool:
    """End what :func:`start` began. False when it is still writing: the lock must then stay
    until the process ends, or the next gateway's record could be replaced by this one's."""
    global _thread
    thread = _thread
    if thread is None:
        return True
    from kiro_crew.sel import SecurityEventLog

    end = getattr(SecurityEventLog._instance, "_end", None)
    _stop.set()
    _wake.set()
    thread.join(_EVERY_SECS)
    if end is not None:
        end.closed = True
    if thread.is_alive():
        return False
    _thread = None
    return True


def _run() -> None:
    from kiro_crew.sel import sel

    global _looks, _failed
    log: SecurityEventLog | None = None
    warned = False
    while not _stop.is_set():
        try:
            log = sel()
            if getattr(log, "_initialized", False):  # not a stand-in for a log that cannot open
                if log._end is None:
                    log._end = EndWatch(log)
                log._end.look()
                _failed = not log._end.sure
        except Exception:
            _failed = True
            if not warned:
                warned = True
                logger.warning("SEL: the end of the log could not be recorded", exc_info=True)
        with _looked:
            _looks += 1
            _looked.notify_all()
        _wake.wait(_EVERY_SECS)
        _wake.clear()
    if log is not None:
        log._end = None


def flush_and_record(log: SecurityEventLog, timeout: float) -> None:
    """Write what is queued, then record the end, before the gateway goes: *timeout* in all."""
    deadline = time.monotonic() + timeout
    log.flush(timeout=timeout)
    with _looked:
        # A look under way may have begun before the last entry, so wait for the one after.
        for target in (_looks + 1, _looks + 2):
            _wake.set()
            if not _looked.wait_for(lambda: _looks >= target, deadline - time.monotonic()):
                return


class Hidden(OSError):
    """The record is out of reach here, as it should be."""


def _hidden_here(log: SecurityEventLog) -> bool:
    """Whether a sandbox hides the record from this process.

    The launcher's mark is an environment variable, which a command can be started without.
    On Linux the hidden folder is a mount point, and an empty one reads as no record yet.
    """
    if launched_in_sandbox():
        return True
    try:
        mounts = Path(_MOUNTINFO).read_bytes()
    except FileNotFoundError:  # not Linux: macOS refuses the read itself
        return False
    from kiro_crew.sandbox_launcher_program import _mount_points_below

    home = os.path.realpath(log._dir)
    points = _mount_points_below(os.fsencode(home), mounts)
    return os.fsencode(os.path.join(home, _FOLDER[0])) in points


def missing_entry(log: SecurityEventLog) -> Entry | None:
    """The entry the gateway saw last that is gone from the log, unless a person confirmed it.

    Raises :class:`Hidden` inside an agent's sandbox, which hides the record, and
    ``OSError`` or ``ValueError`` when the question cannot be answered now. BLOCKING.
    """
    if log._end is not None:
        log._end.look()
        if log._end.missing is None and not log._end.sure:
            raise OSError("the log or the record of its end cannot be read in full")
        return log._end.missing
    if _hidden_here(log):
        raise Hidden(NOT_CHECKED)
    record = _load(log)
    missing, unsure = record.missing, False
    for entry in (*record.doubts, record.entry):
        gone = entry is not None and _is_gone(log, entry)
        missing, unsure = entry if gone else missing, unsure or gone is None
    if missing is not None and not _answer(log, missing).exists():
        return missing
    if unsure:
        raise OSError("the log cannot be read in full")
    return None


def notice() -> str:
    """What Settings says of the log's end, or nothing. Memory only."""
    from kiro_crew.sel import SecurityEventLog

    looked, missing = known()
    if missing is not None:
        return describe(missing)
    end = getattr(SecurityEventLog._instance, "_end", None)
    unsure = _failed or looked and end is not None and not end.sure
    return UNSURE if unsure else ""


def known() -> tuple[bool, Entry | None]:
    """Whether the gateway has looked at its log, and what it found missing. Memory only."""
    from kiro_crew.sel import SecurityEventLog

    end = getattr(SecurityEventLog._instance, "_end", None)
    return (True, end.missing) if end is not None and end.looked else (False, None)


def confirm(log: SecurityEventLog) -> bool:
    """Leave the person's answer for the gateway. False when there is nothing to confirm."""
    missing = missing_entry(log)
    if missing is None:
        return False
    atomic_write(_answer(log, missing), "", fsync=True, mode=0o600)
    fsync_dir(_folder(log))
    return True


def detail(entry: Entry) -> str:
    """What was seen, in words that claim no cause, and how a person settles it."""
    written = _parse_timestamp(entry.time)
    when = f" at {written.astimezone():%Y-%m-%d %H:%M}" if written else ""
    return (
        f"An entry written{when} was there before and is not there now. It may have been "
        "cleaned up to make room for newer ones, or removed, or an older copy of the log may "
        "have been put back. If you know why, run this in a terminal to clear the notice: "
        "kirocrew security verify --accept-end"
    )


def describe(entry: Entry) -> str:
    return f"{TITLE}. {detail(entry)}"
