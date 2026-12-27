"""The bytes a dashboard save writes: frozen prefix, live window, foreign lines.

A session file is a frozen prefix (the on-disk lines older than the in-memory
window, whose count and order a save never changes) followed by the window. A
save whose older rows and file are unchanged since its own last write appends
only its new rows (:func:`appendable_tail`); any other save re-serializes the
whole window. This module owns how those become one
payload: reading and caching the prefix, bounding the file-change copies the
prefix's older rows carry, finding the lines another writer appended into the
window region and merging them back in time order, and archiving what a save
drops -- the ambiguous dedup folds, a rewrite's truncated tail, and the rows the
file-change bound rewrote. ``_save_slot_to_history`` holds the transcript lock
around it and does the atomic replace.

New rules about what a save keeps from the file it replaces belong here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import marshal
import os
import re
from collections import deque
from typing import TYPE_CHECKING, Any, Callable, NamedTuple

from kiro_crew.chat_attachments import same_text_modulo_images
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import display_verdicts
from kiro_crew.dashboard.state import _TRANSIENT_ROLES, row_mid
from kiro_crew.history import (
    _archive_lines,
    _is_header,
    latest_transcript_ts,
    transcript_sort_key,
)

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger("kiro_crew.dashboard.chat_persistence")

# ``omitted_reason`` of a file-change entry whose before/after copies the
# transcript bound dropped. The dashboard card reads it to say why the row has no
# diff (``FileChangeChips.tsx``).
FILE_CHANGES_OLDER_TURN = "older_turn"
# Archive ``reason`` of the rows the bound rewrote, as they were before it. Not
# ``rotate``, so the history reader never re-serves them as transcript rows.
FILE_CHANGES_ARCHIVE_REASON = "file-changes"

# A row or one of its versions carrying a non-empty ``file_changes`` list,
# and a non-empty before/after string (an inline copy, or the id of a whole copy
# in the snapshot store) anywhere in the row. Both match only an unescaped JSON
# key, never the same words inside a string value (whose quotes are escaped), so
# they are cheap byte pre-filters ahead of the one ``json.loads`` that decides.
_FILE_CHANGES_ROW = re.compile(r'"file_changes"\s*:\s*\[\s*\{')
_FILE_CHANGE_COPY = re.compile(r'"(?:before|after)(?:_blob)?"\s*:\s*"(?!")')
# The keys naming an entry's whole sides in the snapshot store.
_FILE_CHANGE_BLOB_KEYS = ("before_blob", "after_blob")
_FILE_CHANGES_ROW_BYTES = re.compile(_FILE_CHANGES_ROW.pattern.encode())
_FILE_CHANGE_COPY_BYTES = re.compile(_FILE_CHANGE_COPY.pattern.encode())
# Bytes the full read folds or splits on besides ``\n`` (``\r`` and the other
# ``str.splitlines`` breaks, raw or UTF-8 encoded). A prefix holding one is read
# the full way, so both reads always yield the same lines. The six single-byte
# breaks come first: an ASCII chunk can hold only those.
_OTHER_LINE_BREAKS = (
    b"\r",
    b"\x0b",
    b"\x0c",
    b"\x1c",
    b"\x1d",
    b"\x1e",
    b"\xc2\x85",
    b"\xe2\x80\xa8",
    b"\xe2\x80\xa9",
)


def _file_change_lists(entry: object) -> list[list[object]]:
    """Every non-empty file-change list the row or one of its versions carries."""
    if not isinstance(entry, dict):
        return []
    lists: list[list[object]] = []
    meta = entry.get("meta")
    own = meta.get("file_changes") if isinstance(meta, dict) else None
    if isinstance(own, list) and own:
        lists.append(own)
    variants = entry.get("variants")
    if isinstance(variants, list):
        for variant in variants:
            changes = variant.get("file_changes") if isinstance(variant, dict) else None
            if isinstance(changes, list) and changes:
                lists.append(changes)
    return lists


def _is_file_change_row(entry: object) -> bool:
    """Whether *entry* or one of its versions carries a non-empty file list."""
    return bool(_file_change_lists(entry))


def _without_file_change_copies(line: str) -> str | None:
    """*line* with its file-change copies dropped, or None to keep it as it is.

    Each entry that still holds a before or after copy, inline or as a
    snapshot-store id (``before_blob`` / ``after_blob``), takes the shape the turn
    budget already gives a path-only entry (``content_omitted``), plus
    ``omitted_reason`` naming why. Its path and every other field stay. A line
    that does not parse, or has no copy left to drop, is kept unchanged.
    """
    try:
        row = json.loads(line)
    except ValueError:
        return None
    change_lists = _file_change_lists(row)
    if not change_lists:
        return None
    dropped = False
    for changes in change_lists:
        for entry in changes:
            if not isinstance(entry, dict) or not any(
                entry.get(key) for key in ("before", "after", *_FILE_CHANGE_BLOB_KEYS)
            ):
                continue
            # The ids go with the copies: the turn keeps neither, and the store's
            # budget reclaims a copy no newer turn names.
            for key in _FILE_CHANGE_BLOB_KEYS:
                entry.pop(key, None)
            entry.update(
                before="",
                after="",
                truncated=True,
                content_omitted=True,
                omitted_reason=FILE_CHANGES_OLDER_TURN,
            )
            entry.pop("snapshot_limit_chars", None)
            entry.pop("turn_budget_chars", None)
            dropped = True
    if not dropped:
        return None
    out = json.dumps(row)
    return out + "\n" if line.endswith("\n") else out


def compact_older_file_change_copies(
    lines: list[str], *, keep_rows: int
) -> tuple[list[str], list[str]]:
    """Drop the file-change copies of every row older than the newest *keep_rows*.

    Counts file-change rows from the end of *lines*: the newest *keep_rows* are
    left as they are and every older one loses its before/after copies. Returns
    the lines to write and the original text of each line it changed, in file
    order. The line count and order never change, so every row offset another
    reader holds stays valid.
    """
    out = list(lines)
    originals: list[str] = []
    seen = 0
    for index in range(len(out) - 1, -1, -1):
        line = out[index]
        if not _FILE_CHANGES_ROW.search(line):
            continue
        seen += 1
        if seen <= keep_rows or not _FILE_CHANGE_COPY.search(line):
            continue
        compacted = _without_file_change_copies(line)
        if compacted is None:
            continue
        originals.append(line if line.endswith("\n") else line + "\n")
        out[index] = compacted
    originals.reverse()
    return out, originals


def _file_changes_keep_turns() -> int:
    """``session.file_changes_keep_turns``, or its default when it cannot be read."""
    try:
        value = KiroCrewConfig.load().session.file_changes_keep_turns
    except Exception:
        logger.debug("Could not read session.file_changes_keep_turns", exc_info=True)
        return KiroCrewConfig().session.file_changes_keep_turns
    if isinstance(value, bool) or not isinstance(value, int):
        return KiroCrewConfig().session.file_changes_keep_turns
    return value


def rows_before_kept_file_changes(lines: list[str]) -> int:
    """How many leading *lines* a size rotation may move out of a chat's live file.

    All of them, unless ``session.file_changes_keep_turns`` is on: the oldest turn
    still inside it that holds file copies stays, with every row after it. A segment
    is never cut back to the limit, so a copy archived early would be kept for good.

    shortcut: an append's rotation does not ask; do so if channel chats get the bound.
    """
    keep_turns = _file_changes_keep_turns()
    first = len(lines)
    seen = 0
    for index in range(len(lines) - 1, -1, -1):
        if seen >= keep_turns:
            break
        if _FILE_CHANGES_ROW.search(lines[index]):
            seen += 1
            if _FILE_CHANGE_COPY.search(lines[index]):
                first = index
    return first


def _file_change_keep_rows(window_entries: list[dict[str, Any]]) -> int | None:
    """Prefix file-change rows the bound leaves whole, or None when it is off."""
    keep_turns = _file_changes_keep_turns()
    if keep_turns <= 0:
        return None
    in_window = sum(1 for e in window_entries if _is_file_change_row(e))
    return max(0, keep_turns - in_window)


def _file_change_prefix_bound(
    state: DashboardState,
    history_key: str,
    window_entries: list[dict[str, Any]],
    archived: list[Path | None],
) -> Callable[[list[str]], list[str]]:
    """The bound a save applies to its frozen prefix when it reads it from disk.

    The chat keeps whole copies for its newest ``session.file_changes_keep_turns``
    file-change rows; 0 turns the bound off. Rows in the in-memory window are
    never changed, so the window's own rows count first and the prefix keeps only
    what is left. The setting is read inside the callable, so a save served from
    the prefix cache reads no config.

    The archive write is the precondition of the change: the callable hands back
    the compacted lines only once the originals are in the session archive, and
    the prefix as read when that write fails, so a failed archive costs a larger
    file and never a row's only copy. Retried on the next save that re-reads the
    prefix. The archive written goes on *archived*.
    """

    def bound(lines: list[str]) -> list[str]:
        keep_rows = _file_change_keep_rows(window_entries)
        if keep_rows is None:
            return lines
        compacted, originals = compact_older_file_change_copies(lines, keep_rows=keep_rows)
        if not originals:
            return lines
        base = state.conversation_log._dir if state.conversation_log else None
        try:
            archived.append(
                _archive_lines(
                    history_key, originals, reason=FILE_CHANGES_ARCHIVE_REASON, base=base
                )
            )
        except Exception:
            logger.warning(
                "Keeping the file-change copies of %d older row(s) of %s: archiving them failed",
                len(originals),
                history_key,
                exc_info=True,
            )
            return lines
        logger.info(
            "Dropped the file-change copies of %d row(s) older than the newest %d in %s",
            len(originals),
            _file_changes_keep_turns(),
            history_key,
        )
        return compacted

    return bound


def _diff_dropped_message_lines(old_lines: list[str], new_lines: list[str]) -> list[str]:
    """Return existing message lines that *new_lines* would drop.

    Both inputs are full file-line lists (metadata line at index 0, which is
    skipped on both sides). Compares by normalized JSON (``sort_keys``, so a
    key-order change is not a spurious drop). Corrupted/unparseable old lines
    are treated as dropped (archived). This is the same drop-detection rule
    ``ConversationLog.rewrite_session`` applies; it is factored out here so the
    dashboard rewrite path and ``rewrite_session`` share one definition.
    """
    if old_lines and _is_header(old_lines[0]):
        old_lines = old_lines[1:]
    kept_serialized: set[str] = set()
    for ln in new_lines[1:]:
        if not ln.strip():
            continue
        try:
            kept_serialized.add(json.dumps(json.loads(ln), sort_keys=True))
        except ValueError:
            continue
    dropped: list[str] = []
    for ln in old_lines:
        if not ln.strip():
            continue
        try:
            normalized = json.dumps(json.loads(ln), sort_keys=True)
        except ValueError:
            dropped.append(ln)  # corrupted line → archive it
            continue
        if normalized not in kept_serialized:
            dropped.append(ln)
    return dropped


def _archive_dropped_lines(
    state: DashboardState, history_key: str, old_lines: list[str], new_lines: list[str]
) -> Path | None:
    """Archive on-disk message lines that *new_lines* (full file) would drop.

    Used only by the rewrite path (rewind/regenerate/fork), which intentionally
    truncates the in-memory window. The frozen prefix is present unchanged in
    both *old_lines* and *new_lines*, so it is never archived — only the dropped
    window tail is. No-op in the steady-state superset case. Returns the archive
    written, or ``None``.
    """
    dropped = _diff_dropped_message_lines(old_lines, new_lines)
    if not dropped:
        return None
    base = state.conversation_log._dir if state.conversation_log else None
    return _archive_lines(history_key, dropped, reason="compact", base=base)


def _foreign_tail_ts(foreign_lines: list[str]) -> str | None:
    """The newest parseable ``ts`` among *foreign_lines*, or ``None``.

    Named and single-sourced so "how a slot learns the disk tail" is one thing a
    reader can find, rather than a loop inlined in the save. Sits beside
    :func:`_interleave_foreign_lines` because they consume the same input: those
    lines are on-disk rows this slot never observed, which is exactly why they are
    the rows its ordering floor would otherwise miss.

    Malformed lines are skipped rather than propagated -- a corrupt row must not
    become the floor (``latest_transcript_ts`` refuses unparseable candidates for
    the same reason).
    """
    tail: str | None = None
    for line in foreign_lines:
        try:
            row_ts = json.loads(line).get("ts")
        except (json.JSONDecodeError, AttributeError):
            continue
        if isinstance(row_ts, str):
            tail = latest_transcript_ts(tail, row_ts)
    return tail


def _interleave_foreign_lines(
    window_entries: list[dict],
    window_lines: list[str],
    foreign_lines: list[str],
) -> list[str]:
    """Merge this save's window with another writer's lines, in time order.

    A bare ``window + foreign`` concatenation preserves both sets but not the
    conversation: it parks every foreign line after the newest window line. That
    was harmless while foreign appends were rare end-of-file arrivals (a cron
    result landing in a dashboard-only transcript). Once a channel tab shares the
    channel's transcript, foreign lines are ordinary turns of the SAME
    conversation that genuinely happened BETWEEN the window's turns — a channel
    reply that arrived before the user's next dashboard message would be filed
    after it, and the reordered file is what the next turn reads back as context.

    Both sequences are individually already chronological, so this is a two-way
    merge rather than a re-sort: neither side's internal order can change, and a
    line with no parseable ``ts`` inherits the previous key from its own sequence
    so it stays beside the line it was written next to. Exact ties keep the
    window's line first, making the result deterministic.
    """
    if not foreign_lines:
        return window_lines

    def keyed(entries, lines):
        out, last = [], (0, 0.0)
        for entry, line in zip(entries, lines):
            key = transcript_sort_key(entry.get("ts") or "")
            if key[0]:  # unparseable — stay adjacent to the previous line
                key = last
            last = key
            out.append((key, line))
        return out

    parsed_foreign = []
    for line in foreign_lines:
        try:
            parsed_foreign.append(json.loads(line))
        except (ValueError, TypeError):
            # Unparseable bytes are still somebody's acknowledged append: keep
            # them rather than dropping them on the floor.
            parsed_foreign.append({})

    left = keyed(window_entries, window_lines)
    right = keyed(parsed_foreign, foreign_lines)
    merged: list[str] = []
    i = j = 0
    while i < len(left) and j < len(right):
        if right[j][0] < left[i][0]:
            merged.append(right[j][1])
            j += 1
        else:
            merged.append(left[i][1])
            i += 1
    merged.extend(line for _, line in left[i:])
    merged.extend(line for _, line in right[j:])
    return merged


def _drop_carried_foreign(foreign: list[str], entries: list[dict]) -> list[str]:
    """*foreign* without the lines one of *entries* now carries itself.

    A cached foreign line can be a same-process row whose window copy reached
    the slot only after the save that preserved it took its snapshot: a
    workflow result appended live and durably while a Regenerate swap's
    snapshot was held. Once the window carries it, re-emitting the cached line
    beside the window's own serialization writes the row twice. Identity is the
    scan's id tier (pass 0): an equal ``meta.mid`` corroborated by
    ``(role, content)`` or ``ts``, each entry absorbing at most one line. An
    id-less line is kept, as the scan keeps any line it cannot place.
    """
    if not foreign:
        return foreign
    by_mid: dict[str, list[dict]] = {}
    for e in entries:
        mid = row_mid(e)
        if mid:
            by_mid.setdefault(mid, []).append(e)
    if not by_mid:
        return foreign
    kept: list[str] = []
    for line in foreign:
        try:
            entry = json.loads(line)
        except ValueError:
            kept.append(line)
            continue
        mid = row_mid(entry) if isinstance(entry, dict) else None
        candidates = by_mid.get(mid) if mid else None
        match = next(
            (
                e
                for e in candidates or ()
                if (entry.get("role"), entry.get("content", ""))
                == (e.get("role"), e.get("content", ""))
                or (entry.get("ts") and entry.get("ts") == e.get("ts"))
            ),
            None,
        )
        if match is None:
            kept.append(line)
        else:
            candidates.remove(match)  # type: ignore[union-attr]
    return kept


def _written_size(text: str) -> int:
    """How many bytes ``atomic_write(path, text)`` puts on disk for *text*.

    UTF-8, with each ``\\n`` written as ``os.linesep`` (its ``newline=None``).
    """
    size = len(text.encode("utf-8"))
    return size + text.count("\n") if os.linesep == "\r\n" else size


def prefix_range(meta_str: str, prefix: str) -> tuple[int, int]:
    """Where a save's frozen prefix sits in the file it writes: ``(offset, size)``.

    The save writes ``meta_str + prefix + window``, so the prefix starts right
    after the metadata line. Recorded in ``slot._frozen_prefix_cache`` instead of
    the prefix text.
    """
    return _written_size(meta_str), _written_size(prefix)


def read_prefix_range(path: Path, where: str | tuple[int | None, ...]) -> str | None:
    """The cached frozen prefix: its text, read back from *path* when cached as a range.

    *where* is the cache's prefix entry: the text itself (cached before a write,
    so a failed write is retried on the same bytes), or the ``(offset, size)`` of
    the prefix in the file the last save wrote. A range that does not start just
    after a newline, end on one and decode as UTF-8 returns ``None``, and the
    caller then reads the whole file.
    """
    if isinstance(where, str):
        return where
    offset, size = where[0] or 0, where[1] or 0
    if size == 0:
        return ""
    if offset <= 0:
        return None
    # Local: the chat_persistence facade's owners may import at module scope only
    # what the facade already imports (test_chat_persistence_composition_contract).
    from kiro_crew.bounded_read import bounded_read

    try:
        with open(path, "rb") as fh:
            fh.seek(offset - 1)
            data = bounded_read(fh, size + 1)
    except OSError:
        return None
    if len(data) != size + 1 or data[:1] != b"\n" or not data.endswith(b"\n"):
        return None
    try:
        text = data[1:].decode("utf-8")
    except UnicodeDecodeError:
        return None
    # The prefix text a save writes never carries a ``\r`` of its own (the read
    # that built it folded every line ending to ``\n``), so one read back is a
    # translated line ending.
    return text.replace("\r\n", "\n") if "\r" in text else text


#: Chunk size for reading a frozen prefix that is checked or copied in Python.
_PREFIX_CHUNK = 1 << 20


def _span(where: tuple) -> tuple[int, int, int | None, int | None]:
    """A cached range as ``(offset, size, crc, msgs)``; older 2-tuples carry neither."""
    if len(where) >= 4:
        return where[0], where[1], where[2], where[3]
    return where[0], where[1], None, None


class PrefixSource:
    """The frozen prefix as a byte range of the transcript, copied when the save writes.

    *crc* is the CRC-32 of those bytes and *msgs* the number of message rows in
    them, when known. A copy that has to read the bytes fills *crc* in, so the
    next save can recognise the same prefix in a file another writer touched.
    *identity* is the file's identity when the range was checked; the copy
    refuses a file that changed since.
    """

    __slots__ = ("path", "offset", "size", "crc", "msgs", "identity")

    def __init__(self, path: Path, offset: int, size: int, crc: int | None, msgs: int | None):
        self.path, self.offset, self.size, self.crc, self.msgs = path, offset, size, crc, msgs
        self.identity = file_identity(path)

    def span(self) -> tuple[int, int, int | None, int | None]:
        """Where these bytes sit in the file as it is now."""
        return (self.offset, self.size, self.crc, self.msgs)

    def span_after(self, meta_str: str) -> tuple[int, int, int | None, int | None]:
        """Where these bytes sit in a file that starts with *meta_str*."""
        return (_written_size(meta_str), self.size, self.crc, self.msgs)

    def copy_to(self, fd: int) -> None:
        """Append the range to *fd* in chunks, checking it against its CRC when known.

        Plain reads and writes, not ``os.copy_file_range``: measured on ext4,
        the kernel copy made the save's fsync grow from about 60 ms to 340 ms
        over five saves.
        """
        import zlib

        with open(self.path, "rb") as src:
            done, crc = 0, 0
            src.seek(self.offset)
            while done < self.size:
                chunk = src.read(min(_PREFIX_CHUNK, self.size - done))
                if not chunk:
                    raise OSError("transcript ended inside its frozen prefix")
                crc = zlib.crc32(chunk, crc)
                view = memoryview(chunk)
                while view:
                    view = view[os.write(fd, view) :]
                done += len(chunk)
            if self.crc is not None and crc != self.crc:
                raise OSError("frozen prefix changed under the save")
            self.crc = crc
        if file_identity(self.path) != self.identity:
            raise OSError("transcript changed while the save copied its frozen prefix")


class StreamedPayload:
    """``head + prefix bytes + tail``: a save whose frozen prefix is copied, not held."""

    __slots__ = ("head", "prefix", "tail")

    def __init__(self, head: str, prefix: PrefixSource, tail: str):
        self.head, self.prefix, self.tail = head, prefix, tail


def streaming_supported() -> bool:
    """Whether a save may copy its prefix: text-mode writes add no ``\\r`` here."""
    return os.linesep == "\n"


def write_payload(
    path: Path,
    payload: str | StreamedPayload,
    write: Callable[..., None],
    *,
    replace_budget_s: float | None,
) -> None:
    """Replace *path* with *payload* through *write* (``atomic_write``), synced."""
    if isinstance(payload, str):
        write(path, payload, fsync=True, replace_budget_s=replace_budget_s)
        return

    def finish(fd: int) -> None:
        payload.prefix.copy_to(fd)
        tail = memoryview(payload.tail.encode("utf-8"))
        while tail:
            tail = tail[os.write(fd, tail) :]
        os.fsync(fd)

    write(
        path,
        payload.head.encode("utf-8"),
        replace_budget_s=replace_budget_s,
        on_staged=finish,
    )


def _message_rows(lines: list[str]) -> int:
    from kiro_crew.transcript_count import message_row

    return sum(1 for line in lines if message_row(line) is not None)


def _prefix_msgs(path: Path, region_start: int, region: bytes | str) -> int | None:
    """Message rows before *region_start*, from the stored count minus *region*'s rows.

    *region* is the file from *region_start* to its end. None when no stored
    count matches the file as it is.
    """
    from kiro_crew.transcript_count import stamp_before_append

    stored = stamp_before_append(path)
    if stored is None or region_start <= 0:
        return None
    if isinstance(region, bytes):
        try:
            region = region.decode("utf-8")
        except UnicodeDecodeError:
            return None
    msgs = stored[2] - _message_rows(region.splitlines())
    return msgs if msgs >= 0 else None


def _cached_prefix_source(path: Path, where: tuple, size: int) -> PrefixSource | None:
    """The cached range of an unchanged file, when its edges still fall on line ends."""
    offset, psize, crc, msgs = _span(where)
    if offset <= 0 or offset + psize > size:
        return None
    try:
        with open(path, "rb") as fh:
            fh.seek(offset - 1)
            before = fh.read(1)
            if psize:
                fh.seek(offset + psize - 1)
                if fh.read(1) != b"\n":
                    return None
            region = fh.read() if msgs is None else b""
    except OSError:
        return None
    if before != b"\n":
        return None
    if msgs is None:
        msgs = _prefix_msgs(path, offset + psize, region)
    return PrefixSource(path, offset, psize, crc, msgs)


def _verified_prefix_source(path: Path, where: tuple, size: int) -> tuple[PrefixSource, str] | None:
    """The cached prefix found again in a file another writer touched, plus the rest.

    The prefix must follow the file's metadata line and match the CRC recorded
    when the slot last wrote it; the text after it comes back decoded, as the
    full read would split it. None sends the caller to the full read.
    """
    import zlib

    _offset, psize, crc, msgs = _span(where)
    if crc is None:
        return None
    try:
        with open(path, "rb") as fh:
            head = fh.readline()
            start = len(head)
            if not head.endswith(b"\n") or b'"_type"' not in head or start + psize > size:
                return None
            got, left = 0, psize
            while left:
                chunk = fh.read(min(_PREFIX_CHUNK, left))
                if not chunk:
                    return None
                got = zlib.crc32(chunk, got)
                left -= len(chunk)
                last = chunk[-1:]
            if psize and last != b"\n":
                return None
            rest = fh.read()
    except OSError:
        return None
    if got != crc:
        return None
    try:
        text = rest.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    if msgs is None:
        msgs = _prefix_msgs(path, start + psize, text)
    return PrefixSource(path, start, psize, crc, msgs), text


def _checked_prefix_rows(rows: bytes, copies: list[bool]) -> bool:
    """Whether whole prefix *rows* read the same split on ``\\n`` as the full read.

    Notes on *copies*, in file order, whether each file-change row still holds
    a before/after copy.
    """
    # Rows are written with ``json.dumps``' default ASCII escaping, so the usual
    # chunk is pure ASCII: valid UTF-8 with no multi-byte break, which leaves
    # only the single-byte ones to look for. Each check holds the GIL, and on a
    # 110 MB transcript the full set cost the event loop ~250 ms against ~16 ms.
    if rows.isascii():
        if any(brk in rows for brk in _OTHER_LINE_BREAKS[:6]):
            return False
    else:
        if any(brk in rows for brk in _OTHER_LINE_BREAKS):
            return False
        try:
            rows.decode("utf-8")
        except UnicodeDecodeError:
            return False
    at = rows.find(b'"file_changes"')
    while at >= 0:
        start = rows.rfind(b"\n", 0, at) + 1
        end = rows.find(b"\n", at) + 1
        if _FILE_CHANGES_ROW_BYTES.search(rows, start, end):
            copies.append(bool(_FILE_CHANGE_COPY_BYTES.search(rows, start, end)))
        at = rows.find(b'"file_changes"', end)
    return True


def _streamed_prefix_source(
    path: Path, disk_older: int, keep_rows: int | None
) -> tuple[PrefixSource, str] | None:
    """The frozen prefix of a file with no cached range, found by reading it in chunks.

    The prefix is the *disk_older* rows after the metadata line. They are read
    a chunk at a time and checked, never held together, and only the rows after
    them come back decoded. None sends the caller to the full read: a damaged
    head, a row that is not UTF-8 or carries a line break the full read treats
    differently, a file with fewer rows, or an older file-change row that still
    holds a copy the bound (*keep_rows*) would drop.
    """
    copies: list[bool] = []
    try:
        with open(path, "rb") as fh:
            head = fh.readline()
            if not head.endswith(b"\n") or b'"_type"' not in head:
                return None
            head.decode("utf-8")
            start, psize, left = len(head), 0, disk_older
            pending: list[bytes] = []  # an unfinished row, in pieces
            while left:
                chunk = fh.read(_PREFIX_CHUNK)
                if not chunk:
                    return None
                if b"\n" not in chunk:
                    pending.append(chunk)
                    continue
                buf = b"".join([*pending, chunk]) if pending else chunk
                end = buf.rfind(b"\n") + 1
                count = buf.count(b"\n", 0, end)
                if count > left:
                    end = 0
                    for _ in range(left):
                        end = buf.index(b"\n", end) + 1
                    count = left
                if not _checked_prefix_rows(buf[:end], copies):
                    return None
                psize += end
                left -= count
                pending = [buf[end:]] if end < len(buf) else []
            rest = b"".join([*pending, fh.read()])
    except (OSError, UnicodeDecodeError):
        return None
    if keep_rows is not None and any(copies[: max(0, len(copies) - keep_rows)]):
        return None
    try:
        text = rest.decode("utf-8")
    except UnicodeDecodeError:
        return None
    del rest
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    # The copy computes the CRC as it reads, for the next save to find this range.
    # The prefix's row count stays unknown, as after the full read: counting it
    # here would parse every row after it once more.
    return PrefixSource(path, start, psize, None, None), text


def post_write_span(meta_str: str, frozen_prefix: str | tuple | PrefixSource) -> tuple:
    """The cache entry for the frozen prefix of the file a save just wrote."""
    if isinstance(frozen_prefix, PrefixSource):
        return frozen_prefix.span_after(meta_str)
    if isinstance(frozen_prefix, str):
        offset, size = prefix_range(meta_str, frozen_prefix)
        if not streaming_supported():
            return (offset, size)
        import zlib

        # The CRC lets the next save find this prefix again after another
        # writer rewrote the metadata line or appended rows.
        return (offset, size, zlib.crc32(frozen_prefix.encode("utf-8")), None)
    return frozen_prefix


def store_count_after_write(path: Path, prefix: tuple | None, lines: list[str]) -> None:
    """Store the message count of a file that is *prefix* followed by *lines*.

    Only when the prefix's own count is known; otherwise the next count reads
    the file, as before.
    """
    if prefix is None or isinstance(prefix, str):
        return
    msgs = _span(prefix)[3]
    if msgs is None:
        return
    from kiro_crew.transcript_count import store_count

    store_count(path, msgs + _message_rows(lines))


def _frozen_prefix_and_foreign_appends(
    slot: _ChatSlot,
    path,
    disk_older: int,
    window_entries: list[dict],
    *,
    collect_foreign: bool = True,
    bound_prefix: Callable[[list[str]], list[str]] | None = None,
    archive_dedup: Callable[[list[str]], object],
    retired_entries: list[dict] | None = None,
    stream: bool = False,
) -> tuple[str | PrefixSource, list[str], list[str]]:
    """Return ``(frozen_prefix, foreign_lines, dedup_dropped)`` for a save.

    With *stream*, a prefix this slot wrote comes back as a
    :class:`PrefixSource` (a byte range the write copies) instead of its text:
    from the cache when the file is unchanged, or found again by its CRC after
    another writer rewrote the metadata line or appended rows. Then only the
    rows after the prefix are read and scanned.

    ``retired_entries`` are the serialized rows a rewrite removes on purpose
    (a Regenerate's previous reply). They take part in the identity scan as
    extra candidates, so their disk copies are matched and dropped, but they
    are never emitted. Every other window-region line the window does not
    carry is still a foreign append and is kept. Without them a rewrite skips
    the scan (``collect_foreign=False``), since a truncated tail and a foreign
    append cannot be told apart.

    ``frozen_prefix`` is the bytes of the first *disk_older* on-disk message
    lines — the turns OLDER than the in-memory window. They keep their count and
    order, so older history survives a restart that only loaded a recent window.
    The one change a save makes to them is *bound_prefix*, applied when the
    prefix is read from disk (never on the cached fast path): the transcript's
    file-change bound (``_file_change_prefix_bound``). The bytes are cached on
    the slot keyed by ``(mtime, size, disk_older)`` so a steady 5s flush is
    O(window) rather than O(file size).

    ``foreign_lines`` are on-disk message lines in the WINDOW region (the bytes
    after the frozen prefix) that this slot's in-memory *window_entries* do NOT
    represent — i.e. acknowledged appends made by ANOTHER process (subagent /
    cron / CLI) that this slot never saw. ``_save_slot_to_history`` captures its
    ``window`` snapshot BEFORE taking ``_locked``, so a cross-process writer can
    fully append + release between the snapshot and this save acquiring the lock;
    a bare ``meta + frozen + window`` replace would then silently delete that
    acknowledged message. Carrying these lines into the payload makes the save
    non-destructive against cross-process appends. Identity is **id-first**: a
    disk line whose ``meta.mid`` (read via :func:`row_mid`) matches a window
    entry's id, corroborated by body or ``ts`` (same ``(role, content)`` — a
    durable copy — or same ``ts`` — an in-place edit), IS that entry's
    persisted copy, so it is dropped silently (the window re-serializes it)
    and never archived. The corroboration is required because ``meta.mid`` is
    caller-suppliable (``_ChatSlot.append`` preserves a pre-existing id), so a
    bare id equality could pair two genuinely distinct messages; an id match
    with NO corroborating entry falls back to the legacy ladder as if id-less,
    which typically preserves the line. A disk line whose ``meta.mid`` matches
    NO available window entry is a foreign append regardless of body equality,
    which is what tells two genuinely distinct identical-content messages
    apart — it still keeps its ``ts`` group ambiguous for the ts-only tier, so
    its presence can never convert a contested group into a silent id-less
    fold. Only an **id-less** disk line resolves
    through the legacy timestamp-first ladder, unchanged: it is treated as
    ours when
    its ``ts`` and role match an id-less window entry (covers in-place edits,
    which keep ``ts`` but change content) OR — as a COUNT-BOUNDED tiebreak — its
    ``(role, content)`` matches an as-yet-unconsumed window entry (covers a
    same-process ``append_if_absent`` copy persisted with a FRESH ``ts``
    distinct from the window entry's in-memory ``ts``). The tiebreak is bounded
    so each window entry absorbs AT MOST ONE disk copy: if the on-disk window
    region holds two id-less lines with identical ``(role, content)`` but
    distinct timestamps — the window's own persisted copy PLUS a genuinely
    distinct event from another process (e.g. a repeated identical cron /
    workflow result) — only the first is folded into the window and the second
    is preserved as a foreign append. A plain ``(role, content)`` set collapsed
    those two real events into one; the bounded, timestamp-first identity
    fixes it for id-less lines, and the ``meta.mid`` tier resolves it exactly
    for stamped lines (see also ``docs/system-specs/modules/history.md``).
    ``dedup_dropped`` is the fresh-``ts`` content-tiebreak drops, each archived
    through *archive_dedup* before this returns; when that write raises they
    are kept in ``foreign_lines`` instead, so even the residual ambiguous case
    (an id-less distinct message indistinguishable from an
    ``append_if_absent`` copy without a stable id) loses no data
    permanently. A corroborated id-matched fold is NOT such a drop: the ids
    plus body/``ts`` agreeing makes it unambiguous, so it does not churn the
    archive.

    Fast path: when BOTH the on-disk mtime AND size match the frozen-prefix
    cache, THIS slot was the last writer and nothing has landed since, so the
    prefix is served from cache and the foreign lines preserved by the previous
    save are re-emitted verbatim from cache — the O(file) read/scan runs ONLY
    when the file changed on disk since our last write. Size is part of the key
    because an append always grows the file even inside a single coarse mtime
    tick, so mtime alone is not a safe change signal for a data-loss guard.
    Re-emitting the cached foreign lines (rather than assuming there are none)
    is what makes the fast path non-destructive: a previous save may have
    preserved a cross-process append INTO the on-disk window region, and since
    ``disk_older`` is unchanged those preserved lines would otherwise be dropped
    by a bare frozen-prefix + in-memory-window rebuild on the very next save.

    Returns ``("", [], [])`` when the file is missing/unreadable/has no metadata line.
    """
    try:
        st = path.stat()
        mtime, size = st.st_mtime, st.st_size
    except OSError:
        return ("", [], [])
    cache = slot._frozen_prefix_cache
    if cache is not None and cache[0] == mtime and cache[1] == size and cache[2] == disk_older:
        # File is byte-identical to our last write → prefix AND the foreign
        # lines that write preserved are both served from cache. Returning the
        # cached foreign lines (a copy, so the caller cannot mutate the cache)
        # keeps the fast path non-destructive: the already-preserved
        # cross-process append is re-emitted instead of silently dropped. No
        # scan runs, so there are no fresh dedup drops to archive. A cached line
        # the window now carries itself is left out (_drop_carried_foreign).
        #
        # The cache holds where the prefix sits in that file, not its text, so
        # an idle slot does not keep a copy of its older history in memory. The
        # range is read back here; a range that does not read back as whole
        # lines falls through to the full read below.
        source: str | PrefixSource | None
        if stream and not isinstance(cache[3], str):
            source = _cached_prefix_source(path, cache[3], size)
        else:
            source = read_prefix_range(path, cache[3])
        if source is not None:
            carriers = [*window_entries, *(retired_entries or ())]
            return (source, _drop_carried_foreign(list(cache[4]), carriers), [])
    verified = (
        _verified_prefix_source(path, cache[3], size)
        if stream
        and cache is not None
        and cache[2] == disk_older
        and not isinstance(cache[3], str)
        and not any(_is_file_change_row(entry) for entry in window_entries)
        else None
    )
    prefix: str | PrefixSource
    if verified is not None:
        # No window file-change rows means keep_rows equals keep_turns, no tighter
        # than the prior bound. Equal disk_older and CRC keep the prefix unchanged.
        prefix, rest = verified
        region = rest.splitlines(keepends=True)
        return _scan_foreign(
            slot,
            path,
            mtime,
            size,
            disk_older,
            window_entries,
            prefix,
            region,
            archive_dedup=archive_dedup,
            retired_entries=retired_entries,
        )
    if stream and verified is None and collect_foreign:
        # No usable cached range (the first save after a restart): find the
        # prefix by reading row by row instead of holding the whole file, its
        # text and its lines at once.
        first = _streamed_prefix_source(
            path,
            disk_older,
            _file_change_keep_rows(window_entries) if bound_prefix is not None else None,
        )
        if first is not None:
            prefix, rest = first
            return _scan_foreign(
                slot,
                path,
                mtime,
                size,
                disk_older,
                window_entries,
                prefix,
                rest.splitlines(keepends=True),
                archive_dedup=archive_dedup,
                retired_entries=retired_entries,
            )
    try:
        # Bytes, so a first line that is not UTF-8 (which the save is about to
        # rewrite as CORRUPT) does not raise here; the rows decode strictly.
        # Imported here: an owner's module scope may import only what the
        # chat_persistence facade already does.
        from kiro_crew.history_projection import _split_transcript_head

        existing, head_undecodable = _split_transcript_head(path.read_bytes())
    except OSError:
        return ("", [], [])
    # An undecodable first line is still the metadata line by position, so the
    # rows after it stay in the frozen prefix rather than being dropped.
    if not existing or ('"_type"' not in existing[0] and not head_undecodable):
        return ("", [], [])
    body = existing[1:]  # message lines only (metadata excluded)
    prefix_lines = body[:disk_older] if disk_older > 0 else []
    if bound_prefix is not None and prefix_lines:
        prefix_lines = bound_prefix(prefix_lines)
    prefix = "".join(prefix_lines)
    if not collect_foreign:
        # Rewrite (rewind / regenerate / fork) INTENTIONALLY truncates the
        # window, so a disk window-region line absent from the (truncated) window
        # is ambiguous between a rewound tail (must drop) and a cross-process
        # append (must keep). Those edits are same-session/same-process (not the
        # cross-process loss this scan guards), so skip the scan and let the
        # rewrite's archive-diff handle the dropped tail. Cache with no foreign
        # lines so a subsequent fast path re-emits nothing extra.
        slot._frozen_prefix_cache = (mtime, size, disk_older, prefix, [])
        return (prefix, [], [])
    return _scan_foreign(
        slot,
        path,
        mtime,
        size,
        disk_older,
        window_entries,
        prefix,
        body[disk_older:],
        archive_dedup=archive_dedup,
        retired_entries=retired_entries,
    )


class _DiskMsg(NamedTuple):
    """One parsed on-disk window-region message line."""

    norm: str
    ts: object
    role: object
    content: object
    mid: str | None


def _scan_foreign(
    slot: _ChatSlot,
    path,
    mtime: float,
    size: int,
    disk_older: int,
    window_entries: list[dict],
    prefix: str | PrefixSource,
    region: list[str],
    *,
    archive_dedup: Callable[[list[str]], object],
    retired_entries: list[dict] | None,
) -> tuple[str | PrefixSource, list[str], list[str]]:
    """The foreign-append scan over *region*, the on-disk lines after the prefix."""
    # Scan the on-disk window region for lines the in-memory window does not
    # carry — those are cross-process appends we must preserve. Identity is
    # id-first (``meta.mid``, the stable per-message id every window append
    # mints and every durable-copy writer carries through), with the legacy
    # timestamp-first ladder — exact triple, ts, then a COUNT-BOUNDED
    # (role, content) tiebreak — retained unchanged for id-less lines (see the
    # module docstring / history.md).
    #
    # Build COUNT-BOUNDED consumption budgets over the window entries so each
    # on-disk window-region line is matched to AT MOST ONE window entry and each
    # window entry absorbs AT MOST ONE disk line. Identity is checked in four
    # tiers of decreasing confidence:
    #   (0) ``meta.mid`` — the stable id stamped at append time and carried onto
    #       durable copies; an id match IS the same message, resolved
    #       first across ALL disk lines so no heuristic tier can steal the
    #       entry, and an id-carrying line whose id matches NO entry is foreign
    #       regardless of body (two distinct identical-content messages carry
    #       distinct ids);
    #   (a) exact (ts, role, content) — an unchanged re-serialization (the common
    #       steady-save case), resolved before the ts/rc passes so a greedy
    #       edit/tiebreak match can never steal an entry a later exact line needs;
    #   (b) ts only — an in-place edit (same ``ts``, changed content: window wins);
    #   (c) (role, content) only — a same-content copy persisted with a FRESH
    #       ``ts`` (the ``append_if_absent`` case), routed to the archive.
    # Tiers (a)-(c) see only id-less disk lines. (a) and (c) index every window
    # entry, so a legacy (pre-id) line folds into its row even if it got an id.
    # (b) indexes only id-less entries, by (ts, role): a saved row keeps its id
    # on disk, so pass 0 folds its edit, and an id-less line is another row.
    # Keying every tier by COUNT (deques of entry indices guarded by a shared
    # ``consumed`` flag) — rather than a ``ts -> entry`` dict plus a per-``ts``
    # ``set`` — is what makes this correct when several messages share one ``ts``.
    # Coarse system clocks (notably Windows' ~15ms tick) can stamp a burst of
    # rapid appends with an IDENTICAL ``datetime.now().isoformat()``; the old
    # dict/set collapsed those colliding-``ts`` entries to a single slot, so a
    # genuine window line was mis-classified as a foreign append and DUPLICATED on
    # disk. The bounded multiset below matches them one-for-one regardless of
    # ``ts`` collisions.
    # Retired rows are matched like window rows; a disk line they absorb is
    # dropped exactly as a window row's own persisted copy is.
    if retired_entries:
        window_entries = [*window_entries, *retired_entries]
    mid_idx: dict[str, "deque[int]"] = {}
    exact_idx: dict[tuple[object, object, object], "deque[int]"] = {}
    ts_idx: dict[tuple[object, object], "deque[int]"] = {}
    rc_idx: dict[tuple[object, object], "deque[int]"] = {}
    for _i, e in enumerate(window_entries):
        _ets = e.get("ts")
        _erole = e.get("role")
        _econtent = e.get("content", "")
        _emid = row_mid(e)
        if _emid:
            mid_idx.setdefault(_emid, deque()).append(_i)
        if _ets:
            exact_idx.setdefault((_ets, _erole, _econtent), deque()).append(_i)
            if not _emid:
                ts_idx.setdefault((_ets, _erole), deque()).append(_i)
        rc_idx.setdefault((_erole, _econtent), deque()).append(_i)
    consumed = [False] * len(window_entries)

    def _take(dq: "deque[int] | None") -> bool:
        """Consume the first not-yet-consumed entry index in ``dq`` (if any)."""
        if not dq:
            return False
        while dq:
            _idx = dq.popleft()
            if not consumed[_idx]:
                consumed[_idx] = True
                return True
        return False

    # Parse the on-disk window-region lines once (skipping blank/corrupt/transient
    # lines exactly as before), so the matching passes share one parse.
    disk_msgs: list[_DiskMsg] = []
    for ln in region:
        if not ln.strip():
            continue
        try:
            entry = json.loads(ln)
        except ValueError:
            continue  # corrupt window-region line — not a preservable message
        if not isinstance(entry, dict) or entry.get("_type") == "metadata":
            continue
        role = entry.get("role")
        if role is None or role in _TRANSIENT_ROLES:
            continue
        norm = ln if ln.endswith("\n") else ln + "\n"
        disk_msgs.append(
            _DiskMsg(
                norm=norm,
                ts=entry.get("ts"),
                role=role,
                content=entry.get("content", ""),
                mid=row_mid(entry),
            )
        )

    # Pass 0 — ``meta.mid``: id-first identity, resolved across ALL disk lines
    # before any heuristic tier so a greedy lower-confidence match can never
    # steal a window entry whose persisted copy is identified by id. An id
    # match folds ONLY when corroborated by body or ``ts`` — ``meta.mid`` is
    # caller-suppliable (``_ChatSlot.append`` preserves a pre-existing id, and
    # the ``/api/chat`` meta rides through), so a bare id equality is not proof
    # of sameness the way a minted-uuid contract would suggest:
    #   * corroborated (same (role, content) — a durable copy — or same ``ts``
    #     — an in-place edit — or the same text modulo PRESERVED IMAGES: the
    #     durable copy landed by ``append_if_absent`` names an image's stored
    #     copy while the window entry, whose rewrite failed open once the
    #     agent's scratch file was gone, still names the original): consume
    #     the entry and drop the line (the window re-serializes it). The ids
    #     matching exactly makes this NOT a dedup drop, so it is not routed to
    #     the ``foreign-dedup`` archive.
    #   * id matches an unconsumed entry but NEITHER body nor ``ts`` agrees
    #     (an id reused across two genuinely distinct messages): leave the
    #     entry unconsumed and let the line fall through to the legacy tiers
    #     as if id-less — typically preserved as foreign, so the distinct
    #     message stays in the transcript rather than being silently folded.
    #   * id matches NO available window entry (unknown id, or every same-id
    #     entry already absorbed its one copy): FOREIGN regardless of body
    #     equality — two genuinely distinct identical-content messages (e.g. a
    #     cron reporting the same status text twice) carry distinct ids, which
    #     is exactly what the body tiebreak could never tell apart — so it is
    #     excluded from the heuristic tiers below (``mid_foreign``) and
    #     preserved, in disk order, by pass 2.
    # Id-less lines fall through with tier (a)-(c) behaviour unchanged.
    handled = [False] * len(disk_msgs)
    mid_foreign = [False] * len(disk_msgs)
    for _j, (_norm, _ts, _role, _content, mid) in enumerate(disk_msgs):
        if mid is None:
            continue
        _live = [_i for _i in mid_idx.get(mid, ()) if not consumed[_i]]
        if not _live:
            mid_foreign[_j] = True
            continue
        for _i in _live:
            _e = window_entries[_i]
            if (
                (_role, _content) == (_e.get("role"), _e.get("content", ""))
                or (_ts and _ts == _e.get("ts"))
                or (
                    _role == _e.get("role")
                    and isinstance(_content, str)
                    and same_text_modulo_images(
                        _content,
                        _e.get("content", ""),
                        sessions_dir=path.parent,
                        stem=path.stem,
                    )
                )
            ):
                consumed[_i] = True
                handled[_j] = True
                break
        # No corroborated entry → deliberate fallthrough to the legacy tiers.

    # Pass 1 — exact (ts, role, content) over id-less lines: unambiguously our
    # own unchanged re-serialization. Resolving these before the ts/rc passes
    # makes the result independent of the disk-line order (an earlier
    # edit/tiebreak match cannot consume an entry that a later exact
    # line requires).
    for _j, (_norm, ts, role, content, _mid) in enumerate(disk_msgs):
        if handled[_j] or mid_foreign[_j]:
            continue
        if ts and _take(exact_idx.get((ts, role, content))):
            handled[_j] = True

    # Disk positions ride along so a dedup drop whose archive fails can return
    # to ``foreign`` in disk order (see below).
    foreign_at: list[tuple[int, str]] = []
    dedup_at: list[tuple[int, str]] = []
    # After the exact pass, an in-place EDIT (same ``ts``, changed content) is the
    # only legitimate reason to drop a still-unmatched disk line by ``ts`` alone.
    # But under COLLIDING timestamps a ts-only match is AMBIGUOUS: a foreign
    # cross-process append that happens to share the ``ts`` is indistinguishable
    # from an edited window entry, and greedily consuming the ts budget would
    # silently DROP that acknowledged foreign line (data loss) — the exact guard
    # this scan exists to uphold. So restrict ts-only matching to the UNAMBIGUOUS
    # singleton case: a ``ts`` carried by EXACTLY ONE still-unmatched window entry
    # AND EXACTLY ONE still-unmatched disk line. Any ts group with more than one
    # unmatched line on either side is ambiguous, so its disk lines fall through
    # to the content tiebreak / foreign preservation below (favouring a rare
    # duplicate over irreversible data loss). Counts are taken from the
    # post-exact-pass state and are static for pass 2 (the ``consumed`` guard in
    # ``_take`` still prevents any double-consumption).
    w_unmatched_ts: dict[object, int] = {}
    for _i, e in enumerate(window_entries):
        _wt = e.get("ts")
        if _wt and not consumed[_i]:
            w_unmatched_ts[_wt] = w_unmatched_ts.get(_wt, 0) + 1
    d_unmatched_ts: dict[object, int] = {}
    for _j, (_norm, ts, _role, _content, _mid) in enumerate(disk_msgs):
        if ts and not handled[_j]:
            d_unmatched_ts[ts] = d_unmatched_ts.get(ts, 0) + 1

    # Pass 2 — for still-unmatched disk lines: ts-only (UNAMBIGUOUS in-place edit)
    # then the bounded (role, content) tiebreak, else genuinely foreign. A line
    # pass 0 already ruled foreign by id bypasses both heuristics (its identity
    # is settled) but is emitted HERE so ``foreign`` keeps disk order — the
    # interleave that re-merges these lines breaks ts ties by adjacency, so
    # reordering them relative to other foreign lines is not harmless. Such a
    # line still counts in ``d_unmatched_ts`` above: it keeps its ``ts`` group
    # ambiguous exactly as it did before the id tier existed, so an id-less
    # line sharing the ``ts`` is preserved (a rare stale duplicate) rather
    # than silently ts-folded into an entry the id-foreign line proves
    # contested (an irreversible drop of an acknowledged append).
    for _j, (norm, ts, role, content, _mid) in enumerate(disk_msgs):
        if handled[_j]:
            continue
        if mid_foreign[_j]:
            foreign_at.append((_j, norm))
            continue
        # ts-match: an in-place edit keeps the ``ts`` but changes content, so the
        # window's version wins and the disk line is dropped silently — but ONLY
        # when the ``ts`` group is an unambiguous 1:1 (else a colliding foreign
        # append could be mistaken for the edit and lost); ``ts_idx`` is above.
        if (
            ts
            and w_unmatched_ts.get(ts, 0) == 1
            and d_unmatched_ts.get(ts, 0) == 1
            and _take(ts_idx.get((ts, role)))
        ):
            continue
        # content tiebreak (bounded): a window entry with this exact
        # (role, content) that no match already consumed absorbs this disk copy —
        # the ``append_if_absent`` fresh-``ts`` case. A drop carrying a DISTINCT
        # non-empty ``ts`` is the genuinely ambiguous case (it could be a distinct
        # message we cannot tell apart without a stable id), so route it through
        # the archive; a ts-less / matching re-serialization is a plain window
        # copy and is dropped silently to avoid archive spam.
        if _take(rc_idx.get((role, content))):
            if ts:
                dedup_at.append((_j, norm))
            continue
        # genuinely foreign → preserve verbatim.
        foreign_at.append((_j, norm))
    # The archive is the precondition of dropping a dedup line: until it lands
    # the transcript holds that line's only copy. When *archive_dedup* raises,
    # the lines are kept as foreign, in disk order, so the payload carries them:
    # a duplicate row at worst, never a lost one. Decided here, before the
    # cache below, so a cached fast path re-emits the same kept lines.
    if dedup_at:
        try:
            archive_dedup([line for _j, line in dedup_at])
        except Exception:
            logger.warning(
                "Slot %s keeping %d foreign-dedup line(s): archiving them failed",
                slot.key,
                len(dedup_at),
                exc_info=True,
            )
            foreign_at = sorted(foreign_at + dedup_at, key=lambda item: item[0])
            dedup_at = []
    foreign = [line for _j, line in foreign_at]
    dedup_dropped = [line for _j, line in dedup_at]
    # Cache the frozen prefix AND the foreign lines together, keyed on the
    # as-read (mtime, size). If this save's atomic_write later fails, the file
    # on disk is unchanged, so a subsequent save that re-reads the same
    # (mtime, size) must re-emit these same preserved foreign lines rather than
    # drop them — hence they are cached here, not just at the post-write site.
    slot._frozen_prefix_cache = (
        mtime,
        size,
        disk_older,
        prefix.span() if isinstance(prefix, PrefixSource) else prefix,
        foreign,
    )
    # Kept lines never fold back into the window, so every re-scan finds them
    # again; warn only about lines not reported before for this slot. Keyed by
    # line hash, not count, so a rotation that swaps lines still reports.
    seen = frozenset(hash(line) for line in foreign)
    fresh = len(seen - slot._foreign_reported)
    if fresh:
        logger.warning(
            "Slot %s save found %d new line(s) another writer appended; keeping %d",
            slot.key,
            fresh,
            len(foreign),
        )
    slot._foreign_reported = seen
    return (prefix, foreign, dedup_dropped)


def _row_digest(m: dict) -> bytes:
    """blake2b of *m*'s ``marshal`` bytes, or ``b""`` when it cannot be marshalled.

    Version 0 writes no object references and no interning flags, so the bytes
    depend only on the values, their types and the dicts' key order. A key-order
    change reads as a change, which only costs a rebuild.
    """
    try:
        # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- dumps only, an in-process fingerprint; nothing is ever unmarshalled
        raw = marshal.dumps(m, 0)
    except ValueError:
        return b""
    return hashlib.blake2b(raw, digest_size=16).digest()


def row_digests(window: list[dict]) -> list[bytes]:
    """One digest per window message, over the raw message.

    The next save compares these to tell an unchanged row apart without
    rebuilding or redacting it, and the entry cache is keyed by them. Raw, not
    the built entry: a message mutated in place changes its digest. A message
    that cannot be marshalled gets ``b""``, which never matches or hits.
    """
    return [_row_digest(m) for m in window]


def first_file_change_row(window: list[dict]) -> int:
    """Index of the first window message carrying file changes, or ``len(window)``.

    A trim that moves such a row into the prefix must take the full path: only a
    prefix read applies the file-change bound (:func:`_file_change_prefix_bound`).
    """
    return next((i for i, m in enumerate(window) if _is_file_change_row(m)), len(window))


def file_identity(path: Path) -> tuple[int, int, int, int] | None:
    """``(st_ino, st_dev, st_mtime_ns, st_size)`` of *path*, or None when it cannot be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_dev, st.st_mtime_ns, st.st_size)


