"""The durable notification log: load, sweep, trim, rewrite and persist.

``notifications.jsonl`` under the data home, the redaction a persisted note gets,
the servability filter, and the one-thread IO pool the persists run on (its
global is rebound only here).
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.loader import config_dir
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.notifications.bus import normalize_note
from kiro_crew.notifications.inbox import enabled_off_loop, expiry_priority, kept_in_ring
from kiro_crew.owner_only_files import owner_only_opener
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger("kiro_crew.dashboard.state")


_NOTIFICATIONS_FILE = "notifications.jsonl"


_MAX_PERSISTED_NOTIFICATIONS = 200


# Fraction of the recency cap reserved for UNSERVABLE notification lines -- a line
# ``_servable_note`` rejects, so ``_load_notifications`` can never serve it. Such a
# line is kept rather than destroyed, but in its own window: see
# ``_maybe_trim_notifications`` for why a shared window turns an append into an
# eviction.
#
# A fraction rather than a second full cap. Two full windows put the post-trim file
# exactly AT the trim threshold, so every later append would re-read and re-write the
# whole file; and this window is a sample of recent damage for a human to look at, not
# history the product serves, so it does not need history's budget.
_UNSERVABLE_NOTIFICATION_CAP_DIVISOR = 4


# ── Notification persistence ──


def _redact_note_value(value: Any) -> Any:
    """Recursively redact every string inside a notification note value.

    Notes carry LLM-derived content in nested structures too (e.g. the
    ``actions`` field is a list of dicts whose ``label`` values may be
    model output), so redaction must descend into lists and dicts rather
    than only scanning top-level strings.
    """
    if isinstance(value, str):
        if not value:
            return value
        value, _ = redact_exfiltration_urls(value)
        value, _ = redact_credentials(value)
        return value
    if isinstance(value, list):
        return [_redact_note_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_note_value(item) for key, item in value.items()}
    return value


def _notifications_path() -> Path:
    """Path to the notifications JSONL file."""
    return config_dir() / _NOTIFICATIONS_FILE


def _note_ts_epoch(note: dict[str, Any]) -> float | None:
    """Best-effort epoch seconds for a note's ``ts`` (ISO string or epoch str)."""
    ts = note.get("ts")
    if ts is None:
        return None
    try:
        parsed = float(ts)
        # float() of a numeric STRING beyond float range (e.g. "-1e999")
        # returns inf/-inf without raising — a -inf epoch would make every
        # TTL comparison read "expired" and the sweep would destroy the row,
        # violating the never-destroy-on-ambiguity rule.
        # NaN likewise carries no ordering meaning. Treat both as
        # unparseable (note kept).
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError, OverflowError):
        # OverflowError: float() of a JSON integer beyond float range (e.g.
        # 10**400) raises rather than returning inf — one poison row must
        # not abort the whole sweep.
        pass
    try:
        return datetime.fromisoformat(str(ts)).timestamp()
    except (ValueError, OverflowError, OSError):
        # .timestamp() raises OverflowError/OSError (not just ValueError) for
        # platform-unrepresentable datetimes -- pre-epoch or far-future ISO
        # strings, most acutely on Windows. Treat them as unparseable (note
        # kept) rather than letting the error escape the sweep: at load time
        # that escape would hit _load_notifications' blanket handler, empty
        # the history, and the next mutation would persist the loss.
        return None


def _last_said_epoch(note: dict[str, Any]) -> float | None:
    """When a note last came: its last repeat, or its ``ts`` for one that came once."""
    again = _note_ts_epoch({"ts": note.get("repeated_at")}) if note.get("repeats") else None
    return again if again is not None else _note_ts_epoch(note)


def sweep_expired_notifications(log: list[dict[str, Any]], *, now: float | None = None) -> int:
    """Remove expired PASSIVE notes in place (RFC Phase 5 TTL sweeper).

    A note expires when it is passive (for a note Smart notification held, by the
    priority it had before: ``inbox.expiry_priority``), carries a positive integer ``ttl``
    (seconds), and ``ts + ttl`` is in the past. Only passive notes sweep —
    critical/default history has recall value and stays until the user acts.
    Notes with unparseable timestamps are kept (never destroy on ambiguity).
    Returns the number of rows removed.
    """
    now = time.time() if now is None else now
    kept: list[dict[str, Any]] = []
    removed = 0
    try:
        for note in log:
            ttl = note.get("ttl")
            # The timestamp is parsed last, and only for a note that can expire:
            # most held notes are not passive or carry no ttl, and parsing theirs
            # decides nothing.
            # A note Smart notification held expires by the priority it had
            # (``inbox.expiry_priority``), not by the passive one holding gave it.
            if (
                expiry_priority(note) == "passive"
                and isinstance(ttl, int)
                and not isinstance(ttl, bool)  # bool is an int subclass
                and ttl > 0
                and (epoch := _last_said_epoch(note)) is not None
                # ttl < now - epoch (not epoch + ttl < now): adding an
                # arbitrarily large int TTL to a float epoch raises
                # OverflowError, and the sweep-wide guard would abort the
                # whole sweep. int-vs-float comparison never overflows.
                and ttl < now - epoch
            ):
                removed += 1
                continue
            kept.append(note)
    except Exception:
        # The sweep is an optimization -- it must NEVER cost data. A poison
        # row escaping here at load time would hit _load_notifications'
        # blanket handler and empty the entire history (persisted on the
        # next mutation); in _deliver_note it would break every delivery.
        logger.warning("Notification TTL sweep aborted", exc_info=True)
        return 0
    if removed:
        log[:] = kept
    return removed


def _read_notification_lines(path: Path) -> list[str]:
    """Every line of the notifications file, terminators intact.

    ``newline=""`` disables the newline translation text mode applies by default. With
    translation on, a read turns a CRLF or a bare CR into a bare LF, so a caller that
    writes those lines back silently rewrites bytes it meant to preserve: the snapshot
    dedupe key for a timestamp-less row is its RAW bytes, so a rewritten terminator
    makes the row differ from its source record, and a later merge appends a duplicate
    instead of collapsing it. A bare CR is worse than a terminator change, because it
    is the byte that split a record into the fragments the merge deliberately keeps.

    Line BOUNDARIES are identical either way: the handle breaks on CR, LF and CRLF
    whether or not it translates them. ``str.splitlines`` would also break on U+2028 and
    others a JSON string may hold, and cut one record into fragments.

    A byte that is not UTF-8 is read as a lone surrogate, so it costs its own line and
    not the file: ``_servable_note`` rejects that line, and :func:`_line_bytes` gives
    its exact bytes back to a caller that writes it.
    """
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as handle:
        return list(handle)


def _line_bytes(lines: list[str]) -> bytes:
    """The bytes on disk of *lines* as :func:`_read_notification_lines` read them."""
    return "".join(lines).encode("utf-8", errors="surrogateescape")


def _is_utf8(line: str) -> bool:
    """Whether *line*, from :func:`_read_notification_lines`, was valid UTF-8 on disk."""
    try:
        line.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


class _ServedStamp(str):
    """The text a stored ``ts`` of another type is served as. ``stored`` is the value a
    rewrite puts back: a snapshot merge tells a number from its text, so a file that held
    the text would take the same row in again, unread."""

    stored: Any


def _stored_row(note: dict[str, Any]) -> dict[str, Any]:
    ts = note.get("ts")
    return {**note, "ts": ts.stored} if isinstance(ts, _ServedStamp) else note