def appendable_tail(
    slot: _ChatSlot,
    path: Path,
    history_key: str,
    window: list[dict],
    digests: list[bytes],
    disk_older: int,
    meta_str: str,
    *,
    rewrite: bool,
    retired_rows: list[dict] | None,
) -> list[str] | None:
    """The lines this save may append instead of rewriting the file, or None.

    ``slot._append_basis`` records what the last committed save left on disk:
    the file's identity, ``disk_older``, the metadata line and the window's
    digests. When the file is still exactly that file (nobody else wrote it,
    nothing tore it), the metadata line is unchanged, and every window row that
    save wrote is still here unchanged -- a trim at the window cap only moves
    rows without file changes into the prefix -- the file already holds this save's full payload
    minus the new rows. Only those are built, redacted and serialized. Neither
    the prefix nor the file is read. Any other case returns None and the save
    takes the full rewrite, which also repairs a torn tail.
    """
    basis = slot._append_basis
    if basis is None or rewrite or retired_rows is not None:
        return None
    where, identity, older, meta, old_digests, first_file_change = basis
    trimmed = disk_older - older
    kept = len(old_digests) - trimmed
    if (
        where != str(path)
        or meta != meta_str
        or trimmed < 0
        or trimmed > first_file_change
        or kept < 0
        or len(window) < kept
        or digests[:kept] != old_digests[trimmed:]
        or b"" in digests[:kept]
        or file_identity(path) != identity
    ):
        return None
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    attachments = (path.parent, path.stem)
    entries = [
        e
        for m in window[kept:]
        if (e := cp._build_message_entry(m, attachments=attachments)) is not None
    ]
    lines = [json.dumps(e) + "\n" for e in entries]
    display_verdicts.note_written_lines(history_key, lines)
    if entries:
        slot.note_disk_tail(None, entries[-1].get("ts"))
    return lines