def _servable_note(line: str) -> dict[str, Any] | None:
    """The note a persisted JSONL line yields, or ``None`` when none can be served.

    The single acceptance test for a notification row, shared by the loader and by the
    append-time trim so the two cannot drift apart. A line the loader would skip must
    not occupy a slot in the trim's live window: it would displace a servable row, and
    the rewrite that follows deletes that row permanently.

    Parsing to a JSON object is not sufficient on its own. ``normalize_note`` raises
    for an object whose ``channel`` is unhashable, so such a row parses here and is
    still unservable, and a trim that asked only ``isinstance(row, dict)`` would count
    it as live history.

    Redaction is part of acceptance rather than the caller's job, for two reasons. Rows
    written before delivery-time redaction existed may carry unredacted LLM-derived
    content and are served to SSE clients straight from the loader's list; and the
    redactor is one of the two steps that can reject a row, so leaving it out of the
    test would reopen the divergence this function closes.

    The note is normalized and redacted in place. A caller that writes the file back
    writes the ORIGINAL bytes, never this dict, so nothing here migrates what is on
    disk. Its ``ts``, which names the note to every reader and in every request, is served
    as text: a restored snapshot can carry a number there, and a damaged row anything.

    Leading and trailing whitespace is stripped HERE rather than by a caller, because
    ``str.strip()`` removes whitespace ``json`` does not accept -- a no-break space, for
    one -- so a caller that strips and a caller that does not reach opposite verdicts on
    the same row. This stripping decides only whether a row can be served; it never
    reaches disk, so it is not the stripping hazard the snapshot dedupe key avoids,
    where a stripped key makes two distinct byte sequences collide and deletes one.

    A line that was not valid UTF-8 is rejected even when it parses: served, its lone
    surrogates would fail every response that encodes the note.

    The loader runs the two halves itself, so that it redacts only the rows it keeps.
    """
    note = _parsed_note(line)
    return note if note is not None and _redact_note(note) else None


def _parsed_note(line: str) -> dict[str, Any] | None:
    """The half of :func:`_servable_note` before redaction."""
    if not _is_utf8(line):
        return None
    try:
        note = normalize_note(json.loads(line.strip()))
        stored = note.get("ts")
        if stored is not None and not isinstance(stored, str):
            note["ts"] = _ServedStamp(stored)
            note["ts"].stored = stored
        return note
    except Exception:  # noqa: BLE001 -- skip the bad row, not the whole file
        # normalize_note can raise on valid-JSON rows with unexpected shapes
        # (e.g. a top-level array); keep the per-line skip semantics instead of
        # losing all history to a caller's outer except.
        logger.debug("Skipping malformed notification row", exc_info=True)
        return None


def _redact_note(note: dict[str, Any]) -> bool:
    """Redact *note* in place; False when it cannot be, so it must not be served."""
    try:
        for key, value in note.items():
            if key != "ts":
                note[key] = _redact_note_value(value)
        return True
    except Exception:  # noqa: BLE001 -- skip the bad row, not the whole file
        logger.debug("Skipping a notification row that cannot be redacted", exc_info=True)
        return False


def _ring_indexes(notes: list[dict[str, Any]], *, on: bool | None = None) -> list[int]:
    """The indexes of *notes* (oldest first) the recency cap keeps.

    One rule for the load, the rewrite and the file trim, the one the in-memory log
    keeps (``NotificationCoordinator._trim_held_notes``): with Smart notification
    on, a note that does not wait leaves before one that does. Its callers run on
    the notification writer, off the event loop, so it may read the config file;
    the boot load uses :func:`_within_ring_at_load` instead. *on* names the setting's
    value where it is not the current one (:func:`hold_file_to_ring`).
    """
    if len(notes) <= _MAX_PERSISTED_NOTIFICATIONS:
        return list(range(len(notes)))
    on = enabled_off_loop() if on is None else on
    return kept_in_ring(notes, _MAX_PERSISTED_NOTIFICATIONS, on=on)


def _within_ring(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*notes* held to the recency cap by :func:`_ring_indexes`."""
    if len(notes) <= _MAX_PERSISTED_NOTIFICATIONS:
        return notes
    return [notes[index] for index in _ring_indexes(notes)]


def _within_ring_at_load(notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*notes* as the gateway's boot load keeps them, reading no file.

    The load runs on a worker thread before the config watcher has a snapshot, so
    the setting is unknown there: the rows either ring rule would keep are kept
    (at most twice the cap, the file's own bound), and the in-memory trim at the
    next delivery, which reads the live snapshot, applies the one rule.
    """
    from kiro_crew.notifications.inbox import kept_now

    return [notes[index] for index in kept_now(notes, _MAX_PERSISTED_NOTIFICATIONS)]


def _load_notifications() -> list[dict[str, Any]]:
    """Load persisted notifications from disk (newest last)."""
    path = _notifications_path()
    if not path.exists():
        return []
    try:
        entries: list[dict[str, Any]] = []
        undecodable: list[int] = []
        for number, line in enumerate(_read_notification_lines(path), start=1):
            parsed = _parsed_note(line)
            if parsed is None:
                if not _is_utf8(line):
                    undecodable.append(number)
                continue
            entries.append(parsed)
        if undecodable:
            # The line's number, never its text: a damaged row can hold a credential.
            logger.warning(
                "%s: skipped %d line(s) that are not valid UTF-8, the first at line %d",
                path,
                len(undecodable),
                undecodable[0],
            )
        # RFC Phase 5: drop expired passive rows BEFORE the recency cap.
        # Sweeping after truncation loses data: with more than N rows on
        # disk, newer expired-passive rows would displace older LIVE rows
        # during truncation, and the next full rewrite would delete those
        # live rows permanently. Disk rewrites lazily on
        # the next mutation; the in-memory view is authoritative for serving.
        sweep_expired_notifications(entries)
        # The recency cap, by the store's one ring rule, reading no config file.
        # Redaction is nearly all the load costs and the boot waits for it, so only the
        # kept rows are redacted; a row that cannot be gives its place to another.
        while True:
            kept = _within_ring_at_load(entries)
            refused = {id(note) for note in kept if not _redact_note(note)}
            if not refused:
                return kept
            entries = [note for note in entries if id(note) not in refused]
    except Exception:
        logger.debug("Failed to load notifications", exc_info=True)
        return []


# Notification file I/O runs exclusively on this single-worker executor when
# an event loop is running: appends (from the delivery sink) and rewrites
# (from delete/ack/clear) execute strictly in submission order, so the QUEUE
# needs no lock and the loop never blocks on file I/O. It is enqueue-only, so
# the loop's submit never waits on another thread's pool-worker start. Creating
# the executor does need a lock -- see _notification_io_executor.
_notification_io_pool: concurrent.futures.ThreadPoolExecutor | None = None


_notification_io_pool_lock = threading.Lock()


def _notification_io_executor() -> concurrent.futures.ThreadPoolExecutor:
    """Lazily create the single-worker executor for notification persistence.

    The creation is locked, not just the queue. An unlocked check-then-set let two
    threads each observe ``None``, each construct a pool, and each proceed: one
    assignment won the global while the loser's worker was already live with its job
    already queued, so the two callers were not serialised against one another at all
    -- which is the single guarantee this executor exists to provide. Narrow window
    (the first notification I/O of the process, twice at once) and unbounded harm: an
    append landing inside a ``_rewrite_notifications`` whole-file write is simply gone,
    because the rewrite did not include it and overwrote the bytes.

    Double-checked so the lock is paid once rather than on every call.
    """
    global _notification_io_pool
    if _notification_io_pool is None:
        with _notification_io_pool_lock:
            if _notification_io_pool is None:
                _notification_io_pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="notif-io"
                )
    return _notification_io_pool


def _ends_a_line(fd: int) -> bool:
    """Whether a row appended to the file open at *fd* starts on a new line.

    Answered only from a byte read at the file's end, or from an empty file: no byte
    there means another writer shortened the file, so its new end is read instead.
    """
    while size := os.lseek(fd, 0, os.SEEK_END):
        os.lseek(fd, size - 1, os.SEEK_SET)
        if last := os.read(fd, 1):
            return last in (b"\n", b"\r")
    return True