def append_tail(path: Path, lines: list[str]) -> None:
    """Append *lines* (each ending in a newline) with one write and an fsync.

    Only after :func:`appendable_tail` proved the file is the one the last save
    wrote, so its tail is that save's newline and needs no read. A failed write
    is truncated back, leaving the file as it was.
    """
    from kiro_crew.atomic_write import append_line
    from kiro_crew.transcript_count import stamp_before_append, store_count

    if lines:
        # A stored count that matched before the append stays exact after it.
        before = stamp_before_append(path)
        append_line(path, "".join(lines)[:-1], fsync=True, check_tail=False)
        if before is not None:
            store_count(path, before[2] + _message_rows(lines))


def compose_payload(
    state: DashboardState,
    slot: _ChatSlot,
    path: Path,
    history_key: str,
    window: list[dict],
    disk_older: int,
    meta_str: str,
    *,
    rewrite: bool,
    retired_rows: list[dict] | None = None,
    digests: list[bytes] | None = None,
) -> tuple[str | StreamedPayload, str | PrefixSource, list[str], Callable[[], None]]:
    """The file a full save writes: ``(payload, frozen_prefix, foreign_lines, drop_archives)``.

    Called under the transcript lock. Archives the ambiguous dedup drops, the rows
    the file-change bound rewrote and, for a rewrite, the dropped window tail before
    the caller's atomic replace.

    The caller calls ``drop_archives`` when that replace raises. While the file is
    unchanged each archive is a second copy of rows it still holds, so it is removed,
    as compaction and rotation do. The cached prefix goes too: a retry served from it
    would write the bound's output and leave out the dedup drops without archiving
    either again.

    ``retired_rows`` names the rows a rewrite removes. With it, the rewrite keeps
    the foreign-append scan, so a row another writer appended after the caller's
    snapshot survives the rewrite instead of being dropped with the retired rows.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners
    from kiro_crew.history_rewrite import _drop_unlanded_archive, _file_identity

    before = _file_identity(path)
    archived: list[Path | None] = []

    # ── Frozen prefix (never rewritten) + freshly serialized window ──
    # Read the verbatim bytes of the on-disk lines OLDER than the
    # in-memory window (cached, O(window) on a steady flush — #5), AND
    # detect any cross-process appends that landed in the on-disk window
    # region since our last write. Then re-serialize the ENTIRE window
    # snapshot so in-place edits and reordering persist, and append the
    # foreign lines so a concurrent cross-process append (landed between
    # this save's pre-lock ``window`` snapshot and the lock) is preserved
    # rather than clobbered by the meta+frozen+window replace.
    # A window longer than the entry cache cannot hit it: this save walks
    # the window in order, so the LRU evicts each entry before the next
    # save reaches it again. Building such a window through the cache
    # would pay the key-hashing cost for a guaranteed 0% hit rate, so the
    # largest windows -- where flush cost hurts most -- go uncached. A
    # window whose payload exceeds the BYTE ceiling self-evicts the same
    # way at a far smaller message count, so it is gated too, on a cheap
    # lower-bound estimate rather than on a measurement that would itself
    # cost what the bypass saves. Gated on the same configured bounds the
    # cache evicts by, so raising them widens the cached path in step.
    cache_max_entries, cache_max_bytes = cp._entry_cache_bounds()
    build_entry = (
        cp._build_message_entry_uncached
        if len(window) > cache_max_entries
        or cp._approx_window_payload_bytes(window) > cache_max_bytes
        else cp._build_message_entry
    )
    # ``path`` is this session's transcript, so its directory and stem are
    # what pairs an attachment with the session that will delete it.
    attachments = (path.parent, path.stem)
    # The newest rows that fit the cache's bounds go through it, keyed by the
    # save's digests; older rows are built uncached. A save walks the window in
    # order, so caching more rows than fit would evict each before the next save
    # reached it, while caching this suffix leaves it as the newest entries.
    if digests is None:
        digests = row_digests(window)
    start, room = max(0, len(window) - cache_max_entries), cache_max_bytes
    for i in range(len(window) - 1, start - 1, -1):
        room -= cp._approx_window_payload_bytes(window[i : i + 1])
        if room < 0:
            start = i + 1
            break
    window_entries: list[dict] = []
    window_lines: list[str] = []
    for i, (m, digest) in enumerate(zip(window, digests)):
        if i >= start and digest:
            e, line = cp._build_message_line(m, attachments=attachments, digest=digest)
        else:
            e = cp._build_message_entry_uncached(m, attachments=attachments)
            line = "" if e is None else json.dumps(e) + "\n"
        if e is not None:
            window_entries.append(e)
            window_lines.append(line)
    # Rows this transcript has not had its display verdicts recorded for; the
    # save projects them once its write commits (display_verdicts).
    display_verdicts.note_written_lines(history_key, window_lines)
    # A rewrite archives every old line its payload does not repeat, so a bound
    # applied on that save would archive the rewritten rows a second time; the
    # next ordinary save applies it instead.
    retired_entries = (
        [e for m in retired_rows if (e := build_entry(m, attachments=attachments)) is not None]
        if retired_rows is not None
        else None
    )
    frozen_prefix, foreign_lines, _dedup_archived = _frozen_prefix_and_foreign_appends(
        slot,
        path,
        disk_older,
        window_entries,
        collect_foreign=not rewrite or retired_entries is not None,
        retired_entries=retired_entries,
        stream=not rewrite and streaming_supported(),
        bound_prefix=(
            None
            if rewrite
            else _file_change_prefix_bound(state, history_key, window_entries, archived)
        ),
        archive_dedup=lambda lines: archived.append(
            _archive_lines(
                history_key,
                lines,
                reason="foreign-dedup",
                base=state.conversation_log._dir if state.conversation_log else None,
            )
        ),
    )
    # A fresh-``ts`` disk copy folded into the window by the bounded
    # (role, content) tiebreak is redundant with a window entry, so the
    # payload does not carry it. It is nonetheless the genuinely ambiguous
    # case (indistinguishable from a distinct same-content message without
    # a stable per-message id), so ``archive_dedup`` archives it before the
    # atomic replace, and keeps it in ``foreign_lines`` when that fails.
    tail = "".join(_interleave_foreign_lines(window_entries, window_lines, foreign_lines))
    payload: str | StreamedPayload = (
        StreamedPayload(meta_str, frozen_prefix, tail)
        if isinstance(frozen_prefix, PrefixSource)
        else meta_str + frozen_prefix + tail
    )

    # Refresh the slot's ordering floor from what is actually going to
    # disk, foreign rows included. This is the only place the slot can
    # learn about a row it never observed: the lock is already held and
    # the foreign lines are already in hand, whereas reading the tail per
    # append would put file I/O on the event loop. It does not make the
    # slot fully symmetric with ConversationLog.append -- a foreign row
    # arriving BETWEEN two saves stays invisible until the next one -- but
    # it closes the reachable shape, where a subagent/cron append is
    # observed at the next flush. The monotone rule itself lives on the
    # slot (note_disk_tail), so this cannot move the floor backwards.
    slot.note_disk_tail(
        _foreign_tail_ts(foreign_lines),
        window_entries[-1].get("ts") if window_entries else None,
    )

    # Rewrite paths (rewind/regenerate/fork) intentionally TRUNCATE the
    # window, so the dropped tail must be archived first to stay
    # recoverable. The default save is a superset of what's on disk
    # (frozen prefix unchanged + same-or-grown window), so it drops
    # nothing — and we skip the O(file) archive-diff read there to keep a
    # steady flush O(window). Both sides are passed as proper
    # per-line lists so the normalized-JSON diff matches the
    # frozen-prefix lines (never archived). The archive is the precondition of
    # the caller's replace, so a failed read or archive raises and nothing is
    # written: the slot keeps ``_pending_rewrite`` and the next save retries.
    if rewrite and path.exists():
        from kiro_crew.history_projection import _split_transcript_bytes

        old_lines = _split_transcript_bytes(path.read_bytes())
        # A rewrite never streams its prefix (stream=not rewrite above).
        assert isinstance(payload, str)
        new_lines = payload.splitlines(keepends=True)
        archived.append(_archive_dropped_lines(state, history_key, old_lines, new_lines))

    def drop_archives() -> None:
        if not any(archived):
            return
        for archive in archived:
            _drop_unlanded_archive(archive, path, before)
        slot._frozen_prefix_cache = None

    return payload, frozen_prefix, foreign_lines, drop_archives