def _persist_notification(note: dict[str, str]) -> bool:
    """Append a single notification to the JSONL file on disk.

    Returns True on success. Failures are swallowed (legacy system producers
    are explicitly best-effort — history is a cache, delivery is the
    broadcast) but reported via the return value so callers that need
    durability (the app push endpoint) can surface them.
    """
    global _seen_file
    path = _notifications_path()
    row = json.dumps(note) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a+", encoding="utf-8", opener=owner_only_opener) as f:
            before = os.fstat(f.fileno())
            if not _ends_a_line(f.fileno()):
                # A write cut short left a torn record: glued onto it, this row is lost.
                row = "\n" + row
            f.write(row)
        # Taken once the handle is closed, so a filesystem that stamps the write time
        # at close does not make every next append look like another writer's change.
        try:
            after = os.stat(path)
        except OSError:
            # The row is written; only the count is unknown, so the next append reads.
            _seen_file = None
            return True
        # The file is read back only to decide whether to trim it. While it is
        # exactly as this process last left it, and grew by exactly this row, the
        # row is one more line and no read is needed until the trim is due.
        seen = _seen_file
        if (
            seen is not None
            and seen.path == path
            and seen.signature == _stat_signature(before)
            and (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
            and after.st_size - before.st_size == _written_size(row)
            and seen.lines < _MAX_PERSISTED_NOTIFICATIONS * 2
        ):
            _seen_file = _SeenFile(path, _stat_signature(after), seen.lines + 1)
            return True
        _seen_file = _maybe_trim_notifications(path)
        return True
    except Exception:
        logger.debug("Failed to persist notification", exc_info=True)
        return False


def _rewrite_notifications(notifications: list[dict[str, str]]) -> bool:
    """Rewrite the entire notifications file from the in-memory list.

    The in-memory list holds only servable rows, so the bounded window of
    UNSERVABLE lines the file keeps for a human to look at (see
    ``_maybe_trim_notifications``) is read back and written first, bytes intact:
    a rewrite must not delete what the store deliberately preserves on ambiguity.

    Written through :func:`atomic_write`, so a write that fails part-way (a full
    disk) leaves the previous file intact and the caller's "nothing changed" holds.

    Returns True on success; a failure is logged and reported, never raised.
    """
    path = _notifications_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        kept_unservable = _unservable_lines(path)
        lines = [json.dumps(_stored_row(n)) + "\n" for n in _within_ring(notifications)]
        atomic_write(path, _line_bytes(kept_unservable + lines), mode=0o600)
        return True
    except Exception:
        logger.debug("Failed to rewrite notifications file", exc_info=True)
        return False


def _unservable_lines(path: Path) -> list[str]:
    """The newest unservable lines of *path*, in file order, terminated, within their cap."""
    if not path.exists():
        return []
    unservable = [line for line in _read_notification_lines(path) if _servable_note(line) is None]
    kept = unservable[-_unservable_cap() :]
    if kept and not kept[-1].endswith(("\n", "\r")):
        # A final line with no terminator would glue onto the first row written after it.
        kept[-1] += "\n"
    return kept


def _unservable_cap() -> int:
    # Never zero. A zero cap does not empty the window, it removes the bound:
    # ``unservable[-0:]`` is the WHOLE list, so a small cap would silently
    # retain every unservable line instead of a recent sample of them.
    return max(1, _MAX_PERSISTED_NOTIFICATIONS // _UNSERVABLE_NOTIFICATION_CAP_DIVISOR)


class _SeenFile(NamedTuple):
    """What this process last knew for certain about the notifications file."""

    path: Path
    #: ``_stat_signature`` of the file when ``lines`` was counted.
    signature: tuple[int, int, int, int]
    #: Lines ``_read_notification_lines`` finds in it.
    lines: int


#: Rebound only by ``_persist_notification``. Each value pairs a signature with the
#: line count the file had at that signature, so a value the file does not match
#: (another writer, another thread's append) costs one read, not a wrong count.
_seen_file: _SeenFile | None = None


def _stat_signature(stat: os.stat_result) -> tuple[int, int, int, int]:
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _written_size(row: str) -> int:
    """Bytes ``row`` takes on disk through a text-mode handle, which writes ``os.linesep``."""
    return len(row.replace("\n", os.linesep).encode("utf-8"))


def hold_file_to_ring(*, on: bool) -> None:
    """Queue a trim of the file to the recency cap, by the ring rule for *on*.

    Called when the Smart notification setting changes, with the value it had until then.
    The file keeps rows the in-memory log has evicted, up to twice the cap, and the two
    rules evict different notes. Left there, a restart would choose again by the new
    rule: drop a note still listed and bring an evicted one back.
    """
    _notification_io_executor().submit(
        _maybe_trim_notifications, _notifications_path(), past=_MAX_PERSISTED_NOTIFICATIONS, on=on
    )


def _maybe_trim_notifications(
    path: Path, *, past: int | None = None, on: bool | None = None
) -> _SeenFile | None:
    """Trim the notifications file if it exceeds *past* lines, 2x the max unless given.

    *on* is the ring rule to trim by, the current setting's unless given.

    Returns the signature and line count of the file it read when it trims nothing.
    After a trim it returns ``None``, as when the read fails: the next append reads
    the file the trim left, once per trim, rather than trusting a count of what this
    call wrote when another writer may have replaced it since.

    Expired passive rows are discarded BEFORE the recency cap — the same
    displacement hazard as the load path: trimming the
    raw tail first would retain newer expired-passive rows while deleting
    older LIVE rows, permanently losing history after the next load-time
    sweep.

    The recency cap counts only LIVE lines: a line ``_servable_note`` accepts and this
    sweep does not find expired, which is exactly what ``_load_notifications`` goes on
    to serve. Both paths ask that one predicate, so the trim cannot come to disagree
    with the loader about what counts as history. An UNSERVABLE line, one the predicate
    rejects, is still kept, because destroying a line on ambiguity is worse than
    holding one nobody can read. It is kept in a separate, smaller window so that it
    cannot displace a live notification.

    Two windows rather than one, because one shared window turns an append into an
    eviction. An unservable line has no dedupe key, so a merge appends it instead of
    collapsing it, which puts it among the NEWEST lines; a single newest-N window over
    the combined list then discards valid older notifications in its favour, and the
    rule meant to avoid destroying data is what destroys it. Neither the framing that
    produces unparseable fragments nor the withheld dedupe key is the thing to change:
    both are deliberate, and both are what stop a fragment being skipped as a false
    duplicate and its bytes lost.

    Retained lines keep their original file order AND their exact bytes, terminator
    included, so a fragment stays beside the neighbours that explain it, a final line
    with no terminator stays final instead of gluing onto the row written after it, and
    a CRLF or bare-CR row still matches the raw dedupe key its source record carries.
    """
    try:
        before = _stat_signature(os.stat(path))
        lines = _read_notification_lines(path)
        if len(lines) <= (_MAX_PERSISTED_NOTIFICATIONS * 2 if past is None else past):
            # Paired with the signature taken BEFORE the read: a change made during
            # or after it leaves the file at a signature that does not match it.
            return _SeenFile(path, before, len(lines))
        live: list[int] = []
        live_rows: list[dict[str, Any]] = []
        unservable: list[int] = []
        for index, line in enumerate(lines):
            row = _servable_note(line)
            if row is None:
                unservable.append(index)
                continue
            if sweep_expired_notifications([row]) == 1:
                continue  # expired passive row -- drop before the cap
            live.append(index)
            live_rows.append(row)
        kept_live = [live[at] for at in _ring_indexes(live_rows, on=on)]
        kept = sorted(set(kept_live) | set(unservable[-_unservable_cap() :]))
        # atomic_write, not path.write_text: a plain write truncates the file first,
        # so a failure part-way (full disk, crash) would leave a truncated or empty
        # notifications.jsonl and lose the whole history. _rewrite_notifications
        # writes through atomic_write for exactly this reason.
        atomic_write(path, _line_bytes([lines[index] for index in kept]), mode=0o600)
        return None
    except Exception:
        logging.getLogger(__name__).debug("notification trim failed", exc_info=True)
        return None
